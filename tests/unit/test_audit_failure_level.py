# Copyright (c) 2026 Kenneth Stott
# Canary: 9c1f7a35-4be8-46d2-a7c0-52d8e3f61b94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a statement does when its audit record cannot be saved (REQ-2410).

Best effort: nothing waits; what a full queue drops is counted, reported, and held by a gap entry
once the store is back. Guaranteed: a statement's start is committed before it runs, or it is
refused; its outcome follows under the same id. Metering and grant use stop neither.
"""

# Requirements: REQ-2410

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import dataclasses
import json
import logging
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest
import sqlglot

from provisa.audit import start as start_mod
from provisa.audit import writer as writer_mod
from provisa.audit.context import audit_identity_scope
from provisa.audit.level import LEVEL_SETTING
from provisa.audit.pipeline import begin_audit, build_audit_record, write_denial
from provisa.audit.start import AuditUnavailable, StartLane, commit_start
from provisa.audit.writer import AuditQueueFull, AuditWriter
from provisa.core import request_deadline, settings_registry
from tests.unit.test_audit_pipeline import _CapturingState, _gov
from tests.unit.test_audit_writer import _DB, _denial, _record, _Store

_SQL = "SELECT * FROM sales.orders"


@pytest.fixture
def store():
    return _Store()


class _Gaps:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def insert(self, _db: object, rows: list[dict[str, Any]]) -> None:
        self.rows += rows


@pytest.fixture
def gaps():
    return _Gaps()


@pytest.fixture
def small(store, gaps):
    """A writer whose queue holds two records, its store held shut by ``store.gate``."""
    writer = AuditWriter(
        capacity=2,
        batch_size=1,
        interval_s=0.01,
        retry_s=0.01,
        insert=store.insert,
        insert_gaps=gaps.insert,
        gap_quiet_s=0.05,
    ).start()
    yield writer
    store.gate.set()
    writer.close(5.0)


def _fill(writer: AuditWriter, store: _Store) -> None:
    store.gate.clear()
    writer.enqueue(_record(0))
    assert store.entered.wait(2)
    writer.enqueue(_record(1))
    writer.enqueue(_record(2))


def _until(holds: Any, seconds: float = 5.0) -> None:
    ends = time.monotonic() + seconds
    while not holds():
        assert time.monotonic() < ends, "it never came to hold"
        time.sleep(0.01)


# -- Best effort ------------------------------------------------------------------------------------


def test_a_full_queue_drops_a_statements_record_at_once_and_a_gap_entry_counts_it(
    small, store, gaps, caplog
):
    _fill(small, store)
    dropped = [_record(n) for n in range(3, 10)]
    begun = time.monotonic()
    with caplog.at_level(logging.ERROR, logger="provisa.audit.gaps"):
        for record in dropped:
            small.enqueue(record)
    assert time.monotonic() - begun < 0.5
    assert small.records_missing == 7
    alerts = [r for r in caplog.records if r.getMessage().startswith("ALERT")]
    assert len(alerts) == 1  # not one a statement
    assert gaps.rows == []  # no entry while the store is down
    store.gate.set()
    _until(lambda: small.records_missing == 0)
    assert sum(row["missing"] for row in gaps.rows) == 7
    assert gaps.rows[0]["started_at"] == dropped[0].logged_at
    assert gaps.rows[-1]["ended_at"] == dropped[-1].logged_at
    assert {(row["tenant_id"], row["region"]) for row in gaps.rows} == {("default", "default")}
    assert small.flush(2.0)
    assert [r["duration_ms"] for r in store.rows()] == [0, 1, 2]


def test_a_gap_entry_that_cannot_be_written_is_tried_again_and_loses_no_count(small, store, gaps):
    _fill(small, store)
    small.enqueue(_record(3))
    fails = [3]
    insert = gaps.insert

    async def failing(db: object, rows: list[dict[str, Any]]) -> None:
        if fails[0]:
            fails[0] -= 1
            raise ConnectionError("store unreachable")
        await insert(db, rows)

    small.store(_DB)._insert_gaps = failing  # noqa: SLF001
    store.gate.set()
    _until(lambda: small.records_missing == 0)
    assert [row["missing"] for row in gaps.rows] == [1]


def test_a_denial_and_an_admins_statement_fail_their_request_and_are_counted(small, store, gaps):
    _fill(small, store)
    for record in (_denial(3), _record(4, kind="admin")):
        with request_deadline.within(0.2), pytest.raises(AuditQueueFull):
            small.enqueue(record)
    assert small.records_missing == 2
    store.gate.set()
    _until(lambda: small.records_missing == 0)
    assert sum(row["missing"] for row in gaps.rows) == 2


def test_a_dropped_record_is_still_metered_and_its_grants_marked(store, gaps):
    metered: list[str] = []
    marked: list[tuple[str, list[str]]] = []

    async def meter(_pool: object, org_id: str) -> None:
        metered.append(org_id)

    async def mark(_db: object, user_id: str, role_ids: list[str]) -> None:
        marked.append((user_id, role_ids))

    async def no_commit(*_args: object) -> None:
        return None

    async def stage(*_args: object) -> str:
        return "production"

    writer = AuditWriter(
        capacity=2,
        batch_size=1,
        interval_s=0.01,
        retry_s=0.01,
        insert=store.insert,
        insert_gaps=gaps.insert,
        meter=meter,
        mark_used=mark,
        deployed_commit=no_commit,
        env_stage=stage,
        gap_quiet_s=0.05,
    ).start()
    try:
        _fill(writer, store)
        pool = object()
        used = dataclasses.replace(
            _record(3, meter_pool=pool), usage_db=object(), used_roles=lambda: ("analyst",)
        )
        writer.enqueue(used)
        writer.enqueue(used)
        store.gate.set()
        _until(lambda: len(metered) == 2 and marked)
    finally:
        store.gate.set()
        writer.close(5.0)
    assert metered == ["default", "default"]
    assert marked == [("alice", ["analyst"])]


@pytest.mark.parametrize("level", ["best_effort", "guaranteed"])
def test_a_metering_failure_holds_up_no_row(store, level):
    async def meter(_pool: object, _org_id: str) -> None:
        raise ConnectionError("control plane unreachable")

    async def no_commit(*_args: object) -> None:
        return None

    async def stage(*_args: object) -> str:
        return "production"

    writer = AuditWriter(
        capacity=50,
        batch_size=2,
        interval_s=0.01,
        retry_s=0.2,
        insert=store.insert,
        meter=meter,
        deployed_commit=no_commit,
        env_stage=stage,
    ).start()
    try:
        pool = object()
        for n in range(40):
            record = _record(n, meter_pool=pool)
            if level == "guaranteed":
                record = dataclasses.replace(record, start_id=100 + n)
            writer.enqueue(record)
        _until(lambda: len(store.rows()) == 40, 2.0)
    finally:
        writer.close(0.1)
    assert [r["duration_ms"] for r in store.rows()] == list(range(40))


def test_what_a_compiled_adapter_dropped_reaches_the_gap_entry(small, store, gaps):
    """The adapter's queue counts what its requests dropped (rust/ops/audit, accept_or_drop); the
    writer takes the counts with its next batch."""
    record = _record(3)
    taken = [[(record, "bob", True, 5, record.logged_at, record.logged_at)]]

    class Queue:
        """The writer's queue, its adapter having dropped five records of one plan."""

        def __init__(self, queue: Any) -> None:
            self._real = queue

        def __getattr__(self, name: str) -> Any:
            return getattr(self._real, name)

        def take_dropped(self) -> list[Any]:
            return taken.pop() if taken else self._real.take_dropped()

    held = small.store(_DB)
    held._queue = Queue(held._queue)  # noqa: SLF001
    small.enqueue(_record(1))
    _until(lambda: gaps.rows)
    assert [row["missing"] for row in gaps.rows] == [5]


