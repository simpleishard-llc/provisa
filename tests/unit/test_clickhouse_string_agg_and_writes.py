# Copyright (c) 2026 Kenneth Stott
# Canary: 5e7a1d40-c8b3-4f92-9d16-0b63f82ae4c5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2167: an ordered string_agg on ClickHouse, run on the embedded engine (GitHub #384: it was
written as groupConcat(sep)(x ORDER BY ...), a syntax error there), a runtime's write sent as
a command (REQ-913: its tree says it is one), and the system's UPDATE, which an entity's hub is
brought up to date by (REQ-2281)."""

# Requirements: REQ-2167, REQ-913, REQ-2281

from __future__ import annotations

import asyncio
from collections.abc import Iterator

import pyarrow as pa
import pytest
from sqlglot import parse_one

from provisa.federation import clickhouse_runtime
from provisa.federation.clickhouse_runtime import ChdbRefused, ClickHouseFederationRuntime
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


def test_a_string_agg_of_no_order_is_kept() -> None:
    assert "groupConcat(',')(v)" in _lowered("string_agg(v, ',')")


class _CommandsOnly:
    """A server's backend that answers a write no Arrow, as a server does."""

    zone_in_statement = False

    def __init__(self) -> None:
        self.commands: list[tuple[str, dict | None]] = []

    def command(self, sql: str, params: dict | None = None) -> None:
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
    backend.commands.clear()
    statement = authored(sql, "clickhouse")
    answer = getattr(runtime, terminal)(statement)
    if terminal == "run":
        answer = asyncio.run(answer)
        assert (answer.rows, list(answer.column_names)) == ([], [])
    assert backend.commands == [(statement.text, None)]


@pytest.fixture
def hub(chdb) -> Iterator[ClickHouseFederationRuntime]:
    command = chdb._backend.command
    command(
        "CREATE TABLE string_agg.hub (k Nullable(Int32), v Nullable(String), n Nullable(Int32)) "
        "ENGINE = MergeTree ORDER BY tuple()"
    )
    command("INSERT INTO string_agg.hub VALUES (1, 'old', 1), (2, 'old', 2), (NULL, 'old', 3)")
    yield chdb
    command("DROP TABLE string_agg.hub")


#: PostgreSQL's rows after each update of the three above, in order of ``n``.
UPDATES = {
    "UPDATE string_agg.hub SET v = 'new'": [(1, "new", 1), (2, "new", 2), (None, "new", 3)],
    "UPDATE string_agg.hub SET v = 'new' WHERE k > 1": [
        (1, "old", 1),
        (2, "new", 2),
        (None, "old", 3),
    ],
    # A subquery of the row itself, as an entity's hub is updated by.
    "UPDATE string_agg.hub SET v = (SELECT s.v FROM string_agg.s AS s WHERE s.k = "
    "string_agg.hub.k), n = n + 10 WHERE k IN (SELECT k FROM string_agg.s)": [
        (None, "old", 3),
        (1, "b", 11),
        (2, "c", 12),
    ],
}


@pytest.mark.parametrize("update", UPDATES)
def test_the_systems_update_writes_the_rows_postgresql_does(hub, update: str) -> None:
    asyncio.run(hub.execute(update, generated=True))
    rows, _ = hub._backend.query("SELECT k, v, n FROM string_agg.hub ORDER BY n")
    assert rows == UPDATES[update]
    tables, _ = hub._backend.query("SELECT name FROM system.tables WHERE database = 'string_agg'")
    assert sorted(name for (name,) in tables) == ["hub", "s"], "the previous rows are dropped"


def test_an_update_that_fails_leaves_the_rows(hub) -> None:
    with pytest.raises(ValueError, match="'nowhere'"):
        asyncio.run(hub.execute("UPDATE string_agg.hub SET nowhere = 1", generated=True))
    with pytest.raises(ChdbRefused):
        asyncio.run(hub.execute("UPDATE string_agg.hub SET v = nowhere", generated=True))
    rows, _ = hub._backend.query("SELECT count() FROM string_agg.hub WHERE v = 'old'")
    assert rows == [(3,)]


def test_a_governed_update_is_sent_as_it_is_written(hub, monkeypatch) -> None:
    """Its table may have other writers, whose rows an exchange would lose."""
    monkeypatch.setattr(clickhouse_runtime, "kept_write", lambda: lambda: None)
    with pytest.raises(ChdbRefused, match="Lightweight updates are not supported"):
        asyncio.run(hub.execute("UPDATE string_agg.hub SET v = 'new' WHERE k = 1", generated=True))


def test_a_read_is_not_sent_as_a_command() -> None:
    runtime = ClickHouseFederationRuntime(_CommandsOnly())  # pyright: ignore[reportArgumentType]
    with pytest.raises(pa.ArrowInvalid):
        runtime.run_arrow(authored("SELECT 'INSERT INTO t'", "clickhouse"))
