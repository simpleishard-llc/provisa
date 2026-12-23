# Copyright (c) 2026 Kenneth Stott
# Canary: ea4557ee-005a-4de2-9ae5-f114d6791a26
#
# This source code is licensed under the Business Source License 1.1
"""REQ-2451: a log belongs to the source it describes -- the log a registered source holds, its
own table with its own read position, change probe and refresh, read from its server's files or
from the table the source keeps; the one log of files a logs source holds; and the log of a
database registered later, attached to it. Snowflake's QUERY_HISTORY is answered from recorded
rows, by DuckDB, so what the statements sent say decides what they return."""

# Requirements: REQ-2451
from __future__ import annotations

import csv
import io
import json
import os
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
import sqlglot

import provisa.core.settings_catalog  # noqa: F401 -- declares the settings read here
from provisa.core.models import Source, Table
from provisa.core.schema_org import sources as sources_table
from provisa.core.table_log import TableLog
from provisa.federation import mail_sync_state, registry_view
from provisa.federation.mail_units import Part, ReplicaUnitJob
from provisa.logs import LANDED_AT, PARSE_ERROR, held
from provisa.logs import preview as logs_preview
from provisa.logs.kept import LogUnreadable
from provisa.logs.loader import LogSwitchedOff, key_columns, make_logs_loader, source_settings
from provisa.logs.presets import SNOWFLAKE
from provisa.logs.settings import InvalidLogsSource, held_logs, log_held_by, parse
from provisa.transpiler.bind_style import PYFORMAT

pytestmark = pytest.mark.unit

SYSLOG = "Oct 12 00:{at:02d}:29 host-a syslogd[603]: line {at}"
NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
ON = {"on": True}


@pytest.fixture
def root(tmp_path, monkeypatch):
    """A directory log files may be read from, on a server of one organization."""
    from provisa.core import secrets_providers

    logs = tmp_path / "logs"
    logs.mkdir()
    monkeypatch.setenv("PROVISA_LOGS_ALLOWED_ROOTS", str(logs))
    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)
    return logs


def _source(source_id: str, mapping: dict[str, Any]) -> Source:
    """A Logs source."""
    return Source.model_validate({"id": source_id, "type": "logs", "mapping": mapping})


def _postgres(source_id: str = "orders-pg", log: dict[str, Any] | None = None) -> Source:
    """A registered PostgreSQL source, its query log as given."""
    return Source.model_validate(
        {
            "id": source_id,
            "type": "postgresql",
            "host": "db",
            "port": 5432,
            "mapping": {} if log is None else {"log": {"query": log}},
        }
    )


def _warehouse(log: dict[str, Any] | None = None) -> Source:
    """A registered Snowflake source, its query log as given."""
    return Source.model_validate(
        {
            "id": "warehouse",
            "type": "snowflake",
            "port": 443,
            "database": "SALES",
            "username": "OPS",
            "password": "${env:SF_OPS_PASSWORD}",
            "federation_hints": {"account": "acme-1", "warehouse": "OPS_WH", "role": "OPS_ROLE"},
            "mapping": {} if log is None else {"log": {"query": log}},
        }
    )


def _log_of(source: Source) -> tuple[Source, str]:
    """The source as its own log is read, and the name of the log's table."""
    (settings,) = held_logs(source.id, source.type.value, source.mapping or {}).values()
    if not settings.on:
        table: Any = SimpleNamespace(schema_name=held.HELD_SCHEMA, log=settings.log or _QUERY)
        return held.reading(source, table), held.table_name(source.id, "query")
    registered = held.table_of(source, "query", settings)
    return held.reading(source, registered), registered.table_name


_QUERY = SimpleNamespace(kind="query")


def _append(path, *lines: str) -> None:
    """``lines`` at the end of the file, last written a minute ago: its last record is whole."""
    with open(path, "a") as f:
        f.writelines(line + "\n" for line in lines)
    at = time.time() - 60
    os.utime(path, (at, at))


# --- the recorded Snowflake ----------------------------------------------------------------------

_DUCK = {"text": "VARCHAR", "bigint": "BIGINT", "double": "DOUBLE", "boolean": "BOOLEAN"}


class _Stream:
    def __init__(self, cursor) -> None:
        self._cursor = cursor
        self.column_names = [d[0] for d in cursor.description]

    async def fetch(self, size: int) -> list[tuple]:
        return self._cursor.fetchmany(size)

    async def close(self) -> None:
        self._cursor.close()