def test_what_a_compiled_adapter_dropped_is_missing_before_the_writer_takes_it(small, store, gaps):
    """REQ-2410: the operator is told of what an adapter's requests dropped as soon as they drop,
    as of a request's own record: not only once the writer, held up by its store, takes the
    queue's count with its next batch."""
    record = _record(3)
    pending: list[Any] = []

    class Queue:
        """The writer's queue, its adapter dropping five records of one plan while the writer
        waits on the store."""

        def __init__(self, queue: Any) -> None:
            self._real = queue

        def __getattr__(self, name: str) -> Any:
            return getattr(self._real, name)

        def take_dropped(self) -> list[Any]:
            taken = [*pending, *self._real.take_dropped()]
            pending.clear()
            return taken

        @property
        def dropped(self) -> int:
            return sum(entry[3] for entry in pending) + self._real.dropped

    held = small.store(_DB)
    held._queue = Queue(held._queue)  # noqa: SLF001
    store.gate.clear()
    small.enqueue(_record(0))
    assert store.entered.wait(2)  # the writer's thread is in the store's insert
    pending.append((record, "bob", True, 5, record.logged_at, record.logged_at))
    assert small.records_missing == 5
    store.gate.set()
    _until(lambda: small.records_missing == 0)
    assert [row["missing"] for row in gaps.rows] == [5]  # counted once


def test_what_the_writer_takes_from_the_adapters_count_is_missing_all_the_while(small, store, gaps):
    """REQ-2410: as the writer moves the adapter's count from its queue into its own, a reader of
    what is missing sees it whole: never in neither place."""
    record = _record(3)
    pending: list[Any] = []
    seen: list[int] = []

    class Queue:
        """The writer's queue, read by another thread while the writer takes its count."""

        def __init__(self, queue: Any) -> None:
            self._real = queue

        def __getattr__(self, name: str) -> Any:
            return getattr(self._real, name)

        def take_dropped(self) -> list[Any]:
            taken = [*pending, *self._real.take_dropped()]
            pending.clear()
            if taken:  # taken from the queue, not yet the writer's own
                reader = threading.Thread(target=lambda: seen.append(small.records_missing))
                reader.start()
                reader.join(0.2)
            return taken

        @property
        def dropped(self) -> int:
            return sum(entry[3] for entry in pending) + self._real.dropped

    held = small.store(_DB)
    held._queue = Queue(held._queue)  # noqa: SLF001
    store.fail_next = 10**6  # the store takes nothing: no gap entry ends the count
    small.enqueue(_record(0))
    assert store.entered.wait(2)
    pending.append((record, "bob", True, 5, record.logged_at, record.logged_at))
    _until(lambda: seen)
    assert seen == [5]
    store.fail_next = 0
    _until(lambda: small.records_missing == 0)
    assert [row["missing"] for row in gaps.rows] == [5]


def test_what_a_compiled_adapter_dropped_is_said_before_the_writer_takes_it(
    small, store, gaps, monkeypatch
):
    """The standing warning says what the adapter dropped as it drops it: the writer, held in a call
    to a store that does not answer, has not taken the count yet (REQ-2410)."""
    from provisa.audit.alerts import RECORDS_MISSING, audit_warnings

    monkeypatch.setattr(writer_mod, "_writer", small)
    record = _record(3)
    dropped = [(record, "bob", True, 5, record.logged_at, record.logged_at)]

    class Queue:
        """The writer's queue, its adapter having dropped five records of one plan."""

        def __init__(self, queue: Any) -> None:
            self._real = queue

        def __getattr__(self, name: str) -> Any:
            return getattr(self._real, name)

        @property
        def dropped(self) -> int:
            return sum(entry[3] for entry in dropped) + self._real.dropped

        def take_dropped(self) -> list[Any]:
            taken = [*dropped, *self._real.take_dropped()]
            dropped.clear()
            return taken

    _fill(small, store)  # the writer waits in a store call; nothing was dropped in Python
    assert small.records_missing == 0
    held = small.store(_DB)
    held._queue = Queue(held._queue)  # noqa: SLF001
    assert small.records_missing == 5
    assert [w["code"] for w in audit_warnings()] == [RECORDS_MISSING]
    store.gate.set()
    _until(lambda: gaps.rows)
    _until(lambda: small.records_missing == 0)
    assert [row["missing"] for row in gaps.rows] == [5]  # counted once, as it passed


# -- Guaranteed -------------------------------------------------------------------------------------


class _Starts:
    """Stands in for the audit store's starts."""

    def __init__(self) -> None:
        self.batches: list[list[dict[str, Any]]] = []
        self.fail = False
        self.hang = False
        self.gate = threading.Event()
        self.gate.set()
        self.entered = threading.Event()
        self.next = 100
        self.tried = 0

    async def insert(self, _db: object, rows: list[dict[str, Any]]) -> list[int]:
        self.tried += 1
        self.entered.set()
        self.gate.wait(10)
        while self.hang:
            await asyncio.sleep(0.01)
        if self.fail:
            raise ConnectionError("store unreachable")
        self.batches.append(rows)
        ids = list(range(self.next, self.next + len(rows)))
        self.next += len(rows)
        return ids


