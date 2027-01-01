# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0c7a52-9e1b-4f6a-8c34-2b7f91e6d8a0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which statements are served, on every surface a client sends SQL on (REQ-264, REQ-266).

A statement is a query, a data write or a session's own temporary table, each governed, or a
session statement pgwire answers itself. Anything else is refused with one message, before it is
routed: over HTTP, pgwire, a Flight ticket and Flight SQL, for every role."""

# Requirements: REQ-264, REQ-266, REQ-615, REQ-1519

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any
from unittest.mock import AsyncMock

import adbc_driver_flightsql.dbapi as flightsql
import adbc_driver_manager
import duckdb
import psycopg
import pyarrow.flight as flight
import pytest
import sqlglot
from sqlglot import expressions as exp

from provisa.compiler.definitions import NotAvailableHere
from provisa.executor.drivers.mysql import MySQLDriver
from provisa.executor.pool import SourcePool
from provisa.executor.result import QueryResult
from tests.unit import test_mutation_answers_by_role as shop
from tests.unit.test_sql_endpoint_governance import sql_client  # noqa: F401  # a fixture

_ROLES = ("whole", "hidden")

#: Statements that are none of those served, each one a parser reads.
_REFUSED = [
    "SET memory_limit = '1GB'",
    "SET VARIABLE v = (SELECT count(*) FROM read_text('/etc/hosts'))",
    "RESET memory_limit",
    "PRAGMA database_list",
    "CALL duckdb_settings()",
    "CALL duckdb_databases()",
    "CALL read_text('/etc/hosts')",
    "CALL query('SELECT name FROM public.people')",
    "EXPLAIN SELECT t.* FROM LATERAL read_text('/etc/hosts') t",
    "EXPLAIN ANALYZE SELECT t.* FROM LATERAL read_text('/etc/hosts') t",
    "PREPARE s AS SELECT t.* FROM LATERAL read_text('/etc/hosts') t",
    # one that names what pgwire answers of the catalog
    "CALL read_text('/etc/pg_catalog.pg_class')",
    "CALL pg_catalog.pg_class()",
    "EXPLAIN SELECT relname FROM pg_catalog.pg_class",
    "EXPLAIN SELECT current_user",
    "DESCRIBE pg_catalog.pg_class",
    "DESCRIBE SELECT current_schema()",
    "PREPARE s AS SELECT current_setting('x')",
    "LOAD json",
    "INSTALL json",
    "DETACH shop",
    "USE shop",
    "CHECKPOINT",
    "VACUUM",
    "ANALYZE public.people",
    "SHOW TABLES",
    "DESCRIBE public.people",
    "DESCRIBE SELECT 1",
    "SUMMARIZE people",
    "EXPLAIN SELECT id FROM public.people",
    "EXPLAIN ANALYZE SELECT id FROM public.people",
    "PREPARE p AS SELECT 1",
    "EXECUTE p",
    "GRANT SELECT ON public.people TO x",
    "COMMENT ON TABLE public.people IS 'x'",
    "KILL 1",
    "BEGIN",
    "COPY (SELECT id FROM public.people) TO '{path}'",
    "COPY public.people TO '{path}'",
    "COPY public.people FROM '{path}'",
    "/* c */ SET threads = 1",
    "-- c\nSET threads = 1",
    # one standing where a query stands
    "SELECT * FROM (DESCRIBE public.people) t",
    "SELECT * FROM ((DESCRIBE public.people)) t",
    "SELECT id FROM public.people UNION ALL (DESCRIBE public.people)",
    "WITH t AS (DESCRIBE public.people) SELECT * FROM t",
    "WITH t AS (PRAGMA version) SELECT * FROM t",
    "SELECT * FROM (WITH a AS (SELECT 1) CREATE TABLE made AS SELECT 1) t",
    "FROM public.people INSERT INTO public.people SELECT *",
    # a PIVOT that is a statement, not a relation's
    "PIVOT public.people ON name USING count(*)",
    "UNPIVOT public.people ON id INTO NAME n VALUE v",
    "SELECT * FROM (PIVOT public.people ON name USING count(*)) t",
    "SELECT * FROM (UNPIVOT public.people ON id INTO NAME n VALUE v) t",
    "SELECT id FROM public.people UNION ALL (PIVOT public.people ON name USING count(*))",
    # a query that makes a table
    "SELECT id INTO made FROM public.people",
    "SELECT id INTO TEMP made FROM public.people",
]
#: Statements the parser does not read: refused as unreadable, with the parser's words.
_UNREAD = [
    "ATTACH '{path}' AS y",
    "FORCE INSTALL json",
    "EXPORT DATABASE '{path}'",
    "SUMMARIZE public.people",
]

#: What pgwire answers itself: its session's statements.
_PGWIRE_OWN = ("SET ", "RESET ", "SHOW ", "BEGIN")
#: What Flight reads as Cypher, whose procedures it names.
_FLIGHT_CYPHER = ("CALL ",)

_SERVED = [
    "SELECT id FROM public.people",
    "SELECT id FROM public.people -- c",
    "SELECT id FROM public.people; -- c",
    "(SELECT id FROM public.people)",
    "((SELECT id FROM public.people))",
    "SELECT id FROM public.people UNION (SELECT 9)",
    "WITH t AS (SELECT id FROM public.people) SELECT id FROM t",
    "SELECT t.id FROM (public.people t JOIN (VALUES (1)) v(n) ON v.n = t.id)",
    "SELECT * FROM (VALUES (1), (2)) v(n)",
    "FROM public.people SELECT id",
]


#: The one message, on every surface.
_WORDS = (
    "this statement is not served: Provisa runs a query, a data write (INSERT, UPDATE, DELETE, "
    "MERGE or TRUNCATE) and a session's own temporary tables, and sends no other statement to an "
    "engine or a source"
)


class _Fronts:
    """The one served table, reached over each surface as a role."""

    def __init__(self, client: Any, state: Any, routed: list[str], path: str) -> None:
        self.client, self.state, self.routed, self.path = client, state, routed, path

    async def http(self, role: str, sql: str, **body: Any) -> tuple[int, Any]:
        answer = await self.client.post(
            "/data/sql", json={"sql": sql, "role": role, **body}, headers={"x-provisa-role": role}
        )
        return answer.status_code, answer.json()

    async def pgwire(
        self,
        role: str,
        sqls: list[str],
        *,
        prepare: bool = False,
        cursor: str | None = None,
        columns: bool = False,
    ) -> list[Any]:
        """Each statement's rows, or the error it was answered; through a server cursor of that
        name (psycopg's DECLARE ... CURSOR FOR the statement) when ``cursor`` is given; with
        each column's type as psycopg displays it and its precision when ``columns`` is set."""
        from tests.unit.pgwire.test_wire_protocol import _free_port, _make_server

        port = _free_port()
        server = _make_server(port)

        def ask() -> list[Any]:
            said: list[Any] = []
            with psycopg.connect(
                host="127.0.0.1",
                port=port,
                user=role,
                password="x",
                dbname="provisa",
                autocommit=True,
            ) as conn:
                for sql in sqls:
                    try:
                        if cursor is None:
                            asked = conn.execute(sql, prepare=prepare)
                            rows = asked.fetchall() if asked.description else []
                            if columns:
                                shown = [(c.type_display, c.precision) for c in asked.description]
                                said.append((rows, shown))
                            else:
                                said.append(rows)
                        else:
                            with conn.cursor(cursor) as named:
                                named.execute(sql)
                                said.append(named.fetchall())
                    except psycopg.Error as exc:
                        said.append(exc)
            return said

        try:
            return await asyncio.to_thread(ask)
        finally:
            server.shutdown()

    async def flight(self, how: str, role: str, sqls: list[str]) -> list[Any]:
        from provisa.api.flight.server import ProvisaFlightServer

        server = ProvisaFlightServer(self.state, location="grpc://127.0.0.1:0")
        uri = f"grpc://127.0.0.1:{server.port}"

        def ticket(sql: str) -> Any:
            with flight.connect(uri) as conn:
                asked = json.dumps({"query": sql, "role": role}).encode()
                return conn.do_get(flight.Ticket(asked)).read_all().to_pylist()

        def statement(sql: str) -> Any:
            headers = {"adbc.flight.sql.rpc.call_header.x-provisa-role": role}
            with flightsql.connect(uri, db_kwargs=headers) as conn, conn.cursor() as cursor:
                cursor.execute(sql)
                return cursor.fetchall()

        def update(sql: str) -> Any:
            headers = {"adbc.flight.sql.rpc.call_header.x-provisa-role": role}
            with (
                flightsql.connect(uri, db_kwargs=headers) as conn,
                adbc_driver_manager.AdbcStatement(conn.adbc_connection) as asked,
            ):
                asked.set_sql_query(sql)
                if how == "prepared update":
                    asked.prepare()
                return asked.execute_update()

        ways = {"ticket": ticket, "statement": statement}

        def ask() -> list[Any]:
            said: list[Any] = []
            for sql in sqls:
                try:
                    said.append(ways.get(how, update)(sql))
                except Exception as exc:  # each client raises its own classes
                    said.append(exc)
            return said

        try:
            return await asyncio.to_thread(ask)
        finally:
            await asyncio.to_thread(server.shutdown)


@pytest.fixture
def org(sql_client, bind_org):  # noqa: F811
    """The org of the served state, bound where the test's own task copies it from, once the client's
    own fixture is done with the state it replaces."""
    bind_org("org-a")


@pytest.fixture
async def fronts(sql_client, org, tmp_path, monkeypatch):  # noqa: F811
    import provisa.api.app as app_mod
    from provisa.api import engine_error_names
    from provisa.api.data import table_written
    from provisa.federation import native_backend
    from provisa.pgwire import _pipeline, governed_plan, temp_keeper

    # A session's stored tables are recorded in the control plane, which is a stand-in here.
    for record in ("note_stored", "note_ended"):
        monkeypatch.setattr(temp_keeper, record, AsyncMock())
    # The engine runs alone: the state's control plane is a stand-in with no database to attach.
    for backend in vars(native_backend).values():
        if isinstance(backend, type) and "_attach_control_plane" in vars(backend):
            monkeypatch.setattr(backend, "_attach_control_plane", lambda self, tenant_db: None)
    monkeypatch.setattr(engine_error_names, "no_internal_schema", lambda text, org_id: text)
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)
    path = str(tmp_path / "shop.duckdb")
    with duckdb.connect(path) as conn:
        conn.execute("CREATE SCHEMA public")
        conn.execute(shop._CREATE)
        conn.execute(shop._INSERT)
    pool = SourcePool()
    await pool.add("shop", "duckdb", "", 0, path, "", "", made_at=0)
    served = shop._Served("duckdb", pool, "public", None, None)
    state = served.state
    state.schemas = served.schemas
    state.auth_config, state.auth_middleware_active, state.multitenancy = None, False, False
    state.org_id, state.settings_overrides = "org-a", {"derived_roles": []}
    state.flight_global_cap = 0
    monkeypatch.setattr(app_mod, "ensure_serving_runtime", AsyncMock())
    monkeypatch.setattr(app_mod, "state", state)
    state.config.default_org_id = "org-a"
    (tmp_path / "store").mkdir()
    state.federation_engine.engine.pin_materialize_store(f"duckdb:///{tmp_path}/store/s.duckdb")
    monkeypatch.setattr(table_written, "after_table_written", AsyncMock())
    logging.getLogger("opentelemetry.attributes").disabled = True

    routed: list[str] = []
    route = _pipeline.route_governed

    async def recorded(governed: Any, *args: Any, **kwargs: Any) -> Any:
        routed.append(governed.sql)
        return await route(governed, *args, **kwargs)

    monkeypatch.setattr(_pipeline, "route_governed", recorded)
    try:
        yield _Fronts(sql_client, state, routed, str(tmp_path / "out"))
    finally:
        await pool.close_all()