class _Snowflake:
    """A Snowflake account's QUERY_HISTORY as the account answers for it, and the pool that holds
    the connection of the source it is registered as."""

    bind_style = PYFORMAT

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.refuses: str | None = None
        self._db = duckdb.connect()
        self._db.execute("SET TimeZone = 'UTC'")
        self._db.execute("ATTACH ':memory:' AS \"SNOWFLAKE\"")
        self._db.execute('CREATE SCHEMA "SNOWFLAKE"."ACCOUNT_USAGE"')
        columns = ", ".join(
            f'"{name}" {_DUCK.get(ir, "TIMESTAMPTZ")}' for name, ir in SNOWFLAKE.columns.items()
        )
        self._db.execute(
            f'CREATE TABLE "SNOWFLAKE"."ACCOUNT_USAGE"."QUERY_HISTORY" ({columns}, "NEW_ONE" TEXT)'
        )
        self.of = lambda _versions: self
        self.open_stream_of_source = 0

    def ran(self, query_id: str, text: str, ended: datetime, **values: Any) -> None:
        row = {
            "QUERY_ID": query_id,
            "QUERY_TEXT": text,
            "START_TIME": ended - timedelta(milliseconds=250),
            "END_TIME": ended,
            "TOTAL_ELAPSED_TIME": 250,
            "EXECUTION_STATUS": "SUCCESS",
            "USER_NAME": "BI_SERVICE",
            **values,
        }
        names = ", ".join(f'"{n}"' for n in row)
        self._db.execute(
            f'INSERT INTO "SNOWFLAKE"."ACCOUNT_USAGE"."QUERY_HISTORY" ({names}) '
            f"VALUES ({', '.join('?' * len(row))})",
            list(row.values()),
        )

    def drop(self, column: str) -> None:
        self._db.execute(
            f'ALTER TABLE "SNOWFLAKE"."ACCOUNT_USAGE"."QUERY_HISTORY" DROP COLUMN "{column}"'
        )

    def has(self, source_id: str) -> bool:
        return source_id == "warehouse"

    def dialect_for(self, _source_id: str) -> str:
        return "snowflake"

    async def answer(self, statement: Any) -> _Stream:
        (text,) = statement.args(PYFORMAT)
        self.sent.append(text)
        if self.refuses:
            raise RuntimeError(self.refuses)
        tree = sqlglot.parse_one(text, read="snowflake")
        return _Stream(self._db.cursor().execute(tree.sql(dialect="duckdb")))

    async def open_stream(self, _source_id: str, statement: Any) -> _Stream:
        self.open_stream_of_source += 1
        return await self.answer(statement)


class _Pool(_Snowflake):
    def bind_style(self, _source_id: str) -> Any:  # type: ignore[override]
        return PYFORMAT


@pytest.fixture
def snowflake():
    return _Pool()


@pytest.fixture
async def state(control_plane, snowflake, monkeypatch):
    """The org's state: its own store, and the sources it has registered."""
    db = control_plane.org()
    async with db.acquire() as conn:
        for source_id, kind in (
            ("app", "logs"),
            ("web", "logs"),
            ("orders-pg", "postgresql"),
            ("warehouse", "snowflake"),
        ):
            await conn.execute_core(sources_table.insert().values(id=source_id, type=kind))
    registered = [_postgres(), _warehouse()]

    async def registered_sources(_state, _conn=None):
        return registered

    monkeypatch.setattr(registry_view, "registered_sources", registered_sources)
    yield SimpleNamespace(
        tenant_db=db, source_pools=snowflake, registered=registered, org_registry={}
    )
    await db.close()


def _register(state: Any, *sources: Source) -> None:
    """``sources`` as they are registered now, each in place of the one of its id."""
    ids = {s.id for s in sources}
    state.registered[:] = [s for s in state.registered if s.id not in ids] + list(sources)


def _columns(source: Any) -> list[tuple[str, str]]:
    return logs_preview.columns(source_settings(source))


async def _pass(loader: Any, source: Any, table: str, landed: dict) -> int:
    """One refresh of ``table`` alone into ``landed``; how many rows it wrote."""
    columns = _columns(source)
    reader = loader.replica_unit_source(source, (table,), {table: columns})
    key = loader.replica_key_columns(source, table)
    part = Part("logs", table, columns, key, loader.replica_stamp_column)

    async def apply(group):
        for changes in group:
            for event in changes.events:
                landed[tuple(event.row[k] for k in changes.pk_columns)] = event.row

    return (await ReplicaUnitJob(reader, {table: part}, apply).run()).rows[table]


async def _rebuild(loader: Any, source: Any, table: str) -> int:
    """A whole build of ``table``, completed; how many rows it copied."""
    reader = loader.replica_group_source(source, (table,), {table: _columns(source)})
    rows = 0
    async for _name, batch in reader.batches(100):
        rows += batch.num_rows
    await reader.committed()
    return rows


async def _token(loader: Any, source: Any, table: str) -> str | None:
    return await loader.freshness_probe(source, SimpleNamespace(table_name=table))()


