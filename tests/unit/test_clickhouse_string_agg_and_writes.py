# Copyright (c) 2026 Kenneth Stott
# Canary: 5e7a1d40-c8b3-4f92-9d16-0b63f82ae4c5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2167, REQ-2474: an ordered string_agg or array_agg on ClickHouse, run on the embedded engine (GitHub #384: it was
written as groupConcat(sep)(x ORDER BY ...), a syntax error there), a runtime's write sent as
a command (REQ-913: its tree says it is one), and the system's UPDATE, which an entity's hub is
brought up to date by (REQ-2281)."""

# Requirements: REQ-2167, REQ-913, REQ-2281, REQ-2474

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import pyarrow as pa
import pytest
from sqlglot import parse_one

from provisa.core.session_time_zone import StatementZone, bind_zone, reset_zone
from provisa.federation.clickhouse_runtime import (
    ChdbRefused,
    ClickHouseFederationRuntime,
    _ServerBackend,
)
from provisa.federation.clickhouse_store import land_clickhouse_native
from provisa.federation.execution_auth import GovernedPlanAuth, asked_before_kept
from provisa.transpiler.function_macros import RowRefused
from provisa.transpiler.transpile import transpile
from tests.bound_statements import authored

#: Each call over (k, v, g) (1, b, x), (2, c, y), (NULL, a, x), (3, NULL, x), and PostgreSQL's answer.
ANSWERS = {
    "string_agg(v, ',' ORDER BY v)": "a,b,c",
    "string_agg(v, ',' ORDER BY v DESC)": "c,b,a",
    "string_agg(v, ',' ORDER BY k)": "b,c,a",
    "string_agg(v, ',' ORDER BY k DESC)": "a,c,b",
    "string_agg(v, ',' ORDER BY k NULLS FIRST)": "a,b,c",
    "string_agg(v, ',' ORDER BY k DESC NULLS LAST)": "c,b,a",
    "string_agg('0' || v, '␟' ORDER BY g, v)": "0a␟0b␟0c",
    "string_agg(v, ',' ORDER BY v) FILTER (WHERE k > 0 OR k IS NULL)": "a,b,c",
    "string_agg(v, ',' ORDER BY v) FILTER (WHERE k > 0)": "b,c",
    "string_agg(v, ',' ORDER BY v) FILTER (WHERE k > 9)": None,
    "string_agg(DISTINCT g, ',' ORDER BY g DESC)": "y,x",
}


@pytest.fixture(scope="module")
def chdb() -> Iterator[ClickHouseFederationRuntime]:
    runtime = ClickHouseFederationRuntime.embedded()
    command = runtime._backend.command
    command("CREATE DATABASE string_agg")
    command(
        "CREATE TABLE string_agg.s (k Nullable(Int32), v Nullable(String), g String) "
        "ENGINE = Memory"
    )
    command(
        "INSERT INTO string_agg.s VALUES (1, 'b', 'x'), (2, 'c', 'y'), (NULL, 'a', 'x'), "
        "(3, NULL, 'x')"
    )
    yield runtime
    command("DROP DATABASE string_agg")
    runtime.close()


def _lowered(call: str) -> str:
    tree = parse_one(f"SELECT {call} AS a FROM string_agg.s", read="postgres")
    return transpile(tree, "clickhouse", generated=False)


@pytest.mark.parametrize("call", ANSWERS)
def test_an_ordered_string_agg_answers_as_postgresql_does(chdb, call: str) -> None:
    rows, _ = chdb._backend.query(_lowered(call))
    assert rows == [(ANSWERS[call],)]


@pytest.mark.parametrize(
    "call",
    [
        "string_agg(v, ',' ORDER BY g, k DESC)",
        "string_agg(v, ',' ORDER BY v) OVER ()",
        "string_agg(v, g ORDER BY v)",
        "string_agg(v, NULL ORDER BY v)",
    ],
)
def test_an_order_with_no_form_is_refused_by_name(call: str) -> None:
    with pytest.raises(RowRefused, match="string_agg"):
        _lowered(call)


#: As ANSWERS, of array_agg: a null value is kept, and no row is NULL.
LISTS = {
    "array_agg(v ORDER BY v)": ["a", "b", "c", None],
    "array_agg(v ORDER BY v DESC)": [None, "c", "b", "a"],
    "array_agg(v ORDER BY k)": ["b", "c", None, "a"],
    "array_agg(v ORDER BY k DESC NULLS LAST)": [None, "c", "b", "a"],
    "array_agg(k ORDER BY g, v)": [None, 1, 3, 2],
    "array_agg(lower(upper(v)) ORDER BY v)": ["a", "b", "c", None],
    'pg_catalog."array_agg"(v ORDER BY v)': ["a", "b", "c", None],
    "array_agg(v ORDER BY v) FILTER (WHERE k > 0)": ["b", "c", None],
    'pg_catalog."array_agg"(v ORDER BY v) FILTER (WHERE k > 0)': ["b", "c", None],
    "array_agg(v ORDER BY v) FILTER (WHERE k > 9)": None,
    "array_agg(DISTINCT g ORDER BY g DESC)": ["y", "x"],
    "array_agg(DISTINCT v ORDER BY v) FILTER (WHERE g = 'x')": ["a", "b", None],
}


@pytest.mark.parametrize("call", LISTS)
def test_an_ordered_array_agg_answers_as_postgresql_does(chdb, call: str) -> None:
    rows, _ = chdb._backend.query(_lowered(call))
    assert rows == [(LISTS[call],)]


@pytest.mark.parametrize(
    "call",
    [
        "array_agg(v ORDER BY g, k DESC)",
        "array_agg(v ORDER BY v) OVER ()",
        'pg_catalog."array_agg"(v ORDER BY v) OVER ()',
        "array_agg(v ORDER BY v) FILTER (WHERE k > 0) OVER ()",
        "array_agg(ARRAY[k] ORDER BY k)",
        "array_agg(ARRAY[k] ORDER BY k) FILTER (WHERE k > 0)",
    ],
)
def test_an_ordered_array_agg_with_no_form_is_refused_by_name(call: str) -> None:
    with pytest.raises(RowRefused, match="array_agg"):
        _lowered(call)


def test_a_string_agg_of_no_order_is_kept() -> None:
    assert "groupConcat(',')(v)" in _lowered("string_agg(v, ',')")


class _CommandsOnly:
    """A server's backend that answers a write no Arrow, as a server does."""

    zone_in_statement = False

    def __init__(self) -> None:
        self.commands: list[tuple[str, dict | None]] = []

    def command(self, sql: str, params: dict | None = None) -> None:
        del sql, params  # the runtime's own DDL

    def write(self, sql: str, params: dict | None = None) -> None:
        self.commands.append((sql, params))

    def query_arrow(self, sql: str, params: dict | None = None) -> pa.Table:
        raise pa.ArrowInvalid(f"Tried reading schema message, was null or length 0: {sql}")

    query_arrow_stream = query_arrow


