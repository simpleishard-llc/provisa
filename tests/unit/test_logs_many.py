# Copyright (c) 2026 Kenneth Stott
# Canary: ea4557ee-005a-4de2-9ae5-f114d6791a26
#
# This source code is licensed under the Business Source License 1.1
"""REQ-2451: a logs source of many logs -- each its own table, read position, change probe and
refresh; a log of files or one a registered source keeps; what a preset says of it; and a log's
own credential. Snowflake's QUERY_HISTORY is answered from recorded rows, by DuckDB, so what the
statements sent say decides what they return."""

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
from provisa.core.models import Table
from provisa.core.schema_org import sources as sources_table
from provisa.core.table_log import TableLog
from provisa.federation import mail_sync_state, registry_view
from provisa.federation.mail_units import Part, ReplicaUnitJob
from provisa.logs import LANDED_AT, PARSE_ERROR
from provisa.logs import preview as logs_preview
from provisa.logs.loader import key_columns, make_logs_loader, source_settings
from provisa.logs.presets import SNOWFLAKE
from provisa.logs.settings import InvalidLogsSource, entries, log_held_by, logs_of, parse
from provisa.logs.via import LogUnreadable
from provisa.transpiler.bind_style import PYFORMAT

pytestmark = pytest.mark.unit

SYSLOG = "Oct 12 00:{at:02d}:29 host-a syslogd[603]: line {at}"
NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
QUERY_LOG = {"preset": "snowflake", "via": "warehouse", "describes": "warehouse"}


@pytest.fixture
def root(tmp_path, monkeypatch):
    """A directory log files may be read from, on a server of one organization."""
    from provisa.core import secrets_providers

    logs = tmp_path / "logs"
    logs.mkdir()
    monkeypatch.setenv("PROVISA_LOGS_ALLOWED_ROOTS", str(logs))
    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)
    return logs


def _source(logs: list[dict[str, Any]], source_id: str = "usage") -> Any:
    return SimpleNamespace(id=source_id, type="logs", mapping={"logs": logs})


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
        for source_id in ("usage", "syslog"):
            await conn.execute_core(sources_table.insert().values(id=source_id, type="logs"))
    registered = [
        SimpleNamespace(id="orders-pg", type="postgresql", mapping={}),
        SimpleNamespace(
            id="warehouse",
            type="snowflake",
            mapping={},
            host="",
            port=443,
            database="SALES",
            username="OPS",
            password="${env:SF_OPS_PASSWORD}",
            federation_hints={"account": "acme-1", "warehouse": "OPS_WH", "role": "OPS_ROLE"},
        ),
    ]

    async def registered_sources(_state, _conn=None):
        return registered

    monkeypatch.setattr(registry_view, "registered_sources", registered_sources)
    yield SimpleNamespace(
        tenant_db=db, source_pools=snowflake, registered=registered, org_registry={}
    )
    await db.close()


def _columns(source: Any, table: str) -> list[tuple[str, str]]:
    return logs_preview.columns(source_settings(source, table))


async def _pass(loader: Any, source: Any, table: str, landed: dict) -> int:
    """One refresh of ``table`` alone into ``landed``; how many rows it wrote."""
    columns = _columns(source, table)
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
    reader = loader.replica_group_source(source, (table,), {table: _columns(source, table)})
    rows = 0
    async for _name, batch in reader.batches(100):
        rows += batch.num_rows
    await reader.committed()
    return rows


async def _token(loader: Any, source: Any, table: str) -> str | None:
    return await loader.freshness_probe(source, SimpleNamespace(table_name=table))()


# --- the list ------------------------------------------------------------------------------------


def test_the_single_form_is_a_list_of_one_named_for_the_source():
    single = {"glob": "/var/log/x", "format": "jsonl"}
    assert entries("syslog", single) == {"syslog": single}
    (name,) = logs_of("syslog", single)
    assert name == "syslog"
    # Whatever name its table was registered under, it is that one log.
    source = SimpleNamespace(id="syslog", type="logs", mapping=single)
    assert source_settings(source, "renamed").glob == "/var/log/x"