# --- the settings ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("log", "says"),
    [
        ({"glob": "/l", "format": "jsonl", "via": "w"}, "via: .*switched on at that source"),
        ({"via": "w", "preset": "snowflake", "describes": "w"}, "via: .*reads files"),
        (
            {"logs": [{"name": "a", "glob": "/l", "format": "jsonl"}]},
            "logs: .*one log.*switched on",
        ),
        ({"logs": []}, "logs: .*not a list of logs"),
        ({"format": "jsonl"}, "name the files to read"),
        ({"name": "a", "glob": "/l", "format": "jsonl"}, "no setting name"),
        ({"glob": "/l.csv", "preset": "postgresql"}, "a query log names"),
        ({"glob": "/l", "preset": "oracle"}, "no log preset 'oracle'"),
        ({"glob": "/l", "preset": "snowflake"}, "a snowflake log is not in files: .*switched on"),
        ({"glob": "/l", "preset": "postgresql", "describes": "p"}, "/l does not say which"),
        ({"glob": "/l", "format": "jsonl", "describes": "p"}, "a log with no kind"),
        (
            {"glob": "/l", "format": "jsonl", "kind": "query", "describes": "p"},
            "a query log maps executed_at and statement_text",
        ),
        (
            {"glob": "/l", "format": "jsonl", "credential": {"username": "u", "password": "p"}},
            "no setting credential",
        ),
    ],
)
def test_a_logs_source_that_cannot_be_is_refused_by_name(log, says):
    with pytest.raises(InvalidLogsSource, match=says):
        parse(log)


@pytest.mark.parametrize(
    ("source_type", "log", "says"),
    [
        ("mysql", {"query": ON}, "a mysql source keeps no query log"),
        ("postgresql", {"access": ON}, "a postgresql source keeps no access log"),
        ("postgresql", {"query": ON}, "name the files the postgresql server writes"),
        ("postgresql", {"query": {"glob": "/l.csv"}}, "says whether it is on"),
        ("postgresql", {"query": {**ON, "glob": "/l"}}, "/l does not say which"),
        ("postgresql", {"query": {**ON, "glob": "/l", "format": "jsonl"}}, "not jsonl"),
        ("postgresql", {"query": {**ON, "glob": "/l.csv", "describes": "w"}}, "setting describes"),
        ("snowflake", {"query": {**ON, "glob": "/l"}}, "has no setting glob"),
        (
            "snowflake",
            {"query": {**ON, "credential": {"username": "u", "password": "hunter2"}}},
            "a log's password is a reference",
        ),
        (
            "snowflake",
            {"query": {**ON, "credential": {"username": "u", "database": "d"}}},
            "the credential of a snowflake log has no setting database",
        ),
        ("snowflake", {"query": {**ON, "credential": {"username": "u"}}}, "its password"),
    ],
)
def test_a_held_log_that_cannot_be_is_refused(source_type, log, says):
    with pytest.raises(InvalidLogsSource, match=says):
        held_logs("s", source_type, {"log": log})


def test_a_held_log_describes_its_source_without_being_told():
    pg = held_logs("orders-pg", "postgresql", {"log": {"query": {**ON, "glob": "/pg/*.csv"}}})
    wh = held_logs("warehouse", "snowflake", {"log": {"query": ON}})
    assert pg["query"].log is not None and pg["query"].log.describes == "orders-pg"
    assert wh["query"].log is not None and wh["query"].log.describes == "warehouse"
    assert held_logs("orders-pg", "postgresql", {}) == {}


def test_a_password_typed_as_a_value_is_not_repeated_in_the_refusal():
    given = {**ON, "credential": {"username": "u", "password": "hunter2"}}
    with pytest.raises(InvalidLogsSource) as refused:
        held_logs("warehouse", "snowflake", {"log": {"query": given}})
    assert "hunter2" not in str(refused.value)


# --- each log on its own ---------------------------------------------------------------------------


def _two(root) -> tuple[Source, Source]:
    return (
        _source("app", {"glob": f"{root}/app.log*", "format": "rfc3164"}),
        _source("web", {"glob": f"{root}/web.log*", "format": "rfc3164"}),
    )


async def test_each_log_is_read_on_from_its_own_position(root, state):
    (app_log, web_log), loader = _two(root), make_logs_loader(state)
    pg, pg_table = _log_of(_postgres(log={**ON, "glob": f"{root}/*.csv"}))
    _append(root / "app.log", SYSLOG.format(at=1), SYSLOG.format(at=2))
    _append(root / "web.log", SYSLOG.format(at=3))
    _append(root / "pg.csv", _pg_csv(NOW, "statement: SELECT 1"))
    app: dict = {}
    web: dict = {}
    of_pg: dict = {}

    async def passed() -> tuple[int, int, int]:
        return (
            await _pass(loader, app_log, "app", app),
            await _pass(loader, web_log, "web", web),
            await _pass(loader, pg, pg_table, of_pg),
        )

    assert await passed() == (2, 1, 1)
    _append(root / "app.log", SYSLOG.format(at=4))
    assert await passed() == (1, 0, 0)
    _append(root / "pg.csv", _pg_csv(NOW, "statement: SELECT 2"))
    assert await passed() == (0, 0, 1)
    assert [r["message"] for r in web.values()] == ["line 3"]