@pytest.fixture
def starts():
    return _Starts()


@contextlib.contextmanager
def _lane_of(starts: _Starts, monkeypatch: Any, commit_s: float) -> Any:
    lane = StartLane(insert=starts.insert, commit_s=commit_s, probe_s=0.2).start()
    monkeypatch.setattr(start_mod, "_lane", lane)
    yield lane
    starts.gate.set()
    starts.hang = False
    lane.close(5.0)


@pytest.fixture
def warm(state):
    """One statement served whole, as a worker's warm-up leaves it: the first in a process loads
    modules and reads the ops reports' SQL, about a second that no test here means to time."""
    with pytest.MonkeyPatch.context() as patched:
        _guarantee(patched)
        with _lane_of(_Starts(), patched, 60.0):
            served = _begin(state)
            commit_start(served)
            assert build_audit_record(served, 200, state) is not None


@pytest.fixture
def lane(warm, starts, monkeypatch):
    with _lane_of(starts, monkeypatch, 0.3) as lane:
        yield lane


@pytest.fixture
def held_lane(starts, monkeypatch):
    """For a test that holds a commit open while it does something else and then lets it succeed:
    the commit's own time is not up first, however slow the machine."""
    with _lane_of(starts, monkeypatch, 60.0) as lane:
        yield lane


def _guarantee(monkeypatch: Any) -> None:
    from provisa.encryption import NullEncryption

    monkeypatch.setenv("PROVISA_AUDIT_FAILURE_LEVEL", "guaranteed")
    monkeypatch.setattr("provisa.encryption.runtime.encryption_service", NullEncryption)


@pytest.fixture
def guaranteed(monkeypatch):
    _guarantee(monkeypatch)


@pytest.fixture
def state():
    return _CapturingState()


@pytest.fixture(autouse=True)
def _bound(monkeypatch, state, bind_org):
    """The org runtime a request is bound to."""
    bind_org("default")
    monkeypatch.setattr("provisa.api.app.state", state)


def _asking(ask: Any) -> threading.Thread:
    """A request's thread, bound to the org of this one."""
    return threading.Thread(target=contextvars.copy_context().run, args=(ask,))


def _begin(state: Any, sql: str = _SQL) -> Any:
    with audit_identity_scope("alice", "pgwire"):
        pending = begin_audit(sql, "analyst", sqlglot.parse_one(_SQL), _gov({"sales.orders": 7}), 1)
    assert pending is not None
    return pending


def test_best_effort_is_the_default_and_opens_no_start(state, monkeypatch):
    monkeypatch.delenv("PROVISA_AUDIT_FAILURE_LEVEL", raising=False)
    assert settings_registry.value(LEVEL_SETTING) == "best_effort"
    pending = _begin(state)
    assert pending.start is None
    commit_start(pending)  # nothing to commit


def test_a_start_is_committed_before_the_statement_and_its_outcome_joins_it(
    guaranteed, lane, starts, state
):
    pending = _begin(state)
    assert starts.batches == []
    commit_start(pending)
    ((row,),) = starts.batches
    assert (row["user_id"], row["role_id"], row["source"]) == ("alice", "analyst", "pgwire")
    assert row["query_text_enc"] == _SQL.encode()
    assert row["table_names"] and row["table_ids"] == [7]
    commit_start(pending)  # every terminal may ask
    assert len(starts.batches) == 1
    record = build_audit_record(pending, 200, state)
    assert record is not None and record.start_id == 100
    assert not record.waits
    assert record.row(None, None)["id"] == 100


def test_a_statement_that_ran_without_its_start_gives_no_answer(guaranteed, lane, state):
    pending = _begin(state)
    with pytest.raises(RuntimeError, match="without its start"):
        build_audit_record(pending, 200, state)


def test_a_statement_that_failed_before_it_ran_is_a_plain_row(guaranteed, lane, state):
    record = build_audit_record(_begin(state), 400, state)
    assert record is not None and record.start_id is None


def test_a_store_that_is_down_refuses_the_statement_and_the_next_ones_at_once(
    guaranteed, lane, starts, state, caplog
):
    starts.fail = True
    pending = _begin(state)
    with caplog.at_level(logging.ERROR), pytest.raises(AuditUnavailable) as refused:
        commit_start(pending)
    assert refused.value.code == "query.audit_unavailable"
    assert any("ALERT" in r.getMessage() for r in caplog.records)
    assert build_audit_record(pending, 503, state) is None
    begun = time.monotonic()
    tried = starts.tried
    for _ in range(200):
        with pytest.raises(AuditUnavailable):
            commit_start(_begin(state))
    assert time.monotonic() - begun < 2.0
    assert starts.tried - tried <= 12  # one try a probe, not one a statement
    starts.fail = False

    def runs() -> bool:
        try:
            commit_start(_begin(state))
        except AuditUnavailable:
            return False
        return True

    _until(runs, 3.0)
    assert not start_mod.store_down()