@pytest.mark.parametrize(
    ("logs", "says"),
    [
        ([{"name": "a", "glob": "/l", "format": "jsonl", "via": "w"}], "log a: .*not both"),
        ([{"name": "a", "format": "jsonl"}], "log a: name the files to read.*registered source"),
        ([{"glob": "/l", "format": "jsonl"}], "log 1 has no name"),
        (
            [
                {"name": "a", "glob": "/l", "format": "jsonl"},
                {"name": "A", "glob": "/m", "format": "jsonl"},
            ],
            "two logs are named A",
        ),
        ([{"name": "a/b", "glob": "/l", "format": "jsonl"}], "log name 'a/b'"),
        ([{"name": "a", "glob": "/l.csv", "preset": "postgresql"}], "log a: a query log names"),
        ([{"name": "a", "via": "w", "preset": "snowflake"}], "log a: a query log names"),
        ([{"name": "a", "glob": "/l", "preset": "oracle"}], "log a: no log preset 'oracle'"),
        ([{"name": "a", "via": "w"}], "log a: a log read via w names the preset"),
        ([{"name": "a", "glob": "/l", "preset": "snowflake"}], "log a: a snowflake log is read"),
        (
            [{"name": "a", "glob": "/l", "preset": "postgresql", "describes": "p"}],
            "log a: /l does not say which",
        ),
        (
            [{"name": "a", "glob": "/l", "format": "jsonl", "describes": "p"}],
            "log a: a log with no kind",
        ),
        (
            [{"name": "a", "glob": "/l", "format": "jsonl", "kind": "query", "describes": "p"}],
            "log a: a query log maps executed_at and statement_text",
        ),
        (
            [{"name": "a", **QUERY_LOG, "credential": {"username": "u", "password": "hunter2"}}],
            "log a: a log's password is a reference",
        ),
        (
            [{"name": "a", **QUERY_LOG, "credential": {"username": "u", "database": "d"}}],
            "log a: the credential of a snowflake log has no setting database",
        ),
        ([], "at least one log"),
    ],
)
def test_a_log_that_cannot_be_is_refused_by_name(logs, says):
    with pytest.raises(InvalidLogsSource, match=says):
        logs_of("usage", {"logs": logs})


def test_a_password_typed_as_a_value_is_not_repeated_in_the_refusal():
    with pytest.raises(InvalidLogsSource) as refused:
        parse({**QUERY_LOG, "credential": {"username": "u", "password": "hunter2"}})
    assert "hunter2" not in str(refused.value)


# --- each log on its own ---------------------------------------------------------------------------


def _two(root) -> Any:
    return _source(
        [
            {"name": "app", "glob": f"{root}/app.log*", "format": "rfc3164"},
            {"name": "web", "glob": f"{root}/web.log*", "format": "rfc3164"},
        ]
    )


async def test_each_log_is_read_on_from_its_own_position(root, state):
    source, loader = _two(root), make_logs_loader(state)
    _append(root / "app.log", SYSLOG.format(at=1), SYSLOG.format(at=2))
    _append(root / "web.log", SYSLOG.format(at=3))
    app: dict = {}
    web: dict = {}
    assert (await _pass(loader, source, "app", app), await _pass(loader, source, "web", web)) == (
        2,
        1,
    )
    _append(root / "app.log", SYSLOG.format(at=4))
    assert (await _pass(loader, source, "app", app), await _pass(loader, source, "web", web)) == (
        1,
        0,
    )
    assert [r["message"] for r in web.values()] == ["line 3"]