def _at(statements: list[str], fronts: _Fronts) -> list[str]:
    return [sql.replace("{path}", fronts.path) for sql in statements]


# --- refused, with one message, on each surface -------------------------------------------------


@pytest.mark.parametrize("role", _ROLES)
async def test_http_refuses_what_is_not_served(fronts, role):
    wrong = []
    for sql in _at(_REFUSED, fronts):
        status, body = await fronts.http(role, sql)
        if (status, body.get("detail"), body.get("code")) != (
            400,
            _WORDS,
            "data.statement_not_served",
        ):
            wrong.append((sql, status, body))
    assert wrong == []
    assert fronts.routed == []


async def test_http_answers_the_refusal_for_its_statement_alone(fronts):
    status, body = await fronts.http(
        "whole", "SET threads = 1; SELECT id FROM public.people", results="each"
    )
    assert status == 200
    refused, read = body["results"]
    assert (refused["error"]["status"], refused["error"]["body"]["detail"]) == (400, _WORDS)
    assert read["data"] == [[1], [2], [3]]


async def test_a_batch_stops_at_what_is_not_served(fronts):
    status, body = await fronts.http("whole", "SELECT id FROM public.people; SET threads = 1")
    assert (status, body["detail"]) == (400, _WORDS)


@pytest.mark.parametrize("prepare", [False, True], ids=["simple", "extended"])
async def test_pgwire_refuses_what_is_not_served(fronts, prepare):
    asked = [
        sql
        for sql in _at(_REFUSED, fronts)
        if not sql.split("\n")[-1].removeprefix("/* c */ ").startswith(_PGWIRE_OWN)
    ]
    if prepare:
        # psycopg's extended protocol: COPY is the simple one's.
        asked = [sql for sql in asked if not sql.startswith("COPY ")]
    said = await fronts.pgwire("hidden", asked, prepare=prepare)
    wrong = [
        (sql, answer)
        for sql, answer in zip(asked, said, strict=True)
        if getattr(answer, "sqlstate", None) != "0A000" or _WORDS not in str(answer)
    ]
    assert wrong == []
    assert fronts.routed == []


