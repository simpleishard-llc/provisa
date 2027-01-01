# Copyright (c) 2026 Kenneth Stott
# Canary: 076610ea-1749-4b09-91d4-3d8e28f7c196
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An error a source raises names what failed and holds no value of a row (REQ-2087, REQ-2152).

Each statement runs through the pipeline on two databases, PostgreSQL's or a DuckDB file's, whose
rows differ only in what the role may not read: a column it is not served, or a row its rules
filter out. What it is told, and what the log keeps, is the same for both, and names no value of
either."""

# Requirements: REQ-2087, REQ-2152

from __future__ import annotations

import asyncio
import json
import logging
import traceback
from typing import Any, NamedTuple
from unittest.mock import AsyncMock, patch

import duckdb
import psycopg
import pyarrow.flight as flight
import pytest

from provisa._encoders import json as encoders
from provisa.api.engine_error_names import client_text
from provisa.compiler.rls import RLSContext, RuleMap, read_rule
from provisa.compiler.sql_types import ColumnRef
from provisa.executor import json_encoders as je
from provisa.executor.drivers.postgresql import _prepare_raw_reader
from provisa.executor.pool import SourcePool
from provisa.pgwire.server import _sqlstate_of
from tests.embedded_pg import PASSWORD, ROLE
from tests.governed_pg import governed_database
from tests.unit import test_mutation_answers_by_role as served_by_role
from tests.unit.pgwire.test_wire_protocol import _free_port, _make_server

_TYPES = {"id": "integer", "name": "varchar", "note": "varchar", "region": "varchar"}
_CREATE = (
    "CREATE TABLE public.people (id integer PRIMARY KEY, name varchar, note varchar,"
    " region varchar NOT NULL CHECK (region <> 'bad'), UNIQUE (name, region))"
)
#: What the role may not read: the name of every row, and all of the row whose region is south.
_HIDDEN = ("q50", "z99")


def _insert(hidden: str) -> str:
    return (
        f"INSERT INTO public.people VALUES (1, '{hidden}', '7', 'north'),"
        f" (2, '{hidden}b', '8', 'north'), (3, '{hidden}c', '{hidden}', 'south'),"
        f" (4, '{hidden}', '9', 'east')"
    )


_ROLES: dict[str, tuple[set[str], dict]] = {
    "whole": (set(), {}),
    "hidden": ({"name"}, {}),
    "ruled": ({"name"}, {}),
}


@pytest.fixture(scope="module")
def database(embedded_postgres):
    return governed_database(embedded_postgres, "test_source_error_no_row_value")


@pytest.fixture(params=["postgresql", "duckdb"])
def shop(request, database, embedded_postgres, tmp_path, bind_org, monkeypatch, source_pools):
    """A function that serves the table, holding ``hidden`` where the role may not read."""
    import provisa.api.app as app_mod
    from provisa.pgwire import governed_plan

    bind_org("org-a")
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)
    monkeypatch.setattr(served_by_role, "_TYPES", _TYPES)
    monkeypatch.setattr(served_by_role, "_ROLES", _ROLES)
    on_pg = request.param == "postgresql"

    async def serve(hidden: str, preset: str | None = None, before: int = 0) -> Any:
        # ``before``: how many rows every role reads stand ahead of the others.
        path = str(tmp_path / f"{hidden}.duckdb")
        if on_pg:
            with psycopg.connect(database.dsn, autocommit=True) as conn:
                conn.execute("DROP TABLE IF EXISTS public.people")
                conn.execute(_CREATE)
                conn.execute(_insert(hidden).encode())
        else:
            with duckdb.connect(path) as conn:
                conn.execute("CREATE SCHEMA public")
                conn.execute(_CREATE)
                conn.execute(
                    "INSERT INTO public.people SELECT 10 + n, 'n' || n, '7', 'north'"
                    f" FROM range({before}) AS r(n)"
                )
                conn.execute(_insert(hidden))
        pool = SourcePool()
        source_pools.append(pool)
        host, port = ("127.0.0.1", embedded_postgres.port) if on_pg else ("", 0)
        name = database.database if on_pg else path
        await pool.add("shop", request.param, host, port, name, ROLE, PASSWORD, made_at=0)
        served = served_by_role._Served(request.param, pool, "public", preset, None)
        # A rule the engines join by: the statement's own condition is met on every row first.
        rule = read_rule(
            "id + 0 IN (SELECT k.id FROM public.people AS k WHERE k.region <> 'south')"
        )
        served.state.rls_contexts["ruled"] = RLSContext(
            rules=RuleMap({served_by_role._TABLE_ID: rule})
        )
        monkeypatch.setattr(app_mod, "state", served.state, raising=False)
        served.kind, served.pool = request.param, pool  # type: ignore[attr-defined]
        return served

    return serve


class _Kept(NamedTuple):
    """What is kept for the operator: the log and the spans."""

    log: pytest.LogCaptureFixture
    spans: Any


@pytest.fixture
def kept(caplog, otel_spans) -> _Kept:
    return _Kept(caplog, otel_spans)


async def _executed(served: Any, sql: str, role: str) -> None:
    """``sql`` as SQL over HTTP, gRPC, REST and MCP have it run."""
    from provisa.api.data import table_written
    from provisa.pgwire import _pipeline

    with patch.object(table_written, "after_table_written", AsyncMock()):
        plan = await _pipeline._govern_and_route(sql, role)
        await _pipeline._execute_plan(plan, served.state)


async def _streamed(served: Any, sql: str, role: str) -> None:
    """``sql`` as pgwire and Flight SQL read it: a stream, drained on a thread of its own."""
    from provisa.federation.runtime import EngineRuntime
    from provisa.pgwire import _pipeline

    plan = await _pipeline._govern_and_route(sql, role)
    statement = plan.bound_statement(served.state.source_pools)

    def _drained() -> None:
        stream = EngineRuntime.execute_native_stream(
            None,  # type: ignore[arg-type]  # the terminal reads nothing of the engine
            plan.handles(served.state),
            plan.source_id,  # type: ignore[arg-type]
            statement,
            run=asyncio.run,
        )
        for _ in stream.batches():
            pass

    await asyncio.to_thread(_drained)


async def _asked(served: Any, field: str, role: str) -> None:
    """The GraphQL mutation ``field``, as the endpoint answers it."""
    await served.ask(role, f"mutation {{ {field} }}")


async def _failure(run: Any, served: Any, statement: str, role: str, kept: _Kept) -> tuple:
    """What is told of ``statement``'s failure: the error's class, its text, the SQLSTATE pgwire
    answers it with, its whole traceback as a log prints it, and the log with the spans."""
    kept.log.clear()
    kept.spans.clear()
    with kept.log.at_level(logging.DEBUG):
        with pytest.raises(Exception) as raised:
            await run(served, statement, role)
        logging.getLogger("test").error("failed", exc_info=raised.value)
    exc = raised.value
    detail = getattr(exc, "detail", None)
    text = client_text(str(detail if detail is not None else exc))
    printed = "".join(traceback.format_exception(exc))
    spans = "".join(span.to_json() for span in kept.spans.get_finished_spans())
    return type(exc).__name__, text, _sqlstate_of(exc), printed, kept.log.text + spans


async def _same_for_both(
    shop: Any, run: Any, statement: str, role: str, kept: _Kept, preset: str | None = None
) -> tuple[Any, str, str]:
    """The failure of ``statement``, which must be one failure whatever the hidden values are."""
    told = []
    for hidden in _HIDDEN:
        served = await shop(hidden, preset)
        name, text, sqlstate, printed, logged = await _failure(run, served, statement, role, kept)
        await served.pool.close_all()
        for value in _HIDDEN:
            assert value not in text, text
            assert value not in printed, printed
            assert value not in logged, logged
        told.append((name, text, sqlstate))
    assert told[0] == told[1]
    return served, told[0][1], told[0][2]


#: Each write that fails on a row, what it is told on each database, and PostgreSQL's code of it.
_WRITES = {
    "not null": (
        "UPDATE public.people SET region = NULL WHERE id = 1",
        'null value in column "region" of relation "people" violates not-null constraint',
        "23502",
    ),
    "check": (
        "UPDATE public.people SET region = 'bad' WHERE id = 1",
        ('new row for relation "people" violates check constraint "people_region_check"', None),
        "23514",
    ),
    "upsert": (
        "INSERT INTO public.people (id, region) VALUES (2, 'k')"
        " ON CONFLICT (id) DO UPDATE SET region = 'bad'",
        ('new row for relation "people" violates check constraint "people_region_check"', None),
        "23514",
    ),
    "unique over a column not served": (
        "UPDATE public.people SET region = 'east' WHERE id = 1",
        'duplicate key value violates a unique constraint of relation "people"',
        "23505",
    ),
}


@pytest.mark.parametrize("case", _WRITES)
async def test_a_refused_write_names_the_constraint_and_no_row(shop, case, kept):
    sql, expected, code = _WRITES[case]
    served, text, sqlstate = await _same_for_both(shop, _executed, sql, "hidden", kept)
    if isinstance(expected, tuple):  # DuckDB gives a CHECK no name
        unnamed = 'new row for relation "people" violates a check constraint'
        expected = expected[0] if served.kind == "postgresql" else unnamed
    assert text == expected if served.kind == "postgresql" else text.endswith(expected)
    assert "name" not in text.replace("relation", "")
    assert sqlstate == code or served.kind == "duckdb"


async def test_a_merge_that_fails_names_no_row(shop, kept):
    sql = (
        "MERGE INTO public.people AS t USING (SELECT 1 AS id) AS s ON t.id = s.id"
        " WHEN MATCHED THEN UPDATE SET region = 'bad'"
    )
    _, text, _ = await _same_for_both(shop, _executed, sql, "hidden", kept)
    assert 'relation "people" violates' in text


async def test_a_role_served_every_column_is_told_the_constraint_by_name(shop, kept):
    sql = _WRITES["unique over a column not served"][0]
    served, text, _ = await _same_for_both(shop, _executed, sql, "whole", kept)
    if served.kind == "postgresql":  # DuckDB names no constraint
        assert text == ('duplicate key value violates unique constraint "people_name_region_key"')


@pytest.mark.parametrize(
    ("preset", "field"),
    [
        (None, 'updatePeople(set: {region: "bad"}, where: {id: {eq: 1}}) { affected_rows }'),
        (
            "hasura_graphql",
            'update_people(_set: {region: "bad"}, where: {id: {_eq: 1}}) { affected_rows }',
        ),
        (
            "hasura_graphql",
            'update_people(_set: {region: "east"}, where: {id: {_eq: 1}}) { affected_rows }',
        ),
    ],
)
async def test_a_graphql_mutation_that_fails_names_no_row(shop, preset, field, kept):
    _, text, _ = await _same_for_both(shop, _asked, field, "hidden", kept, preset)
    assert 'relation "people"' in text and "constraint" in text


#: Statements whose own condition meets the row the role's rule filters out, before the rule.
_MEETS_HIDDEN_ROW = [
    "DELETE FROM public.people AS t WHERE CAST(note AS int) = 1",
    "UPDATE public.people SET note = 'x' WHERE CAST(note AS int) = 1",
]
#: The same of a read, on PostgreSQL: DuckDB runs no condition that can fail before a read's rule.
_READ_MEETS_HIDDEN_ROW = "SELECT id FROM public.people WHERE CAST(note AS int) = 1"


@pytest.mark.parametrize("sql", _MEETS_HIDDEN_ROW)
async def test_an_error_met_on_a_filtered_row_tells_nothing_of_it(shop, sql, kept):
    _, text, _ = await _same_for_both(shop, _executed, sql, "ruled", kept)
    assert "a value could not be converted" in text or "integer" in text
    assert "converted to" not in text


@pytest.mark.parametrize("shop", ["postgresql"], indirect=True)
@pytest.mark.parametrize("run", [_executed, _streamed])
async def test_an_error_a_read_meets_on_a_filtered_row_tells_nothing_of_it(shop, run, kept):
    _, text, sqlstate = await _same_for_both(shop, run, _READ_MEETS_HIDDEN_ROW, "ruled", kept)
    # A role is told no type: it could choose its cast by a row's value.
    assert (text, sqlstate) == ("a value could not be converted", "22P02")


#: Expressions that fail on the filtered row's value alone, with a message that quotes it.
_REFUSES_HIDDEN = {
    "regclass": (
        "postgresql",
        "CAST(note AS regclass)",
        ("undefined table (SQLSTATE 42P01)", "42P01"),
    ),
    "tsquery": (
        "postgresql",
        "to_tsquery('simple', note || repeat(' x', length(note) - 1))",
        ("syntax error (SQLSTATE 42601)", "42601"),
    ),
    "setting": (
        "postgresql",
        "current_setting(note, length(note) = 1)",
        # Refused before it is sent: only a setting written out is judged to be the session's own.
        (
            "[V007] Function 'current_setting' is not served: it reads or acts on its server,"
            " outside the tables a statement is governed by",
            "42501",
        ),
    ),
    "time zone": (
        "duckdb",
        "CASE WHEN length(note) > 1 THEN timezone(note, now()) END",
        ("Not implemented Error: the source refused the statement", "XX000"),
    ),
}


@pytest.mark.parametrize(
    ("shop", "expression", "expected"),
    _REFUSES_HIDDEN.values(),
    ids=_REFUSES_HIDDEN,
    indirect=["shop"],
)
async def test_a_name_read_from_a_filtered_row_is_not_told(shop, expression, expected, kept):
    sql = f"UPDATE public.people SET note = 'x' WHERE ({expression}) IS NOT NULL"
    _, text, sqlstate = await _same_for_both(shop, _executed, sql, "ruled", kept)
    assert (text, sqlstate) == expected


def _altered(shop: Any, dsn: str, *ddl: str) -> Any:
    """``shop`` with ``ddl`` run on the table it serves."""

    async def serve(hidden: str, preset: str | None = None) -> Any:
        served = await shop(hidden, preset)
        with psycopg.connect(dsn, autocommit=True) as conn:
            for statement in ddl:
                conn.execute(statement.encode())
        return served

    return serve


@pytest.mark.parametrize("shop", ["postgresql"], indirect=True)
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("EXECUTE 'SELECT ' || NEW.name;", ("undefined column (SQLSTATE 42703)", "42703")),
        ("PERFORM NEW.name::regclass;", ("undefined table (SQLSTATE 42P01)", "42P01")),
        (
            "PERFORM to_tsquery('simple', NEW.name || ' x');",
            ("syntax error (SQLSTATE 42601)", "42601"),
        ),
        (
            "PERFORM set_config(NEW.name, '1', true);",
            ("undefined object (SQLSTATE 42704)", "42704"),
        ),
    ],
)
async def test_a_triggers_own_statement_tells_no_value(shop, database, body, expected, kept):
    altered = _altered(
        shop,
        database.dsn,
        "CREATE OR REPLACE FUNCTION public.reads_name() RETURNS trigger LANGUAGE plpgsql AS"
        f" $$ BEGIN {body} RETURN NEW; END $$",
        "CREATE TRIGGER reads_name BEFORE UPDATE ON public.people FOR EACH ROW"
        " EXECUTE FUNCTION public.reads_name()",
    )
    sql = "UPDATE public.people SET note = 'x' WHERE id = 1"
    _, text, sqlstate = await _same_for_both(altered, _executed, sql, "hidden", kept)
    assert (text, sqlstate) == expected


@pytest.mark.parametrize("shop", ["postgresql"], indirect=True)
@pytest.mark.parametrize(
    ("ddl", "expected"),
    [
        (
            "ADD COLUMN pay int, ADD CONSTRAINT people_pay_max CHECK (note <> 'x' OR pay IS NOT NULL)",
            'new row for relation "people" violates a check constraint',
        ),
        (
            "ADD COLUMN pay int DEFAULT 1, ADD CONSTRAINT people_pay_note UNIQUE (pay, note)",
            'duplicate key value violates a unique constraint of relation "people"',
        ),
        (
            "ADD CONSTRAINT one_note UNIQUE (note)",
            'duplicate key value violates a unique constraint of relation "people"',
        ),
        (
            "ADD UNIQUE (note)",
            'duplicate key value violates unique constraint "people_note_key"',
        ),
        (
            "ADD COLUMN pay int DEFAULT 1, ADD CONSTRAINT people_paid_fk"
            " FOREIGN KEY (note) REFERENCES public.paid (note) NOT VALID",
            'the statement violates a foreign key constraint on table "people"',
        ),
    ],
)
async def test_a_constraint_is_named_to_a_role_served_all_it_covers(
    shop, database, ddl, expected, kept
):
    altered = _altered(
        shop,
        database.dsn,
        "CREATE TABLE IF NOT EXISTS public.paid (note varchar PRIMARY KEY)",
        "UPDATE public.people SET note = 'x' WHERE id = 2" if "UNIQUE" in ddl else "SELECT 1",
        f"ALTER TABLE public.people {ddl}",
    )
    sql = "UPDATE public.people SET note = 'x' WHERE id = 1"
    for role in ("hidden", "whole"):
        _, text, _ = await _same_for_both(altered, _executed, sql, role, kept)
        assert text == expected


async def test_an_error_met_past_a_streams_first_batch_tells_nothing_of_the_row(shop, kept):
    """The last row fails, long after the stream was opened."""
    sql = (
        "SELECT CAST(CASE WHEN g.n = 199999 THEN p.region ELSE '1' END AS int) AS x"
        " FROM generate_series(1, 200000) AS g(n) CROSS JOIN public.people AS p WHERE p.id = 1"
    )
    served = await shop("q50")
    _, text, _, printed, logged = await _failure(_streamed, served, sql, "hidden", kept)
    assert "north" not in text + printed + logged


async def _loaded(served: Any, value: str, role: str) -> None:
    """A bulk load (``COPY ... FROM STDIN``) of a row whose region is ``value``."""
    rows = [(8, "ok"), (9, value)]
    handles = served.state.source_pools.of(None)
    served_to = served.state.contexts[role]
    await handles.load("shop", "public", "people", ["id", "region"], rows, served=served_to)


async def test_a_bulk_load_that_fails_names_no_row(shop, kept):
    _, text, _ = await _same_for_both(shop, _loaded, "bad", "hidden", kept)
    assert 'relation "people" violates' in text


async def _passed_through(served: Any, sql: str, role: str) -> None:
    """``sql`` as pgwire forwards it to a PostgreSQL source, its rows never decoded."""
    from provisa.federation.runtime import EngineRuntime

    runtime = EngineRuntime.__new__(EngineRuntime)
    stream = runtime.execute_pg_passthrough(
        served.state.source_pools.of(None), "shop", sql, [], [0], described_oids=None
    )
    for _ in stream.batches():
        pass


@pytest.mark.parametrize("shop", ["postgresql"], indirect=True)
async def test_a_forwarded_read_that_fails_names_no_row(shop, kept):
    sql = "SELECT CAST(name AS int) AS n FROM public.people"
    _, text, sqlstate = await _same_for_both(shop, _passed_through, sql, "hidden", kept)
    # A role is told no type: it could choose its cast by a row's value.
    assert (text, sqlstate) == ("a value could not be converted", "22P02")


#: Enough rows that DuckDB, whose threads run ahead of the reader, meets the last one's error after
#: it has handed the first batch over.
_AHEAD = 2_000_000


@pytest.fixture
def clients(monkeypatch):
    """What reads a statement as a role over each protocol that streams, from a served state."""

    async def ready(*_args: Any, **_kwargs: Any) -> None:
        return None

    for name in ("ensure_serving_runtime", "ensure_org_encryption", "ensure_org_runtime"):
        monkeypatch.setattr(f"provisa.api.app.{name}", ready)

    def opened(served: Any) -> Any:
        state = served.state
        state.auth_config, state.auth_middleware_active = None, False
        state.multitenancy, state.schemas, state.org_id = False, served.schemas, "org-a"
        state.settings_overrides = {"derived_roles": []}
        state.flight_global_cap = None

    async def pgwire(served: Any, sql: str, role: str) -> None:
        opened(served)
        port = _free_port()
        server = _make_server(port)

        def read() -> None:
            with psycopg.connect(
                host="127.0.0.1", port=port, user=role, password="x", dbname="provisa"
            ) as conn:
                conn.execute(sql.encode()).fetchall()

        try:
            await asyncio.to_thread(read)
        finally:
            server.shutdown()
            server.server_close()

    async def ticket(served: Any, sql: str, role: str) -> None:
        from provisa.api.flight.server import ProvisaFlightServer

        opened(served)
        server = ProvisaFlightServer(served.state, location="grpc://127.0.0.1:0")
        asked = flight.Ticket(json.dumps({"query": sql, "role": role}).encode())

        def read() -> None:
            with flight.connect(f"grpc://127.0.0.1:{server.port}") as conn:
                try:
                    conn.do_get(asked).read_all()
                except flight.FlightError as exc:
                    # What gRPC adds holds the call's port and time; the whole is kept as the cause.
                    said = str(exc).partition(" gRPC client debug context")[0]
                    raise type(exc)(said) from exc

        try:
            await asyncio.to_thread(read)
        finally:
            await asyncio.to_thread(server.shutdown)

    return {"pgwire": pgwire, "ticket": ticket}


@pytest.mark.parametrize("shop", ["duckdb"], indirect=True)
@pytest.mark.parametrize("protocol", ["pgwire", "ticket"])
@pytest.mark.parametrize(
    ("type_", "words"),
    [
        ("money", "invalid text representation (SQLSTATE 22P02)"),
        ("double precision", "a value could not be converted"),
    ],
)
async def test_a_client_told_of_an_error_past_the_first_batch_reads_no_value(
    shop, clients, protocol, type_, words, kept
):
    async def long(hidden: str, preset: str | None = None) -> Any:
        return await shop(hidden, preset, _AHEAD)

    # A role with no rule on rows: DuckDB meets the condition on the last rows whatever its plan.
    sql = f"SELECT id FROM public.people WHERE CAST(note AS {type_}) IS NOT NULL"
    _, text, _ = await _same_for_both(long, clients[protocol], sql, "hidden", kept)
    assert words in text
    assert "converted to" not in text


@pytest.mark.parametrize(
    ("oid", "value", "words"),
    [
        (23, "q50", "not an integer"),
        (701, "q50", "not a float"),
        (1700, "q50", "not a numeric"),
        (1700, "1Eq50", "not a numeric"),
        (790, "q50", "invalid input syntax for type money"),
        (790, "98765432109876543210", "value is out of range for type money"),
        (1186, "q50 days", "not an interval"),
        (1186, "q50", "not an interval"),
    ],
)
def test_the_encoders_own_refusal_of_a_cell_holds_no_value(database, oid, value, words):
    """The reader of PostgreSQL's cells raises in Provisa's own words, which are told as they are:
    they name what the cell is not, never what it holds."""
    _prepare_raw_reader()
    with psycopg.connect(database.dsn) as conn:
        result = conn.execute("SELECT %s::text AS v", (value,)).pgresult
    cells = encoders.PgBatches([result], None, [oid])
    column = ColumnRef(alias=None, column="v", field_name="v", nested_in=None)
    with pytest.raises(encoders.EncodeError) as refused:
        encoders.graphql.encode_field(cells, je.plan_tuples([column]), None)
    assert str(refused.value) == words
    assert value not in repr(refused.value)
