# Copyright (c) 2026 Kenneth Stott
# Canary: cdd67ff0-a730-432a-966d-1402718e1ee7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1895: a governed write on the ClickHouse engine is asked again once it has its turn, and no
attach of the process moves while it runs; the worker counts it until it ends, so a move another
worker makes waits for it (``core.admitted_writes``)."""

# Requirements: REQ-1895, REQ-1914

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pyarrow as pa
import pytest

from provisa.api.errors import SourceBeingRebuilt
from provisa.core import admitted_writes
from provisa.federation import clickhouse_runtime
from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime
from tests.bound_statements import authored

_WRITE = authored("INSERT INTO t SELECT 1", "clickhouse")


class _Backend:
    """A ClickHouse that answers every statement with no rows, holding a query until ``free``."""

    zone_in_statement = False

    def __init__(self) -> None:
        self.ran: list[str] = []
        self.running = threading.Event()
        self.free = threading.Event()
        self.free.set()

    def command(self, sql: str, params: dict | None = None) -> None:
        del params
        self.ran.append(sql)

    def write(self, sql: str, params: dict | None = None) -> None:
        del params
        self._answer(sql)

    def _answer(self, sql: str) -> pa.Table:
        self.ran.append(sql)
        self.running.set()
        assert self.free.wait(10)
        return pa.table({"written": pa.array([], pa.int64())})

    def query_arrow(self, sql: str, params: dict | None = None) -> pa.Table:
        del params
        return self._answer(sql)

    def query_arrow_stream(self, sql: str, params: dict | None = None) -> Any:  # noqa: ANN401
        del params
        table = self._answer(sql)
        return table.schema, iter(table.to_batches())

    def query(self, sql: str, params: dict | None = None) -> tuple[list[tuple], list[str]]:
        del params
        self.ran.append(sql)
        return [], []

    def close(self) -> None:
        pass


def _runtime() -> tuple[ClickHouseFederationRuntime, _Backend]:
    backend = _Backend()
    runtime = ClickHouseFederationRuntime(backend)
    backend.ran.clear()
    return runtime, backend


_TERMINALS = {
    "run_sync": lambda rt: rt.run_sync(_WRITE).rows,
    "run": lambda rt: asyncio.run(rt.run(_WRITE)),
    "run_arrow": lambda rt: rt.run_arrow(_WRITE),
    "run_arrow_stream": lambda rt: list(rt.run_arrow_stream(_WRITE)[1]),
}


@pytest.mark.parametrize("terminal", sorted(_TERMINALS))
def test_a_write_is_asked_again_once_it_has_its_turn(monkeypatch, terminal: str) -> None:
    def ask() -> None:
        raise SourceBeingRebuilt("s")

    monkeypatch.setattr(clickhouse_runtime, "kept_write", lambda: ask)
    runtime, backend = _runtime()
    with pytest.raises(SourceBeingRebuilt):
        _TERMINALS[terminal](runtime)
    assert backend.ran == [], "refused before it ran"


@pytest.mark.parametrize("move", ["release_source", "drop_source", "attach_source"])
@pytest.mark.parametrize("terminal", sorted(_TERMINALS))
def test_no_attach_of_the_process_moves_while_a_write_runs(
    monkeypatch, terminal: str, move: str
) -> None:
    monkeypatch.setattr(clickhouse_runtime, "kept_write", lambda: lambda: None)
    runtime, backend = _runtime()
    moved: list[str] = []
    monkeypatch.setattr(runtime, "_drop_made", lambda key: moved.append(key[0]))
    monkeypatch.setattr(runtime, "_attach", lambda source, columns: moved.append(source.id))
    runtime._made[("s", "cat")] = set()  # noqa: SLF001
    monkeypatch.setattr(clickhouse_runtime, "refuse_moved_on", lambda _source_id: None)
    source = type("Source", (), {"id": "s", "catalog": "cat"})()
    calls = {
        "release_source": lambda: runtime.release_source("s", "cat"),
        "drop_source": lambda: runtime.drop_source("s"),
        "attach_source": lambda: runtime.attach_source(source),
    }
    backend.free.clear()
    writer = threading.Thread(target=_TERMINALS[terminal], args=(runtime,))
    writer.start()
    assert backend.running.wait(5)
    assert len(admitted_writes.under_way()) == 1, "the running write is not counted"
    mover = threading.Thread(target=calls[move])
    mover.start()
    mover.join(0.3)
    assert moved == [], "the attach moved under a running write"
    backend.free.set()
    writer.join(5)
    mover.join(5)
    assert moved == ["s"]
    assert admitted_writes.under_way() == ()


def test_a_read_holds_nothing(monkeypatch) -> None:
    monkeypatch.setattr(clickhouse_runtime, "kept_write", lambda: None)
    runtime, backend = _runtime()
    backend.free.clear()
    reader = threading.Thread(target=lambda: list(runtime.run_arrow_stream(_WRITE)[1]))
    reader.start()
    assert backend.running.wait(5)
    try:
        assert admitted_writes.under_way() == ()
        with runtime._attach_gate.write():  # noqa: SLF001 - a move does not wait for a read
            pass
    finally:
        backend.free.set()
        reader.join(5)