async def test_pgwire_refuses_an_unreadable_statement_that_names_its_catalog(fronts, tmp_path):
    before = sorted(p.name for p in tmp_path.iterdir())
    asked = _at(["ATTACH '{path}' AS pg_class", "EXPORT DATABASE '{path}/pg_catalog'"], fronts)
    said = await fronts.pgwire("hidden", asked)
    assert [answer for answer in said if not isinstance(answer, Exception)] == []
    assert fronts.routed == []
    assert sorted(p.name for p in tmp_path.iterdir()) == before


async def test_pgwire_refuses_what_is_not_served_inside_its_own_commands(fronts):
    held = ["CALL read_text('/etc/hosts')", "EXPLAIN SELECT 1", "DESCRIBE public.people"]
    asked = [f"COPY ({sql}) TO STDOUT" for sql in held]
    asked += [f"DECLARE c{i} CURSOR WITH HOLD FOR {sql}" for i, sql in enumerate(held)]
    asked += [f"SELECT 1; {sql}" for sql in held]
    said = await fronts.pgwire("hidden", asked)
    wrong = [
        (sql, answer)
        for sql, answer in zip(asked, said, strict=True)
        if getattr(answer, "sqlstate", None) != "0A000" or _WORDS not in str(answer)
    ]
    assert wrong == []
    assert [sql for sql in fronts.routed if sql != "SELECT 1"] == []


async def test_pgwire_answers_its_session_statements_itself(fronts):
    said = await fronts.pgwire(
        "hidden",
        [
            "SET memory_limit = '1GB'",
            "SET search_path TO public",
            "SHOW server_version",
            "BEGIN",
            "COMMIT",
            "RESET ALL",
            "SELECT id FROM public.people",
        ],
    )
    assert not [answer for answer in said if isinstance(answer, Exception)], said
    assert said[-1] == [(1,), (2,), (3,)]
    assert fronts.routed == ["SELECT id FROM public.people"]


@pytest.mark.parametrize("how", ["ticket", "statement"])
async def test_flight_refuses_what_is_not_served(fronts, how):
    asked = [sql for sql in _at(_REFUSED, fronts) if not sql.startswith(_FLIGHT_CYPHER)]
    said = await fronts.flight(how, "hidden", asked)
    wrong = [
        (sql, answer)
        for sql, answer in zip(asked, said, strict=True)
        if not isinstance(answer, Exception) or _WORDS not in str(answer)
    ]
    assert wrong == []
    assert fronts.routed == []


