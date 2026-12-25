# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 5d1c9e37-6b84-4f2a-9c05-e7a3182f4b60
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every relation of a statement is judged by one rule, wherever it stands (REQ-001, REQ-266).

A relation is a registered table, a CTE, a row generator, or a function a client's statement may
read as one. What follows LATERAL is judged as what stands without it, and an item of a kind the
validator does not know is refused. The LATERAL forms that read only what the statement was given
-- a correlated subquery, unnest, generate_series, PostgreSQL's functions of JSON -- are answered,
of the rows and columns the role is served."""

# Requirements: REQ-001, REQ-039, REQ-266

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock

import duckdb
import psycopg
import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.rls import RLSContext, RuleMap, read_rule
from provisa.compiler.sql_gen import CompilationContext
from provisa.compiler.sql_validator import READ, GovernanceRefused
from provisa.compiler.stage2 import GovernanceContext
from provisa.compiler.view_expand import VIEW_MARK
from provisa.executor.pool import SourcePool
from provisa.pgwire.catalog_route import CLIENT_TABLE_FUNCTIONS
from tests.embedded_pg import PASSWORD, ROLE
from tests.governed_pg import governed_database
from tests.sql_text import validate_sql
from tests.unit import test_mutation_answers_by_role as served_table
from tests.unit.test_sql_endpoint_governance import sql_client  # noqa: F401  # a fixture

# --------------------------------------------------------------------------- #
# The rule                                                                     #
# --------------------------------------------------------------------------- #

_ALL = {"id": "steward", "capabilities": [], "domain_access": ["*"]}


def _gov() -> GovernanceContext:
    return GovernanceContext(
        rls_rules={},
        masking_rules={},
        visible_columns={1: frozenset({"id", "doc"})},
        table_map={"bank.customer": 1},
        all_columns={1: [("id", "integer"), ("doc", "jsonb")]},
        limit_ceiling=None,
        sample_size=None,
    )


def _codes(sql: str | exp.Expr, **kwargs: Any) -> set[str]:
    found = validate_sql(
        sql, CompilationContext(), _gov(), _ALL, [], bypass_relationship_guard=True, **kwargs
    )
    return {v.code for v in found}


_FROM = "SELECT c.id FROM bank.customer c "
_REFUSED = [
    "CROSS JOIN LATERAL f('a') t",
    "CROSS JOIN LATERAL \"f\"('a') t",
    "CROSS JOIN LATERAL f('a') WITH ORDINALITY AS t(v, n)",
    "LEFT JOIN LATERAL f('a') t ON true",
    ", LATERAL f('a') t",
    "CROSS JOIN LATERAL evil.f('a') t",
    "CROSS JOIN LATERAL cat.evil.f('a') t",
    "CROSS JOIN LATERAL f('a').g t",
    "CROSS JOIN LATERAL pg_catalog.f('a') t",
    "CROSS JOIN LATERAL evil.unnest(ARRAY[1]) t",
    "CROSS JOIN LATERAL cat.pg_catalog.unnest(ARRAY[1]) t",
    "CROSS JOIN LATERAL evil.generate_series(1, 2) t",
    "CROSS JOIN evil.generate_series(1, 2) t",
    "CROSS JOIN cat.pg_catalog.generate_series(1, 2) t",
    "CROSS JOIN LATERAL evil.jsonb_each(c.doc) t",
    "CROSS JOIN LATERAL explode(ARRAY[1]) t",
    "CROSS JOIN LATERAL jsonb_populate_record(CAST(NULL AS bank.customer), c.doc) t",
    "CROSS JOIN LATERAL upper('a') t",
    "CROSS JOIN LATERAL current_user t",
    "CROSS JOIN LATERAL CAST('a' AS text) t",
    "CROSS JOIN LATERAL read_csv('a') t",
    "CROSS JOIN LATERAL read_parquet('a') t",
    "CROSS JOIN LATERAL TABLE(f('a')) t",
    "CROSS JOIN LATERAL (f('a')) t",
    "CROSS JOIN LATERAL (LATERAL f('a')) t",
    "CROSS JOIN LATERAL (SELECT * FROM f('a')) t",
    "CROSS JOIN LATERAL (SELECT * FROM bank.other) t",
    "CROSS JOIN LATERAL (SELECT 1 FROM (VALUES (1)) v CROSS JOIN LATERAL f('a') u) t",
    "CROSS JOIN LATERAL bank.other t",
    "CROSS JOIN LATERAL other",
    "CROSS JOIN LATERAL $1 t",
    "CROSS JOIN LATERAL unnest(ARRAY(SELECT v FROM f('a') AS t(v))) t",
    "CROSS JOIN LATERAL unnest(ARRAY[1]) t CROSS JOIN LATERAL f('a') u",
    "CROSS APPLY f('a') t",
    "OUTER APPLY f('a') t",
    "LATERAL VIEW f('a') t",
    "JOIN f('a') t ON true",
    "JOIN f(generate_series(1, 2)) t ON true",
    "CROSS JOIN ROWS FROM (f('a'), generate_series(1, 2)) t",
    "CROSS JOIN (LATERAL f('a')) t",
    "CROSS JOIN f('a') PIVOT(max(v) FOR k IN ('x')) t",
    "WHERE c.id IN (SELECT 1 FROM (VALUES (1)) v CROSS JOIN LATERAL f('a') t)",
    "WHERE EXISTS (SELECT 1 FROM LATERAL f('a') t)",
]
_REFUSED_WHOLE = [
    "SELECT t.* FROM LATERAL f('a') t",
    "SELECT t.* FROM TABLE(f('a')) t",
    "WITH x AS (SELECT t.* FROM LATERAL f('a') t) SELECT * FROM x",
    "SELECT c.id FROM bank.customer c UNION ALL SELECT t.v FROM LATERAL f('a') AS t(v)",
    "PIVOT f('a') ON k USING max(v)",
    "UPDATE bank.customer SET id = t.v FROM LATERAL f('a') AS t(v)",
    "DELETE FROM bank.customer USING LATERAL f('a') AS t(v) WHERE id = t.v",
    "DELETE FROM LATERAL f('a')",
    "MERGE INTO bank.customer c USING LATERAL f('a') AS t(v) ON c.id = t.v "
    "WHEN MATCHED THEN DELETE",
    "INSERT INTO bank.customer (id) SELECT t.v FROM LATERAL f('a') AS t(v)",
    "INSERT INTO FUNCTION f('a') SELECT id FROM bank.customer",
]


def _numbered(statements: list[str]) -> list[Any]:
    return [pytest.param(s, id=str(i)) for i, s in enumerate(statements)]


@pytest.mark.parametrize("sql", _numbered([_FROM + r for r in _REFUSED] + _REFUSED_WHOLE))
def test_a_relation_that_is_not_governed_is_refused_wherever_it_stands(sql):
    assert "V006" in _codes(sql)


@pytest.mark.parametrize("kind", ["pivot", "describe", "command"])
def test_an_item_of_a_kind_the_check_does_not_know_is_refused(kind):
    held = exp.table_("customer", db="bank")
    item = {
        "pivot": lambda: exp.Subquery(this=exp.Pivot(this=held), alias="t"),
        "describe": lambda: exp.Subquery(this=exp.Describe(this=held), alias="t"),
        "command": lambda: exp.Command(this="SHOW"),
    }[kind]()
    from provisa.compiler.sql_validator import _check_registered_relations

    for tree in (
        exp.Select(expressions=[exp.Star()], from_=exp.From(this=item.copy())),
        exp.Select(
            expressions=[exp.Star()],
            from_=exp.From(this=held.copy()),
            joins=[exp.Join(this=item.copy())],
        ),
    ):
        found = _check_registered_relations(tree, _gov(), CompilationContext())
        assert [v.code for v in found] == ["V006"]


_JSON = [
    f"{kind}_{gives}"
    for kind in ("json", "jsonb")
    for gives in ("array_elements", "array_elements_text", "each", "each_text", "object_keys")
] + ["jsonb_path_query"]
_KEPT = [
    "CROSS JOIN LATERAL (SELECT d.id FROM bank.customer d WHERE d.id = c.id) t",
    "CROSS JOIN LATERAL (SELECT c.id UNION ALL SELECT 9) t",
    "CROSS JOIN LATERAL (VALUES (c.id)) t",
    "CROSS APPLY (SELECT c.id AS n) t",
    "CROSS JOIN LATERAL unnest(ARRAY[c.id]) t",
    "CROSS JOIN LATERAL unnest(ARRAY[c.id]) WITH ORDINALITY AS t(v, n)",
    "CROSS JOIN LATERAL pg_catalog.unnest(ARRAY[c.id]) t",
    "CROSS JOIN LATERAL generate_series(1, c.id) t",
    "CROSS JOIN LATERAL pg_catalog.generate_series(1, c.id) t",
    "CROSS JOIN pg_catalog.generate_series(1, 2) t",
    "CROSS JOIN LATERAL jsonb_to_recordset(c.doc) AS t(a int)",
    "CROSS JOIN LATERAL json_to_record(c.doc) AS t(a int)",
    "CROSS JOIN LATERAL pg_catalog.jsonb_each(c.doc) t",
    *(f"CROSS JOIN LATERAL {name}(c.doc) t" for name in _JSON),
]


@pytest.mark.parametrize("sql", _numbered([_FROM + r for r in _KEPT]))
def test_a_lateral_that_reads_what_it_is_given_is_admitted(sql):
    assert _codes(sql) == set()


def test_a_lateral_function_of_a_column_the_role_is_not_served_is_refused():
    assert _codes(_FROM + "CROSS JOIN LATERAL jsonb_each(c.secret) t") == {"V003"}


def test_a_catalog_statement_reads_its_functions_after_lateral():
    sql = _FROM + "CROSS JOIN LATERAL pg_catalog.aclexplode(c.doc) t"
    assert _codes(sql, table_functions=CLIENT_TABLE_FUNCTIONS) == set()
    assert _codes(sql) == {"V006"}
    evil = _FROM + "CROSS JOIN LATERAL evil.aclexplode(c.doc) t"
    assert _codes(evil, table_functions=CLIENT_TABLE_FUNCTIONS) == {"V006"}


def test_a_command_is_a_relation_only_where_it_is_run():
    """A call after LATERAL is not run as the command, so its name admits no function there."""
    given = {"table_functions": frozenset({"f"})}
    assert _codes(_FROM + "JOIN f('a') t ON true", **given) == set()
    assert _codes(_FROM + "CROSS JOIN LATERAL f('a') t", **given) == {"V006"}


@pytest.mark.parametrize(
    ("relation", "codes"), [("f('a')", {"V006"}), ("jsonb_each(c.doc)", set())], ids=["0", "1"]
)
def test_a_views_definition_is_judged_by_the_same_rule(relation, codes):
    body = f"SELECT c.id FROM bank.customer c CROSS JOIN LATERAL {relation} t"
    assert _codes(f'SELECT v.id FROM (SELECT * FROM ({body}) AS "{VIEW_MARK}bank.v") v') == codes


# --------------------------------------------------------------------------- #
# What each client is answered                                                 #
# --------------------------------------------------------------------------- #

_TYPES = {"id": "integer", "name": "varchar", "note": "varchar", "region": "varchar"} | {
    "doc": "jsonb"
}
_HIDDEN = "hidden-value"
_RULED, _WHOLE = "ruled", "whole"
_PEOPLE = "FROM public.people p CROSS JOIN LATERAL "

#: Read through no registered table: refused for every role on every client.
_NOT_GOVERNED = [
    f"SELECT t.* {_PEOPLE}query('SELECT note, name FROM public.people') t",
    f"SELECT t.* {_PEOPLE}query_table('people') t",
    f"SELECT t.* {_PEOPLE}duckdb_databases() t",
    f"SELECT t.v {_PEOPLE}regexp_split_to_table(p.note, 'q') AS t(v)",
    "SELECT t.* FROM LATERAL query('SELECT note, name FROM public.people') t",
    "SELECT t.x FROM public.people p, ROWS FROM (query('SELECT 1 AS x')) AS t(x)",
]
#: Each statement answered on both sources, with the ruled role's rows and the whole role's.
_ANSWERED = [
    (
        f"SELECT t.n {_PEOPLE}(SELECT q.note AS n FROM public.people q WHERE q.id = p.id) AS t",
        ["n1"],
        ["n1", _HIDDEN],
    ),
    (f"SELECT t.x {_PEOPLE}unnest(ARRAY[p.id, 7]) AS t(x)", [1, 7], [1, 3, 7, 7]),
    (f"SELECT t.x {_PEOPLE}generate_series(1, p.id) AS t(x)", [1], [1, 1, 2, 3]),
]
#: PostgreSQL's functions of a served JSON column, on a PostgreSQL source.
_ANSWERED_JSON = [
    (f"SELECT t.v {_PEOPLE}jsonb_array_elements_text(p.doc) AS t(v)", ["10"], ["10", "30"]),
    (f"SELECT t.v {_PEOPLE}jsonb_path_query(p.doc, '$[0]') AS t(v)", ["10"], ["10", "30"]),
]


@pytest.fixture(scope="module")
def database(embedded_postgres):
    return governed_database(embedded_postgres, "test_relations_after_lateral").dsn


@pytest.fixture
def in_org(bind_org):
    """The org bound where the test runs: an async fixture's own context is not the test's."""
    bind_org("org-a")


@pytest.fixture(params=["postgresql", "duckdb"])
async def source(request, database, embedded_postgres, tmp_path, in_org):
    """The table on one source, served to a role that sees everything and to one with a row rule
    and a hidden column."""
    import provisa.api.app as app_mod
    from provisa.pgwire import governed_plan

    # Undone when the test ends, before a client it asked first puts its own state back.
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(governed_plan, "_rebuild_in_progress", lambda: False)
        patched.setattr(served_table, "_TYPES", _TYPES)
        patched.setattr(served_table, "_ROLES", {_WHOLE: (set(), {}), _RULED: ({"name"}, {})})
        on_pg = request.param == "postgresql"
        path = str(tmp_path / "shop.duckdb")
        made = [
            "CREATE SCHEMA IF NOT EXISTS public",
            "DROP TABLE IF EXISTS public.people",
            "CREATE TABLE public.people (id integer PRIMARY KEY, name varchar, note varchar, "
            f"region varchar, doc {'jsonb' if on_pg else 'json'})",
            f"INSERT INTO public.people VALUES (1, '{_HIDDEN}', 'n1', 'north', '[10]'), "
            f"(3, '{_HIDDEN}', '{_HIDDEN}', 'south', '[30]')",
        ]
        if on_pg:
            with psycopg.connect(database, autocommit=True) as conn:
                for statement in made:
                    conn.execute(statement)
        else:
            with duckdb.connect(path) as conn:
                for statement in made:
                    conn.execute(statement)
        pool = SourcePool()
        name = "test_relations_after_lateral" if on_pg else path
        host, port = ("127.0.0.1", embedded_postgres.port) if on_pg else ("", 0)
        await pool.add("shop", request.param, host, port, name, ROLE, PASSWORD, made_at=0)
        shop = served_table._Served(request.param, pool, "public", None, None)
        state = shop.state
        state.rls_contexts[_RULED] = RLSContext(
            rules=RuleMap({served_table._TABLE_ID: read_rule("region = 'north'")})
        )
        state.auth_config, state.auth_middleware_active, state.multitenancy = None, False, False
        state.schemas, state.org_id, state.flight_global_cap = shop.schemas, "org-a", 0
        state.settings_overrides = {"derived_roles": []}
        state.config.default_org_id = "org-a"
        patched.setattr(app_mod, "state", state, raising=False)
        patched.setattr(app_mod, "ensure_serving_runtime", AsyncMock())
        try:
            yield request.param, state
        finally:
            await pool.close_all()


async def _judge(ask: Any, kind: str) -> None:
    """Ask each statement through ``ask(role, sql)``, which gives the rows' values as text or the
    refusal as text. A failure names the statement by its place, and none of what was read."""
    wrong = []
    for role in (_RULED, _WHOLE):
        for i, sql in enumerate(_NOT_GOVERNED):
            said = await ask(role, sql)
            if not isinstance(said, str) or "V006" not in said:
                wrong.append(f"{role} not refused {i}")
        answered = _ANSWERED + (_ANSWERED_JSON if kind == "postgresql" else [])
        for i, (sql, ruled, whole) in enumerate(answered):
            said = await ask(role, sql)
            expected = ruled if role == _RULED else whole
            if isinstance(said, str) or sorted(map(str, said)) != sorted(map(str, expected)):
                wrong.append(f"{role} not answered {i}")
    assert not wrong, wrong


async def test_over_http(sql_client, source):  # noqa: F811
    kind, _ = source

    async def ask(role: str, sql: str) -> Any:
        got = await sql_client.post(
            "/data/sql", json={"sql": sql, "role": role}, headers={"x-provisa-role": role}
        )
        if got.status_code != 200:
            return got.text
        (rows,) = got.json()["data"].values()
        return [value for row in rows for value in row.values()]

    await _judge(ask, kind)


async def test_over_pgwire(source):
    from tests.unit.pgwire.test_wire_protocol import _free_port, _make_server

    kind, _ = source
    port = _free_port()
    server = _make_server(port)

    def read(role: str, sql: str) -> Any:
        given = {"host": "127.0.0.1", "port": port, "user": role, "password": "x"}
        with psycopg.connect(**given, dbname="provisa", autocommit=True) as conn:
            try:
                return [value for row in conn.execute(sql.encode()) for value in row]
            except psycopg.Error as refused:
                return str(refused)

    async def ask(role: str, sql: str) -> Any:
        return await asyncio.to_thread(read, role, sql)

    try:
        await _judge(ask, kind)
    finally:
        server.shutdown()


@pytest.mark.parametrize("by", ["ticket", "flight_sql"])
async def test_over_flight(source, by):
    import adbc_driver_flightsql.dbapi as flight_sql
    import adbc_driver_manager
    import pyarrow as pa
    import pyarrow.flight as fl

    from provisa.api.flight.server import ProvisaFlightServer

    kind, state = source
    server = ProvisaFlightServer(state, location="grpc://127.0.0.1:0")
    uri = f"grpc://127.0.0.1:{server.port}"

    def ticket(role: str, sql: str) -> list[Any]:
        with fl.connect(uri) as client:
            asked = fl.Ticket(json.dumps({"query": sql, "role": role}).encode())
            rows = client.do_get(asked).read_all().to_pylist()
        return [value for row in rows for value in row.values()]

    def statement(role: str, sql: str) -> list[Any]:
        header = {"adbc.flight.sql.rpc.call_header.x-provisa-role": role}
        with flight_sql.connect(uri, db_kwargs=header) as conn, conn.cursor() as cursor:
            cursor.execute(sql)
            return [value for row in cursor.fetchall() for value in row]

    def read(role: str, sql: str) -> Any:
        try:
            return (ticket if by == "ticket" else statement)(role, sql)
        except (pa.ArrowException, adbc_driver_manager.Error) as refused:
            return str(refused)

    async def ask(role: str, sql: str) -> Any:
        return await asyncio.to_thread(read, role, sql)

    try:
        await _judge(ask, kind)
    finally:
        await asyncio.to_thread(server.shutdown)


@pytest.mark.parametrize("sdl_joins", [True, False], ids=["graphql", "cypher_and_sparql"])
async def test_a_compiled_statement_is_judged_by_the_same_rule(source, sdl_joins):
    """GraphQL, Cypher and SPARQL hand the pipeline a tree through one entry."""
    from provisa.compiler.directives import NO_CACHE_HINT
    from provisa.compiler.params import EntryStatement
    from provisa.pgwire import _pipeline

    _, state = source

    async def ask(role: str, sql: str) -> Any:
        tree = sqlglot.parse_one(sql, read=READ)
        plan = await _pipeline._govern_and_route_compiled(
            EntryStatement(tree=tree, text=tree.sql(dialect="postgres"), params=()),
            role,
            state=state,
            cache_hint=NO_CACHE_HINT,
            sdl_joins=sdl_joins,
        )
        return [value for row in (await _pipeline._execute_plan(plan, state)).rows for value in row]

    for role in (_RULED, _WHOLE):
        for sql in _NOT_GOVERNED:
            with pytest.raises(GovernanceRefused, match="V006"):
                await ask(role, sql)
    for sql, ruled, _ in _ANSWERED:
        assert sorted(map(str, await ask(_RULED, sql))) == sorted(map(str, ruled))


@pytest.mark.parametrize("before", ["CROSS JOIN", "CROSS JOIN LATERAL"], ids=["plain", "lateral"])
@pytest.mark.parametrize(
    ("relation", "refused"),
    [("query('SELECT 1 AS v')", True), ("generate_series(1, 2)", False)],
    ids=["not_governed", "generator"],
)
async def test_a_read_of_a_view_judges_the_relations_of_its_definition(
    monkeypatch, before, relation, refused
):
    """The view as its reader names it, expanded and judged by the pipeline."""
    from tests.unit.test_view_inputs_in_service import _build, _read_the_view, _view

    body = f'SELECT o.id FROM "sales"."orders" o {before} {relation} AS t(v)'
    state = _build(monkeypatch, view=_view(body), withdrawn=[])
    if refused:
        with pytest.raises(GovernanceRefused, match="V006"):
            await _read_the_view(state)
    else:
        assert '"orders"' in await _read_the_view(state)


#: Bolt's message tags: a record, and a refusal.
_RECORD, _FAILURE = 0x71, 0x7F


async def _bolt(cypher: str) -> dict[int, list[Any]]:
    """What the ruled role is sent for ``cypher``, by message tag."""
    from unittest.mock import patch

    from tests.unit.test_bolt_show_databases import _make_session
    from tests.unit.test_bolt_tx_results_by_qid import _said

    session, writer = _make_session([_RULED])
    with patch.object(session, "_resolve_db", return_value=(_RULED, False)):
        await session.handle_run([cypher, {}, {}])
        pulled = session.handle_pull([{"n": -1}])
        if asyncio.iscoroutine(pulled):
            await pulled
    said: dict[int, list[Any]] = {}
    for tag, fields in await _said(writer):
        said.setdefault(tag, []).append(fields)
    return said


@pytest.mark.parametrize(
    "cypher",
    [
        "CALL query('SELECT name FROM public.people') YIELD name RETURN name",
        "UNWIND query('SELECT name FROM public.people') AS x RETURN x",
        "MATCH (p:People) UNWIND query('SELECT name FROM public.people') AS x RETURN x",
        "MATCH (p:People) CALL { WITH p UNWIND query('SELECT name FROM public.people') AS x "
        "RETURN x } RETURN x",
    ],
    ids=["0", "1", "2", "3"],
)
async def test_cypher_reads_no_function_as_a_relation(source, cypher):
    """Cypher has no way to write one: the call is refused as it is read. The same session
    answers the role's own rows."""
    assert (await _bolt("MATCH (p:People) RETURN p.id"))[_RECORD] == [[[1]]]
    said = await _bolt(cypher)
    assert _RECORD not in said
    ((failure,),) = said[_FAILURE]
    assert "'query'" in failure["message"]  # unknown to Cypher, by its name