@pytest.mark.parametrize("terminal", ["run", "run_sync", "run_arrow", "run_arrow_stream"])
@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO t SELECT 1",
        "CREATE TABLE t (k Int32) ENGINE = Memory",
        "DROP TABLE t",
        "DELETE FROM t WHERE k = 1",
    ],
)
def test_a_write_is_sent_as_a_command(terminal: str, sql: str) -> None:
    backend = _CommandsOnly()
    runtime = ClickHouseFederationRuntime(backend)  # pyright: ignore[reportArgumentType]
    statement = authored(sql, "clickhouse")
    answer = getattr(runtime, terminal)(statement)
    if terminal == "run":
        answer = asyncio.run(answer)
        assert (answer.rows, list(answer.column_names)) == ([], [])
    assert backend.commands == [(statement.text, None)]


@pytest.fixture
def hub(chdb) -> Iterator[ClickHouseFederationRuntime]:
    command = chdb._backend.command
    command("CREATE DATABASE org_acme_replicas")
    command(
        "CREATE TABLE org_acme_replicas.hub (k Nullable(Int32), v Nullable(String), n Nullable(Int32)) "
        "ENGINE = MergeTree ORDER BY tuple()"
    )
    command(
        "INSERT INTO org_acme_replicas.hub VALUES (1, 'old', 1), (2, 'old', 2), (NULL, 'old', 3)"
    )
    yield chdb
    command("DROP DATABASE org_acme_replicas")