async def test_an_unreadable_statement_is_refused_with_the_same_words(fronts):
    asked = _at(_UNREAD, fronts)
    over_flight = [await fronts.flight(how, "hidden", asked) for how in ("ticket", "statement")]
    over_pgwire = await fronts.pgwire("hidden", asked)
    for i, sql in enumerate(asked):
        status, body = await fronts.http("hidden", sql)
        first = body["detail"].splitlines()[0]
        assert status == 400 and first.startswith("SQL parse error: "), (sql, body)
        for said in (*(answers[i] for answers in over_flight), over_pgwire[i]):
            assert isinstance(said, Exception) and first in str(said), (sql, said)
    assert fronts.routed == []


#: An expression where a statement stands, which PostgreSQL's grammar does not read, and the word
#: PostgreSQL's syntax error names.
_NO_STATEMENT = {"wat": "wat", "WAT": "WAT", "wat foo": "wat", "(1)": "1"}


async def test_an_expression_where_a_statement_stands_is_a_syntax_error(fronts):
    asked = list(_NO_STATEMENT)
    words = [f'syntax error at or near "{word}"' for word in _NO_STATEMENT.values()]
    for prepare in (False, True):
        said = await fronts.pgwire("hidden", asked, prepare=prepare)
        for sql, word, answer in zip(asked, words, said, strict=True):
            assert isinstance(answer, psycopg.ProgrammingError), (sql, prepare, answer)
            assert answer.sqlstate == "42601" and word in str(answer), (sql, prepare, answer)
    for sql, word in zip(asked, words, strict=True):
        status, body = await fronts.http("hidden", sql)
        assert (status, body["detail"]) == (400, f"SQL parse error: {word}"), (sql, body)
    for how in ("ticket", "statement"):
        said = await fronts.flight(how, "hidden", asked)
        for sql, word, answer in zip(asked, words, said, strict=True):
            assert isinstance(answer, Exception) and word in str(answer), (sql, how, answer)
    assert fronts.routed == []


#: What a cursor is declared over that is no query, and PostgreSQL's words for it: its DECLARE
#: takes one query, so anything else there is a syntax error (42601), as psycopg's own suite asks
#: (test_cursor_server.py::test_execute_error).
_NO_CURSOR_QUERY = {
    "": "syntax error at end of input",
    "wat": 'syntax error at or near "wat"',
    "create table ssc ()": 'syntax error at or near "create"',
    "CREATE TABLE ssc (a INT)": 'syntax error at or near "CREATE"',
    "select 1; select 2": "cannot insert multiple commands into a prepared statement",
    "INSERT INTO public.people (id, name, region) VALUES (9, 'x', 'west')": (
        'syntax error at or near "INSERT"'
    ),
}


async def test_a_cursor_over_what_is_no_query_is_a_syntax_error(fronts):
    asked = list(_NO_CURSOR_QUERY)
    said = await fronts.pgwire("whole", asked, cursor="foo")
    for sql, words, answer in zip(asked, _NO_CURSOR_QUERY.values(), said, strict=True):
        assert isinstance(answer, psycopg.ProgrammingError), (sql, answer)
        assert answer.sqlstate == "42601" and words in str(answer), (sql, answer)
    assert fronts.routed == []
    asked = ["DECLARE c CURSOR FOR SELECT id FROM public.people", "FETCH ALL FROM c"]
    said = await fronts.pgwire("hidden", asked)
    assert said == [[], [(1,), (2,), (3,)]]


#: PostgreSQL's interval fields restrictions (psycopg's test_column.py::test_details_interval_fields).
_INTERVAL_FIELDS = [
    "year to month",
    "day to hour",
    "day to minute",
    "day to second",
    "hour to minute",
    "hour to second",
    "minute to second",
]


async def test_a_cast_to_an_interval_with_its_fields_is_served(fronts):
    asked = [f"SELECT NULL::interval {fields}" for fields in _INTERVAL_FIELDS]
    said = await fronts.pgwire("hidden", asked, columns=True)
    expected = [([(None,)], [("interval", None)])] * len(asked)
    assert said == expected, list(zip(asked, said, strict=True))


#: Queries PostgreSQL reads and DuckDB's parser does not: a cursor over one is still served.
_READ_BY_POSTGRES_ALONE = [
    "SELECT id FROM public.people FOR UPDATE",
    "SELECT id FROM public.people FOR SHARE",
    "SELECT * FROM ONLY public.people",
    "SELECT id FROM public.people ORDER BY id FETCH FIRST 1 ROWS WITH TIES",
]


async def test_a_cursor_is_declared_over_a_query_duckdb_does_not_read(fronts):
    plain = await fronts.pgwire("hidden", _READ_BY_POSTGRES_ALONE)
    assert not [answer for answer in plain if isinstance(answer, Exception)], plain
    asked = []
    for i, sql in enumerate(_READ_BY_POSTGRES_ALONE):
        asked += [f"DECLARE c{i} CURSOR FOR {sql}", f"FETCH ALL FROM c{i}"]
    said = await fronts.pgwire("hidden", asked)
    assert said == [answer for rows in plain for answer in ([], rows)], said


