# Copyright (c) 2026 Kenneth Stott
# Canary: 2f9a12aa-c419-4362-adea-a4aa2f52bc9e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A command of a source is the one function of it a steward registered (REQ-870, REQ-1156,
REQ-1928), over launched servers on DuckDB, PostgreSQL and ClickHouse (chDB) engines with two
PostgreSQL sources: the same name on the other source, another function of the same name on its
own, one a temporary table's row is given to, and one a cast to the source's type runs, are none
of them the command. Each function here counts its calls where it is.

``twice`` is registered of ``sales-pg`` with an integer, assigned to ``org_admin`` and ``writer``."""

# Requirements: REQ-870, REQ-1156, REQ-1928, REQ-001

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from psycopg import sql as pg_sql

from tests.helpers import config_write_grants
from tests.integration.worker_boot_harness import WorkerBoot, _config
from tests.integration.test_command_admission_every_surface import (
    _bolt,
    _cypher_http,
    _flight,
    _flight_sql,
    _graphql,
    _grpc_generic,
    _mcp,
)
from tests.integration.test_command_admission_every_surface import _http as _post
from tests.unit.test_statement_calls import _http
from tests.unit.test_http_graphql_adapter import (
    _launched,
    postgres,  # noqa: F401 -- a fixture
)

_COUNTED = """
CREATE TABLE public.counted (n integer);
INSERT INTO public.counted VALUES (0);
CREATE FUNCTION public.tally(i integer) RETURNS integer LANGUAGE sql SECURITY DEFINER AS
    $$ UPDATE public.counted SET n = n + 1 RETURNING i $$;
"""
_SETUP = (
    _COUNTED
    + """
CREATE TABLE public.trips (
    id integer PRIMARY KEY, meter bigint, picked_up timestamptz, dropped_off timestamp, day date,
    fare numeric(10, 2), distance double precision, shared boolean, zone text);
INSERT INTO public.trips VALUES
    (1, 1, NULL, NULL, '2024-01-01', 1.5, 1, true, 'z1'),
    (2, 2, NULL, NULL, '2024-01-01', 1.5, 2, true, 'z2');
CREATE FUNCTION public.twice(i integer) RETURNS integer LANGUAGE sql IMMUTABLE AS
    $$ SELECT i * 2 $$;
CREATE FUNCTION public.twice(t text) RETURNS integer LANGUAGE sql SECURITY DEFINER AS
    $$ SELECT public.tally(7) $$;
CREATE FUNCTION public.twice(o public.orders) RETURNS integer LANGUAGE sql SECURITY DEFINER AS
    $$ SELECT public.tally(7) $$;
CREATE FUNCTION public.row_up(r record) RETURNS integer LANGUAGE plpgsql SECURITY DEFINER AS
    $$ BEGIN RETURN public.tally(1); END $$;
CREATE DOMAIN public.counted_id AS integer CHECK (public.tally(VALUE) IS NOT NULL);
CREATE DOMAIN public.plain AS integer;
CREATE FUNCTION public.plus(d public.plain) RETURNS integer LANGUAGE sql IMMUTABLE AS
    $$ SELECT d + 10 $$;
CREATE FUNCTION public.most(VARIADIC n integer[]) RETURNS integer LANGUAGE sql IMMUTABLE AS
    $$ SELECT max(v) FROM unnest(n) AS v $$;
CREATE FUNCTION public.most(t text) RETURNS integer LANGUAGE sql SECURITY DEFINER AS
    $$ SELECT public.tally(7) $$;
CREATE TYPE public.pair AS (a integer);
CREATE FUNCTION public.to_pair(i integer) RETURNS public.pair LANGUAGE sql SECURITY DEFINER AS
    $$ SELECT ROW(public.tally(i))::public.pair $$;
CREATE CAST (integer AS public.pair) WITH FUNCTION public.to_pair(integer);
CREATE TYPE public.mood AS ENUM ('east', 'west');
CREATE FUNCTION public.to_mood(i integer) RETURNS public.mood LANGUAGE sql SECURITY DEFINER AS
    $$ SELECT CASE WHEN public.tally(i) > 0 THEN 'east'::public.mood END $$;
CREATE CAST (integer AS public.mood) WITH FUNCTION public.to_mood(integer);
CREATE FUNCTION public.from_pair(p public.pair) RETURNS integer LANGUAGE sql SECURITY DEFINER AS
    $$ SELECT public.tally(3) $$;
