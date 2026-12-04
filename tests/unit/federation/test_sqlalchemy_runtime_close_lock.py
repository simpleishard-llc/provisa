# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0f3b9e-8a41-4c7e-b2d6-1f9e7a3c4b58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``close()`` closes the SQLAlchemy runtime's one held DBAPI connection under ``_con_lock``
(REQ-1912, REQ-2236).

``run()`` and the cache terminal's ``isolated_sync`` session use that connection one statement at a
time under ``_con_lock``. A ``close()`` that skips the lock closes the connection under a statement
still in flight on another thread."""

# Requirements: REQ-1912, REQ-2236

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from provisa.federation.sqlalchemy_runtime import SqlAlchemyFederationRuntime
from tests.unit.federation.test_sqlalchemy_runtime_mysql import _MySqlConnection


class _RecordingConnection(_MySqlConnection):
    """Records whether a statement was in flight at the moment close() reached the connection."""

    def __init__(self) -> None:
        super().__init__()
        self.closed_mid_statement: bool | None = None

    def close(self) -> None:
        with self.guard:
            self.closed_mid_statement = self.busy
        self.closed = True


@pytest.fixture
def runtime(monkeypatch: pytest.MonkeyPatch):
    rt = SqlAlchemyFederationRuntime(url="sqlite://")
    real = rt._con
    monkeypatch.setattr(rt, "_con", _RecordingConnection())
    yield rt
    monkeypatch.setattr(rt, "_con", real)
    rt.close()


def test_close_waits_for_an_in_flight_run(runtime: SqlAlchemyFederationRuntime) -> None:
    con = runtime._con
    assert isinstance(con, _RecordingConnection)
    errors: list[BaseException] = []

    def _read() -> None:
        try:
            asyncio.run(runtime.run("SELECT 1"))
        except BaseException as exc:  # noqa: BLE001 - collected and asserted on below
            errors.append(exc)

    reader = threading.Thread(target=_read)
    reader.start()
    deadline = time.monotonic() + 5
    while not con.busy:
        assert time.monotonic() < deadline, "run() never put a statement in flight"
        time.sleep(0.001)
    runtime.close()
    reader.join(5)
    assert errors == []
    assert con.closed_mid_statement is False