async def test_nothing_is_written_to_a_file(fronts, tmp_path):
    before = sorted(p.name for p in tmp_path.iterdir())
    for sql in (
        f"COPY (SELECT id FROM public.people) TO '{fronts.path}'",
        f"INSERT OVERWRITE DIRECTORY '{fronts.path}' SELECT 1",
        f"INSERT INTO FUNCTION file('{fronts.path}') SELECT 1",
    ):
        status, body = await fronts.http("whole", sql)
        assert status in (400, 403), (sql, body)
    assert fronts.routed == []
    assert sorted(p.name for p in tmp_path.iterdir()) == before


# --- still served -------------------------------------------------------------------------------


async def test_a_query_is_served_in_each_form(fronts):
    for sql in _SERVED:
        status, body = await fronts.http("hidden", sql)
        assert status == 200, (sql, body)
        assert body["data"]["sql"], sql


async def test_a_bare_values_list_is_served_and_what_it_reads_is_governed(fronts):
    status, body = await fronts.http("hidden", "VALUES (1), (2)")
    assert status == 200, body
    assert [list(row.values()) for row in body["data"]["sql"]] == [[1], [2]]
    status, body = await fronts.http("hidden", "VALUES ((SELECT max(name) FROM public.people))")
    assert status == 403, body


async def test_a_write_is_served(fronts):
    status, body = await fronts.http(
        "whole", "INSERT INTO public.people (id, name, region) VALUES (4, 'dee', 'west')"
    )
    assert status == 200, body
    status, body = await fronts.http("whole", "DELETE FROM public.people WHERE id = 1")
    assert status == 200, body
    status, body = await fronts.http("whole", "SELECT id FROM public.people ORDER BY id")
    assert [row["id"] for row in body["data"]["sql"]] == [2, 3, 4]


#: Writes in a form no role is served, and the words each is refused in.
_FORMS = {
    "INSERT OVERWRITE public.people (id, name, region) VALUES (9, 'z', 'z')": (
        "'people' does not take INSERT OVERWRITE"
    ),
    "TRUNCATE public.people CASCADE": "'people' does not take TRUNCATE ... CASCADE",
    "INSERT INTO public.people REPLACE USING (id) SELECT 1, 'z', 'z'": (
        "'people' does not take INSERT ... REPLACE USING"
    ),
    "INSERT INTO public.people REPLACE WHERE id = 1 SELECT 1, 'z', 'z'": (
        "'people' does not take INSERT ... REPLACE WHERE"
    ),
    "INSERT INTO public.people (id, name, region) VALUES (1, 'z', 'z') "
    "ON CONFLICT (id) UPDATE SET region = 'z'": (
        "'people' does not take INSERT ... ON CONFLICT with any other action"
    ),
    "INSERT INTO public.people PARTITION (region = 'z') (id, name) VALUES (9, 'z')": (
        "'people' does not take INSERT ... PARTITION (column = value)"
    ),
    "INSERT INTO public.people STORED AS PARQUET SELECT 9, 'z', 'z'": (
        "'people' does not take this form of INSERT"
    ),
    "DELETE public.people, public.people FROM public.people": (
        "'people' does not take DELETE naming its tables before FROM"
    ),
    "DELETE FROM public.people TABLESAMPLE (10)": "'people' does not take this form of DELETE",
    "DELETE FROM public.people PARTITION (p0)": "'people' does not take this form of DELETE",
    "UPDATE public.people PARTITION (p0) SET region = 'z'": (
        "'people' does not take this form of UPDATE"
    ),
    "UPDATE public.people AS a JOIN public.people AS b ON a.id = b.id SET region = 'z'": (
        "'people' does not take a table joined to the one it writes"
    ),
}


async def _held(fronts) -> list[int]:
    _status, body = await fronts.http("whole", "SELECT id FROM public.people ORDER BY id")
    return [row["id"] for row in body["data"]["sql"]]


def _holding(fronts, *operations: str) -> None:
    """Leave role ``whole`` its write grants for ``operations`` alone."""
    (people,) = [t for t in fronts.state.tables if t["table_name"] == "people"]
    people["write_grants"] = [
        g for g in people["write_grants"] if g["role"] == "whole" and g["operation"] in operations
    ]


@pytest.mark.parametrize("operations", [("insert", "update", "delete"), ("insert",)])
async def test_every_surface_refuses_a_write_form_no_role_is_served(fronts, operations):
    from provisa.api.mcp import tools

    _holding(fronts, *operations)
    asked = list(_FORMS)
    for sql, words in _FORMS.items():
        status, body = await fronts.http("whole", sql)
        assert (status, body["code"]) == (400, "data.write_form_not_supported"), body
        assert words in body["detail"], body
        assert body["params"]["table"] == "people", body
        with pytest.raises(NotAvailableHere) as refused:
            await tools.run_sql(fronts.state, "whole", sql)
        assert words in str(refused.value)
    for prepare in (False, True):
        said = await fronts.pgwire("whole", asked, prepare=prepare)
        for (sql, words), answer in zip(_FORMS.items(), said, strict=True):
            assert getattr(answer, "sqlstate", None) == "0A000", (sql, answer)
            assert words in str(answer), (sql, answer)
    # Flight takes a write as a Flight SQL update, plain or prepared.
    for how in ("update", "prepared update"):
        said = await fronts.flight(how, "whole", asked)
        for (sql, words), answer in zip(_FORMS.items(), said, strict=True):
            assert isinstance(answer, Exception) and words in str(answer), (sql, answer)
    assert fronts.routed == []
    assert await _held(fronts) == [1, 2, 3]


