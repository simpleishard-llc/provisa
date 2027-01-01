# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 7c2e9b14-53d8-4a6f-8e01-b94d6f27c3a5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The names a statement writes that are no relation's (REQ-913, REQ-001): a type, a function and
TABLE.

A registered table's row type is not served, wherever a statement a role wrote names a type. A
quoted function name is matched as written. ``TABLE t`` is refused as a statement that is not
served, never read as a relation named TABLE."""

# Requirements: REQ-001, REQ-039, REQ-264, REQ-266, REQ-913

from __future__ import annotations

import asyncio
from typing import Any

import psycopg
import pytest
import sqlglot

from provisa.compiler.rls import RLSContext
from provisa.compiler.served_statements import StatementNotServed, refuse_unserved
from provisa.compiler.sql_gen import CompilationContext
from provisa.compiler.sql_types import RegisteredTable
from provisa.compiler.sql_validator import READ
from provisa.compiler.stage2 import GovernanceContext
from provisa.compiler.view_expand import VIEW_MARK
from provisa.pgwire.catalog_route import CLIENT_TABLE_FUNCTIONS
from tests.sql_text import validate_sql
from tests.unit.test_relations_after_lateral import (
    _RULED,
    _WHOLE,
    database,  # noqa: F401  # a fixture
    in_org,  # noqa: F401  # a fixture
    source,  # noqa: F401  # a fixture
)
from tests.unit.test_sql_endpoint_governance import sql_client  # noqa: F401  # a fixture

# --------------------------------------------------------------------------- #
# The rule                                                                     #
# --------------------------------------------------------------------------- #

_ALL = {"id": "steward", "capabilities": [], "domain_access": ["*"]}


def _registered(table_id: int, schema: str, table: str, held_by: str = "shop") -> RegisteredTable:
    return RegisteredTable(
        table_id=table_id,
        domain_id="bank",
        schema=schema,
        table=table,
        catalog=held_by,
        physical=table,
        source_id=held_by,
    )


#: The role is served the first alone. Two sources hold a ``public.payments``.
_REGISTRY = (
    _registered(1, "public", "tbl_customer"),
    _registered(2, "public", "payments"),
    _registered(3, "public", "payments", "other"),
    _registered(4, "Hr", "Staff"),
    _registered(5, "public", "date"),
    _registered(6, "public", "object"),
)


def _gov(role_wrote: bool = True) -> GovernanceContext:
    return GovernanceContext(
        visible_columns={1: frozenset({"id", "doc"})},
        table_map={"bank.customer": 1},
        all_columns={1: [("id", "integer"), ("doc", "jsonb")]},
        role_wrote=role_wrote,
    )


def _codes(sql: str, role_wrote: bool = True, **kwargs: Any) -> set[str]:
    found = validate_sql(
        sql,
        CompilationContext(registry=_REGISTRY),
        _gov(role_wrote),
        _ALL,
        [],
        bypass_relationship_guard=True,
        **kwargs,
    )
    return {v.code for v in found}


_ROW_TYPES = [
    "public.tbl_customer",
    "PUBLIC.TBL_CUSTOMER",
    '"public"."tbl_customer"',
    "tbl_customer",
    '"tbl_customer"',
    "tbl_customer[]",
    "public.tbl_customer[][]",
    "_tbl_customer",
    "public._tbl_customer",
    "shop.public.tbl_customer",
    "public.payments",
    "payments",
    '"Hr"."Staff"',
    '"Staff"',
    "public.date",
    "object",
]


@pytest.mark.parametrize("named", _ROW_TYPES)
@pytest.mark.parametrize(
    "form",
    [
        "SELECT NULL::{}",
        "SELECT to_jsonb(CAST(NULL AS {})) FROM bank.customer",
        "SELECT c.id FROM bank.customer c WHERE NULL::{} IS NULL",
        "SELECT t.* FROM bank.customer c CROSS JOIN LATERAL jsonb_to_record(c.doc) AS t(x {})",
        "SELECT JSON_QUERY(c.doc, '$' RETURNING {}) FROM bank.customer c",
        "WITH x AS (SELECT NULL::{} AS v) SELECT v FROM x",
        "INSERT INTO bank.customer (doc) SELECT to_jsonb(NULL::{})",
    ],
    ids=["alone", "in_a_call", "where", "record", "returning", "cte", "write"],
)
def test_a_registered_tables_row_type_is_refused_wherever_a_type_is_named(form, named):
    assert "V006" in _codes(form.format(named))


@pytest.mark.parametrize(
    "call", ["_payments('{}')", "public._payments('{}')", "\"_payments\"('{}')"]
)
def test_an_array_of_a_row_type_called_as_a_function_is_refused(call):
    assert _codes(f"SELECT to_jsonb({call}) FROM bank.customer") == {"V006"}


@pytest.mark.parametrize(
    "named",
    [
        "date",
        "text",
        "int",
        "_text",
        "numeric(10, 2)",
        "timestamptz[]",
        "regclass",
        "interval",
        "double precision",
        '"char"',
        "mood",
        "public.mood",
        "public.mood[]",
        "hr.payments",
        "vector(3)",
    ],
)
def test_any_other_type_is_served(named):
    assert _codes(f"SELECT NULL::{named} FROM bank.customer") == set()


def test_a_type_a_surface_or_an_administrator_wrote_is_theirs():
    """A surface casts to its columns' own types; a view's body is its administrator's."""
    assert _codes("SELECT NULL::payments FROM bank.customer", role_wrote=False) == set()
    body = "SELECT to_jsonb(NULL::payments) AS id FROM bank.customer"
    assert _codes(f'SELECT v.id FROM (SELECT * FROM ({body}) AS "{VIEW_MARK}bank.v") v') == set()