async def test_a_whole_build_of_one_log_leaves_the_others_position(root, state):
    source, loader = _two(root), make_logs_loader(state)
    _append(root / "app.log", SYSLOG.format(at=1))
    _append(root / "web.log", SYSLOG.format(at=2))
    await _pass(loader, source, "web", {})
    assert await _rebuild(loader, source, "app") == 1
    assert await _pass(loader, source, "web", {}) == 0
    assert await _pass(loader, source, "app", {}) == 0
    # A file gone from one log is forgotten there and nowhere else.
    (root / "app.log").unlink()
    await _pass(loader, source, "app", {})
    async with state.tenant_db.acquire() as conn:
        (kept,) = await mail_sync_state.links_of(conn, "usage")
    assert kept.startswith("web/")


async def test_a_log_that_cannot_be_read_holds_back_no_other(root, state, monkeypatch):
    monkeypatch.delenv("LOGS_MANY_UNSET", raising=False)
    source = _source(
        [
            {"name": "gone", "glob": "${env:LOGS_MANY_UNSET}/x.log", "format": "rfc3164"},
            {"name": "web", "glob": f"{root}/web.log", "format": "rfc3164"},
        ]
    )
    loader = make_logs_loader(state)
    _append(root / "web.log", SYSLOG.format(at=2))
    assert await _pass(loader, source, "web", {}) == 1
    assert await _token(loader, source, "web")
    with pytest.raises(InvalidLogsSource, match="LOGS_MANY_UNSET"):
        await _token(loader, source, "gone")


async def test_a_log_s_probe_moves_with_its_own_files_only(root, state):
    source, loader = _two(root), make_logs_loader(state)
    _append(root / "app.log", SYSLOG.format(at=1))
    _append(root / "web.log", SYSLOG.format(at=2))
    before = {name: await _token(loader, source, name) for name in ("app", "web")}
    _append(root / "app.log", SYSLOG.format(at=3))
    assert await _token(loader, source, "app") != before["app"]
    assert await _token(loader, source, "web") == before["web"]


async def test_a_source_of_one_log_given_a_second_reads_its_first_on(root, state):
    loader = make_logs_loader(state)
    first = {"glob": f"{root}/app.log", "format": "rfc3164"}
    _append(root / "app.log", SYSLOG.format(at=1))
    single = SimpleNamespace(id="syslog", type="logs", mapping=first)
    assert await _pass(loader, single, "syslog", {}) == 1
    many = _source(
        [
            {"name": "syslog", **first},
            {"name": "web", "glob": f"{root}/web.log", "format": "jsonl"},
        ],
        "syslog",
    )
    assert await _pass(loader, many, "syslog", {}) == 0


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


# --- Snowflake's history, via its source -------------------------------------------------------------


async def test_the_history_is_read_on_and_a_late_row_is_not_missed(state, snowflake):
    source = _source([{"name": "wh", **QUERY_LOG}])
    loader = make_logs_loader(state)
    snowflake.ran("q1", "SELECT 1", NOW - timedelta(hours=3))
    snowflake.ran("q2", "SELECT 2", NOW)
    landed: dict = {}
    assert await _pass(loader, source, "wh", landed) == 2
    assert landed[("q2",)]["END_TIME"] == NOW.replace(tzinfo=None)  # landed as UTC
    assert landed[("q2",)][LANDED_AT] is not None
    # A statement that ended before the last one read, and reached the view after it.
    snowflake.ran("q3", "SELECT 3", NOW - timedelta(minutes=40))
    await _pass(loader, source, "wh", landed)
    assert sorted(key for (key,) in landed) == ["q1", "q2", "q3"]
    assert "q1" not in str(await _reread(loader, source))  # nor is the whole history read again


async def _reread(loader: Any, source: Any) -> list[str]:
    landed: dict = {}
    await _pass(loader, source, "wh", landed)
    return [key for (key,) in landed]