async def test_a_role_holding_only_an_insert_grant_adds_rows_and_changes_none(fronts):
    _holding(fronts, "insert")
    row = "INSERT INTO public.people (id, name, region) VALUES ({}, 'z', 'z')"
    status, body = await fronts.http("whole", row.format(4))
    assert status == 200, body
    assert not isinstance((await fronts.pgwire("whole", [row.format(5)]))[0], Exception)
    assert not isinstance((await fronts.flight("update", "whole", [row.format(6)]))[0], Exception)
    for sql in ("DELETE FROM public.people WHERE id = 1", "UPDATE public.people SET region = 'z'"):
        status, body = await fronts.http("whole", sql)
        assert status == 403, (sql, body)
    assert await _held(fronts) == [1, 2, 3, 4, 5, 6]


#: An INSERT that changes a row the table holds, with the grants it needs beside the insert grant.
_REPLACE = "INSERT OR REPLACE INTO public.people (id, name, region) VALUES (1, '{0}', '{0}')"
_DUPLICATE = (
    "INSERT INTO public.people (id, name, region) VALUES (1, '{0}', '{0}') "
    "ON DUPLICATE KEY UPDATE region = '{0}'"
)


async def _rows(fronts) -> list[tuple]:
    read = "SELECT id, name, region FROM public.people ORDER BY id"
    _status, body = await fronts.http("whole", read)
    return [tuple(row.values()) for row in body["data"]["sql"]]


async def test_every_surface_replaces_a_row_for_a_role_holding_every_grant(fronts):
    held = await _rows(fronts)
    status, body = await fronts.http("whole", _REPLACE.format("http"))
    assert status == 200, body
    assert await _rows(fronts) == [(1, "http", "http"), *held[1:]]
    for prepare in (False, True):
        said = await fronts.pgwire("whole", [_REPLACE.format(f"pg{prepare}")], prepare=prepare)
        assert not isinstance(said[0], Exception), said
        assert (await _rows(fronts))[0] == (1, f"pg{prepare}", f"pg{prepare}")
    for how in ("update", "prepared update"):
        said = await fronts.flight(how, "whole", [_REPLACE.format(how)])
        assert not isinstance(said[0], Exception), said
        assert await _rows(fronts) == [(1, how, how), *held[1:]]