#: PostgreSQL's rows after each update of the three above, in order of ``n``.
UPDATES = {
    "UPDATE org_acme_replicas.hub SET v = 'new'": [(1, "new", 1), (2, "new", 2), (None, "new", 3)],
    "UPDATE org_acme_replicas.hub SET v = 'new' WHERE k > 1": [
        (1, "old", 1),
        (2, "new", 2),
        (None, "old", 3),
    ],
    # A subquery of the row itself, as an entity's hub is updated by.
    "UPDATE org_acme_replicas.hub SET v = (SELECT s.v FROM string_agg.s AS s WHERE s.k = "
    "org_acme_replicas.hub.k), n = n + 10 WHERE k IN (SELECT k FROM string_agg.s)": [
        (None, "old", 3),
        (1, "b", 11),
        (2, "c", 12),
    ],
    # A joined update, as an entity's hub is brought to its staged rows: a row no row of the
    # joined table matches (k is 3 nowhere there, NULL in the third) keeps its values.
    "UPDATE org_acme_replicas.hub SET v = s.v, n = n + 10 FROM string_agg.s AS s "
    "WHERE s.k = org_acme_replicas.hub.k": [
        (None, "old", 3),
        (1, "b", 11),
        (2, "c", 12),
    ],
}


@pytest.mark.parametrize("update", UPDATES)
def test_the_systems_update_writes_the_rows_postgresql_does(hub, update: str) -> None:
    asyncio.run(hub.execute(update, generated=True))
    rows, _ = hub._backend.query("SELECT k, v, n FROM org_acme_replicas.hub ORDER BY n")
    assert rows == UPDATES[update]
    tables, _ = hub._backend.query(
        "SELECT name FROM system.tables WHERE database = 'org_acme_replicas'"
    )
    assert tables == [("hub",)], "the previous rows are dropped"


#: A DELETE by a subquery of the row itself, as an entity's hub is deleted from (REQ-2394).
UNHELD = (
    "DELETE FROM org_acme_replicas.hub WHERE NOT EXISTS(SELECT 1 FROM string_agg.s AS s "
    "WHERE s.k = org_acme_replicas.hub.k AND s.v = 'b')"
)


@pytest.mark.parametrize(
    ("delete", "left"),
    [
        (UNHELD, [(1, "old", 1)]),
        # A condition that is NULL deletes no row: k is NULL in the third.
        (f"{UNHELD} AND k > 0", [(1, "old", 1), (None, "old", 3)]),
    ],
)
def test_the_systems_delete_by_the_row_itself_leaves_the_rows_postgresql_does(
    hub, delete: str, left: list[tuple]
) -> None:
    asyncio.run(hub.execute(delete, generated=True))
    rows, _ = hub._backend.query("SELECT k, v, n FROM org_acme_replicas.hub ORDER BY n")
    assert rows == left
    tables, _ = hub._backend.query(
        "SELECT name FROM system.tables WHERE database = 'org_acme_replicas'"
    )
    assert tables == [("hub",)], "the previous rows are dropped"


@pytest.mark.parametrize(
    "condition",
    [
        "n = 2",
        "k IN (SELECT s.k FROM string_agg.s AS s WHERE s.v = 'c')",
        # The subquery's own hub, not the row's.
        "n IN (SELECT hub.n FROM org_acme_replicas.hub AS hub WHERE hub.k = 2)",
    ],
)
def test_any_other_delete_is_sent_as_it_is_written(hub, monkeypatch, condition: str) -> None:
    """Its table may have another writer (a domain's links are every entity's of the domain),
    whose rows an exchange would lose."""
    sent: list[str] = []
    monkeypatch.setattr(hub._backend, "write", lambda sql, params=None: sent.append(sql))
    monkeypatch.setattr(hub._backend, "command", lambda sql, params=None: pytest.fail(sql))
    asyncio.run(hub.execute(f"DELETE FROM org_acme_replicas.hub WHERE {condition}", generated=True))
    assert [sql.split()[0] for sql in sent] == ["DELETE"]


def test_a_governed_delete_by_the_row_itself_is_sent_as_it_is_written(hub) -> None:
    with asked_before_kept(GovernedPlanAuth(stamp="s", writes=True)), pytest.raises(ChdbRefused):
        asyncio.run(hub.execute(UNHELD, generated=True))
    rows, _ = hub._backend.query("SELECT count() FROM org_acme_replicas.hub")
    assert rows == [(3,)]


def test_an_update_that_fails_leaves_the_rows(hub) -> None:
    with pytest.raises(ValueError, match="'nowhere'"):
        asyncio.run(hub.execute("UPDATE org_acme_replicas.hub SET nowhere = 1", generated=True))
    with pytest.raises(ChdbRefused):
        asyncio.run(hub.execute("UPDATE org_acme_replicas.hub SET v = nowhere", generated=True))
    rows, _ = hub._backend.query("SELECT count() FROM org_acme_replicas.hub WHERE v = 'old'")
    assert rows == [(3,)]


def test_a_governed_update_is_sent_as_it_is_written(hub) -> None:
    """Its table may have other writers, whose rows an exchange would lose. The runtime runs it on
    a thread that does not see the call's own context."""
    governed = GovernedPlanAuth(stamp="s", writes=True)
    with (
        asked_before_kept(governed),
        pytest.raises(ChdbRefused, match="Lightweight updates are not supported"),
    ):
        asyncio.run(
            hub.execute("UPDATE org_acme_replicas.hub SET v = 'new' WHERE k = 1", generated=True)
        )


def test_an_update_of_a_table_provisa_does_not_write_is_sent_as_it_is_written(chdb) -> None:
    with pytest.raises(ChdbRefused, match="(?i)update"):
        asyncio.run(chdb.execute("UPDATE string_agg.s SET v = 'new' WHERE k = 1", generated=True))


class _Client:
    """A clickhouse-connect client that records each command and its settings."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, dict | None]] = []

    def command(self, sql: str, parameters: Any = None, settings: dict | None = None) -> None:
        del parameters
        self.sent.append((sql, settings))


def test_only_a_requests_own_write_is_in_its_zone() -> None:
    """A landing run on a request's thread keeps the instants it holds, whatever zone the request
    is in; the statement the request sent reads its own zone."""
    backend = _ServerBackend.__new__(_ServerBackend)
    client = _Client()
    backend._client = client  # type: ignore[attr-defined]
    token = bind_zone(StatementZone("America/New_York", name="America/New_York"))
    try:
        land_clickhouse_native(
            backend,
            parts=("org_acme_replicas", "t"),
            columns=[("at", "timestamp")],
            rows=[{"at": "2026-12-24 10:00:00"}],
            shape="replace",
        )
        landed = list(client.sent)
        backend.write("INSERT INTO t SELECT now()")
    finally:
        reset_zone(token)
    assert [settings for _, settings in landed] == [None, None]
    settings = client.sent[-1][1]
    assert settings is not None and settings["session_timezone"] == "America/New_York"


def test_a_show_is_a_read() -> None:
    runtime = ClickHouseFederationRuntime(_CommandsOnly())  # pyright: ignore[reportArgumentType]
    with pytest.raises(pa.ArrowInvalid, match="SHOW TABLES"):
        runtime.run_arrow(authored("SHOW TABLES", "clickhouse"))


def test_a_read_is_not_sent_as_a_command() -> None:
    runtime = ClickHouseFederationRuntime(_CommandsOnly())  # pyright: ignore[reportArgumentType]
    with pytest.raises(pa.ArrowInvalid):
        runtime.run_arrow(authored("SELECT 'INSERT INTO t'", "clickhouse"))