async def test_a_column_the_history_no_longer_has_is_named_never_read_as_empty(state, snowflake):
    snowflake.ran("q1", "SELECT 1", NOW)
    snowflake.drop("ROWS_PRODUCED")
    loader = make_logs_loader(state)
    with pytest.raises(
        LogUnreadable,
        match=r"log wh: SNOWFLAKE\.ACCOUNT_USAGE\.QUERY_HISTORY has no column ROWS_PRODUCED",
    ):
        await _pass(loader, _source([{"name": "wh", **QUERY_LOG}]), "wh", {})


async def test_looking_at_the_history_is_no_change_in_it(state, snowflake):
    source = _source([{"name": "wh", **QUERY_LOG}])
    loader = make_logs_loader(state)
    snowflake.ran("q1", "SELECT 1", NOW)
    before = await _token(loader, source, "wh")
    await _pass(loader, source, "wh", {})
    for n, text in enumerate(snowflake.sent):  # the account logs what Provisa sent, too
        snowflake.ran(f"own{n}", text, NOW + timedelta(minutes=n + 1))
    assert await _token(loader, source, "wh") == before
    snowflake.ran("late", "SELECT 0", NOW - timedelta(minutes=30))
    assert await _token(loader, source, "wh") != before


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
    source = _source([{"name": "wh", **QUERY_LOG, "credential": credential}])
    assert await _pass(loader, source, "wh", {}) == 1
    await _token(loader, source, "wh")
    assert snowflake.open_stream_of_source == 0  # never over the source's own connection
    assert len(opened) == len(closed) == 2
    args, kwargs = opened[0]
    assert ("LOG_READER", "of-the-log") == args[5:7]
    # Its warehouse in place of the source's, and not the role of the source's own login.
    assert kwargs["extra"] == {"account": "acme-1", "warehouse": "LOG_WH"}


def test_a_log_s_own_credential_binds_the_vault_it_is_in():
    from provisa.federation.source_vault import names_org_secret

    credential = {"username": "u", "password": "${secret:SF_LOGS}"}
    assert names_org_secret(_source([{"name": "wh", **QUERY_LOG, "credential": credential}]))
    assert not names_org_secret(_source([{"name": "wh", **QUERY_LOG}]))


# --- saving -------------------------------------------------------------------------------------------


def _input(logs: list[dict[str, Any]], source_id: str = "usage") -> Any:
    return SimpleNamespace(id=source_id, type="logs", mapping_json=json.dumps({"logs": logs}))


@pytest.fixture
def admin(state, monkeypatch):
    from provisa.api import app

    monkeypatch.setattr(app, "state", state)
    return state


async def test_the_sources_a_log_names_are_registered_and_of_its_kind(admin):
    from provisa.api.admin._logs_source import logs_sources_refusal

    async def said(log: dict[str, Any]) -> str:
        refused = await logs_sources_refusal(_input([{"name": "a", **log}]))
        assert refused is not None and refused.code == "schema.logs_invalid"
        return refused.message

    assert await logs_sources_refusal(_input([{"name": "a", **QUERY_LOG}])) is None
    assert "log a: no source nope is registered to read it via" in await said(
        {**QUERY_LOG, "via": "nope"}
    )
    assert "orders-pg is a postgresql source" in await said({**QUERY_LOG, "via": "orders-pg"})
    assert "no source nope is registered for it to describe" in await said(
        {**QUERY_LOG, "describes": "nope"}
    )


async def test_a_refused_history_is_told_at_the_save_by_the_name_of_the_table(
    admin, root, snowflake
):
    from provisa.api.admin._logs_source import logs_notes

    logs = [
        {"name": "wh", **QUERY_LOG},
        {"name": "app", "glob": f"{root}/app.log", "format": "rfc3164"},
    ]
    assert await logs_notes(_input(logs)) is None
    snowflake.refuses = "Object does not exist or not authorized"
    said = await logs_notes(_input(logs))
    assert said is not None and said.success  # the other log is unaffected
    assert "log wh: SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY could not be read via warehouse" in (
        said.message
    )


