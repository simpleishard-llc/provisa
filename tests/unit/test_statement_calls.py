# Copyright (c) 2026 Kenneth Stott
# Canary: dcbd7346-d0b7-412c-aa32-658f500c209d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a statement may call, over launched servers on DuckDB, PostgreSQL and ClickHouse (chDB)
engines: PostgreSQL's functions, the engine's, Provisa's, and the query commands its role may use
(REQ-870, REQ-1156, REQ-1928). Every other name is refused before anything runs, which the source
says itself: each function here counts its calls.

``masked`` is assigned no command; ``org_admin`` is assigned each. ``hidden_up`` is registered by
nobody, and ``other_up`` is the function behind the command ``bump``."""

# Requirements: REQ-870, REQ-1156, REQ-1928

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from tests.integration.worker_boot_harness import WorkerBoot
from tests.unit.test_http_graphql_adapter import (
    _connect,
    _launched,
    _send,
    postgres,  # noqa: F401 -- a fixture
)

_SETUP = """
CREATE TABLE public.trips (
    id integer PRIMARY KEY, meter bigint, picked_up timestamptz, dropped_off timestamp, day date,
    fare numeric(10, 2), distance double precision, shared boolean, zone text);
INSERT INTO public.trips VALUES
    (1, 1, NULL, NULL, '2024-01-01', 1.5, 1, true, 'z1'),
    (2, 2, NULL, NULL, '2024-01-01', 1.5, 2, true, 'z2');
CREATE TABLE public.counted (n integer);
INSERT INTO public.counted VALUES (0);
CREATE FUNCTION public.tally(i integer) RETURNS integer LANGUAGE sql SECURITY DEFINER AS
    $$ UPDATE public.counted SET n = n + 1 RETURNING i $$;
CREATE FUNCTION public.count_up(i integer) RETURNS integer LANGUAGE sql SECURITY DEFINER AS
    $$ SELECT public.tally(i) $$;
CREATE FUNCTION public.other_up(i integer) RETURNS integer LANGUAGE sql SECURITY DEFINER AS
    $$ SELECT public.tally(i) $$;
CREATE FUNCTION public.hidden_up(i integer) RETURNS integer LANGUAGE sql SECURITY DEFINER AS
    $$ SELECT public.tally(i) $$;
CREATE FUNCTION public.hidden_up(o public.orders) RETURNS integer LANGUAGE sql SECURITY DEFINER AS
    $$ SELECT public.tally(1) $$;
CREATE FUNCTION public.region(i integer) RETURNS integer LANGUAGE sql SECURITY DEFINER AS
    $$ SELECT public.tally(i) $$;
CREATE FUNCTION public.row_up(r record) RETURNS integer LANGUAGE plpgsql SECURITY DEFINER AS
    $$ BEGIN RETURN public.tally(1); END $$;
CREATE FUNCTION public."Mixed_Up"(i integer) RETURNS integer LANGUAGE sql SECURITY DEFINER AS
    $$ SELECT public.tally(i) $$;
CREATE FUNCTION public.levenshtein(a text, b text) RETURNS integer LANGUAGE sql SECURITY DEFINER AS
    $$ SELECT public.tally(1) $$;
CREATE FUNCTION public.soundex(a text) RETURNS integer LANGUAGE sql SECURITY DEFINER AS
    $$ SELECT public.tally(1) $$;
CREATE FUNCTION public.hidden_step(s integer, i integer) RETURNS integer LANGUAGE sql
    SECURITY DEFINER AS $$ SELECT public.tally(i) $$;
CREATE AGGREGATE public.hidden_sum(integer) (SFUNC = public.hidden_step, STYPE = integer);
CREATE OPERATOR public.|+| (FUNCTION = public.hidden_step, LEFTARG = integer, RIGHTARG = integer);
CREATE FUNCTION public.struct(a integer) RETURNS integer LANGUAGE sql SECURITY DEFINER AS
    $$ SELECT public.tally(a) $$;
CREATE FUNCTION public.twice(i integer) RETURNS integer LANGUAGE sql IMMUTABLE AS
    $$ SELECT i * 2 $$