def test_requests_do_not_pile_up_behind_a_store_that_hangs(guaranteed, lane, starts, state):
    starts.hang = True
    waited: list[float] = []

    def ask() -> None:
        begun = time.monotonic()
        with pytest.raises(AuditUnavailable):
            commit_start(_begin(state))
        waited.append(time.monotonic() - begun)

    threads = [_asking(ask) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert len(waited) == 20 and max(waited) < 1.0


def test_requests_that_wait_together_share_a_commit(guaranteed, held_lane, starts, state):
    starts.gate.clear()
    first = _asking(lambda: commit_start(_begin(state)))
    first.start()
    assert starts.entered.wait(2)
    others = [_asking(lambda: commit_start(_begin(state))) for _ in range(30)]
    for thread in others:
        thread.start()
    (held,) = held_lane._stores.values()  # noqa: SLF001
    _until(lambda: held.waiting.qsize() == 30)
    starts.gate.set()
    for thread in (first, *others):
        thread.join(5)
    assert [len(batch) for batch in starts.batches] == [1, 30]


def test_one_start_the_store_refuses_fails_its_own_statement_only(guaranteed, monkeypatch, state):
    from tests.unit.test_audit_writer import _not_null

    given: list[str] = []

    async def insert(_db: object, rows: list[dict[str, Any]]) -> list[int]:
        if any(row["query_text_enc"] == b"bad" for row in rows):
            raise _not_null()
        given.extend(row["query_text_enc"].decode() for row in rows)
        return list(range(len(rows)))

    lane = StartLane(insert=insert, commit_s=0.3, probe_s=0.2).start()
    monkeypatch.setattr(start_mod, "_lane", lane)
    try:
        with pytest.raises(AuditUnavailable):
            commit_start(_begin(state, "bad"))
        assert not lane.down()
        commit_start(_begin(state, "SELECT 1"))
    finally:
        lane.close(5.0)
    assert given == ["SELECT 1"]


def test_a_request_whose_time_is_up_waits_no_longer(guaranteed, lane, starts, state):
    starts.gate.clear()
    begun = time.monotonic()
    with pytest.raises(TimeoutError):  # the deadline's own error
        with request_deadline.within(0.1):
            commit_start(_begin(state))
    assert time.monotonic() - begun < 0.6


def test_the_outcome_of_a_recorded_statement_never_waits_and_is_no_gap(small, store, gaps):
    _fill(small, store)
    begun = time.monotonic()
    small.enqueue(dataclasses.replace(_record(3), start_id=9))
    assert time.monotonic() - begun < 0.2
    assert small.records_missing == 0


def test_a_denial_whose_start_is_saved_is_not_dropped(small, store):
    from provisa.audit.pipeline import complete_audit_record

    _fill(small, store)
    with request_deadline.within(0.2), pytest.raises(AuditQueueFull):
        small.enqueue(dataclasses.replace(_record(3, status_code=403), start_id=9))
    monkey = pytest.MonkeyPatch()
    with monkey.context() as patched:
        patched.setattr(writer_mod, "_writer", small)
        served = dataclasses.replace(_record(4), start_id=10)
        with request_deadline.within(0.2), pytest.raises(AuditQueueFull):
            complete_audit_record(served, time.monotonic(), 403, 0)


def test_a_statement_that_gives_up_before_its_start_is_saved_leaves_none(
    guaranteed, held_lane, starts, state
):
    starts.gate.clear()
    first = _asking(lambda: commit_start(_begin(state)))
    first.start()
    assert starts.entered.wait(2)
    pending = _begin(state, "SELECT 2")
    with pytest.raises(TimeoutError), request_deadline.within(0.05):
        commit_start(pending)
    assert build_audit_record(pending, 503, state) is None
    starts.gate.set()
    first.join(5)
    commit_start(_begin(state, "SELECT 3"))
    texts = [row["query_text_enc"] for batch in starts.batches for row in batch]
    assert texts == [_SQL.encode(), b"SELECT 3"]


def test_a_statement_that_gives_up_while_its_start_is_saved_has_its_refusal_as_outcome(
    guaranteed, held_lane, starts, state, monkeypatch
):
    seen: list[Any] = []
    monkeypatch.setattr(writer_mod, "audit_writer", lambda: SimpleNamespace(enqueue=seen.append))
    starts.gate.clear()
    pending = _begin(state)
    with pytest.raises(TimeoutError), request_deadline.within(0.05):
        commit_start(pending)
    assert seen == []
    starts.gate.set()
    _until(lambda: seen)
    (record,) = seen
    assert (record.start_id, record.status_code, record.query_text) == (100, 503, _SQL)
    assert build_audit_record(pending, 503, state) is None  # not recorded a second time
    with pytest.raises(AuditUnavailable):
        commit_start(pending)


def test_a_store_that_hangs_holds_up_its_own_statements_only(guaranteed, monkeypatch, state):
    stuck, healthy = SimpleNamespace(), SimpleNamespace()
    let_go = threading.Event()

    def begin(db: object) -> Any:
        pending = _begin(state)
        pending.start.record_db = db
        return pending

    async def insert(db: object, rows: list[dict[str, Any]]) -> list[int]:
        while db is stuck and not let_go.is_set():
            time.sleep(0.01)  # a driver's call blocks its thread
        return list(range(len(rows)))

    lane = StartLane(insert=insert, commit_s=1.0, probe_s=0.2).start()
    monkeypatch.setattr(start_mod, "_lane", lane)
    refused: list[bool] = []

    def ask() -> None:
        with pytest.raises(AuditUnavailable):
            commit_start(begin(stuck))
        refused.append(True)

    held = [_asking(ask) for _ in range(3)]
    try:
        for thread in held:
            thread.start()
        _until(lambda: len(lane._stores) == 1)  # noqa: SLF001
        for _ in range(20):
            begun = time.monotonic()
            commit_start(begin(healthy))
            assert time.monotonic() - begun < 0.5
        for thread in held:
            thread.join(5)
        assert len(refused) == 3 and lane.down()
        commit_start(begin(healthy))
    finally:
        let_go.set()
        lane.close(5.0)


def test_the_store_down_warning_clears_once_the_store_answers(guaranteed, lane, starts, state):
    starts.fail = True
    with pytest.raises(AuditUnavailable):
        commit_start(_begin(state))
    assert start_mod.store_down()
    time.sleep(0.5)
    assert start_mod.store_down()
    starts.fail = False
    _until(lambda: not start_mod.store_down())  # with no statement asking
    assert all(batch == [] for batch in starts.batches)


def test_a_stores_thread_ends_when_it_has_nothing_to_do(guaranteed, lane, state, monkeypatch):
    monkeypatch.setattr(start_mod, "_STAY_S", 0.0)
    monkeypatch.setattr(start_mod, "_IDLE_S", 0.01)
    commit_start(_begin(state))
    _until(lambda: not lane._stores)  # noqa: SLF001
    commit_start(_begin(state))


def test_closing_the_lane_refuses_what_waits(guaranteed, lane, starts, state, monkeypatch):
    starts.hang = True
    ended: list[bool] = []
    handed: list[bool] = []
    hand = lane._hand  # noqa: SLF001
    monkeypatch.setattr(lane, "_hand", lambda start: (hand(start), handed.append(True))[0])

    def ask() -> None:
        with pytest.raises(AuditUnavailable):
            commit_start(_begin(state))
        ended.append(True)

    threads = [_asking(ask) for _ in range(5)]
    for thread in threads:
        thread.start()
    assert starts.entered.wait(2)
    _until(lambda: len(handed) == 5)  # one that has not asked yet would find the lane closed
    lane.close(5.0)
    for thread in threads:
        thread.join(5)
    assert len(ended) == 5
    with pytest.raises(RuntimeError, match="stopped"):
        commit_start(_begin(state))


# -- over a restart ---------------------------------------------------------------------------------


class _Db(SimpleNamespace):
    search_path = "org_default"


def _kept(
    folder: Any, missing: int = 4, denials: Any = (), db: Any = _Db, tenant: str = "default"
) -> Any:
    """The file of a process that has ended: the gap of ``missing`` records, and ``denials``."""
    from provisa.audit.gap_files import OwnFile, denial

    at = _record(0).logged_at
    gap = {"tenant_id": tenant, "region": "default", "started_at": at, "ended_at": at}
    own = OwnFile(folder, db.search_path)
    own.save(
        [{**gap, "missing": missing}] if missing else [],
        [denial(rec.row(None, None), None, rec.logged_at) for rec in denials],
    )
    own.release()
    (path,) = folder.glob("*.json")
    return path


def _files(folder: Any, record_db_of: Any, gone: Any = None) -> Any:
    from provisa.audit.gap_files import GapFiles

    async def stays(_schema: str, _left: Any) -> bool:
        return False

    return GapFiles(folder, record_db_of, stays if gone is None else gone)


def _missing(path: Any) -> int:
    said = json.loads(path.read_text())
    return sum(gap["missing"] for gap in said["gaps"])


def _kept_writer(folder: Any, store: _Store, gaps: Any, served: Any, **given: Any) -> AuditWriter:
    options: dict[str, Any] = {
        "capacity": 2,
        "batch_size": 1,
        "interval_s": 0.01,
        "retry_s": 0.01,
        "insert": store.insert,
        "insert_gaps": gaps.insert,
        "gap_quiet_s": 0.05,
        "look_s": 0.02,
        "gap_files": _files(folder, served.get),
        "control_plane": lambda: None,
        **given,
    }
    return AuditWriter(**options).start()


@pytest.mark.parametrize("hangs", [False, True])
def test_a_gap_open_at_a_stop_is_entered_after_the_restart(tmp_path, gaps, hangs):
    """The store fails, or never answers, up to and through the stop."""
    db = _Db()
    down = _Store()
    let_go = threading.Event()

    async def insert(_db: object, _rows: list[dict[str, Any]]) -> None:
        down.entered.set()
        while hangs and not let_go.is_set():
            time.sleep(0.01)  # a driver's call blocks its thread
        raise ConnectionError("store unreachable")

    down.insert = insert  # type: ignore[method-assign]
    unreachable = SimpleNamespace(insert=insert)
    folder = tmp_path / "gaps"
    first = _kept_writer(folder, down, unreachable, {})
    lost = [_record(n, db=db) for n in range(10)]
    first.enqueue(lost[0])
    assert down.entered.wait(2)
    for record in lost[1:]:
        first.enqueue(record)
    begun = time.monotonic()
    first.close(0.1)
    assert time.monotonic() - begun < 4.0
    let_go.set()
    (kept,) = folder.glob("*.json")
    assert kept.stat().st_mode & 0o777 == 0o600 and "SELECT" not in kept.read_text()

    served: dict[str, Any] = {}
    second = _kept_writer(folder, _Store(), gaps, served)
    try:
        time.sleep(0.1)
        assert gaps.rows == [] and kept.exists()  # its org is not served yet
        served["org_default"] = _Db()
        _until(lambda: not kept.exists())
    finally:
        second.close(5.0)
    (row,) = gaps.rows
    assert (row["missing"], row["tenant_id"], row["region"]) == (10, "default", "default")
    assert (row["started_at"], row["ended_at"]) == (lost[0].logged_at, lost[-1].logged_at)


def test_a_kept_gap_is_tried_until_it_is_entered_and_counts_as_missing(tmp_path, gaps):
    _kept(tmp_path)
    up = [False]
    insert = gaps.insert

    async def answers(db: object, rows: list[dict[str, Any]]) -> None:
        if not up[0]:
            raise ConnectionError("store unreachable")
        await insert(db, rows)

    gaps.insert = answers
    writer = _kept_writer(tmp_path, _Store(), gaps, {"org_default": _Db()})
    try:
        _until(lambda: writer.records_missing == 4)
        up[0] = True
        _until(lambda: writer.records_missing == 0)
    finally:
        writer.close(5.0)
    assert [row["missing"] for row in gaps.rows] == [4]
    assert not list(tmp_path.glob("*.json"))


def test_what_a_stop_leaves_unwritten_is_kept_before_the_store_is_tried_again(tmp_path):
    """A process killed while it waits for the store has kept the count; one whose store takes the
    rows after all keeps none. A denial is kept whole and counted in no gap; the outcome of a
    statement whose start is saved is neither."""
    db, down = _Db(), [True]
    at_try: list[list[tuple[int, int]]] = []
    denied = dataclasses.replace(_record(1, db=db, status_code=403), start_id=7)
    served = dataclasses.replace(_record(2, db=db), start_id=8)

    async def insert(_db: object, _rows: list[dict[str, Any]]) -> None:
        at_try.append(
            [
                (_missing(p), len(json.loads(p.read_text())["denials"]))
                for p in tmp_path.glob("*.json")
            ]
        )
        if down[0]:
            if at_try[-1]:
                down[0] = False
            raise ConnectionError("store unreachable")

    files = _files(tmp_path, lambda _schema: None)
    writer = AuditWriter(
        retry_s=0.05, insert=insert, gap_files=files, control_plane=lambda: None
    ).start()
    for record in (_record(0, db=db), denied, served):
        writer.enqueue(record)
    _until(lambda: at_try)
    assert writer.close(5.0) == 0
    assert [(1, 1)] in at_try and not list(tmp_path.iterdir())


def test_a_folder_that_fails_stops_no_record(tmp_path, store, monkeypatch):
    from provisa.core.host_lock import FileLock

    _kept(tmp_path)

    def fails(_lock: Any) -> bool:
        raise OSError("read-only file system")

    monkeypatch.setattr(FileLock, "try_acquire", fails)
    db = _Db()
    writer = _kept_writer(tmp_path, store, _Gaps(), {"org_default": db})
    try:
        _until(lambda: "read-only" in (writer.store(db).last_error or ""))
        writer.enqueue(_record(1, db=db))
        assert writer.flush(2.0)
    finally:
        writer.close(5.0)
    assert len(store.rows()) == 1


def test_a_kept_gap_finds_the_store_of_its_org_as_the_server_serves_it(
    control_plane, monkeypatch, tmp_path
):
    """The application's own lookup, on the audit store itself."""
    from sqlalchemy import select

    from provisa.api.app import AppState
    from provisa.api.org_runtime import OrgRuntime
    from provisa.audit.gap_files import GapFiles
    from provisa.core.schema_org import query_audit_gap

    db = control_plane.org()
    _kept(tmp_path, 6, db=db)
    served = AppState()
    monkeypatch.setattr("provisa.api.app.state", served)
    writer = AuditWriter(
        interval_s=0.01, retry_s=0.01, look_s=0.02, gap_files=GapFiles(tmp_path)
    ).start()
    try:
        time.sleep(0.1)
        assert list(tmp_path.glob("*.json"))
        runtime = OrgRuntime(org_id="default")
        runtime.record_db = db
        served.org_registry.set("default", runtime)
        _until(lambda: not list(tmp_path.glob("*.json")))
    finally:
        writer.close(5.0)
    with db.engine.connect() as conn:
        assert conn.execute(select(query_audit_gap.c.missing)).scalar_one() == 6


def test_a_statement_dropped_while_an_entry_is_written_begins_its_own_gap():
    from provisa.audit.gaps import Drops

    drops = Drops(quiet_s=0.0, most_s=0.0)
    first, second, third = (_record(n) for n in range(3))
    drops.add(first)
    drops.add(third)
    (gap,) = drops.due(everything=False)
    drops.add(second)  # it ended before the last one the entry holds
    assert drops.records_missing == 3
    drops.written(gap)
    (rest,) = drops.due(everything=False)
    assert (rest.missing, rest.first, rest.last) == (1, second.logged_at, second.logged_at)
    drops.add(third)
    drops.not_written(rest)
    (whole,) = drops.due(everything=False)
    assert (whole.missing, whole.first, whole.last) == (2, second.logged_at, third.logged_at)


def test_a_store_failure_is_logged_without_the_rows_values(guaranteed, monkeypatch, state, caplog):
    from sqlalchemy.exc import OperationalError

    async def insert(_db: object, _rows: list[dict[str, Any]]) -> list[int]:
        raise OperationalError("INSERT", {"user_id": "a-users-name"}, Exception("gone"))

    lane = StartLane(insert=insert, commit_s=0.3, probe_s=0.2).start()
    monkeypatch.setattr(start_mod, "_lane", lane)
    writer = AuditWriter(retry_s=0.01, interval_s=0.01, insert=insert, insert_gaps=insert).start()  # type: ignore[arg-type]
    try:
        with pytest.raises(AuditUnavailable):
            commit_start(_begin(state))
        writer.enqueue(_record(1))
        _until(lambda: writer.last_error is not None)
        assert "a-users-name" not in writer.status()
    finally:
        lane.close(5.0)
        writer.close(0.0)
    assert "gone" in caplog.text and "a-users-name" not in caplog.text


# -- a search answered as a stream ------------------------------------------------------------------


@pytest.mark.parametrize("ends", ["done", "closed", "failed", "denied"])
async def test_a_streamed_search_is_recorded_as_it_ended(
    guaranteed, lane, starts, state, monkeypatch, small, store, ends
):
    from provisa.api.data import action_exec
    from provisa.api.errors import ApiError
    from provisa.vector import text_runtime

    monkeypatch.setattr(writer_mod, "_writer", small)
    state.tracked_functions = {text_runtime.SEARCH_TEXT: {"arguments": []}}

    async def approved(_name: str, _fn: dict, args: dict, _state: Any, _role: Any) -> dict:
        return args

    async def messages(*_a: Any) -> Any:
        yield {"type": "start", "rows": [{}, {}]}
        if ends == "failed":
            raise ConnectionError("the engine went away")
        if ends == "denied":
            raise ApiError(403, "authz.x", "refused")
        yield {"type": "done"}

    monkeypatch.setattr(action_exec, "_approved", approved)
    monkeypatch.setattr(action_exec, "bind_named_args", lambda _n, given, _s, _r: given)
    monkeypatch.setattr(text_runtime, "_search_messages", messages)
    with audit_identity_scope("alice", "rest"):
        stream = text_runtime.search_text_stream(state, "analyst", {})
        await anext(stream)
        assert (
            len(starts.batches) == 1 and small.pending() == 0
        )  # started, and not yet said to be served
        if ends == "closed":
            await stream.aclose()
        else:
            try:
                assert [m["type"] async for m in stream] == ["done"]
            except (ConnectionError, ApiError):
                assert ends in ("failed", "denied")
    assert small.flush(2.0), small.status()
    (row,) = store.rows()
    assert (row["id"], row["row_count"]) == (100, 2)
    assert row["status_code"] == {"failed": 500, "denied": 403}.get(ends, 200)


async def test_a_streamed_search_that_fails_before_it_answers_is_not_recorded_as_served(
    state, monkeypatch, small, store
):
    from provisa.api.data import action_exec
    from provisa.vector import text_runtime

    monkeypatch.setattr(writer_mod, "_writer", small)
    state.tracked_functions = {text_runtime.SEARCH_TEXT: {"arguments": []}}

    async def approved(_name: str, _fn: dict, args: dict, _state: Any, _role: Any) -> dict:
        return args

    async def fails(*_a: Any, **_k: Any) -> None:
        raise ConnectionError("the engine went away")

    monkeypatch.setattr(action_exec, "_approved", approved)
    monkeypatch.setattr(action_exec, "bind_named_args", lambda _n, given, _s, _r: given)
    monkeypatch.setattr(text_runtime, "_asked", fails)
    given = {"question": "q", "domains": "", "tables": "", "k": 5}
    with audit_identity_scope("alice", "rest"), pytest.raises(ConnectionError):
        await anext(text_runtime.search_text_stream(state, "analyst", given))
    assert small.flush(2.0), small.status()
    assert [row["status_code"] for row in store.rows()] == [500]


async def test_a_grpc_stream_its_client_closes_is_recorded_with_the_rows_read(monkeypatch):
    import inspect

    from provisa.grpc import server
    from provisa.pgwire import _pipeline

    ended: list[tuple[int, int]] = []

    async def finalize(plan: Any, status: int, _state: Any) -> None:
        ended.append((status, plan.row_count))

    monkeypatch.setattr(_pipeline, "finalize_audit", finalize)
    await server._record_closed(SimpleNamespace(row_count=None), 7, None)  # noqa: SLF001
    assert ended == [(200, 7)]
    source = inspect.getsource(server.ProvisaServicer._handle_query_bound)  # noqa: SLF001
    assert source.count("await _record_closed(") == 3  # each of its streams


@pytest.mark.parametrize("fails", ["residency", "execute", "first batch", "source"])
async def test_a_grpc_read_that_fails_before_its_first_row_has_its_outcome(monkeypatch, fails):
    """Past the statement's committed start. On the engine's route its source cannot be landed, the
    engine refuses the statement, or its first batch fails; on the direct route its source does."""
    from provisa.api import generated_plan
    from provisa.federation import live_concurrency, query_residency
    from provisa.grpc import query_ir, server
    from provisa.pgwire import _pipeline
    from provisa.transpiler.router import Route

    ended: list[int] = []

    async def finalize(_plan: Any, status: int, _state: Any = None) -> None:
        ended.append(status)

    async def nothing(*_a: Any, **_k: Any) -> None:
        return None

    async def land(*_a: Any, **_k: Any) -> None:
        if fails == "residency":
            raise RuntimeError("cannot be landed")

    def execute(*_a: Any, **_k: Any) -> Any:
        if fails == "execute":
            raise RuntimeError("refused")

        class Stream:
            column_names = ("a",)

            def __iter__(self) -> Any:
                raise RuntimeError("no batch")

        return Stream()

    async def open_stream(*_a: Any) -> None:
        raise RuntimeError("no such table")

    plan = SimpleNamespace(
        source_id="pg",
        handles=lambda _state: SimpleNamespace(open_stream=open_stream),
        bound_statement=lambda _pools: None,
        materialize=None,
        cache_hit=None,
        route=Route.DIRECT if fails == "source" else Route.ENGINE,
        auto_deliver=None,
        physical_sql="s",
        physical_tree=None,
        pk_bounds=None,
        role_id="r",
        exec_params=[],
        session_hints=None,
        warnings=[],
        audit=None,
        row_limit=None,
    )

    async def governed(*_a: Any, **_k: Any) -> Any:
        return plan

    for where, name, stand_in in (
        (_pipeline, "finalize_audit", finalize),
        (_pipeline, "_govern_and_route_compiled", governed),
        (_pipeline, "require_governed_plan", lambda _plan: None),
        (_pipeline, "engine_statement", lambda *_a: None),
        (start_mod, "commit_start", lambda _pending: None),
        (_pipeline, "response_cache_tee", lambda *_a, **_k: None),
        (query_residency, "ensure_rows_resident", land),
        (query_residency, "pushdown_row_materialize", nothing),
        (query_residency, "make_resident", nothing),
        (query_ir, "resolve_read_mask", lambda *_a: None),
        (query_ir, "grpc_table_to_graphql", lambda *_a, **_k: ("q", {})),
        (
            generated_plan,
            "compile_generated_graphql",
            lambda *_a: [SimpleNamespace(pipeline_statement=lambda: None, columns=[])],
        ),
        (server, "plan_authorization", lambda _plan: None),
        (server, "cache_hint_from_grpc_metadata", lambda _sent: None),
        (
            server,
            "role_surface",
            lambda _state, _role: SimpleNamespace(
                context=SimpleNamespace(with_exact_decimals=lambda: None), schema=None
            ),
        ),
        (
            live_concurrency,
            "acquire_plan_permits",
            lambda *_a: SimpleNamespace(release=lambda: None, wrap_stream=lambda stream: stream),
        ),
    ):
        monkeypatch.setattr(where, name, stand_in)

    class Servicer(server.ProvisaServicer):
        _pb2 = SimpleNamespace(
            Orders=SimpleNamespace(DESCRIPTOR=SimpleNamespace(fields_by_name={}, fields=[]))
        )

        def __init__(self) -> None:
            self._state = SimpleNamespace(
                federation_engine=SimpleNamespace(execute_engine_sync=execute),
                source_pools=SimpleNamespace(has=lambda _s: True, supports_stream=lambda _s: True),
            )

        async def _delivery_or_abort(self, _context: Any, _role: str) -> Any:
            return True, None

    request = SimpleNamespace(
        HasField=lambda _f: False,
        DESCRIPTOR=SimpleNamespace(fields_by_name={}),
        read_mask=SimpleNamespace(paths=[]),
        limit=0,
        offset=0,
        order_by=[],
    )

    class Aborted(Exception):
        pass

    async def abort(*_a: Any) -> None:
        raise Aborted

    context = SimpleNamespace(
        invocation_metadata=tuple, abort=abort, set_trailing_metadata=lambda _m: None
    )
    with pytest.raises((RuntimeError, Aborted)):
        async for _ in Servicer()._handle_query_bound(request, context, "Orders", "r"):  # noqa: SLF001
            pass
    assert ended == [500]


# -- every terminal ---------------------------------------------------------------------------------


def test_the_one_check_every_terminal_makes_commits_the_start(guaranteed, lane, starts, state):
    from provisa.pgwire import _pipeline

    pending = _begin(state)
    plan = SimpleNamespace(audit=pending, stamp=_pipeline._mint_stamp())  # noqa: SLF001
    _pipeline.require_governed_plan(plan)  # type: ignore[arg-type]
    assert pending.start is not None and pending.start.id == 100


def test_a_denial_at_guaranteed_is_a_plain_row(guaranteed, lane, starts, state, monkeypatch):
    seen: list[Any] = []
    monkeypatch.setattr(
        writer_mod, "audit_writer", lambda: SimpleNamespace(enqueue=seen.append, queue=None)
    )
    with audit_identity_scope("alice", "sql"):
        asyncio.run(write_denial(_SQL, "analyst", None, _gov({"sales.orders": 7}), state))
    assert starts.batches == []
    (record,) = seen
    assert record.kind == "denial" and record.start_id is None and record.waits


@pytest.mark.parametrize("started", [True, False])
def test_a_statement_that_fails_before_its_terminal_has_its_outcome(monkeypatch, started):
    """Waking the engine, or landing what the statement reads, can fail after its start is saved.
    At Best effort there is no start to answer for, and nothing is recorded, as before."""
    from provisa.pgwire import _pipeline

    ended: list[int] = []

    async def fails(_plan: Any, _state: Any) -> None:
        raise ConnectionError("the engine did not wake")

    async def finalize(_plan: Any, status: int, _state: Any) -> None:
        ended.append(status)

    monkeypatch.setattr(_pipeline, "_execute_plan_with_secrets", fails)
    monkeypatch.setattr(_pipeline, "finalize_audit", finalize)
    audit = SimpleNamespace(start=object() if started else None)
    plan = SimpleNamespace(audit=audit, scratch=[], makes=None)
    with pytest.raises(ConnectionError):
        asyncio.run(_pipeline._execute_plan_bound(plan, None))  # type: ignore[arg-type]  # noqa: SLF001
    assert ended == ([500] if started else [])


def test_a_command_response_that_fails_in_the_engine_has_its_outcome(
    guaranteed, lane, starts, state, monkeypatch
):
    from provisa.api.data.action_governance import govern_action_rows
    from provisa.audit import pipeline
    from provisa.compiler.rls import RLSContext
    from tests.unit import test_action_governance as actions
    from tests.unit.test_row_rule_table_names_fix_10 import _NOT_TAKEN, read_rule

    ended: list[tuple[Any, int]] = []

    async def write_audit(pending: Any, status: int, _state: Any, **_said: Any) -> None:
        ended.append((pending.start.id, status))

    monkeypatch.setattr(pipeline, "write_audit", write_audit)
    rule = read_rule(_NOT_TAKEN["a column the response lacks"])
    served = actions._state({"analyst": RLSContext({}, domain_rules={"sales": rule})})  # noqa: SLF001
    served.record_db, served.tables = state.record_db, state.tables
    with audit_identity_scope("alice", "sql"), pytest.raises(Exception, match="amount_paid"):
        asyncio.run(govern_action_rows(actions.ROWS, actions.FN, "analyst", served))
    assert ended == [(100, 500)]


# -- the setting ------------------------------------------------------------------------------------


def test_high_security_means_guaranteed(monkeypatch):
    monkeypatch.delenv("PROVISA_AUDIT_FAILURE_LEVEL", raising=False)
    monkeypatch.setenv("PROVISA_SECURITY_MODE", "high")
    assert settings_registry.value(LEVEL_SETTING) == "guaranteed"


def test_a_standing_warning_says_what_the_audit_store_does(small, store, monkeypatch, lane, starts):
    from provisa.audit.alerts import RECORDS_MISSING, STORE_DOWN, audit_warnings

    monkeypatch.setattr(writer_mod, "_writer", small)
    assert audit_warnings() == []
    _fill(small, store)
    small.enqueue(_record(3))
    assert [w["code"] for w in audit_warnings()] == [RECORDS_MISSING]
    store.gate.set()
    _until(lambda: audit_warnings() == [])
    lane._mark_down(object(), "gone")  # noqa: SLF001
    assert [w["code"] for w in audit_warnings()] == [STORE_DOWN]


# -- on the audit store itself ----------------------------------------------------------------------


def test_the_log_holds_the_start_the_outcome_and_the_gap(control_plane, state, guaranteed):
    """Two rows of two tables, joined by one id; neither is ever updated. A start with no outcome
    reads as unknown."""
    from sqlalchemy import select

    from provisa.audit.query_log import (
        init_audit_schema,
        log_gaps,
        log_queries,
        log_starts,
        statements_run,
    )
    from provisa.core.schema_org import query_audit_gap, query_audit_log, query_audit_start

    db = control_plane.org()
    first, second, third = (_begin(state, f"SELECT {n}") for n in range(3))
    rows = []
    for pending in (first, second, third):
        assert pending.start is not None
        rows.append(pending.start._row())  # noqa: SLF001

    async def write() -> list[int]:
        await init_audit_schema(db)  # its rules: the template holds the tables only
        assert await log_starts(db, []) == []  # what asks a store whether it takes records again
        ids = await log_starts(db, rows)
        await log_queries(db, [dataclasses.replace(_record(5), start_id=ids[1]).row(None, None)])
        await log_queries(db, [_record(6).row(None, None)])
        now = _record(0).logged_at
        await log_gaps(
            db,
            [
                {
                    "tenant_id": "default",
                    "region": "default",
                    "started_at": now,
                    "ended_at": now,
                    "missing": 4,
                }
            ],
        )
        return ids

    ids = asyncio.run(write())
    assert len(set(ids)) == 3
    run = statements_run()
    with db.engine.begin() as conn:
        started = conn.execute(select(query_audit_start.c.id, query_audit_start.c.query_text_enc))
        assert dict(tuple(row) for row in started) == {
            ids[n]: f"SELECT {n}".encode() for n in range(3)
        }
        logged = [i for (i,) in conn.execute(select(query_audit_log.c.id))]
        assert ids[1] in logged and len(logged) == 2 and not {ids[0], ids[2]} & set(logged)
        said = dict(tuple(r) for r in conn.execute(select(run.c.id, run.c.outcome)))
        assert {i: said[i] for i in ids} == {
            ids[0]: "unknown",
            ids[1]: "recorded",
            ids[2]: "unknown",
        }
        assert len(said) == 4
        assert conn.execute(select(query_audit_gap.c.missing)).scalar_one() == 4
        # Append-only: neither table's rows can be changed or removed.
        for table in (query_audit_start, query_audit_gap):
            before = conn.execute(select(table)).fetchall()
            conn.execute(table.delete())
            conn.execute(table.update().values(tenant_id="x"))
            assert conn.execute(select(table)).fetchall() == before


def test_an_outcome_is_not_written_twice(control_plane, state, guaranteed):
    """A commit whose answer was lost is tried again: the log refuses the second row by its id."""
    from sqlalchemy.exc import IntegrityError

    from provisa.audit.query_log import log_queries

    db = control_plane.org()
    row = dataclasses.replace(_record(5), start_id=77).row(None, None)
    asyncio.run(log_queries(db, [row]))
    with pytest.raises(IntegrityError):
        asyncio.run(log_queries(db, [row]))


def test_asking_a_store_whether_it_takes_records_commits_something():
    """A transaction that wrote nothing ends at once where one that wrote waits for a standby, so
    it would call a store healthy that then refuses every start."""
    from provisa.audit.query_log import log_starts

    ran: list[str] = []

    class _Conn:
        @contextlib.asynccontextmanager
        async def transaction(self):
            yield

        async def execute_core(self, statement):
            ran.append(str(statement))
            return SimpleNamespace(fetchall=list)

    class _Pool:
        @contextlib.asynccontextmanager
        async def acquire(self):
            yield _Conn()

    assert asyncio.run(log_starts(_Pool(), [])) == []
    assert "pg_logical_emit_message" in ran[-1]
