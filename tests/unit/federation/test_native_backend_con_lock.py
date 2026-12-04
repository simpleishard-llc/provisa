# Copyright (c) 2026 Kenneth Stott
# Canary: 16a2e71b-d17b-4549-9b2e-dd6f21b1350b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The API-result cache terminal shares the SQLAlchemy runtime's one held DBAPI connection with
``run()`` one statement at a time (REQ-1912, REQ-2236).

``isolated_sync`` hands the cache writer the runtime's ``connection``, the same PyMySQL connection
``run()`` executes on from the default executor's threads. PyMySQL connections are not shareable
between threads (``threadsafety = 1``): two statements in flight on one put its replies out of
sequence and it closes the socket, after which every read fails with ``InterfaceError(0, '')``.
So the session ``isolated_sync`` yields is held under the runtime's ``_con_lock``, the lock
``run()`` holds for each statement."""

# Requirements: REQ-1912, REQ-2236

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest

from provisa.federation.engine import build_sqlalchemy_engine
from provisa.federation.sqlalchemy_backend import SqlAlchemyBackend
from provisa.federation.sqlalchemy_runtime import SqlAlchemyFederationRuntime
from tests.unit.federation.test_sqlalchemy_runtime_mysql import _MySqlConnection


class _Backend(SqlAlchemyBackend):
    def __init__(self, runtime: SqlAlchemyFederationRuntime) -> None:
        super().__init__(engine=build_sqlalchemy_engine(url="sqlite://"))
        self._rt = runtime

    def _new_runtime(self) -> SqlAlchemyFederationRuntime:
        return self._rt


@pytest.fixture
def runtime(monkeypatch: pytest.MonkeyPatch):
    rt = SqlAlchemyFederationRuntime(url="sqlite://")
    real = rt._con
    monkeypatch.setattr(rt, "_con", _MySqlConnection())
    yield rt
    monkeypatch.setattr(rt, "_con", real)
    rt.close()


def test_run_waits_while_the_cache_terminal_holds_the_connection(
    runtime: SqlAlchemyFederationRuntime,
) -> None:
    backend = _Backend(runtime)
    done = threading.Event()

    def _read() -> None:
        asyncio.run(runtime.run("SELECT 1"))
        done.set()

    with backend.isolated_sync(None) as conn:
        reader = threading.Thread(target=_read)
        reader.start()
        assert not done.wait(0.3)  # run() is held off while the session is open
        conn.execute("CREATE TABLE t (v int)")
    reader.join(5)
    assert done.is_set()
    assert not runtime._con.closed  # pyright: ignore[reportAttributeAccessIssue]


def test_cache_writes_and_reads_concurrently_never_share_the_connection(
    runtime: SqlAlchemyFederationRuntime,
) -> None:
    backend = _Backend(runtime)
    errors: list[BaseException] = []

    def _write() -> None:
        try:
            for _ in range(3):
                with backend.isolated_sync(None) as conn:
                    conn.execute("INSERT INTO t VALUES (?)", [1])
        except BaseException as exc:  # noqa: BLE001 - collected and asserted on below
            errors.append(exc)

    async def _reads() -> list[Any]:
        return await asyncio.gather(*(runtime.run("SELECT 1") for _ in range(4)))

    writers = [threading.Thread(target=_write) for _ in range(2)]
    for w in writers:
        w.start()
    asyncio.run(_reads())
    for w in writers:
        w.join(5)
    assert errors == []
    assert not runtime._con.closed  # pyright: ignore[reportAttributeAccessIssue]
