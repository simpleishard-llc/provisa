# Copyright (c) 2026 Kenneth Stott
# Canary: b86c8e6f-7823-4899-9ab8-372739e81b23
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1914: a governed write the engine runs is checked as it is sent and again once it stops
waiting (for the attach walk of its sources, for the engine's own connection), before its rows are
kept: a source it writes that moved while it waited refuses it."""

# Requirements: REQ-1914

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.api.errors import SourceBeingRebuilt
from provisa.api.org_runtime import OrgRuntime, SourcesRead
from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
from provisa.federation.execution_auth import (
    GovernedPlanAuth,
    asked_before_kept,
    before_kept,
)
from provisa.federation.native_backend import NativeEngineBackend
from tests.bound_statements import duck

READ_AT = 5


def _governed(*, writes: bool) -> tuple[GovernedPlanAuth, OrgRuntime]:
    """A governed statement on ``crm``, read at ``READ_AT``, and the worker it runs on."""
    runtime = OrgRuntime(org_id="default")
    runtime.source_versions_now = {"crm": 3}
    read = SourcesRead(runtime, READ_AT)
    auth = GovernedPlanAuth("stamp", sources_read=read, sources=frozenset({"crm"}), writes=writes)
    return auth, runtime


def _moves(runtime: OrgRuntime) -> None:
    runtime.raise_source_versions({"crm": READ_AT + 1})


def test_a_write_is_asked_again_in_its_block() -> None:
    auth, runtime = _governed(writes=True)
    with asked_before_kept(auth):
        before_kept()()
        _moves(runtime)
        with pytest.raises(SourceBeingRebuilt):
            before_kept()()
    before_kept()()  # past its block, no write is asked


def test_a_read_is_asked_at_the_head_of_its_answer_not_here() -> None:
    auth, runtime = _governed(writes=False)
    with asked_before_kept(auth):
        _moves(runtime)
        before_kept()()


class _Backend(NativeEngineBackend):
    """The native backend with an attach walk during which the source moves."""

    def __init__(self, runtime: OrgRuntime, ran: list[str]) -> None:  # noqa: D107 -- no base init
        self._org_runtime = runtime
        self._ran = ran

    @property
    def dialect(self) -> str:  # type: ignore[override]
        return "duckdb"

    async def _attached_runtime(self, state: Any, statement: Any = None) -> Any:
        _moves(self._org_runtime)  # the walk the write waited for moved its source
        ran = self._ran

        class _Runtime:
            async def run(self, *_a: Any) -> Any:
                ran.append("run")

        return _Runtime()

    def _runtime_call(self, statement: Any) -> tuple[Any, ...]:
        return (statement,)


def test_a_write_whose_source_moved_while_its_sources_attached_is_not_run() -> None:
    auth, runtime = _governed(writes=True)
    ran: list[str] = []
    backend = _Backend(runtime, ran)

    async def _send() -> None:
        with asked_before_kept(auth):
            await backend.execute(SimpleNamespace(), duck("select 1"))

    with pytest.raises(SourceBeingRebuilt):
        asyncio.run(_send())
    assert ran == []


@pytest.fixture
def duckdb_runtime():
    rt = DuckDBFederationRuntime()
    yield rt
    rt.close()


def test_a_write_waiting_for_the_engines_catalog_is_asked_once_it_has_it(
    duckdb_runtime: DuckDBFederationRuntime,
) -> None:
    """A write waiting while the catalog is held (an attach moving) is asked when it gets in."""
    auth, runtime = _governed(writes=True)
    duckdb_runtime.run_sync(duck("create table t(x int)"))
    gate = duckdb_runtime._catalog_gate  # noqa: SLF001 -- the gate an attach holds as it moves
    held, waiting = threading.Event(), threading.Event()
    outcome: list[BaseException | None] = []

    def _attach_moves() -> None:
        with gate.write():
            held.set()
            waiting.wait(timeout=5)
            _moves(runtime)

    async def _write() -> None:
        with asked_before_kept(auth):
            await duckdb_runtime.run(duck("insert into t values (1)"))

    def _send() -> None:
        try:
            asyncio.run(_write())
            outcome.append(None)
        except BaseException as exc:  # noqa: BLE001 -- the outcome is what is asserted
            outcome.append(exc)

    mover = threading.Thread(target=_attach_moves)
    mover.start()
    assert held.wait(timeout=5)
    sender = threading.Thread(target=_send)
    sender.start()
    waiting.set()
    mover.join(timeout=10)
    sender.join(timeout=10)
    assert len(outcome) == 1 and isinstance(outcome[0], SourceBeingRebuilt)
    assert duckdb_runtime.run_sync(duck("select count(*) from t")).rows == [(0,)]