class _MySQL(MySQLDriver):
    """A MySQL source that takes each statement as sent and runs none."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[str] = []

    async def execute(self, statement: Any) -> QueryResult:
        self.sent.append(statement.text)
        return QueryResult(rows=[], column_names=[], rowcount=1)

    async def execute_reporting_generated(self, statement: Any) -> QueryResult:
        return await self.execute(statement)

    async def close(self) -> None:
        pass


async def _on_mysql(fronts) -> _MySQL:
    """The served table on a MySQL source: the one whose own form ON DUPLICATE KEY UPDATE is."""
    driver, state = _MySQL(), fronts.state
    await state.source_pools.remove("shop")
    await state.source_pools.add_driver("shop", driver, "mysql", made_at=0)
    state.source_types, state.source_dialects = {"shop": "mysql"}, {"shop": "mysql"}
    return driver


async def test_every_surface_sends_on_duplicate_key_update_for_a_role_holding_its_grants(fronts):
    driver = await _on_mysql(fronts)
    _holding(fronts, "insert", "update")
    sql = _DUPLICATE.format("z")
    status, body = await fronts.http("whole", sql)
    assert status == 200, body
    said = [
        *await fronts.pgwire("whole", [sql]),
        *await fronts.pgwire("whole", [sql], prepare=True),
        *await fronts.flight("update", "whole", [sql]),
        *await fronts.flight("prepared update", "whole", [sql]),
    ]
    assert not [answer for answer in said if isinstance(answer, Exception)], said
    written = [sent for sent in driver.sent if sent.startswith("INSERT")]
    assert written == 5 * [
        "INSERT INTO `public`.`people` (`id`, `name`, `region`) VALUES (1, 'z', 'z') "
        "ON DUPLICATE KEY UPDATE region = 'z'"
    ]


@pytest.mark.parametrize(
    ("form", "missing"),
    [(_REPLACE, "the update and delete grants"), (_DUPLICATE, "the update grant")],
    ids=["replace", "duplicate"],
)
async def test_every_surface_refuses_a_role_holding_only_an_insert_grant_a_change_of_a_held_row(
    fronts, form, missing
):
    _holding(fronts, "insert")
    held, sql = await _rows(fronts), form.format("z")
    fronts.routed.clear()
    status, body = await fronts.http("whole", sql)
    assert status == 403 and f"needs {missing}" in body["detail"], body
    said = [
        *await fronts.pgwire("whole", [sql]),
        *await fronts.pgwire("whole", [sql], prepare=True),
        *await fronts.flight("update", "whole", [sql]),
        *await fronts.flight("prepared update", "whole", [sql]),
    ]
    for answer in said:
        assert isinstance(answer, Exception) and f"needs {missing}" in str(answer), answer
    assert fronts.routed == []
    assert await _rows(fronts) == held


async def test_a_delete_naming_several_tables_by_alias_is_refused(fronts):
    sql = "DELETE a, b FROM public.people AS a JOIN public.people AS b ON a.id = b.id"
    status, body = await fronts.http("whole", sql)
    assert status in (400, 403), body
    for answers in (
        await fronts.pgwire("whole", [sql]),
        await fronts.flight("update", "whole", [sql]),
    ):
        assert isinstance(answers[0], Exception)
    assert fronts.routed == []
    assert await _held(fronts) == [1, 2, 3]


#: Writes on a session's own temporary table that would do other than they say.
_TEMP_FORMS = [
    "INSERT OVERWRITE t (id, region) VALUES (9, 'z')",
    "INSERT OVERWRITE t SELECT 9, 'z'",
    "INSERT OR REPLACE INTO t (id, region) VALUES (1, 'z')",
    "INSERT INTO t REPLACE WHERE id = 1 SELECT 9, 'z'",
    "INSERT INTO t REPLACE USING (id) SELECT 1, 'z'",
    "INSERT INTO t (id, region) VALUES (1, 'z') ON CONFLICT (id) DO UPDATE SET region = 'z'",
    "INSERT INTO t (id, region) VALUES (1, 'z') ON CONFLICT (id) DO NOTHING",
    "INSERT INTO t (id, region) VALUES (1, 'z') ON DUPLICATE KEY UPDATE region = 'z'",
    "INSERT INTO t BY NAME SELECT 'z' AS region, 9 AS id",
    "DELETE public.people FROM t",
    "DELETE FROM t USING public.people p WHERE t.id = 1",
    "DELETE FROM t ORDER BY id LIMIT 1",
    "DELETE FROM t TABLESAMPLE (10)",
    "UPDATE t SET region = 'z' FROM public.people p WHERE t.id = 1",
    "UPDATE t SET region = 'z' ORDER BY id LIMIT 1",
]


async def test_a_temporary_table_refuses_a_write_it_would_not_do_as_written(fronts):
    made = "CREATE TEMP TABLE t AS SELECT id, region FROM public.people"
    read = "SELECT id, region FROM t ORDER BY id"
    whole = [[1, "north"], [2, "north"], [3, "south"]]
    for sql in _TEMP_FORMS:
        status, body = await fronts.http("whole", f"{made}; {sql}; {read}", results="each")
        assert status == 200, (sql, body)
        _made, refused, left = body["results"]
        assert refused.get("error", {}).get("status") == 400, (sql, refused)
        assert "temporary table t" in refused["error"]["body"]["detail"], (sql, refused)
        assert left["data"] == whole, (sql, left)
    said = await fronts.pgwire("whole", [made, *_TEMP_FORMS, read])
    assert said[-1] == [tuple(row) for row in whole]
    for sql, answer in zip(_TEMP_FORMS, said[1:-1], strict=True):
        assert getattr(answer, "sqlstate", None) == "0A000", (sql, answer)


async def test_a_temporary_table_takes_the_writes_it_does_as_written(fronts):
    asked = [
        "CREATE TEMP TABLE t AS SELECT id, region FROM public.people",
        "INSERT INTO t AS x (id, region) VALUES (4, 'a')",
        "INSERT OR IGNORE INTO t (id, region) VALUES (5, 'b')",
        "INSERT INTO t (id, region) VALUES (6, 'c') ON CONFLICT DO NOTHING",
        "UPDATE t AS x SET region = 'd' WHERE x.id < 3",
        "DELETE t FROM t WHERE id = 3",
        "SELECT id, region FROM t ORDER BY id",
    ]
    status, body = await fronts.http("whole", "; ".join(asked), results="each")
    assert status == 200, body
    assert [r.get("error") for r in body["results"]] == [None] * len(asked), body
    assert body["results"][-1]["data"] == [[1, "d"], [2, "d"], [4, "a"], [5, "b"], [6, "c"]]


async def test_a_temporary_table_refusal_answers_400_in_its_own_words(fronts):
    sql, words = "CREATE TEMP TABLE t (a)", "give each column a name and a type"
    status, body = await fronts.http("hidden", sql)
    assert status == 400 and words in body["detail"], body
    status, body = await fronts.http("hidden", sql, results="each")
    (refused,) = body["results"]
    assert refused["error"]["status"] == 400, body
    assert words in refused["error"]["body"]["detail"], body
    status, body = await fronts.http("hidden", "CREATE TEMP TABLE t AS EXECUTE p")
    assert status == 400 and body["detail"] != "Internal server error", body
    assert fronts.routed == []


async def test_a_temporary_tables_rows_may_not_come_from_what_is_not_served(fronts):
    for source in ("DESCRIBE public.people", "(DESCRIBE public.people)"):
        status, body = await fronts.http("hidden", f"CREATE TEMP TABLE t AS {source}")
        assert status == 400, (source, body)
    assert fronts.routed == []


async def test_a_temporary_table_is_served_and_no_other_statement_on_it(fronts, tmp_path):
    made = "CREATE TEMP TABLE t AS SELECT id FROM public.people WHERE id > 1; "
    status, body = await fronts.http(
        "hidden",
        made + "INSERT INTO t VALUES (9); SELECT id FROM t ORDER BY id; DROP TABLE t",
        results="each",
    )
    assert status == 200, body
    assert [r.get("error") for r in body["results"]] == [None] * 4, body
    assert body["results"][2]["data"] == [[2], [3], [9]]
    before = sorted(p.name for p in tmp_path.iterdir())
    for sql in (
        f"COPY t TO '{fronts.path}'",
        f"COPY (SELECT id FROM t) TO '{fronts.path}'",
        "DESCRIBE t",
        "INSERT INTO t SELECT * FROM (DESCRIBE t) d",
    ):
        status, body = await fronts.http("hidden", made + sql, results="each")
        first, refused = body["results"]
        assert "error" not in first, body
        assert refused["error"]["status"] == 400, (sql, refused)
        assert refused["error"]["body"]["detail"] == _WORDS, sql
    # Read as an INSERT with no rows, which the temporary table's own rule refuses.
    status, body = await fronts.http(
        "hidden", made + "INSERT INTO t (DESCRIBE public.people)", results="each"
    )
    assert "error" in body["results"][1], body
    assert sorted(p.name for p in tmp_path.iterdir()) == before


@pytest.mark.parametrize("analyze", [False, True])
async def test_explain_takes_what_is_served(fronts, analyze):
    fronts.state.roles["hidden"]["capabilities"].append("query_development")

    async def explained(sql: str) -> Any:
        return await fronts.client.post(
            "/data/sql/explain",
            json={"sql": sql, "role": "hidden", "analyze": analyze},
            headers={"x-provisa-role": "hidden"},
        )

    refused = await explained("SET threads = 1")
    assert (refused.status_code, refused.json()["detail"]) == (400, _WORDS)
    assert fronts.routed == []
    answered = await explained("SELECT id FROM public.people")
    assert answered.status_code == 200, answered.text


@pytest.mark.parametrize("how", ["ticket", "statement"])
async def test_flight_answers_a_call_as_cypher_and_runs_nothing(fronts, how):
    calls = [sql for sql in _REFUSED if sql.startswith(_FLIGHT_CYPHER)]
    said = await fronts.flight(how, "hidden", calls)
    assert [answer for answer in said if not isinstance(answer, Exception)] == []
    assert fronts.routed == []


# --- the rule itself ----------------------------------------------------------------------------


def _read(sql: str) -> Any:
    from provisa.compiler.sql_validator import READ

    return sqlglot.parse_one(sql, read=READ)


@pytest.mark.parametrize(
    "sql",
    [
        *_SERVED,
        "VALUES (1)",
        "INSERT INTO t VALUES (1)",
        "INSERT INTO t SELECT * FROM u",
        "UPDATE t SET a = 1",
        "DELETE FROM t",
        "MERGE INTO t USING s ON t.id = s.id WHEN MATCHED THEN UPDATE SET a = 1",
        "TRUNCATE t",
        "WITH w AS (INSERT INTO t VALUES (1) RETURNING id) SELECT id FROM w",
        "WITH w AS (VALUES (1)) SELECT * FROM w",
        "SELECT ARRAY(SELECT 1), EXISTS (SELECT 1), 1 IN (SELECT 1)",
        "SELECT * FROM a, LATERAL (SELECT 1) t",
        "SELECT * FROM a PIVOT (count(id) FOR name IN ('x', 'y'))",
        "SELECT * FROM (SELECT * FROM a) s PIVOT (count(id) FOR name IN ('x', 'y')) AS p",
        "SELECT * FROM a UNPIVOT (v FOR n IN (b, c))",
    ],
)
def test_the_rule_takes_a_query_or_a_write(sql):
    from provisa.compiler.served_statements import refuse_unserved

    refuse_unserved(_read(sql))


@pytest.mark.parametrize("sql", _REFUSED)
def test_the_rule_refuses_the_rest(sql):
    from provisa.compiler.served_statements import StatementNotServed, refuse_unserved

    with pytest.raises(StatementNotServed) as raised:
        refuse_unserved(_read(sql))
    assert str(raised.value) == _WORDS


#: One statement of each kind the parser has a reader of its own for, and each it keeps as a command.
_KINDS = [
    *_REFUSED,
    "ALTER TABLE t ADD COLUMN a INT",
    "CREATE TABLE t AS SELECT 1",
    "DROP TABLE t",
    "CACHE TABLE t",
    "REFRESH TABLE t",
    "COMMIT",
    "ROLLBACK",
    "REVOKE SELECT ON t FROM x",
]


@pytest.mark.parametrize(
    "place",
    [
        "SELECT * FROM ({}) t",
        "SELECT ({})",
        "SELECT f(({}))",
        "SELECT 1 WHERE EXISTS (({}))",
        "SELECT 1 WHERE 1 IN ({})",
        "SELECT ARRAY(({}))",
        "SELECT 1 UNION {}",
        "SELECT 1 UNION ({})",
        "WITH t AS ({}) SELECT * FROM t",
        "WITH t AS (SELECT 1) {}",
        "SELECT * FROM (WITH t AS (SELECT 1) {}) u",
        "INSERT INTO t {}",
        "INSERT INTO t ({})",
        "SELECT * FROM a, LATERAL ({}) t",
    ],
)
def test_no_other_statement_is_read_inside_a_query(place):
    """Each kind of statement, put in each place a query stands: the parser does not read it, or
    reads its words as names, or the rule refuses it. None is left in the tree as a statement."""
    from sqlglot.errors import ParseError

    from provisa.compiler.served_statements import StatementNotServed, refuse_unserved
    from provisa.compiler.write_admission import WRITES

    statements = {type(_read(sql)) for sql in _KINDS}
    statements -= {exp.Select, exp.Union, exp.Subquery, exp.Alias, exp.Column, *WRITES}
    left = []
    for sql in _KINDS:
        written = place.format(sql)
        try:
            tree = _read(written)
        except ParseError:
            continue
        try:
            refuse_unserved(tree)
        except StatementNotServed:
            continue
        if any(type(node) in statements and node.arg_key != "pivots" for node in tree.walk()):
            left.append(written)
    assert left == []


def test_a_batch_read_as_one_text_is_refused():
    from provisa.compiler.served_statements import StatementNotServed, refuse_unserved

    with pytest.raises(StatementNotServed):
        refuse_unserved(_read("SELECT 1; SET threads = 1"))