async def test_a_held_log_s_position_is_apart_from_what_the_source_s_own_reads_keep(root, state):
    async with state.tenant_db.acquire() as conn:
        await mail_sync_state.keep_links(conn, "orders-pg", "someone@example.com", {"": "cursor"})
    pg, table = _log_of(_postgres(log={**ON, "glob": f"{root}/*.csv"}))
    loader = make_logs_loader(state)
    _append(root / "pg.csv", _pg_csv(NOW, "statement: SELECT 1"))
    assert await _rebuild(loader, pg, table) == 1
    assert await _pass(loader, pg, table, {}) == 0
    async with state.tenant_db.acquire() as conn:
        kept = await mail_sync_state.links_of(conn, "orders-pg")
    ours = [account for account in kept if account.startswith("query/")]
    assert len(ours) == 1 and set(kept) - set(ours) == {"someone@example.com"}


async def test_a_whole_build_of_one_log_leaves_the_others_position(root, state):
    (app_log, web_log), loader = _two(root), make_logs_loader(state)
    _append(root / "app.log", SYSLOG.format(at=1))
    _append(root / "web.log", SYSLOG.format(at=2))
    await _pass(loader, web_log, "web", {})
    assert await _rebuild(loader, app_log, "app") == 1
    assert await _pass(loader, web_log, "web", {}) == 0
    assert await _pass(loader, app_log, "app", {}) == 0
    # A file gone from one log is forgotten there and nowhere else.
    (root / "app.log").unlink()
    await _pass(loader, app_log, "app", {})
    async with state.tenant_db.acquire() as conn:
        assert await mail_sync_state.links_of(conn, "app") == {}
        assert len(await mail_sync_state.links_of(conn, "web")) == 1


async def test_a_log_that_cannot_be_read_holds_back_no_other(root, state, monkeypatch):
    monkeypatch.delenv("LOGS_MANY_UNSET", raising=False)
    gone = _source("app", {"glob": "${env:LOGS_MANY_UNSET}/x.log", "format": "rfc3164"})
    _app, web_log = _two(root)
    _register(state, gone, web_log)
    loader = make_logs_loader(state)
    _append(root / "web.log", SYSLOG.format(at=2))
    assert await _pass(loader, web_log, "web", {}) == 1
    assert await _token(loader, web_log, "web")
    with pytest.raises(InvalidLogsSource, match="LOGS_MANY_UNSET"):
        await _token(loader, gone, "app")


async def test_a_log_s_probe_moves_with_its_own_files_only(root, state):
    (app_log, web_log), loader = _two(root), make_logs_loader(state)
    _register(state, app_log, web_log)
    _append(root / "app.log", SYSLOG.format(at=1))
    _append(root / "web.log", SYSLOG.format(at=2))
    before = await _token(loader, app_log, "app"), await _token(loader, web_log, "web")
    _append(root / "app.log", SYSLOG.format(at=3))
    assert await _token(loader, app_log, "app") != before[0]
    assert await _token(loader, web_log, "web") == before[1]


async def test_a_log_s_check_follows_what_its_source_says_of_it_now(root, state):
    """The check is made once, when the table is first watched: a log switched on, or given other
    files, after that is watched as it is now."""
    off = _postgres(log={"on": False, "glob": f"{root}/pg.csv"})
    source, table = _log_of(off)
    check = make_logs_loader(state).freshness_probe(source, SimpleNamespace(table_name=table))
    _register(state, off)
    was_off = await check()
    _append(root / "pg.csv", _pg_csv(NOW, "statement: SELECT 1"))
    _append(root / "moved.csv", _pg_csv(NOW, "statement: SELECT 2"))
    _register(state, _postgres(log={**ON, "glob": f"{root}/pg.csv"}))
    on = await check()
    assert on != was_off
    _register(state, _postgres(log={**ON, "glob": f"{root}/moved.csv"}))
    moved = await check()
    assert moved != on
    _append(root / "moved.csv", _pg_csv(NOW, "statement: SELECT 3"))
    assert await check() != moved


async def test_a_log_switched_off_is_not_read_and_reads_on_when_it_is_on_again(root, state):
    loader = make_logs_loader(state)
    glob = {"glob": f"{root}/pg.csv"}
    on, table = _log_of(_postgres(log={**ON, **glob}))
    off, _ = _log_of(_postgres(log={"on": False, **glob}))
    bare, _ = _log_of(_postgres(log={"on": False}))
    _append(root / "pg.csv", _pg_csv(NOW, "statement: SELECT 1"))
    assert await _pass(loader, on, table, {}) == 1
    _append(root / "pg.csv", _pg_csv(NOW, "statement: SELECT 2"))
    assert await _pass(loader, off, table, {}) == 0
    assert loader.replica_key_columns(bare, table) == loader.replica_key_columns(on, table)
    _register(state, _postgres(log={"on": False, **glob}))
    token = await _token(loader, off, table)
    _append(root / "pg.csv", _pg_csv(NOW, "statement: SELECT 3"))
    assert token is not None and await _token(loader, off, table) == token
    with pytest.raises(LogSwitchedOff, match="orders-pg is switched off"):
        await _rebuild(loader, off, table)
    assert await _pass(loader, on, table, {}) == 2