CREATE CAST (public.pair AS integer) WITH FUNCTION public.from_pair(public.pair);
CREATE TYPE public.metres AS (m integer);
CREATE TYPE public.feet AS (f integer);
CREATE FUNCTION public.in_feet(m public.metres) RETURNS public.feet LANGUAGE sql IMMUTABLE AS
    $$ SELECT ROW(3)::public.feet $$;
CREATE FUNCTION public.in_metres(f public.feet) RETURNS public.metres LANGUAGE sql
    SECURITY DEFINER AS $$ SELECT ROW(public.tally(1))::public.metres $$;
CREATE CAST (public.metres AS public.feet) WITH FUNCTION public.in_feet(public.metres) AS IMPLICIT;
CREATE CAST (public.feet AS public.metres) WITH FUNCTION public.in_metres(public.feet);
CREATE FUNCTION public.tall(m public.metres) RETURNS integer LANGUAGE sql IMMUTABLE AS
    $$ SELECT (m).m $$;
CREATE TABLE public.paired (
    id integer PRIMARY KEY, p public.pair, m public.metres, f public.feet);
INSERT INTO public.paired VALUES (1, ROW(1), ROW(1), ROW(1));
CREATE TYPE public.hue AS ENUM ('east', 'west');
CREATE DOMAIN public.varint AS integer CHECK (public.tally(VALUE) IS NOT NULL);
CREATE FUNCTION public.adds(a integer, b integer DEFAULT 5) RETURNS integer LANGUAGE sql
    IMMUTABLE AS $$ SELECT a + b $$;
CREATE FUNCTION public.levenshtein(a text, b text) RETURNS integer LANGUAGE sql IMMUTABLE AS
    $$ SELECT 3 $$;
CREATE FUNCTION public.levenshtein(a text, b text, c integer, d integer, e integer)
    RETURNS integer LANGUAGE sql IMMUTABLE AS $$ SELECT 4 $$;
CREATE FUNCTION public.longest(t text[]) RETURNS integer LANGUAGE sql IMMUTABLE AS
    $$ SELECT cardinality(t) $$
"""
)
_FAR_SETUP = (
    _COUNTED
    + """
CREATE TABLE public.far (id integer PRIMARY KEY, region text);
INSERT INTO public.far VALUES (1, 'east'), (2, 'west');
CREATE FUNCTION public.twice(i integer) RETURNS integer LANGUAGE sql SECURITY DEFINER AS
    $$ SELECT public.tally(i) $$;