_FROM = "SELECT c.id FROM bank.customer c CROSS JOIN "


@pytest.mark.parametrize("before", ["LATERAL ", "LATERAL pg_catalog."])
@pytest.mark.parametrize("name", ["JSONB_EACH", "Jsonb_Each"])
def test_a_quoted_function_name_is_matched_as_written(before, name):
    assert _codes(f'{_FROM}{before}"{name}"(c.doc) t') == {"V006"}
    assert _codes(f'{_FROM}{before}"{name.lower()}"(c.doc) t') == set()
    assert _codes(f"{_FROM}{before}{name}(c.doc) t") == set()


@pytest.mark.parametrize("before", ["", "pg_catalog.", "LATERAL "])
def test_a_catalog_statements_quoted_function_is_matched_as_written(before):
    given = {"table_functions": CLIENT_TABLE_FUNCTIONS}
    assert _codes(f'{_FROM}{before}"ACLEXPLODE"(c.doc) t', **given) == {"V006"}
    assert _codes(f'{_FROM}{before}"aclexplode"(c.doc) t', **given) == set()
    assert _codes(f"{_FROM}{before}ACLEXPLODE(c.doc) t", **given) == set()


def test_a_quoted_command_is_called_by_its_registered_name():
    given = {"table_functions": frozenset({"score"})}
    assert _codes(f'{_FROM}"Score"(1) t', **given) == set()


def test_a_function_that_acts_on_its_server_is_refused_however_it_is_quoted():
    assert _codes("SELECT \"PG_READ_FILE\"('a') FROM bank.customer") == {"V007"}


@pytest.mark.parametrize(
    "sql",
    [
        "TABLE people",
        "table people",
        "WITH x AS (TABLE people) SELECT * FROM x",
        "SELECT * FROM (TABLE people) t",
        "SELECT * FROM (TABLE people)",
        "SELECT 1 FROM a JOIN (table people) t ON true",
        "INSERT INTO people TABLE other",
        "INSERT INTO people (TABLE other)",
        "SELECT (TABLE other)",
        "SELECT * FROM (DESCRIBE people) t",
        "SELECT * FROM (PIVOT people ON id USING max(id)) t",
    ],
)
def test_a_command_in_a_querys_place_is_refused_plainly(sql):
    with pytest.raises(StatementNotServed):
        refuse_unserved(sqlglot.parse_one(sql, read=READ))


@pytest.mark.parametrize(
    "sql",
    [
        'SELECT * FROM "table" t',
        'SELECT * FROM ("table" t)',
        "INSERT INTO people VALUES (1)",
        "INSERT INTO people (id) SELECT id FROM other",
        "INSERT INTO people DEFAULT VALUES",
        "MERGE INTO people p USING other o ON p.id = o.id "
        "WHEN NOT MATCHED THEN INSERT (id) VALUES (o.id)",
    ],
)
def test_what_is_no_command_is_served(sql):
    refuse_unserved(sqlglot.parse_one(sql, read=READ))


# --------------------------------------------------------------------------- #
# What each client is answered                                                 #
# --------------------------------------------------------------------------- #

_ASKED = [
    "SELECT to_jsonb(jsonb_populate_record(NULL::public.people, '{\"id\": 1}'))::text AS j "
    "FROM public.people",
    "SELECT to_jsonb('(1,,,,)'::people)::text AS j FROM public.people",
    "SELECT to_jsonb('{}'::_people || NULL::public.people)::text AS j FROM public.people",
    "SELECT to_jsonb(public._people('{\"(1,,,,)\"}'))::text AS j FROM public.people",
    "SELECT to_jsonb(t.x)::text AS j FROM public.people p CROSS JOIN LATERAL "
    'jsonb_to_record(\'{"x": {"id": 1}}\'::jsonb) AS t(x public.people)',
    "SELECT to_jsonb(NULL::public.people) AS j",
    "SELECT t.* FROM pg_catalog.pg_class c CROSS JOIN LATERAL "
    "jsonb_populate_record(NULL::public.people, '{}') t",
]


async def _refused(ask: Any) -> None:
    """Each statement is refused by the rule; a failure names it by its place alone."""
    wrong = []
    for role in (_RULED, _WHOLE):
        for i, sql in enumerate(_ASKED):
            said = await ask(role, sql)
            if "V006" not in said or "region" in said:
                wrong.append(f"{role} {i}")
    assert not wrong, wrong


async def test_over_http(sql_client, source):  # noqa: F811
    async def ask(role: str, sql: str) -> str:
        got = await sql_client.post(
            "/data/sql", json={"sql": sql, "role": role}, headers={"x-provisa-role": role}
        )
        return got.text

    await _refused(ask)


async def test_over_pgwire(source):  # noqa: F811
    from tests.unit.pgwire.test_wire_protocol import _free_port, _make_server

    port = _free_port()
    server = _make_server(port)

    def read(role: str, sql: str) -> str:
        given: dict[str, Any] = {"host": "127.0.0.1", "port": port, "user": role, "password": "x"}
        with psycopg.connect(**given, dbname="provisa", autocommit=True) as conn:
            try:
                return str(conn.execute(sql.encode()).fetchall())
            except psycopg.Error as refused:
                return str(refused)

    async def ask(role: str, sql: str) -> str:
        return await asyncio.to_thread(read, role, sql)

    try:
        await _refused(ask)
    finally:
        server.shutdown()


@pytest.mark.parametrize("ruled", [True, False], ids=["row_rule", "hidden_column_alone"])
async def test_an_insert_of_a_whole_table_is_refused_plainly(sql_client, source, ruled):  # noqa: F811
    _, state = source
    if not ruled:
        state.rls_contexts[_RULED] = RLSContext.empty()
    sql = "INSERT INTO public.people TABLE public.people"
    got = await sql_client.post(
        "/data/sql", json={"sql": sql, "role": _RULED}, headers={"x-provisa-role": _RULED}
    )
    assert got.status_code == 400, got.text
    assert got.json()["code"] == "data.statement_not_served"