# --- PostgreSQL's own files ------------------------------------------------------------------------


def _pg_csv(at: datetime, message: str) -> str:
    values = [""] * 26
    values[0] = at.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3] + " UTC"
    values[1], values[2], values[3], values[11], values[13] = "app", "shop", "42", "LOG", message
    values[22] = "psql"
    out = io.StringIO()
    csv.writer(out, lineterminator="").writerow(values)
    return out.getvalue()


@pytest.mark.parametrize(
    ("given", "fmt"),
    [
        ({"glob": "/pg/*.csv"}, "postgresql_csvlog"),
        ({"glob": "/pg/postgresql-*.json"}, "postgresql_jsonlog"),
        ({"glob": "/pg/postgresql.log.1"}, "postgresql_stderr"),
        ({"glob": "/pg/all", "format": "postgresql_csvlog"}, "postgresql_csvlog"),
        ({"glob": "/pg/all", "line_prefix": "%m %u@%d "}, "postgresql_stderr"),
    ],
)
def test_the_postgresql_preset_reads_each_form_the_server_writes(given, fmt):
    log = parse({"preset": "postgresql", "describes": "orders-pg", **given})
    assert log.format == fmt and log.log is not None and log.log.kind == "query"
    assert {"executed_at", "statement_text"} <= set(log.log.mapping)
    columns = {c.name for c in log.parser().columns([])}
    assert log.log.columns() <= columns


def test_the_plain_form_maps_only_what_its_prefix_writes():
    mapping = {"preset": "postgresql", "describes": "orders-pg", "glob": "/pg/x.log"}
    plain = parse(mapping).log
    named = parse({**mapping, "line_prefix": "%m [%p] %q%u@%d "}).log
    assert plain is not None and "db_user" not in plain.mapping
    assert named is not None and (named.mapping["db_user"], named.mapping["database_name"]) == (
        "user",
        "database",
    )


@pytest.mark.parametrize(
    ("message", "text", "ms"),
    [
        ("statement: SELECT 1", "SELECT 1", None),
        ("duration: 1.250 ms  statement: SELECT\n  1", "SELECT\n  1", "1.250"),
        ("duration: 0.1 ms  execute <unnamed>: SELECT $1", "SELECT $1", "0.1"),
        ("execute s1/c1: SELECT $1", "SELECT $1", None),
        ("connection authorized: user=app", None, None),
        ("duration: 0.1 ms", None, "0.1"),
    ],
)
def test_a_postgresql_statement_is_taken_out_of_its_message(message, text, ms):
    log = parse({"preset": "postgresql", "describes": "p", "glob": "/pg/x.csv"}).log
    assert log is not None
    values = log.values({**dict.fromkeys(log.columns()), "message": message})
    assert (values["statement_text"], values["duration_ms"]) == (text, ms)


# --- Snowflake's history, as its source keeps it -------------------------------------------------------------


async def test_the_history_is_read_on_and_a_late_row_is_not_missed(state, snowflake):
    source, table = _log_of(_warehouse(ON))
    loader = make_logs_loader(state)
    snowflake.ran("q1", "SELECT 1", NOW - timedelta(hours=3))
    snowflake.ran("q2", "SELECT 2", NOW)
    landed: dict = {}
    assert await _pass(loader, source, table, landed) == 2
    assert landed[("q2",)]["END_TIME"] == NOW.replace(tzinfo=None)  # landed as UTC
    assert landed[("q2",)][LANDED_AT] is not None
    # A statement that ended before the last one read, and reached the view after it.
    snowflake.ran("q3", "SELECT 3", NOW - timedelta(minutes=40))
    await _pass(loader, source, table, landed)
    assert sorted(key for (key,) in landed) == ["q1", "q2", "q3"]
    assert "q1" not in str(
        await _reread(loader, source, table)
    )  # nor is the whole history read again


async def _reread(loader: Any, source: Any, table: str) -> list[str]:
    landed: dict = {}
    await _pass(loader, source, table, landed)
    return [key for (key,) in landed]


async def test_a_column_the_history_no_longer_has_is_named_never_read_as_empty(state, snowflake):
    snowflake.ran("q1", "SELECT 1", NOW)
    snowflake.drop("ROWS_PRODUCED")
    loader = make_logs_loader(state)
    with pytest.raises(
        LogUnreadable,
        match=r"the query log of warehouse: SNOWFLAKE\.ACCOUNT_USAGE\.QUERY_HISTORY has no column ROWS_PRODUCED",
    ):
        await _pass(loader, *_log_of(_warehouse(ON)), {})


async def test_looking_at_the_history_is_no_change_in_it(state, snowflake):
    _register(state, _warehouse(ON))
    source, table = _log_of(_warehouse(ON))
    loader = make_logs_loader(state)
    snowflake.ran("q1", "SELECT 1", NOW)
    before = await _token(loader, source, table)
    await _pass(loader, source, table, {})
    for n, text in enumerate(snowflake.sent):  # the account logs what Provisa sent, too
        snowflake.ran(f"own{n}", text, NOW + timedelta(minutes=n + 1))
    assert await _token(loader, source, table) == before
    snowflake.ran("late", "SELECT 0", NOW - timedelta(minutes=30))
    assert await _token(loader, source, table) != before


