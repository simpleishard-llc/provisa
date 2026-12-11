# Copyright (c) 2026 Kenneth Stott
# Canary: cd81bbbb-a533-4ff4-89cc-270a561a664d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: a decision about a statement reads its tree, not the text ``.sql()`` renders of it.

Each behaviour test below is a statement whose rendered text and tree disagree: a keyword in a
name or a string literal, a size parameter in a type's text."""

# Requirements: REQ-913

from __future__ import annotations

from types import SimpleNamespace

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.pgwire.client_statement import ClientStatement
from provisa.transpiler.node_names import pg_call_name, pg_type_name
from tests.write_governance import grants_over

# -- the names read from the nodes ---------------------------------------------------------------

_TYPES = [
    "int", "int4", "bigint", "smallint", "real", "double precision", "float(10)", "numeric",
    "numeric(10,2)", "decimal(5)", "text", "varchar", "varchar(10)", "character varying(3)",
    "char", "char(4)", '"char"', "name", "bytea", "boolean", "date", "time", "timetz",
    "timestamp", "timestamp(3)", "timestamptz", "timestamptz(6)", "interval", "interval day",
    "interval day to second", "interval(3)", "json", "jsonb", "jsonpath", "uuid", "xml", "money",
    "inet", "oid", "regclass", "regtype", "regprocedure", "pg_catalog.regclass",
    "pg_catalog.text", "oidvector", "tid", "pg_node_tree", "record", "tsvector", "cstring",
    "int[]", "text[]", "int[][]", "bit(3)", "varbit(5)", "point", "int4range", '"MyType"',
    "public.mytype", "_int4",
]  # fmt: skip


def _cast_to(type_text: str) -> exp.DataType:
    cast = sqlglot.parse_one(f"SELECT CAST(x AS {type_text})", read="postgres").find(exp.Cast)
    assert cast is not None
    return cast.to


@pytest.mark.parametrize("type_text", _TYPES)
def test_a_sized_type_name_is_the_name_postgres_writes(type_text):
    data_type = _cast_to(type_text)
    assert pg_type_name(data_type, sized=True) == data_type.sql(dialect="postgres").lower()


@pytest.mark.parametrize(
    ("type_text", "name"),
    [
        ("varchar(10)", "varchar"),
        ("numeric(10,2)", "decimal"),
        ("interval day to second", "interval"),
        ("bit(3)", "bit"),
        ("int", "int"),
        ("double precision", "double precision"),
        ("pg_catalog.regclass", "pg_catalog.regclass"),
        ('"char"', '"char"'),
        ("text[]", "text[]"),
    ],
)
def test_a_type_name_has_no_size(type_text, name):
    assert pg_type_name(_cast_to(type_text)) == name


@pytest.mark.parametrize(
    ("call", "name"),
    [
        ("json_each(x)", "json_each"),
        ("generate_series(1, 3)", "generate_series"),
        ("string_agg(v, ',')", "string_agg"),
        ("date_trunc('day', v)", "date_trunc"),
        ("percentile_cont(0.5)", "percentile_cont"),
        ("lower(v)", "lower"),
        ('"MyFn"(1)', "myfn"),
    ],
)
def test_a_call_is_named_as_postgres_names_it(call, name):
    node = sqlglot.parse_one(f"SELECT {call}", read="postgres").selects[0]
    assert pg_call_name(node) == name


# -- a cast names an unaliased column by its type, not the type's size ----------------------------


@pytest.mark.parametrize(
    ("sql", "name"),
    [
        ("SELECT '101'::bit(3)", "bit"),
        ("SELECT '1 day'::interval day", "interval"),
    ],
)
def test_a_cast_names_its_column_by_the_type_without_its_size(sql, name):
    from provisa.compiler.result_shape import name_as_postgres

    tree = sqlglot.parse_one(sql, read="postgres")
    assert isinstance(tree, exp.Query)
    name_as_postgres(tree)
    assert tree.selects[0].alias == name


# -- ON CONFLICT DO NOTHING takes no update grant, whatever its constraint is called -------------


def _insert_only_gov():
    from provisa.compiler.stage2 import GovernanceContext

    gov = GovernanceContext()
    gov.role_id = "writer"
    gov.can_write = True
    gov.table_map = {"account": 1, "sf.account": 1}
    gov.all_columns = {1: [("id", "varchar"), ("name", "varchar")]}
    gov.write_grants = {1: {"insert": grants_over("writer", ["id", "name"])["insert"]}}
    gov.write_ops = {1: frozenset({"insert"})}
    gov.write_returns_rows = {1: True}
    gov.write_refused_forms = {1: frozenset()}
    return gov


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO sf.account (id, name) VALUES ('1', 'A') "
        "ON CONFLICT ON CONSTRAINT update_key DO NOTHING",
        "INSERT INTO sf.account (id, name) VALUES ('1', 'A') "
        "ON CONFLICT (id) WHERE name = 'UPDATE' DO NOTHING",
    ],
)
def test_on_conflict_do_nothing_needs_no_update_grant(sql):
    from provisa.compiler.write_admission import admit_write

    admit_write(sqlglot.parse_one(sql, read="postgres"), _insert_only_gov())


def test_on_conflict_do_update_still_needs_the_update_grant():
    from provisa.compiler.write_admission import WriteNotAdmitted, admit_write

    sql = (
        "INSERT INTO sf.account (id, name) VALUES ('1', 'A') "
        "ON CONFLICT (id) DO UPDATE SET name = 'B'"
    )
    with pytest.raises(WriteNotAdmitted):
        admit_write(sqlglot.parse_one(sql, read="postgres"), _insert_only_gov())


# -- a minted session refuses a setting naming a principal, not a value saying "role" ------------

_ORDERS = "sales.orders"
_STATE = SimpleNamespace(tracked_functions={}, tracked_webhooks={})


@pytest.mark.parametrize(
    "sql",
    [
        "SET application_name = 'my role'",
        "SET search_path = role",
        "SHOW role",
    ],
)
def test_a_minted_session_takes_a_setting_that_only_mentions_a_role(sql):
    from provisa.pgwire import minted

    minted.refuse_outside_call(ClientStatement(sql), (_ORDERS,), _STATE)


@pytest.mark.parametrize(
    "sql",
    [
        "SET role = admin",
        "SET SESSION role = admin",
        'SET "role" = admin',
        "SET session_authorization = admin",
        "SET LOCAL provisa.role = 'admin'",
        'SET "provisa.role" = admin',
        "SET ROLE admin",
        "SET LOCAL ROLE admin",
        "SET SESSION AUTHORIZATION admin",
        "RESET ROLE",
        "RESET SESSION AUTHORIZATION",
        "RESET provisa.role",
    ],
)
def test_a_minted_session_refuses_a_setting_naming_a_principal(sql):
    from provisa.pgwire import minted
    from provisa.pgwire.minted import CallTokenRefused

    with pytest.raises(CallTokenRefused):
        minted.refuse_outside_call(ClientStatement(sql), (_ORDERS,), _STATE)
