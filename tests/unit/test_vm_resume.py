# Copyright (c) 2026 Kenneth Stott
# Canary: bb3590c2-6e9e-47eb-8cd4-a7f79553b1c6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006: a process sees its VM resume from a suspend, and reconnects its pools after it.

The coordinator is suspended by its front door when idle, and the sandbox VM suspends itself; a
resume brings each process back as it was, with its pooled connections to other machines dead."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio

import pytest
import sqlalchemy as sa

from provisa import vm_resume


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(vm_resume, "_clocks", None)
    monkeypatch.setattr(vm_resume, "_resumed", None)


def _clocks(monkeypatch, wall: float, mono: float) -> None:
    monkeypatch.setattr(vm_resume, "_wall", lambda: wall)
    monkeypatch.setattr(vm_resume, "_monotonic", lambda: mono)


def _suspend_for(monkeypatch, seconds: float, at=(1_000_000.0, 50.0)) -> None:
    """Two looks: one before a suspend of ``seconds``, one a minute of running after it."""
    wall, mono = at
    _clocks(monkeypatch, wall, mono)
    vm_resume.resumed_at()
    _clocks(monkeypatch, wall + seconds + 60, mono + 60)


def test_a_resume_is_seen_by_the_wall_clock_running_ahead_of_the_monotonic(monkeypatch):
    _clocks(monkeypatch, 1_000_000.0, 50.0)
    assert vm_resume.resumed_at() is None
    # A minute later on both clocks: running, not suspended.
    _clocks(monkeypatch, 1_000_060.0, 110.0)
    assert vm_resume.resumed_at() is None
    # Three hours on the wall clock, a minute on the monotonic: suspended between the two looks.
    _clocks(monkeypatch, 1_010_860.0, 170.0)
    resumed = vm_resume.resumed_at()
    assert resumed is not None and resumed.timestamp() == 1_010_860.0
    # And remembered at the next look.
    _clocks(monkeypatch, 1_010_920.0, 230.0)
    assert vm_resume.resumed_at() == resumed


def _file_engine(tmp_path):
    return sa.create_engine(f"sqlite:///{tmp_path / 'control.db'}", pool_size=2)


def _driver_connection(engine):
    """The DBAPI connection the pool hands out next (and takes back)."""
    with engine.connect() as conn:
        return conn.connection.dbapi_connection


def test_a_resumed_process_reconnects_its_control_plane_pools(monkeypatch, tmp_path):
    """Simulated: the pooled connection held before the suspend is not the one handed out after
    it. A pooled connection to another machine died while the VM slept, and its first use could
    hang until TCP gave up; dropped, the next checkout connects again."""
    engine = _file_engine(tmp_path)
    before = _driver_connection(engine)
    assert _driver_connection(engine) is before  # pooled, while the VM runs
    reconnect = vm_resume.Reconnect(lambda: [engine])

    _suspend_for(monkeypatch, 3 * 3600)
    assert reconnect.after_resume() is True

    after = _driver_connection(engine)
    assert after is not before
    with engine.connect() as conn:
        assert conn.execute(sa.text("select 1")).scalar() == 1


def test_a_vm_that_was_not_suspended_keeps_its_pools(monkeypatch, tmp_path):
    engine = _file_engine(tmp_path)
    before = _driver_connection(engine)
    reconnect = vm_resume.Reconnect(lambda: [engine])
    _clocks(monkeypatch, 1_000_000.0, 50.0)
    assert reconnect.after_resume() is False
    _clocks(monkeypatch, 1_000_065.0, 115.0)  # a slow tick is not a suspend
    assert reconnect.after_resume() is False
    assert _driver_connection(engine) is before


def test_each_resume_reconnects_once(monkeypatch):
    disposed: list[str] = []

    class _Engine:
        def dispose(self):
            disposed.append("x")

    shared = _Engine()
    # One engine named twice (the tenant engine every org's handle is over) is dropped once.
    reconnect = vm_resume.Reconnect(lambda: [shared, shared])
    _suspend_for(monkeypatch, 3600)
    assert reconnect.after_resume() is True
    assert reconnect.after_resume() is False
    assert disposed == ["x"]
    # The next suspend is a new resume.
    _suspend_for(monkeypatch, 3600, at=(1_100_000.0, 500.0))
    assert reconnect.after_resume() is True
    assert disposed == ["x", "x"]


def test_a_drop_that_failed_is_tried_again_at_the_next_look(monkeypatch):
    attempts: list[int] = []

    class _Engine:
        def dispose(self):
            attempts.append(1)
            if len(attempts) == 1:
                raise RuntimeError("pool busy")

    reconnect = vm_resume.Reconnect(lambda: [_Engine()])
    _suspend_for(monkeypatch, 3600)
    with pytest.raises(RuntimeError, match="pool busy"):
        reconnect.after_resume()
    assert reconnect.after_resume() is True
    assert len(attempts) == 2


def test_the_watch_reconnects_and_goes_on_after_a_failure(monkeypatch, caplog):
    looks: list[int] = []

    class _Reconnect:
        def after_resume(self):
            looks.append(1)
            if len(looks) == 1:
                raise RuntimeError("pool busy")
            if len(looks) == 3:
                raise asyncio.CancelledError

    monkeypatch.setattr(vm_resume, "LOOK_EVERY_S", 0)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(vm_resume.watch(_Reconnect()))  # pyright: ignore[reportArgumentType]
    assert len(looks) == 3
    assert "reconnecting the control-plane pools after a resume failed" in caplog.text