"""


def _command(name: str, kind: str, function: str) -> dict[str, Any]:
    return {
        "name": name,
        "source_id": "sales-pg",
        "schema": "public",
        "function_name": function,
        "returns": "",
        "kind": kind,
        "domain_id": "sales",
        "visible_to": ["org_admin"],
        "arguments": [{"name": "i", "type": "Int"}],
        "output_columns": [{"name": function, "type": "integer"}],
    }


#: A view whose definition calls a function of its source: the model's, whoever reads it.
_DOUBLED = {
    "source_id": "__derived__",
    "domain_id": "sales",
    "schema": "views",
    "table": "doubled",
    "view_sql": "SELECT o.id, public.twice(o.id) AS d FROM sales.orders AS o",
    "columns": [
        {"name": n, "data_type": "integer", "visible_to": ["org_admin", "masked"]}
        for n in ("id", "d")
    ],
}
#: And a row rule that does.
_RULE = {
    "description": "Test rule.",
    "table_id": "orders",
    "role_id": "masked",
    "filter": "public.twice(id) < 3",
}

_ENGINES = ("duckdb", "pg", "clickhouse")


@pytest.fixture(scope="module", params=_ENGINES)
def server(postgres, request, tmp_path_factory) -> Iterator[WorkerBoot]:  # noqa: F811
    engine = request.param
    database = f"provisa_calls_{engine}"
    env = {"PROVISA_ENGINE": engine}
    if engine == "pg":
        env["PROVISA_ENGINE_URL"] = env["PROVISA_MATERIALIZE_URL"] = postgres.dsn(database)
    elif engine == "clickhouse":
        url = f"chdb://{tmp_path_factory.mktemp('chdb')}"
        env["PROVISA_ENGINE_URL"] = env["PROVISA_MATERIALIZE_URL"] = url
    with _launched(
        postgres,
        database,
        env=env,
        setup=_SETUP,
        federation_engine=engine,
        tables=(_DOUBLED,),
        rls_rules=[_RULE],
        functions=[
            _command("count_up", "mutation", "count_up"),
            _command("bump", "mutation", "other_up"),
            _command("twice", "query", "twice"),
        ],
    ) as boot:
        yield boot


@pytest.fixture
def ships_soundex(request) -> bool:
    return request.node.callspec.params["server"] == "clickhouse"


def _http(boot: WorkerBoot, role: str, sql: str) -> tuple[bool, str]:
    with _connect(boot) as sock:
        answer = _send(
            sock, "POST", "/data/sql", json.dumps({"sql": sql}).encode(), {"X-Provisa-Role": role}
        )
    return answer.status == 200, answer.body.decode()


def _pgwire(boot: WorkerBoot, role: str, sql: str) -> tuple[bool, str]:
    with psycopg.connect(
        host="127.0.0.1",
        port=boot.ports["pgwire"],
        user=role,
        password="provisa",
        dbname="provisa",
        autocommit=True,
    ) as conn:
        try:
            return True, json.dumps(conn.execute(sql.encode()).fetchall(), default=str)
        except psycopg.Error as exc:
            return False, str(exc)


_SURFACES = {"http": _http, "pgwire": _pgwire}


@pytest.fixture
def counted(server, postgres):  # noqa: F811
    """How many calls the source has run."""

    def read() -> int:
        with psycopg.connect(postgres.dsn(server.database), autocommit=True) as conn:
            row = conn.execute("SELECT n FROM public.counted").fetchone()
        assert row is not None
        return row[0]

    return read


def _refused(server, counted, surface: str, role: str, sql: str) -> str:
    before = counted()
    accepted, said = _SURFACES[surface](server, role, sql)
    assert counted() == before, f"{sql} ran: {said}"
    assert not accepted, f"{sql}: {said}"
    return said


#: A function of the source, as a statement may write its name.
_NAMES = [
    "count_up",
    "COUNT_UP",
    '"count_up"',
    "public.count_up",
    'public."count_up"',
    "sales.count_up",
    "other_up",
    "bump",
    "hidden_up",
    "public.hidden_up",
    '"Mixed_Up"',
    'public."Mixed_Up"',
]


@pytest.mark.parametrize("role", ["masked", "org_admin"])
@pytest.mark.parametrize("name", _NAMES)
def test_a_function_the_role_may_not_call_is_refused(server, counted, name, role):
    said = _refused(server, counted, "http", role, f"SELECT {name}(id) FROM sales.orders")
    assert "V009" in said, said


_ELSEWHERE = {
    "where": "SELECT id FROM sales.orders WHERE {f}(id) > 0",
    "argument": "SELECT abs({f}(id)) FROM sales.orders",
    "case": "SELECT CASE WHEN {f}(id) = 1 THEN 1 END AS c FROM sales.orders",
    "order by": "SELECT id FROM sales.orders ORDER BY {f}(id)",
    "group by": "SELECT count(*) AS n FROM sales.orders GROUP BY {f}(id)",
    "having": "SELECT region FROM sales.orders GROUP BY region HAVING max({f}(id)) > 0",
    "subquery": "SELECT q.c FROM (SELECT {f}(id) AS c FROM sales.orders) q",
    "cte": "WITH q AS (SELECT {f}(id) AS c FROM sales.orders) SELECT c FROM q",
    "union": "SELECT id FROM sales.orders UNION ALL SELECT {f}(id) FROM sales.orders",
    "no table": "SELECT {f}(1) + 1 AS c",
    "values": "SELECT * FROM (VALUES ({f}(1))) v(c)",
    "join": "SELECT o.id FROM sales.orders o JOIN sales.trips t ON {f}(o.id) = t.id",
    "from": "SELECT f.* FROM sales.orders o, {f}(1) f",
    "lateral": "SELECT o.id FROM sales.orders o CROSS JOIN LATERAL {f}(o.id) f",
    "rows from": "SELECT o.id FROM sales.orders o, ROWS FROM ({f}(1)) f",
}


@pytest.mark.parametrize("name", ["count_up", "hidden_up"])
@pytest.mark.parametrize("form", list(_ELSEWHERE))
def test_it_is_refused_wherever_it_stands(server, counted, form, name):
    for surface in _SURFACES:
        for role in ("masked", "org_admin"):
            _refused(server, counted, surface, role, _ELSEWHERE[form].format(f=name))


@pytest.mark.parametrize(
    "write",
    [
        "UPDATE sales.orders SET region = 'x' WHERE {f}(id) = 1",
        "UPDATE sales.orders SET region = {f}(id)::text",
        "DELETE FROM sales.orders WHERE id = 9 RETURNING {f}(id)",
        "INSERT INTO sales.orders (id) SELECT {f}(id) + 10 FROM sales.orders",
        "INSERT INTO sales.orders (id) VALUES ({f}(10))",
    ],
)
@pytest.mark.parametrize("name", ["count_up", "hidden_up"])
def test_it_is_refused_in_a_write(server, counted, write, name):
    said = _refused(server, counted, "http", "org_admin", write.format(f=name))
    assert "V009" in said, said


@pytest.mark.parametrize(
    "call",
    [
        "public.levenshtein(region, 'a')",
        "public.soundex(region)",
        "hidden_sum(id) FILTER (WHERE id > 0)",
        "public.hidden_sum(id) FILTER (WHERE id > 0)",
        "hidden_sum(id) OVER ()",
        "public.hidden_sum(id) OVER ()",
        "hidden_up(o)",
        "(o).hidden_up",
        "o.hidden_up",
        "((o)).hidden_up",
        "(SELECT o).hidden_up",
        "(o.id).hidden_up",
        "(abs(o.id)).hidden_up",
        "o.id.hidden_up",
        "id.hidden_up",
        "id OPERATOR(|+|) 1",
        "(o.id).hidden_up, 1 AS hidden_up",
        "(1).hidden_up, 1 AS hidden_up",
        "struct(id)",
        "(o.id).region",
        "id OPERATOR(public.|+|) 1",
        "id |+| 1",
    ],
)
def test_no_spelling_of_a_call_passes(server, counted, call):
    _refused(server, counted, "http", "org_admin", f"SELECT {call} FROM sales.orders o")


@pytest.mark.parametrize("surface", list(_SURFACES))
@pytest.mark.parametrize("call", ["struct(a := id)", '"struct"(a := id)', "struct(id AS a)"])
def test_a_struct_with_its_fields_named_calls_no_function_of_that_name(
    server, counted, surface, call
):
    """It is the value ``{'a': id}`` to the reader, and is written to the source as no call."""
    _refused(server, counted, surface, "org_admin", f"SELECT {call} FROM sales.orders o")


@pytest.mark.parametrize("surface", list(_SURFACES))
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT q.row_up FROM (SELECT id FROM sales.orders) q",
        "SELECT (q).row_up FROM (SELECT id FROM sales.orders) q",
        "WITH q AS (SELECT id FROM sales.orders) SELECT q.row_up FROM q",
        "SELECT q.m.hidden_up FROM (SELECT id AS m FROM sales.orders) q",
        "SELECT o.id FROM sales.orders o, LATERAL (SELECT o.id AS a) q WHERE q.row_up = 1",
        "SELECT t.row_up FROM twice(1) t",
    ],
)
def test_a_relations_name_calls_no_function_of_its_row(server, counted, surface, sql):
    _refused(server, counted, surface, "org_admin", sql)


def test_a_function_no_database_here_ships(server, counted, ships_soundex):
    """PostgreSQL has ``soundex`` from an extension alone; ClickHouse ships it."""
    if not ships_soundex:
        _refused(server, counted, "http", "masked", "SELECT soundex(region) FROM sales.orders")


@pytest.mark.parametrize("surface", list(_SURFACES))
@pytest.mark.parametrize("form", ["SELECT {f}(id) FROM sales.orders", "SELECT * FROM {f}(1)"])
def test_a_command_not_assigned_reads_as_a_name_nobody_registered(server, counted, surface, form):
    told = {
        name: _refused(server, counted, surface, "masked", form.format(f=name)).lower()
        for name in ("count_up", "twice", "hidden_up", "nosuch_up")
    }
    assert len({said.replace(name, "<name>") for name, said in told.items()}) == 1, told


def test_a_mutation_is_named_to_a_role_that_may_use_it(server, counted):
    said = _refused(server, counted, "http", "org_admin", "SELECT count_up(id) FROM sales.orders")
    assert "writes to its source and is called on its own" in said


@pytest.mark.parametrize("surface", list(_SURFACES))
@pytest.mark.parametrize("sql", ["SELECT count_up(1)", "SELECT * FROM COUNT_UP(1)"])
def test_a_mutation_called_on_its_own_runs_once(server, counted, surface, sql):
    before = counted()
    accepted, said = _SURFACES[surface](server, "org_admin", sql)
    assert accepted, said
    assert counted() == before + 1


@pytest.mark.parametrize("surface", list(_SURFACES))
@pytest.mark.parametrize("name", ["twice", "TWICE", "public.twice"])
def test_a_query_command_is_called_by_a_role_that_may_use_it(server, surface, name):
    accepted, said = _SURFACES[surface](
        server, "org_admin", f"SELECT id, {name}(id) AS d FROM sales.orders WHERE id = 2"
    )
    assert accepted and "4" in said, said


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT lower(region) AS r, length(region) AS n FROM sales.orders",
        "SELECT count(*) AS n, max(id) AS m, coalesce(min(id), 0) AS c FROM sales.orders",
        "SELECT pg_catalog.lower(region) AS r FROM sales.orders",
        "SELECT id, row_number() OVER (ORDER BY id) AS n FROM sales.orders",
        "SELECT extract(year FROM now()) AS y, greatest(id, 3) AS g FROM sales.orders",
        "SELECT id OPERATOR(pg_catalog.+) 1 AS n FROM sales.orders",
        "SELECT (o).region FROM sales.orders o",
    ],
)
def test_the_databases_own_functions_are_served(server, sql):
    for surface in _SURFACES:
        accepted, said = _SURFACES[surface](server, "masked", sql)
        assert accepted, (surface, said)


def test_a_databases_function_read_as_a_relation_is_not_refused_by_name(server, request):
    """The call is admitted on every engine. ClickHouse then refuses what the transpiler writes of
    this one: GENERATE_SERIES in upper case, which it does not know, with a column list."""
    runs = request.node.callspec.params["server"] != "clickhouse"
    for surface in _SURFACES:
        accepted, said = _SURFACES[surface](
            server, "masked", "SELECT g.n FROM generate_series(1, 3) AS g(n)"
        )
        assert "is not served" not in said, (surface, said)
        assert accepted or not runs, (surface, said)


#: A call that reads or acts on the engine, by the engine that ships it (server_functions).
_OF_THE_ENGINE = {
    "duckdb": [
        "SELECT json_serialize_plan('SELECT current_setting(''temp_directory'')', optimize := true)",
        "SELECT write_log('x') AS c",
        "SELECT sleep_ms(1) AS c",
        "SELECT getvariable('x') AS c",
        "SELECT stats(id) AS c FROM sales.orders",
    ],
    "pg": [],
    "clickhouse": [
        """SELECT length("file"('/etc/passwd')) AS c""",
        """SELECT length("FILE"('/etc/passwd')) AS c""",
        """SELECT * FROM "file"('/etc/passwd', 'LineAsString')""",
        """SELECT * FROM "url"('http://127.0.0.1:1/', 'LineAsString')""",
        "SELECT hostName() AS c",
        "SELECT getServerSetting('max_connections') AS c",
        "SELECT GETSETTING('max_threads') AS c",
        "SELECT sleep(1) AS c",
        "SELECT serverUUID() AS c",
        "SELECT dictGet('default.nosuch', 'a', 1) AS c",
        "SELECT joinGet('default.nosuch', 'a', 1) AS c",
    ],
}
#: One the source of the table runs, whatever the engine.
_OF_THE_SOURCE = [
    "SELECT o.id, setseed(0.5) AS c FROM sales.orders o",
    "SELECT o.id, pg_catalog.setseed(0.5) AS c FROM sales.orders o",
    "SELECT setseed(0.5) AS c, txid_current() AS t FROM sales.orders",
]


@pytest.fixture
def engine(request) -> str:
    return request.node.callspec.params["server"]


@pytest.mark.parametrize("surface", list(_SURFACES))
def test_a_function_that_reads_or_acts_on_its_server_is_refused(server, engine, surface):
    for sql in (*_OF_THE_ENGINE[engine], *_OF_THE_SOURCE):
        for role in ("masked", "org_admin"):
            accepted, said = _SURFACES[surface](server, role, sql)
            assert not accepted, f"{sql}: {said}"
            assert "V007" in said, (sql, said)


#: The same, each answered over pgwire by Provisa itself, on no server (pgwire.catalog): a setting
#: no session has is the empty text there.
_ANSWERED_ON_THE_WIRE = {
    "SELECT current_setting('temp_directory') AS c": '[[""]]',
    "SELECT current_setting('data_directory') || '' AS c": '[[""]]',
    "SELECT current_setting('data_directory') AS c FROM sales.orders WHERE id = 1": '[[""]]',
    "SELECT pg_sleep(0) AS c": '[[""]]',
    "SELECT txid_current() IS NULL AS c FROM sales.orders WHERE id = 1": "[[false]]",
}


@pytest.mark.parametrize("sql", list(_ANSWERED_ON_THE_WIRE))
def test_what_the_wire_answers_itself_is_refused_over_http(server, sql):
    accepted, said = _http(server, "masked", sql)
    assert not accepted and "V007" in said, said
    assert _pgwire(server, "masked", sql) == (True, _ANSWERED_ON_THE_WIRE[sql])


@pytest.mark.parametrize("surface", list(_SURFACES))
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT {'a': 1} AS c",
        "SELECT {'a': 1}.a AS c",
        "SELECT s.st.a AS c FROM (SELECT {'a': 1} AS st) s",
        "SELECT MAP {'a': 1} AS c",
        "SELECT {} AS c",
        "WITH q AS (SELECT {} AS a) SELECT a FROM q",
    ],
)
def test_a_struct_or_map_written_as_a_value_is_no_call(server, engine, surface, sql):
    accepted, said = _SURFACES[surface](server, "masked", sql)
    if engine == "duckdb":
        assert accepted, said
    elif engine == "clickhouse" or "{}" not in sql:  # the engine's own answer to the form
        assert "is not served" not in said, said


@pytest.mark.parametrize("surface", list(_SURFACES))
def test_a_setting_of_the_session_is_told(server, engine, surface):
    if engine != "clickhouse":  # it has no setting of that name
        accepted, said = _SURFACES[surface](server, "masked", "SELECT current_setting('timezone')")
        assert accepted, said


def test_what_the_model_calls_is_not_its_readers_call(server):
    """``masked`` may not call ``twice``: its row rule on orders does, and so does the view."""
    for column, sql in (
        ("id", "SELECT id FROM sales.orders"),
        ("d", "SELECT d FROM sales.doubled"),
    ):
        accepted, said = _http(server, "masked", sql)
        assert accepted, said
        want = {"id": 1, "d": 2}[column]
        assert json.loads(said)["data"]["sql"] == [{column: want}], said
        assert _pgwire(server, "masked", sql) == (True, json.dumps([[want]]))


_READ = "MATCH (n:Orders) RETURN public.hidden_up(n.id) AS c"
_GRAPH = {
    "cypher": ("/data/cypher", {"query": _READ}),
    "cypher where": (
        "/data/cypher",
        {"query": "MATCH (n:Orders) WHERE public.hidden_up(n.id) = 1 RETURN n.id AS c"},
    ),
    "cypher bare": ("/data/cypher", {"query": "MATCH (n:Orders) RETURN hidden_up(n.id) AS c"}),
    "cypher write": (
        "/data/cypher",
        {"query": "MATCH (n:Orders) WHERE public.hidden_up(n.id) = 1 SET n.region = 'x'"},
    ),
    "neo4j query api": ("/db/neo4j/query/v2", {"statement": _READ}),
}


@pytest.mark.parametrize("asked", list(_GRAPH))
def test_a_graph_statement_calls_no_function_of_the_source(server, counted, asked):
    path, body = _GRAPH[asked]
    before = counted()
    with _connect(server) as sock:
        answer = _send(
            sock, "POST", path, json.dumps(body).encode(), {"X-Provisa-Role": "org_admin"}
        )
    assert counted() == before, answer
    assert answer.status >= 400 or json.loads(answer.body)["errors"], answer
    assert b"hidden_up" in answer.body.lower(), answer