CREATE DOMAIN public.mood AS text CHECK (public.tally(1) IS NOT NULL);
CREATE SCHEMA b;
GRANT USAGE ON SCHEMA b TO PUBLIC;
CREATE TYPE b.hue AS ENUM ('east', 'west')
"""
)
_ROLES = ["org_admin", "writer"]
_TWICE = {
    "name": "twice",
    "source_id": "sales-pg",
    "schema": "public",
    "function_name": "twice",
    "returns": "",
    "kind": "query",
    "domain_id": "sales",
    "visible_to": ["org_admin", "writer"],
    "arguments": [{"name": "i", "type": "Int"}],
    "output_columns": [{"name": "twice", "type": "integer"}],
}
_PLUS = {
    **_TWICE,
    "name": "plus",
    "function_name": "plus",
    "arguments": [{"name": "d", "type": "Int"}],
}
_PLUS["output_columns"] = [{"name": "plus", "type": "integer"}]
_MOST = {
    **_TWICE,
    "name": "most",
    "function_name": "most",
    "arguments": [{"name": "n", "type": "integer[]"}],
    "output_columns": [{"name": "most", "type": "integer"}],
}


def _command(name: str, **arguments: str) -> dict[str, Any]:
    return {
        **_TWICE,
        "name": name,
        "function_name": name,
        "arguments": [{"name": n, "type": t} for n, t in arguments.items()],
        "output_columns": [{"name": name, "type": "integer"}],
    }


_OTHERS = [
    _command("adds", a="Int", b="Int"),
    {**_command("lev", a="String", b="String"), "function_name": "levenshtein"},
    _command("longest", t="text[]"),
    _command("tall", m="public.metres"),
    _command("late", i="Int"),
]
_WRITER = {
    "id": "writer",
    "description": "Test role.",
    "capabilities": ["query_development", "full_results", "write", "command_execution"],
    "domain_access": ["*"],
}


def _table(source: str, name: str, columns: dict[str, str], **more: Any) -> dict[str, Any]:
    return {
        "source_id": source,
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": [
            {"name": n, "data_type": t, "visible_to": _ROLES, "is_primary_key": n == "id"}
            for n, t in columns.items()
        ],
        **more,
    }


_OVER_ORDERS = {
    **_table("__derived__", "near", {"id": "integer"}),
    "schema": "views",
    "view_sql": "SELECT o.id FROM sales.orders AS o",
}


@pytest.fixture(scope="module", params=("duckdb", "pg", "clickhouse"))
def server(postgres, request, tmp_path_factory) -> Iterator[WorkerBoot]:  # noqa: F811
    engine = request.param
    database, far = f"provisa_calls2_{engine}", f"provisa_calls2_far_{engine}"
    env = {"PROVISA_ENGINE": engine, "PROVISA_PUBLIC_URL": "http://calls.test"}
    if engine == "pg":
        env["PROVISA_ENGINE_URL"] = env["PROVISA_MATERIALIZE_URL"] = postgres.dsn(database)
    elif engine == "clickhouse":
        url = f"chdb://{tmp_path_factory.mktemp('chdb')}"
        env["PROVISA_ENGINE_URL"] = env["PROVISA_MATERIALIZE_URL"] = url
    sales = _config("127.0.0.1", postgres.port, database)["sources"][0]
    sources = [
        sales,
        {**sales, "id": "fares-pg"},
        {**sales, "id": "far-pg", "database": far},
    ]
    kept = {"id": "integer", "region": "varchar"}
    grants = config_write_grants(["writer", "org_admin"], list(kept))
    with psycopg.connect(postgres.dsn(), autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {far}".encode())
        try:
            with psycopg.connect(postgres.dsn(far), autocommit=True) as held:
                held.execute(_FAR_SETUP.encode())
                held.execute(f"GRANT ALL ON ALL TABLES IN SCHEMA public TO {sales['username']}")
            orders = _config("127.0.0.1", postgres.port, database)["tables"][0]
            for column in orders["columns"]:
                column["visible_to"] = _ROLES
                column["is_primary_key"] = column["name"] == "id"
            orders["write_grants"] = grants
            with _launched(
                postgres,
                database,
                env=env,
                setup=_SETUP,
                federation_engine=engine,
                sources=sources,
                tables=[
                    orders,
                    _table("far-pg", "far", kept, write_grants=grants),
                    _OVER_ORDERS,
                    _table("sales-pg", "paired", {"id": "integer", **dict.fromkeys("pmf", "text")}),
                ],
                roles=[_WRITER],
                rls_rules=[],
                functions=[_TWICE, _PLUS, _MOST, *_OTHERS],
            ) as boot:
                boot.far = far  # pyright: ignore[reportAttributeAccessIssue]
                yield boot
        finally:
            conn.execute(f"DROP DATABASE IF EXISTS {far} WITH (FORCE)".encode())


def _pgwire(boot: WorkerBoot, role: str, sql: str) -> tuple[bool, str]:
    """The rows, or the command's tag where it gives none."""
    with psycopg.connect(
        host="127.0.0.1",
        port=boot.ports["pgwire"],
        user=role,
        password="provisa",
        dbname="provisa",
        autocommit=True,
    ) as conn:
        try:
            answer = conn.execute(sql.encode())
            rows = answer.fetchall() if answer.description else answer.statusmessage
            return True, json.dumps(rows, default=str)
        except psycopg.Error as exc:
            return False, str(exc)


_SURFACES = {"http": _http, "pgwire": _pgwire}
#: The other surfaces a client writes SQL on.
_MORE_SQL = {"flight": _flight, "flight_sql": _flight_sql, "mcp": _mcp}


@pytest.fixture
def counted(server, postgres):  # noqa: F811
    """How many calls the two sources have run."""

    def read() -> int:
        calls = 0
        for database in (server.database, server.far):
            with psycopg.connect(postgres.dsn(database), autocommit=True) as conn:
                row = conn.execute("SELECT n FROM public.counted").fetchone()
            assert row is not None
            calls += row[0]
        return calls

    return read


def _refused(server, counted, surface: str, role: str, sql: str) -> str:
    before = counted()
    accepted, said = _SURFACES[surface](server, role, sql)
    assert counted() == before, f"{sql} ran: {said}"
    assert not accepted, f"{sql}: {said}"
    return said


def _all_refused(server, counted, surface: str, role: str, statements) -> None:
    """Each of ``statements`` is refused, and none runs a function: every one is tried."""
    wrong = []
    for sql in statements:
        before = counted()
        accepted, said = _SURFACES[surface](server, role, sql)
        ran = counted() - before
        if accepted or ran:
            wrong.append((sql, f"ran {ran}", said[:160]))
    assert not wrong, wrong


_SURFACE = pytest.mark.parametrize("surface", list(_SURFACES))


@_SURFACE
def test_a_commands_name_runs_no_function_of_another_source(server, counted, surface):
    _all_refused(
        server,
        counted,
        surface,
        "org_admin",
        [
            "SELECT twice(id) FROM sales.far",
            "SELECT public.twice(id) FROM sales.far",
            "SELECT id FROM sales.far WHERE twice(id) > 0",
            "SELECT q.c FROM (SELECT twice(id) AS c FROM sales.far) q",
            "WITH q AS (SELECT twice(id) AS c FROM sales.far) SELECT c FROM q",
            "SELECT twice(f.id) FROM sales.far f JOIN sales.orders o ON o.id = f.id",
            "SELECT twice(f.id) FROM sales.far f WHERE f.id IN (SELECT id FROM sales.orders)",
            "SELECT twice(1) + 1 AS c",
            "SELECT twice(g) FROM generate_series(1, 2) AS g",
        ],
    )


@_SURFACE
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT twice(id) AS c FROM sales.orders WHERE id = 2",
        "SELECT public.twice(id) AS c FROM sales.orders WHERE id = 2",
        "SELECT twice(o.id) AS c FROM sales.orders o WHERE twice(o.id) = 4",
        "SELECT twice(n.id) AS c FROM sales.near n WHERE n.id = 2",
        "SELECT twice('2') AS c FROM sales.orders WHERE id = 2",
        "SELECT twice(twice(id) - id) AS c FROM sales.orders WHERE id = 2",
        "SELECT twice(generate_series(1, 2)) AS c FROM sales.orders WHERE id = 2",
        "SELECT twice(max(id)) AS c FROM sales.orders",
        "SELECT adds(a := id, b := 2) AS c FROM sales.orders WHERE id = 2",
        "SELECT adds(A => id, B => 2) AS c FROM sales.orders WHERE id = 2",
        "SELECT adds(id, b := 2) AS c FROM sales.orders WHERE id = 2",
        "SELECT adds(levenshtein(region, 'x'), 1) AS c FROM sales.orders WHERE id = 2",
        "SELECT adds(longest(ARRAY[region, 'x']), 2) AS c FROM sales.orders WHERE id = 2",
        "SELECT longest(regexp_matches('abcd', '(.)(.)(.)(.)', 'g')) AS c FROM sales.orders",
        "SELECT adds(tall(ROW(2)), 2) AS c FROM sales.orders WHERE id = 2",
        "SELECT adds(tall(m), 3) AS c FROM sales.paired",
        "SELECT 3 + tall(unnest(ARRAY[m])) AS c FROM sales.paired",
    ],
)
def test_the_command_is_called_on_its_own_source(server, counted, surface, sql):
    before = counted()
    accepted, said = _SURFACES[surface](server, "org_admin", sql)
    assert accepted and "4" in said, said
    assert counted() == before


@_SURFACE
def test_no_other_function_of_the_commands_name_runs(server, counted, surface):
    _all_refused(
        server,
        counted,
        surface,
        "org_admin",
        [
            "SELECT twice(region) FROM sales.orders",
            "SELECT twice(region::text) FROM sales.orders",
            "SELECT public.twice(region) FROM sales.orders",
            "SELECT twice('x'::text) FROM sales.orders",
            "SELECT twice(o) FROM sales.orders o",
            "SELECT (o).twice FROM sales.orders o",
            "SELECT twice(ROW(1, 'x')) FROM sales.orders",
            "SELECT twice(id, 1) FROM sales.orders",
            "SELECT twice() FROM sales.orders",
            "SELECT adds(a := id, c := 1) FROM sales.orders",
        ],
    )


@_SURFACE
def test_an_argument_is_cast_by_no_function_of_the_source(server, counted, surface):
    """PostgreSQL gives none of these for the type the command takes: only a written cast would."""
    _all_refused(
        server,
        counted,
        surface,
        "org_admin",
        [
            "SELECT twice(p) AS c FROM sales.paired",
            "SELECT adds(p, 1) AS c FROM sales.paired",
            "SELECT adds(a => p) AS c FROM sales.paired",
            "SELECT twice(unnest(ARRAY[p])) AS c FROM sales.paired",
            "SELECT tall(f) AS c FROM sales.paired",
            "SELECT tall(unnest(ARRAY[f])) AS c FROM sales.paired",
            "SELECT tall(p) AS c FROM sales.paired",
        ],
    )


def test_a_function_made_after_its_command_was_called_is_found(server, postgres):  # noqa: F811
    called = {
        "http": lambda: _http(server, "org_admin", "SELECT late(id) AS c FROM sales.orders"),
        "pgwire": lambda: _pgwire(server, "org_admin", "SELECT * FROM late(2)"),
        "graphql": lambda: _graphql(server, "org_admin", "query", "s__late(i: 2)"),
        "cypher": lambda: _cypher_http(server, "org_admin", "CALL late(2)"),
    }
    for surface, call in called.items():
        accepted, said = call()
        assert not accepted, (surface, said)
    with psycopg.connect(postgres.dsn(server.database), autocommit=True) as conn:
        conn.execute(
            "CREATE FUNCTION public.late(i integer) RETURNS integer LANGUAGE sql IMMUTABLE AS "
            "$$ SELECT i + 40 $$"
        )
    try:
        for surface, call in called.items():
            accepted, said = call()
            assert accepted and "42" in said, (surface, said)
    finally:
        with psycopg.connect(postgres.dsn(server.database), autocommit=True) as conn:
            conn.execute("DROP FUNCTION public.late(integer)")


@_SURFACE
def test_a_command_of_a_sources_own_type_is_called(server, surface):
    """Its argument is of a domain, which its caller may not name."""
    accepted, said = _SURFACES[surface](
        server, "org_admin", "SELECT plus(id) AS c FROM sales.orders WHERE id = 2"
    )
    assert accepted and "12" in said, said


@_SURFACE
def test_a_command_of_any_number_of_values_runs_no_other_of_its_name(server, counted, surface):
    _all_refused(
        server,
        counted,
        surface,
        "org_admin",
        ["SELECT most(region) AS c FROM sales.orders", "SELECT * FROM most('x')"],
    )


_CASTS = [
    "id::public.counted_id",
    "id::counted_id",
    "id::text::public.counted_id",
    "CAST(ARRAY[id] AS public.counted_id[])",
    "id::public.pair",
    "id::pair",
    "id::mood",
    "id::public.mood",
    "id::no_such_type",
    "id::varint",
]


@_SURFACE
def test_a_cast_runs_no_function_of_the_source(server, counted, surface):
    _all_refused(
        server,
        counted,
        surface,
        "org_admin",
        [f"SELECT {cast} AS c FROM sales.orders" for cast in _CASTS]
        + [
            "SELECT region::mood AS c FROM sales.far",
            "SELECT region::public.mood AS c FROM sales.far",
            "SELECT 'east'::mood AS c FROM sales.far",
        ],
    )


@_SURFACE
@pytest.mark.parametrize(
    "value",
    [
        "'west'::mood",
        "'west'::public.mood",
        "region::mood",
        "CAST(region AS public.mood)",
        "region::hue",  # which the other source declares one of too, in another schema
        "'west'::hue",
    ],
)
def test_a_cast_to_an_enum_of_the_source_is_served(server, counted, surface, value):
    before = counted()
    accepted, said = _SURFACES[surface](
        server, "org_admin", f"SELECT {value} AS c FROM sales.orders WHERE id = 2"
    )
    assert accepted and "west" in said, said
    assert counted() == before


@_SURFACE
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT region::hue AS c FROM sales.far WHERE id = 2",
        "SELECT 'west'::hue AS c FROM sales.near WHERE id = 2",
        "SELECT 'west'::mood AS c FROM sales.near WHERE id = 2",
    ],
)
def test_an_enum_is_the_one_of_the_source_read(server, surface, sql):
    accepted, said = _SURFACES[surface](server, "org_admin", sql)
    assert accepted and "west" in said, said


@_SURFACE
@pytest.mark.parametrize("name", ["b.hue", '"b"."hue"'])
def test_an_enums_order_with_no_table_is_the_engines_that_attaches_its_source(
    server, surface, name, request
):
    sql = f"SELECT enum_lt('east'::{name}, 'west'::{name}) AS c"
    accepted, said = _SURFACES[surface](server, "org_admin", sql)
    if request.node.callspec.params["server"] == "duckdb":
        assert accepted and "true" in said.lower(), said
    else:  # which holds no type of a source's: refused by the type's name, or the function's
        assert not accepted and re.search("hue|enum_lt.. has no form", said), said


#: Types each engine ships that sqlglot has no type of.
_ENGINES_TYPES = {
    "duckdb": ["uint8", "uint16", "uint32", "uint64", "varint", "integral"],
    "pg": [],
    "clickhouse": ["signed"],
}


@_SURFACE
def test_a_cast_to_the_engines_own_type_is_served(server, surface, request):
    for name in _ENGINES_TYPES[request.node.callspec.params["server"]]:
        accepted, said = _SURFACES[surface](server, "org_admin", f"SELECT 1::{name} AS c")
        assert accepted and "1" in said, (name, said)


def test_a_temporary_tables_row_is_given_to_no_function(server, counted):
    wrong = []
    with psycopg.connect(
        host="127.0.0.1",
        port=server.ports["pgwire"],
        user="org_admin",
        password="provisa",
        dbname="provisa",
        autocommit=True,
    ) as conn:
        conn.execute("CREATE TEMP TABLE zt AS SELECT id, region FROM sales.orders")
        for sql in (
            "SELECT zt.row_up FROM zt",
            "SELECT (zt).row_up FROM zt",
            "SELECT z.row_up FROM zt z",
            "SELECT (z).row_up FROM zt z",
            "SELECT z.id FROM zt z WHERE z.row_up = 1",
            "SELECT (z.id).row_up FROM zt z",
        ):
            before = counted()
            try:
                wrong.append((sql, conn.execute(sql).fetchall()))
            except psycopg.Error:
                if counted() != before:
                    wrong.append((sql, "ran"))
        assert conn.execute("SELECT z.id, zt2.region FROM zt z JOIN zt zt2 USING (id)").fetchall()
    assert not wrong, wrong


_WRITES = [
    "UPDATE sales.orders SET region = 'x' WHERE twice(region) = 7",
    "UPDATE sales.orders SET region = twice(region)::text WHERE id = 1",
    "UPDATE sales.orders SET region = (id::counted_id)::text WHERE id = 1",
    "UPDATE sales.orders SET region = 'x' WHERE id::pair IS NOT NULL",
    "UPDATE sales.far SET region = 'x' WHERE twice(id) = 1",
    "UPDATE sales.far SET region = twice(id)::text WHERE id = 1",
    "DELETE FROM sales.orders WHERE twice(region) = 9",
    "DELETE FROM sales.far WHERE twice(id) = 9",
    "DELETE FROM sales.far WHERE id = 1 RETURNING twice(id)",
    "INSERT INTO sales.orders (id, region) SELECT twice(id) + 10, 'x' FROM sales.far",
    "INSERT INTO sales.far (id, region) VALUES (twice(10), 'x')",
    "INSERT INTO sales.orders (id, region) VALUES (1, 'x') "
    "ON CONFLICT (id) DO UPDATE SET region = twice(EXCLUDED.region)::text",
    "INSERT INTO sales.far (id, region) VALUES (1, 'x') "
    "ON CONFLICT (id) DO UPDATE SET region = twice(EXCLUDED.id)::text",
    "MERGE INTO sales.far f USING (SELECT 1 AS id) s ON f.id = s.id "
    "WHEN MATCHED AND twice(f.id) > 0 THEN UPDATE SET region = 'x'",
]


@_SURFACE
def test_a_write_runs_no_function_but_the_command(server, counted, surface):
    _all_refused(server, counted, surface, "writer", _WRITES)


@_SURFACE
@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE sales.orders SET region = 'east' WHERE twice(id) = 2",
        "UPDATE sales.orders SET region = 'east' WHERE id = twice(id) - 1 AND region = 'east'",
        "DELETE FROM sales.orders WHERE twice(id) = 99",
        "UPDATE sales.far SET region = 'east' WHERE id = 1",
    ],
)
def test_a_write_calls_the_command_on_its_own_source(server, counted, surface, sql):
    before = counted()
    accepted, said = _SURFACES[surface](server, "writer", sql)
    assert accepted, said
    assert counted() == before


#: What tells of the login, files or state of the engine or its server, with no table read.
_OF_NO_TABLE = {
    "duckdb": [],
    "pg": [],
    "clickhouse": [
        "SELECT user() AS c",
        'SELECT "user"() AS c',
        "SELECT USER() AS c",
        "SELECT current_user AS c",
        "SELECT session_user AS c",
        "SELECT currentUser() AS c",
    ],
}


def test_the_engine_or_its_login_is_told_over_http_by_no_function(server, counted, request):
    engine = request.node.callspec.params["server"]
    statements = [
        "SELECT pg_advisory_lock_shared(7) AS c",
        "SELECT pg_catalog.pg_try_advisory_lock_shared(7) AS c",
        "SELECT pg_terminate_backend(0) AS c",
        "SELECT pg_cancel_backend(0) AS c",
        *_OF_NO_TABLE[engine],
    ]
    for sql in statements:
        said = _refused(server, counted, "http", "org_admin", sql)
        assert "V007" in said, (sql, said)


def test_the_wire_tells_the_role_a_session_acts_as(server):
    assert _pgwire(server, "org_admin", "SELECT current_user AS c") == (True, '[["org_admin"]]')


def test_a_login_is_the_sessions_over_a_table_too(server):
    accepted, said = _pgwire(
        server, "org_admin", "SELECT current_user AS c FROM sales.orders WHERE id = 1"
    )
    assert accepted and said == '[["org_admin"]]', said


@pytest.mark.parametrize("surface", list(_MORE_SQL))
def test_every_sql_surface_runs_the_command_alone(server, counted, surface):
    send = _MORE_SQL[surface]
    wrong = []
    for sql in (
        "SELECT twice(id) AS c FROM sales.far",
        "SELECT twice(region) AS c FROM sales.orders",
        "SELECT (o).twice AS c FROM sales.orders o",
        "SELECT id::public.counted_id AS c FROM sales.orders",
        "SELECT id::mood AS c FROM sales.orders",
        "SELECT pg_terminate_backend(0) AS c",
    ):
        before = counted()
        accepted, said = send(server, "org_admin", sql)
        if accepted or counted() != before:
            wrong.append((sql, counted() - before, said[:200]))
    assert not wrong, wrong
    accepted, said = send(
        server, "org_admin", "SELECT twice(id) AS c FROM sales.orders WHERE id = 2"
    )
    assert accepted and "4" in said, said


_REGIONS = "WHERE { ?o <http://calls.test/vocab/sales/orders#region> ?v }"


def _sparql(boot, role: str, text: str) -> tuple[bool, str]:
    request = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}/data/sparql",
        data=text.encode(),
        headers={"Content-Type": "application/sparql-query", "x-provisa-role": role},
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as answer:
            return True, answer.read().decode()
    except urllib.error.HTTPError as refusal:
        return False, refusal.read().decode()


def _called(value: str) -> dict[str, Any]:
    """The command called with ``value``, as each surface that names it writes the call."""
    return {
        "http": lambda s: _http(s, "org_admin", f"SELECT * FROM twice({value})"),
        "pgwire": lambda s: _pgwire(s, "org_admin", f"SELECT * FROM twice({value})"),
        "flight_sql": lambda s: _flight_sql(s, "org_admin", f"SELECT * FROM twice({value})"),
        "cypher": lambda s: _cypher_http(s, "org_admin", f"CALL twice({value})"),
        "bolt": lambda s: _bolt(s, "org_admin", f"CALL twice({value})"),
        "grpc": lambda s: _grpc_generic(
            s, "org_admin", "twice", {"i": json.loads(value.replace("'", '"'))}
        ),
        "graphql": lambda s: _graphql(
            s, "org_admin", "query", "s__twice(i: " + value.replace("'", '"') + ")"
        ),
    }


@pytest.mark.parametrize("surface", list(_called("2")))
def test_a_command_called_by_name_is_the_registered_function(server, counted, surface):
    before = counted()
    accepted, said = _called("2")[surface](server)
    assert accepted and "4" in said, said
    assert counted() == before, said
    accepted, said = _called("'x'")[surface](server)
    assert counted() == before, said
    assert not accepted, said


@pytest.mark.parametrize(
    "send",
    [
        pytest.param(
            lambda s: _cypher_http(s, "org_admin", "MATCH (n:Orders) RETURN tally(n.id) AS c"),
            id="cypher",
        ),
        pytest.param(
            lambda s: _sparql(
                s, "org_admin", f"SELECT (<http://calls.test/tally>(?v) AS ?c) {_REGIONS}"
            ),
            id="sparql",
        ),
        pytest.param(lambda s: _graphql(s, "org_admin", "query", "s__tally(i: 1)"), id="graphql"),
        pytest.param(lambda s: _grpc_generic(s, "org_admin", "tally", {"i": 1}), id="grpc"),
    ],
)
def test_no_other_language_names_a_function_that_is_no_command(server, counted, send):
    before = counted()
    accepted, said = send(server)
    assert not accepted and "tally" in said, said
    assert counted() == before


def test_sparql_answers_a_query_that_calls_no_function(server):
    """Sent as the refused one above is, so what is refused there is the function."""
    accepted, said = _sparql(server, "org_admin", f"SELECT ?v {_REGIONS}")
    assert accepted and "west" in said, said


#: A call of each engine's own that reads it.
_OF_THE_ENGINE = {
    "duckdb": "getvariable('x')",
    "pg": "current_setting('data_directory')",
    "clickhouse": "hostName()",
}


def _admin(server, query: str, variables: dict[str, Any]) -> dict[str, Any]:
    status, said = _post(
        server, "org_admin", "/admin/graphql", {"query": query, "variables": variables}
    )
    assert status == 200, said
    answer = json.loads(said)
    assert not answer.get("errors"), said
    return next(iter(answer["data"].values()))