async def test_a_log_with_its_own_login_is_read_with_it_and_nothing_else_is(
    state, snowflake, monkeypatch
):
    from provisa.executor import pool

    monkeypatch.setenv("SF_LOGS_PASSWORD", "of-the-log")
    opened: list[tuple[tuple, dict]] = []
    closed: list[Any] = []

    async def connected(*args: Any, **kwargs: Any) -> Any:
        opened.append((args, kwargs))
        return SimpleNamespace(bind_style=PYFORMAT, open_stream=snowflake.answer)

    async def close_connected(driver: Any) -> None:
        closed.append(driver)

    monkeypatch.setattr(pool, "connected", connected)
    monkeypatch.setattr(pool, "close_connected", close_connected)
    credential = {
        "username": "LOG_READER",
        "password": "${env:SF_LOGS_PASSWORD}",
        "warehouse": "LOG_WH",
    }
    snowflake.ran("q1", "SELECT 1", NOW)
    loader = make_logs_loader(state)
    _register(state, _warehouse({**ON, "credential": credential}))
    source, table = _log_of(_warehouse({**ON, "credential": credential}))
    assert await _pass(loader, source, table, {}) == 1
    await _token(loader, source, table)
    assert snowflake.open_stream_of_source == 0  # never over the source's own connection
    assert len(opened) == len(closed) == 2
    args, kwargs = opened[0]
    assert ("LOG_READER", "of-the-log") == args[5:7]
    # Its warehouse in place of the source's, and not the role of the source's own login.
    assert kwargs["extra"] == {"account": "acme-1", "warehouse": "LOG_WH"}


def test_a_log_s_own_credential_binds_the_vault_it_is_in():
    from provisa.federation.source_vault import names_org_secret

    credential = {"username": "u", "password": "${secret:SF_LOGS}"}
    assert names_org_secret(_warehouse({**ON, "credential": credential}))
    assert not names_org_secret(_warehouse(ON))


# --- saving -------------------------------------------------------------------------------------------


def _input(source: Source) -> Any:
    return SimpleNamespace(
        id=source.id, type=source.type.value, mapping_json=json.dumps(source.mapping)
    )


@pytest.fixture
def admin(state, monkeypatch):
    from provisa.api import app

    monkeypatch.setattr(app, "state", state)
    return state


def test_a_log_kept_in_another_source_s_table_or_a_list_is_refused_at_the_save(admin, root):
    from provisa.api.admin.schema_common import logs_refusal

    files = {"glob": f"{root}/*.log", "format": "rfc3164"}
    assert logs_refusal(_input(_source("app", files))) is None
    for given, named in (
        ({"logs": [{"name": "a", **files}]}, "logs"),
        ({"via": "warehouse", "preset": "snowflake", "describes": "warehouse"}, "via"),
    ):
        refused = logs_refusal(_input(_source("app", given)))
        assert refused is not None and refused.code == "schema.logs_invalid"
        assert f"'app': {named}: " in refused.message
        assert "switched on at that source" in refused.message


def test_a_source_s_own_log_is_checked_at_its_save(admin, root, tmp_path, monkeypatch):
    from provisa.api.admin.schema_common import logs_refusal

    assert logs_refusal(_input(_postgres())) is None
    assert logs_refusal(_input(_postgres(log={**ON, "glob": f"{root}/*.csv"}))) is None
    unread = logs_refusal(_input(_postgres(log=ON)))
    assert unread is not None and unread.code == "schema.log_invalid"
    outside = logs_refusal(_input(_postgres(log={**ON, "glob": f"{tmp_path}/other/*.csv"})))
    assert outside is not None and outside.code == "schema.log_path_refused"
    # Switched off, nothing is read, so nowhere is out of reach.
    off = {"on": False, "glob": f"{tmp_path}/other/*.csv"}
    assert logs_refusal(_input(_postgres(log=off))) is None


async def test_a_refused_history_is_told_at_the_save_by_the_name_of_the_table(admin, snowflake):
    from provisa.api.admin._logs_source import logs_notes

    assert await logs_notes(_input(_warehouse(ON))) is None
    snowflake.refuses = "Object does not exist or not authorized"
    said = await logs_notes(_input(_warehouse(ON)))
    assert said is not None and said.success  # the source is saved whatever its log answers
    assert "SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY could not be read" in said.message
    assert "query log of warehouse" in said.message
    assert await logs_notes(_input(_warehouse({"on": False}))) is None


