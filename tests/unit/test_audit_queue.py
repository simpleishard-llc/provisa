# Copyright (c) 2026 Kenneth Stott
# Canary: aec72936-383e-4f54-bd18-fe1f971e485d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The audit queue is the compiled one (provisa._encoders.audit, REQ-2404), and no record is lost
or written twice: not between callers on many threads, not at shutdown, not in a forked process,
not for a streamed statement whose outcome is joined to its record on the writer's thread. The
queue's own rules are tested in its crate (rust/ops/audit); the writer's in test_audit_writer.py."""

# Requirements: REQ-2404, REQ-074, REQ-1386, REQ-1882

from __future__ import annotations

import dataclasses
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from provisa.audit import writer as writer_mod
from provisa.audit.writer import AuditQueueFull, AuditRecord, AuditWriter, StoreWriter
from provisa.core import request_deadline
from provisa.encryption import NullEncryption

REPO = Path(__file__).resolve().parents[2]


def _record(n: int, user: str = "alice") -> AuditRecord:
    return AuditRecord(
        record_db=None,
        tenant_id="default",
        user_id=user,
        role_id="analyst",
        query_text=f"SELECT {n}",
        language="sql",
        table_ids=(),
        source="pgwire",
        status_code=200,
        duration_ms=n,
        logged_at=datetime.now(timezone.utc),
        trace_id="0af7651916cd43dd8448eb211c80319c",
        encryption=NullEncryption(),
        model_stamp=1,
        model_env="prod",
        enforced={},
        route_reason=None,
        sources=(),
        data_age=None,
        region="eu",
        time_travel=None,
        tables=[],
        query_log=True,
    )


def _denial(n: int, user: str = "alice") -> AuditRecord:
    """A denial's record: one that waits for room in a full queue (REQ-2410 drops a served one's)."""
    return dataclasses.replace(_record(n, user), status_code=403, kind="denial")


class _Store:
    def __init__(self) -> None:
        self.rows: list[dict] = []
        self.open = threading.Event()
        self.open.set()
        self.entered = threading.Event()

    async def insert(self, _db: object, rows: list[dict]) -> None:
        self.entered.set()
        assert self.open.wait(20), "the test never let the insert go"
        self.rows += rows


def test_the_writers_queue_is_the_compiled_one():
    from provisa._encoders import audit

    assert isinstance(StoreWriter(object()).queue, audit.Queue)
    assert AuditQueueFull is audit.AuditQueueFull and issubclass(AuditQueueFull, RuntimeError)


def test_records_of_concurrent_callers_are_each_written_once_and_in_their_callers_order():
    """Sixteen callers against a queue that is full most of the time, and a shutdown while they
    run: what each was told was accepted is what is written."""
    store = _Store()
    writer = AuditWriter(capacity=20, batch_size=10, interval_s=0.001, insert=store.insert).start()
    accepted: dict[str, int] = {}
    refusals: list[str] = []

    def call(user: str) -> None:
        for n in range(100_000):
            try:
                writer.enqueue(_denial(n, user))
            except RuntimeError as exc:
                accepted[user] = n
                refusals.append(str(exc))
                return

    callers = [threading.Thread(target=call, args=(f"user-{i}",)) for i in range(16)]
    for caller in callers:
        caller.start()
    while len(store.rows) < 2_000:
        time.sleep(0.005)
    assert writer.close(20.0) == 0
    for caller in callers:
        caller.join(20)
    assert len(refusals) == 16 and all("not running" in text for text in refusals)
    written: dict[str, list[int]] = {user: [] for user in accepted}
    for row in store.rows:
        written[row["user_id"]].append(row["duration_ms"])
    assert written == {user: list(range(n)) for user, n in accepted.items()}


def test_a_caller_held_by_a_full_queue_at_shutdown_is_refused_or_its_record_is_written():
    """It was let in by the writer's last look at the queue, after which nothing read it: the
    caller was told its record was accepted, and it was lost."""
    store = _Store()
    writer = AuditWriter(capacity=1, batch_size=1, interval_s=0.001, insert=store.insert).start()
    store.open.clear()
    writer.enqueue(_record(0))
    assert store.entered.wait(10)
    writer.enqueue(_record(1))  # the queue is full
    outcome: list[object] = []

    def held() -> None:
        try:
            with request_deadline.within(15.0):
                writer.enqueue(_denial(2))
            outcome.append("accepted")
        except RuntimeError as exc:
            outcome.append(exc)

    caller = threading.Thread(target=held)
    caller.start()
    time.sleep(0.2)
    threading.Timer(0.2, store.open.set).start()
    unwritten = writer.close(10.0)
    caller.join(20)
    written = [row["duration_ms"] for row in store.rows]
    assert written == ([0, 1, 2] if outcome == ["accepted"] else [0, 1])
    assert unwritten == 0 and writer.pending() == 0


def test_a_writer_cancelled_before_its_first_step_accepts_nothing(monkeypatch):
    """Its thread ended having run none of the writer, so nothing would drain a record."""

    class Ended:
        def done(self) -> bool:
            return True

    def never_stepped(coro, *, name):
        coro.close()
        return Ended()

    monkeypatch.setattr("provisa.core.connection_loop.spawn_long_lived", never_stepped)
    writer = AuditWriter().start()
    with pytest.raises(RuntimeError, match="not running"):
        writer.enqueue(_record(1))
    assert not writer.running()
    assert writer.pending() == 0


def test_a_caller_with_no_deadline_waits_the_fixed_time_for_room(monkeypatch):
    monkeypatch.setattr(writer_mod, "_NO_DEADLINE_WAIT_S", 0.3)
    store = _Store()
    writer = AuditWriter(capacity=1, batch_size=1, interval_s=0.001, insert=store.insert).start()
    try:
        store.open.clear()
        writer.enqueue(_record(0))
        assert store.entered.wait(10)
        writer.enqueue(_record(1))
        started = time.monotonic()
        with pytest.raises(AuditQueueFull) as refused:
            writer.enqueue(_denial(2))
        assert time.monotonic() - started >= 0.3
        assert str(refused.value) == (
            "audit queue full (1 records) for 0.3s: the audit writer is not keeping up or its "
            "store is unreachable; the statement's audit record was not accepted"
        )
    finally:
        store.open.set()
        assert writer.close(10.0) == 0


def test_a_streamed_statements_outcome_is_joined_to_the_record_made_when_it_opened(monkeypatch):
    from provisa.audit.pipeline import complete_audit_record

    store = _Store()
    writer = AuditWriter(interval_s=0.001, insert=store.insert).start()
    monkeypatch.setattr(writer_mod, "audit_writer", lambda: writer)
    opened = _record(0)
    before = datetime.now(timezone.utc)
    complete_audit_record(opened, time.monotonic() - 2.0, 402, 7)
    after = datetime.now(timezone.utc)
    assert writer.close(10.0) == 0
    (row,) = store.rows
    assert (row["status_code"], row["row_count"]) == (402, 7)
    assert 2_000 <= row["duration_ms"] < 3_000
    assert before <= row["logged_at"] <= after
    assert row["logged_at"].tzinfo == timezone.utc
    # Every other column is the record's own, as Python made it.
    expected = dataclasses.replace(
        opened,
        status_code=402,
        row_count=7,
        duration_ms=row["duration_ms"],
        logged_at=row["logged_at"],
    ).row(None, None)
    assert row == expected


_FORKS = """
import os, sys, threading
sys.path.insert(0, {tests!r})
from test_audit_queue import _record
from provisa.audit import writer as w

w.start_audit_writer()
child = os.fork()
if child == 0:
    try:
        w.audit_writer().enqueue(_record(1))
    except RuntimeError as exc:
        os._exit(0 if "not running" in str(exc) and not w.audit_writer_running() else 3)
    os._exit(4)
_, status = os.waitpid(child, 0)
assert w.audit_writer().running()
w.shutdown_audit_writer(5.0)
sys.exit(os.waitstatus_to_exitcode(status))
"""


def test_a_forked_process_does_not_hand_records_to_its_parents_writer():
    """The child has a copy of the writer and not its thread: a record it accepted was never
    written."""
    done = subprocess.run(
        [sys.executable, "-c", _FORKS.format(tests=str(REPO / "tests" / "unit"))],
        cwd=REPO,
        env={**os.environ, "PYTHONPATH": str(REPO)},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr
