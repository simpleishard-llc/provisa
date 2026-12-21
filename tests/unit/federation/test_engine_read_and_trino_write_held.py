# Copyright (c) 2026 Kenneth Stott
# Canary: 22024dec-8b1d-4a4b-9d03-b53f9fb4c3b2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1914, REQ-1895: Flight SQL's ENGINE read terminal refuses a read whose source moved and
counts a governed write it runs; on Trino a governed write is asked again once it has its turn,
counted until it ends, and no catalog of the process moves while it runs."""

# Requirements: REQ-1895, REQ-1914

from __future__ import annotations

import asyncio
import contextlib
import threading
import types

import pytest
import sqlglot.expressions as exp

from provisa.api.errors import SourceBeingRebuilt
from provisa.api.org_runtime import OrgRuntime, SourcesRead
from provisa.core import admitted_writes
from provisa.executor.result import QueryResult
from provisa.federation.engine import build_duckdb_engine, build_trino_engine
from provisa.federation.execution_auth import GovernedPlanAuth, asked_before_kept, kept_write
from provisa.federation.runtime import EngineRuntime
from provisa.pgwire._pipeline import _mint_stamp

READ_AT = 5


def _governed(*, writes: bool) -> tuple[GovernedPlanAuth, OrgRuntime]:
    runtime = OrgRuntime(org_id="default")
    runtime.source_versions_now = {"crm": 3}
    read = SourcesRead(runtime, READ_AT)
    auth = GovernedPlanAuth(
        _mint_stamp(), sources_read=read, sources=frozenset({"crm"}), writes=writes
    )
    return auth, runtime


def _state(**extra):
    return types.SimpleNamespace(
        engine_conn=object(),
        engine_conn_kwargs={"source": "provisa/org-1", "catalog": "system", "schema": "org_1"},
        engine_session_hints={},
        active_engine_endpoint=None,
        active_isolated_org=None,
        active_org_id="org-1",
        active_org_tier=None,
        flight_client=object(),
        **extra,
    )


class _ReadBackend:
    """Stands in for the engine: records whether a governed write is counted as it runs."""

    def __init__(self, seen: list) -> None:
        self.seen = seen

    def execute_read(self, state, statement, *, kept):
        del state, statement, kept
        self.seen.append((kept_write() is not None, len(admitted_writes.under_way())))
        return QueryResult(rows=[(1,)], column_names=["x"])

    def execute_stream(self, state, statement):
        del state, statement
        import pyarrow as pa

        schema = pa.schema([("x", pa.int64())])
        return schema, iter([pa.record_batch([pa.array([1])], schema=schema)])


def _engine(seen: list) -> tuple[EngineRuntime, object]:
    rt = EngineRuntime(build_duckdb_engine(), _state())
    statement = rt.bound(exp.select(exp.Literal.number(1)), ())
    rt._backend = _ReadBackend(seen)  # noqa: SLF001
    return rt, statement


# -- Flight SQL DoGet's ENGINE terminal (execute_engine_read) ------------------------------------


def test_control_the_stream_terminal_refuses_a_moved_read() -> None:
    auth, runtime = _governed(writes=False)
    runtime.raise_source_versions({"crm": READ_AT + 1})
    rt, statement = _engine([])
    with pytest.raises(SourceBeingRebuilt):
        _schema, batches = rt.execute_engine_stream(statement, authorization=auth)
        list(batches)


def test_flight_read_terminal_refuses_a_read_whose_source_moved() -> None:
    auth, runtime = _governed(writes=False)
    runtime.raise_source_versions({"crm": READ_AT + 1})
    seen: list = []
    rt, statement = _engine(seen)
    with pytest.raises(SourceBeingRebuilt):
        result = rt.execute_engine_read(statement, kept=False, authorization=auth)
        list(result.rows)
    assert seen == [], "a read whose source moved was sent"


def test_flight_read_terminal_asks_a_read_again_at_the_head_of_its_answer() -> None:
    """A source that moves between the statement's sending and its answer refuses the answer."""
    auth, runtime = _governed(writes=False)

    class _MovesWhileRunning(_ReadBackend):
        def execute_read(self, state, statement, *, kept):
            result = super().execute_read(state, statement, kept=kept)
            runtime.raise_source_versions({"crm": READ_AT + 1})
            return result

    seen: list = []
    rt, statement = _engine(seen)
    rt._backend = _MovesWhileRunning(seen)  # noqa: SLF001
    with pytest.raises(SourceBeingRebuilt):
        rt.execute_engine_read(statement, kept=False, authorization=auth)
    assert seen == [(False, 0)], "the read was sent, as its source had not moved yet"


def test_flight_read_terminal_counts_a_governed_write() -> None:
    auth, _ = _governed(writes=True)
    seen: list = []
    rt, statement = _engine(seen)
    rt.execute_engine_read(statement, kept=False, authorization=auth)
    assert seen == [(True, 0)], f"the write ran with nothing to ask it again: {seen}"


# -- Trino ----------------------------------------------------------------------------------------


class _Trino:
    """The proxy's two entry points, recording how many governed writes are counted as each runs;
    a statement waits on ``free`` while it runs."""

    def __init__(self) -> None:
        self.ran: list[tuple[str, int]] = []
        self.running = threading.Event()
        self.free = threading.Event()
        self.free.set()

    def _run(self, kind: str) -> QueryResult:
        self.ran.append((kind, len(admitted_writes.under_way())))
        self.running.set()
        assert self.free.wait(10)
        return QueryResult(rows=[(1,)], column_names=["n"])

    def whole(self, transport, statement, **kwargs) -> QueryResult:
        del transport, statement, kwargs
        return self._run("whole")

    def streamed(self, transport, statement, **kwargs) -> QueryResult:
        del transport, statement, kwargs
        return self._run("streamed")


@pytest.fixture
def trino(monkeypatch) -> tuple[EngineRuntime, object, _Trino]:
    fake = _Trino()
    monkeypatch.setattr("provisa.executor.trino_flight.execute_trino_flight", fake.whole)
    monkeypatch.setattr("provisa.executor.trino_flight.execute_trino_flight_sync", fake.streamed)
    rt = EngineRuntime(build_trino_engine(), _state(source_pools=None))
    monkeypatch.setattr(rt._backend, "_serve_code_sources", lambda state, statement: None)  # noqa: SLF001
    statement = rt.bound(exp.select(exp.Literal.number(1)), ())
    return rt, statement, fake


def _trino_async(rt: EngineRuntime, statement, auth) -> QueryResult:
    async def _go():
        with asked_before_kept(auth):
            return await rt._backend.execute(rt._state, statement)  # noqa: SLF001

    return asyncio.run(_go())


def _trino_sync(rt: EngineRuntime, statement, auth):
    with asked_before_kept(auth):
        return rt._backend.execute_sync(rt._state, statement).rows  # noqa: SLF001


_TRINO_TERMINALS = {"execute": _trino_async, "execute_sync": _trino_sync}


@pytest.mark.parametrize("terminal", sorted(_TRINO_TERMINALS))
def test_trino_governed_write_is_counted_while_it_runs(trino, terminal: str) -> None:
    rt, statement, fake = trino
    auth, _ = _governed(writes=True)
    _TRINO_TERMINALS[terminal](rt, statement, auth)
    assert [count for _kind, count in fake.ran] == [1], f"counted by nothing: {fake.ran}"
    assert admitted_writes.under_way() == ()


@pytest.mark.parametrize("terminal", sorted(_TRINO_TERMINALS))
def test_trino_governed_write_is_asked_again_once_it_has_its_turn(trino, terminal: str) -> None:
    rt, statement, fake = trino
    auth, runtime = _governed(writes=True)

    def _moved_while_waiting(state, statement) -> None:
        del state, statement
        runtime.raise_source_versions({"crm": READ_AT + 1})

    rt._backend._serve_code_sources = _moved_while_waiting  # noqa: SLF001
    with pytest.raises(SourceBeingRebuilt):
        _TRINO_TERMINALS[terminal](rt, statement, auth)
    assert fake.ran == [], "the write was sent after its source moved"


@pytest.mark.parametrize("terminal", sorted(_TRINO_TERMINALS))
def test_trino_read_holds_nothing(trino, terminal: str) -> None:
    rt, statement, fake = trino
    auth, _ = _governed(writes=False)
    _TRINO_TERMINALS[terminal](rt, statement, auth)
    assert [count for _kind, count in fake.ran] == [0]


@pytest.mark.parametrize("move", ["register_source", "drop_source"])
@pytest.mark.parametrize("terminal", sorted(_TRINO_TERMINALS))
def test_no_trino_catalog_of_the_process_moves_while_a_write_runs(
    trino, monkeypatch, terminal: str, move: str
) -> None:
    rt, statement, fake = trino
    backend = rt._backend  # noqa: SLF001
    moved: list[str] = []

    @contextlib.contextmanager
    def _conn(state):
        del state
        yield object()

    monkeypatch.setattr(type(backend), "_provisioning_conn", lambda self, state: _conn(state))
    monkeypatch.setattr(
        "provisa.core.catalog.drop_catalog",
        lambda conn, source_id, catalog_name=None: moved.append(source_id),
    )
    monkeypatch.setattr("provisa.core.operator_floor.floor_setting", lambda source: "floored")
    source = types.SimpleNamespace(id="crm")
    calls = {
        "register_source": lambda: backend.register_source(
            rt._state,  # noqa: SLF001
            source,
            "",
            made_at=1,
        ),
        "drop_source": lambda: backend.drop_source(rt._state, "crm"),  # noqa: SLF001
    }
    auth, _ = _governed(writes=True)
    fake.free.clear()
    writer = threading.Thread(target=_TRINO_TERMINALS[terminal], args=(rt, statement, auth))
    writer.start()
    try:
        assert fake.running.wait(5)
        assert len(admitted_writes.under_way()) == 1, "the running write is not counted"
        mover = threading.Thread(target=calls[move])
        mover.start()
        mover.join(0.3)
        assert moved == [], "the catalog moved under a running write"
    finally:
        fake.free.set()
        writer.join(5)
    mover.join(5)
    assert moved == ["crm"]
    assert admitted_writes.under_way() == ()


# -- ClickHouse: a deleted source's drop takes its catalog's turn --------------------------------


def test_clickhouse_drop_source_takes_its_catalogs_turn(monkeypatch) -> None:
    from provisa.federation import clickhouse_runtime
    from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime

    class _Backend:
        zone_in_statement = False

        def command(self, sql, params=None) -> None:
            del sql, params

        def query(self, sql, params=None):
            del sql, params
            return [], []

        def close(self) -> None:
            pass

    runtime = ClickHouseFederationRuntime(_Backend())
    current: list[str | None] = [None]
    dropped: list[tuple[str, str | None]] = []

    @contextlib.contextmanager
    def _turn(catalog: str):
        current[0] = catalog
        try:
            yield
        finally:
            current[0] = None

    monkeypatch.setattr(clickhouse_runtime, "one_at_a_time", _turn)
    monkeypatch.setattr(runtime, "_drop_made", lambda key: dropped.append((key[1], current[0])))
    runtime._made[("s", "cat_a")] = set()  # noqa: SLF001
    runtime._made[("s", "cat_b")] = set()  # noqa: SLF001
    runtime._made[("other", "cat_c")] = set()  # noqa: SLF001
    runtime.drop_source("s")
    assert sorted(dropped) == [("cat_a", "cat_a"), ("cat_b", "cat_b")], dropped