async def test_two_logs_that_read_one_file_are_told_of_when_either_is_saved(admin, root):
    from provisa.api.admin._logs_source import logs_notes

    _append(root / "pg.csv", _pg_csv(NOW, "statement: SELECT 1"))
    one = _source("app", {"glob": f"{root}/*.csv", "format": "postgresql_csvlog"})
    assert await logs_notes(_input(one)) is None
    admin.registered[0] = pg = _postgres(log={**ON, "glob": f"{root}/pg.csv"})
    said = await logs_notes(_input(one))
    assert said is not None and said.success
    assert "app and the query log of orders-pg both read" in said.message
    admin.registered.append(one)
    said = await logs_notes(_input(pg))
    assert said is not None and "the query log of orders-pg and app both read" in said.message


def test_every_log_s_files_are_places_the_source_names():
    from provisa.core.source_uploads import locations

    assert locations("logs", {"mapping": {"glob": "/l/a"}}) == ["/l/a"]
    held_log = {"mapping": {"log": {"query": {"on": True, "glob": "/l/pg.csv"}}}}
    assert "/l/pg.csv" in locations("postgresql", held_log)


# --- the table's own word ------------------------------------------------------------------------------


def _table(**given: Any) -> Table:
    return Table.model_validate(
        {
            "source_id": "warehouse",
            "domain_id": "ops",
            "schema": "public",
            "table": "ran",
            "columns": [{"name": "at", "visible_to": []}, {"name": "sql", "visible_to": []}],
            **given,
        }
    )


def test_a_table_outside_a_logs_source_may_say_it_is_a_log():
    log = {
        "kind": "query",
        "describes": "warehouse",
        "mapping": {"executed_at": "at", "statement_text": "sql"},
    }
    held = log_held_by(SimpleNamespace(type="snowflake"), _table(log=log))
    assert held == TableLog.model_validate(log)
    assert log_held_by(SimpleNamespace(type="snowflake"), _table()) is None
    with pytest.raises(ValueError, match="names columns the table has not: when"):
        _table(log={**log, "mapping": {"executed_at": "when", "statement_text": "sql"}})
    with pytest.raises(ValueError, match="names the registered source it describes"):
        _table(log={**log, "describes": None})


# --- the requirement's scenario ----------------------------------------------------------------------


@pytest.fixture
async def saved(admin, monkeypatch):
    """Registers a source as a save does, its tables as a rebuild does; the sources as they stand."""
    from provisa.core.repositories import source as source_repo

    async def registered_sources(_state, _conn=None):
        async with admin.tenant_db.acquire() as conn:
            rows = await source_repo.list_in_production(conn)
            return [source_repo.source_from_row(row) for row in rows]

    monkeypatch.setattr(registry_view, "registered_sources", registered_sources)

    async def save(source: Source) -> None:
        async with admin.tenant_db.acquire() as conn:
            await source_repo.upsert(conn, source)
            await held.sync(conn)

    return save


async def _tables(state: Any, source_id: str | None = None) -> dict[str, dict]:
    from provisa.core.repositories import table as table_repo

    async with state.tenant_db.acquire() as conn:
        rows = [r for r in await table_repo.list_all(conn) if not r["retired"]]
    return {r["table_name"]: r for r in rows if source_id in (None, r["source_id"])}


async def test_each_registered_source_holds_its_own_log(admin, root, snowflake, saved):
    """REQ-2451's scenario, but for the attached log (tests/integration/test_source_log_e2e.py)."""
    from provisa.api.admin._logs_source import logs_notes
    from provisa.api.admin.schema_common import logs_refusal
    from provisa.core.repositories import source as source_repo

    _append(root / "postgresql-1.csv", _pg_csv(NOW, "duration: 1.5 ms  statement: SELECT 1"))
    snowflake.ran("q1", "SELECT 2", NOW, DATABASE_NAME="SALES", SCHEMA_NAME="PUBLIC")
    sources = {
        "orders-pg": _postgres(log={**ON, "glob": f"{root}/*.csv"}),
        "warehouse": _warehouse(ON),
    }
    for source in sources.values():
        assert logs_refusal(_input(source)) is None
        await saved(source)
        assert await logs_notes(_input(source)) is None

    # Each source has its log as a table of its own, describing it, and no Logs source was made.
    names = {"orders-pg": "orders_pg_query_log", "warehouse": "warehouse_query_log"}
    for source_id, name in names.items():
        assert set(await _tables(admin, source_id)) == {name}
    assert all(
        s.type.value != "logs"
        for s in await registry_view.registered_sources(admin)
        if s.id in sources
    )
    tables = await _tables(admin)
    assert {n: tables[n]["log"]["describes"] for n in names.values()} == {
        name: source_id for source_id, name in names.items()
    }

    # The statements of both are rows of the common view: what each table's log says it gives.
    loader = make_logs_loader(admin)
    read = {
        source_id: held.reading(source, tables[names[source_id]])
        for source_id, source in sources.items()
    }
    said = {}
    for source_id, name in names.items():
        landed: dict = {}
        assert await _pass(loader, read[source_id], name, landed) == 1
        log = TableLog.model_validate(tables[name]["log"])
        (row,) = landed.values()
        said[source_id] = log.values(row)
    assert snowflake.open_stream_of_source > 0
    pg, wh = said["orders-pg"], said["warehouse"]
    assert (pg["statement_text"], pg["duration_ms"], pg["db_user"], pg["database_name"]) == (
        "SELECT 1",
        "1.5",
        "app",
        "shop",
    )
    assert pg["executed_at"] == NOW.replace(tzinfo=None)
    assert (wh["statement_id"], wh["statement_text"], wh["default_schema"], wh["duration_ms"]) == (
        "q1",
        "SELECT 2",
        "PUBLIC",
        250,
    )

    # The PostgreSQL files grow and the Snowflake history does not.
    before = {s: await _token(loader, read[s], name) for s, name in names.items()}
    _append(root / "postgresql-1.csv", _pg_csv(NOW, "statement: SELECT 3"))
    moved = [s for s, name in names.items() if await _token(loader, read[s], name) != before[s]]
    assert moved == ["orders-pg"]
    assert await _pass(loader, read["orders-pg"], names["orders-pg"], {}) == 1

    # Removed, its log goes with it; the other's stays.
    async with admin.tenant_db.acquire() as conn:
        assert await source_repo.delete(conn, "orders-pg")
        await held.sync(conn)
    assert set(await _tables(admin)) == {names["warehouse"]}