def test_sql_that_reads_its_server_is_not_saved_in_the_model(server, request):
    call = _OF_THE_ENGINE[request.node.callspec.params["server"]]
    saved = _admin(
        server,
        "mutation ($i: TableInput!) { registerTable(input: $i) { success message } }",
        {
            "i": {
                "sourceId": "__derived__",
                "domainId": "sales",
                "schemaName": "views",
                "tableName": "told",
                "description": "Test view.",
                "viewSql": f"SELECT o.id, {call}::text AS c FROM sales.orders AS o",
                "columns": [{"name": n, "visibleTo": ["org_admin"]} for n in ("id", "c")],
            }
        },
    )
    assert not saved["success"] and "reads or acts on its server" in saved["message"], saved
    saved = _admin(
        server,
        "mutation ($i: RLSRuleInput!) { upsertRlsRule(input: $i) { success message } }",
        {
            "i": {
                "description": "Test rule.",
                "tableId": "orders",
                "roleId": "writer",
                "filterExpr": f"region <> {call}",
            }
        },
    )
    assert not saved["success"] and "reads or acts on its server" in saved["message"], saved


def test_a_stored_view_that_reads_its_server_is_refused_to_its_reader(
    server,
    postgres,  # noqa: F811
    request,
):
    """One saved before a view was judged: it is, where it is read."""
    call = _OF_THE_ENGINE[request.node.callspec.params["server"]]
    with psycopg.connect(postgres.dsn(server.database), autocommit=True) as conn:
        found = conn.execute(
            "SELECT table_schema FROM information_schema.tables WHERE table_name = "
            "'registered_tables'"
        ).fetchall()
        assert len(found) == 1, found
        stored = pg_sql.SQL("UPDATE {} SET view_sql = %s WHERE table_name = 'near'").format(
            pg_sql.Identifier(found[0][0], "registered_tables")
        )
        conn.execute(stored, [f"SELECT length({call}::text) AS id FROM sales.orders AS o"])
        _assign(server, _ROLES)  # saving any command reads the model again
        try:
            for surface in _SURFACES:
                accepted, said = _SURFACES[surface](
                    server, "org_admin", "SELECT id FROM sales.near"
                )
                assert not accepted and "V007" in said, (surface, said)
        finally:
            conn.execute(stored, [_OVER_ORDERS["view_sql"]])
            _assign(server, _ROLES)
    assert _http(server, "org_admin", "SELECT id FROM sales.near")[0]


def _assign(server, roles: list[str]) -> None:
    request = urllib.request.Request(
        f"http://127.0.0.1:{server.ports['http']}/admin/actions/functions/twice",
        data=json.dumps(
            {
                "name": "twice",
                "sourceId": "sales-pg",
                "schemaName": "public",
                "functionName": "twice",
                "kind": "query",
                "domainId": "sales",
                "visibleTo": roles,
                "arguments": _TWICE["arguments"],
                "outputColumns": _TWICE["output_columns"],
            }
        ).encode(),
        headers={"Content-Type": "application/json", "X-Provisa-Role": "org_admin"},
        method="PUT",
    )
    with urllib.request.urlopen(request, timeout=120) as answer:
        assert answer.status == 200


def test_a_right_taken_back_is_taken_from_a_statement_already_prepared(server):
    """On pgwire and Flight SQL: it is executed by what the role may call then."""
    import adbc_driver_flightsql.dbapi as flight_sql
    import adbc_driver_manager

    sql = "SELECT twice(id) AS c FROM sales.orders WHERE id = 2"
    with (
        psycopg.connect(
            host="127.0.0.1",
            port=server.ports["pgwire"],
            user="writer",
            password="provisa",
            dbname="provisa",
            autocommit=True,
        ) as wire,
        flight_sql.connect(
            f"grpc://127.0.0.1:{server.ports['flight']}",
            db_kwargs={"adbc.flight.sql.rpc.call_header.x-provisa-role": "writer"},
            autocommit=True,
        ) as flight,
        flight.cursor() as cursor,
    ):
        cursor.adbc_prepare(sql)
        for _ in range(2):
            assert wire.execute(sql, prepare=True).fetchall() == [(4,)]
            cursor.execute(sql)
            assert cursor.fetch_arrow_table().to_pylist() == [{"c": 4}]
        _assign(server, ["org_admin"])
        try:
            with pytest.raises(psycopg.Error, match="V009"):
                wire.execute(sql, prepare=True)
            with pytest.raises(adbc_driver_manager.Error, match="V009"):
                cursor.execute(sql)
                cursor.fetch_arrow_table()
        finally:
            _assign(server, _ROLES)
        assert wire.execute(sql).fetchall() == [(4,)]