async def test_two_logs_that_read_one_file_are_told_of_when_either_is_saved(admin, root):
    from provisa.api.admin._logs_source import logs_notes

    _append(root / "app.log", SYSLOG.format(at=1))
    one = {"name": "app", "glob": f"{root}/*.log", "format": "rfc3164"}
    two = {"name": "again", "glob": f"{root}/app.log", "format": "rfc3164"}
    within = await logs_notes(_input([one, two]))
    assert within is not None and within.success and "app and again both read" in within.message
    admin.registered.append(_source([two], "other"))
    across = await logs_notes(_input([one]))
    assert across is not None and "app and again of other both read" in across.message


def test_every_log_s_files_are_places_the_source_names():
    from provisa.core.source_uploads import locations

    logs = [{"name": "a", "glob": "/l/a"}, {"name": "b", "via": "w"}, {"name": "c", "glob": "/l/c"}]
    assert locations("logs", {"mapping": {"logs": logs}}) == ["/l/a", "/l/c"]
    assert locations("logs", {"mapping": {"glob": "/l/a"}}) == ["/l/a"]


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


# --- the requirement's scenario ----------------------------------------------------------------------------


async def test_a_postgresql_log_and_a_snowflake_log_in_one_source(admin, root, snowflake):
    from provisa.api.admin._logs_source import logs_notes, logs_sources_refusal
    from provisa.api.admin.introspect import native_tables
    from provisa.api.admin.schema_common import logs_refusal

    logs = [
        {
            "name": "orders_log",
            "preset": "postgresql",
            "glob": f"{root}/*.csv",
            "describes": "orders-pg",
        },
        {"name": "warehouse_log", **QUERY_LOG},
    ]
    _append(root / "postgresql-1.csv", _pg_csv(NOW, "duration: 1.5 ms  statement: SELECT 1"))
    snowflake.ran("q1", "SELECT 2", NOW, DATABASE_NAME="SALES", SCHEMA_NAME="PUBLIC")
    asked = _input(logs)
    assert logs_refusal(asked) is None
    assert await logs_sources_refusal(asked) is None and await logs_notes(asked) is None

    # One table for each log, and no Snowflake credential was asked for.
    source = _source(logs)
    admin.registered.append(source)
    tables = await native_tables("usage", "logs", "default", snowflake, None, admin)
    assert [t.name for t in tables] == ["orders_log", "warehouse_log"]
    loader = make_logs_loader(admin)
    landed: dict[str, dict] = {"orders_log": {}, "warehouse_log": {}}
    for name, rows in landed.items():
        assert await _pass(loader, source, name, rows) == 1
    assert snowflake.open_stream_of_source > 0

    # Each says what its columns give the common view of statements (REQ-2452).
    said = {}
    for name, rows in landed.items():
        held = log_held_by(source, SimpleNamespace(table_name=name, log=None))
        assert held is not None and held.kind == "query"
        (row,) = rows.values()
        said[name] = (held.describes, held.values(row))
    assert said["orders_log"][0] == "orders-pg"
    pg, wh = said["orders_log"][1], said["warehouse_log"][1]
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
    before = {name: await _token(loader, source, name) for name in landed}
    _append(root / "postgresql-1.csv", _pg_csv(NOW, "statement: SELECT 3"))
    moved = [name for name in landed if await _token(loader, source, name) != before[name]]
    assert moved == ["orders_log"]
    assert await _pass(loader, source, "orders_log", landed["orders_log"]) == 1

    # A query log that names no describes.
    del logs[1]["describes"]
    refused = logs_refusal(_input(logs))
    assert refused is not None and "log warehouse_log: a query log names" in refused.message


def test_the_key_of_each_kind_of_log():
    files = parse({"glob": "/l", "format": "jsonl"})
    assert PARSE_ERROR not in key_columns(files) and key_columns(parse(QUERY_LOG)) == ("QUERY_ID",)