async def test_an_attached_log_s_replica_is_not_taken_for_one_whose_table_is_gone(
    admin, root, saved, monkeypatch
):
    """A build of the model before the attachment may converge after it: it has no such table, and
    keeps from retiring the replica only by the newer model stamp the replica's record carries."""
    from contextlib import asynccontextmanager

    from provisa.core import config_stamp
    from provisa.core.repositories import table as table_repo
    from provisa.events import app_wiring
    from provisa.federation import replica_state
    from provisa.logs import attach

    _append(root / "pg.csv", _pg_csv(NOW, "statement: SELECT 1"))
    files = _source(
        "pg_files",
        {"preset": "postgresql", "glob": f"{root}/pg.csv", "describes": "orders-pg"},
    )
    await saved(files)
    columns = [{"name": n, "data_type": t, "visible_to": []} for n, t in _columns(files)]
    given = {"source_id": "pg_files", "domain_id": "ops", "schema": "default", "table": "pg_files"}
    async with admin.tenant_db.acquire() as conn:
        await table_repo.upsert(conn, Table.model_validate({**given, "columns": columns}))
    await saved(_postgres())
    admin.model_db = admin.tenant_db

    @asynccontextmanager
    async def lock(_key):
        yield

    async def carried(_state, _reader, _table, source, now):
        key = {"source_id": source.id, "schema_name": now.schema_name}
        return {**key, "table_name": now.table_name, "build_state": "idle"}

    monkeypatch.setattr(app_wiring, "replica_write_lock_factory", lambda _state: lock)
    monkeypatch.setattr(attach, "_carry", carried)
    before = (await config_stamp.read(admin.tenant_db))[config_stamp.MODEL]
    await attach.attach(admin, "orders-pg", "pg_files")
    after = (await config_stamp.read(admin.tenant_db))[config_stamp.MODEL]
    async with admin.tenant_db.acquire() as conn:
        record = await replica_state.read(conn, ("orders-pg", "provisa_logs", "pg_files"))
    assert record is not None and before < after == record.model_stamp


async def test_the_table_of_a_held_log_keeps_what_a_steward_set(admin, root, saved):
    from provisa.core.repositories import table as table_repo

    await saved(_postgres(log={**ON, "glob": f"{root}/*.log"}))
    before = (await _tables(admin, "orders-pg"))["orders_pg_query_log"]
    assert "user" not in {c["column_name"] for c in before["columns"]}
    async with admin.tenant_db.acquire() as conn:
        await table_repo.update_values(
            conn, before["id"], {"alias": "Statements", "cache_ttl": 60, "description": "Ours"}
        )
        assert not await held.sync(conn)
    # Another prefix: another set of columns, on the same table.
    await saved(_postgres(log={**ON, "glob": f"{root}/*.log", "line_prefix": "%m [%p] %q%u@%d "}))
    after = (await _tables(admin, "orders-pg"))["orders_pg_query_log"]
    assert (after["id"], after["alias"], after["cache_ttl"], after["description"]) == (
        before["id"],
        "Statements",
        60,
        "Ours",
    )
    assert after["log"]["mapping"]["db_user"] == "user"
    assert "user" in {c["column_name"] for c in after["columns"]}
    granted = {c["column_name"]: c["visible_to"] for c in after["columns"]}
    assert all(granted[c["column_name"]] == c["visible_to"] for c in before["columns"])
    # Switched off, the table stays with its rows.
    await saved(_postgres(log={"on": False}))
    assert set(await _tables(admin, "orders-pg")) == {"orders_pg_query_log"}


def test_the_key_of_each_kind_of_log():
    files = parse({"glob": "/l", "format": "jsonl"})
    (history,) = held_logs("warehouse", "snowflake", {"log": {"query": ON}}).values()
    assert PARSE_ERROR not in key_columns(files) and key_columns(history) == ("QUERY_ID",)
