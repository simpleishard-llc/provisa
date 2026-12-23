# Copyright (c) 2026 Kenneth Stott
# Canary: 0b7e4c92-1a5d-4e38-8f60-3c9d2a7b5e14
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The audit writer (provisa.audit.writer): the audit INSERT is off the request path.

REQ-074/REQ-1386 amended 2026-10-01 — a request thread enqueues its finished audit record and
returns; one writer thread per process inserts the queued records in batches. What must hold:

- the request does not wait for the INSERT;
- records land, batched, within the batch interval, each exactly once;
- nothing is lost quietly: a full queue drops a statement's own record, counts it and writes a gap
  entry (REQ-2410, test_audit_failure_level.py), and makes a denial's wait for the request's
  remaining deadline and then raise; a failed insert is logged at error and retried until it lands;
- shutdown writes what is queued;
- every worker process has its own writer and all of them land rows in the one log.
"""

# Requirements: REQ-074, REQ-1386, REQ-1454, REQ-1882

from __future__ import annotations

import asyncio
import logging
import multiprocessing
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import pytest

from provisa.audit.writer import AuditQueueFull, AuditRecord, AuditWriter
from provisa.core import request_deadline
from provisa.encryption import NullEncryption
from tests.frozen_heap import heap_frozen_as_a_ready_worker_freezes_it

_DB = object()


def _record(
    n: int,
    *,
    db: object = _DB,
    meter_pool: object | None = None,
    hot_counts: object | None = None,
    route: str | None = None,
    status_code: Any = 200,  # Any: None stands for a status nobody worked out
    query_log: bool = True,
    kind: str = "query",
) -> AuditRecord:
    return AuditRecord(
        record_db=db,
        tenant_id="default",
        user_id="alice",
        role_id="analyst",
        query_text=f"SELECT {n}",
        language="sql",
        table_ids=(7,),
        source="pgwire",
        status_code=status_code,
        duration_ms=n,
        logged_at=datetime.now(timezone.utc),
        trace_id=None,
        encryption=NullEncryption(),
        meter_pool=meter_pool,
        meter_org="default",
        route=route,
        hot_counts=hot_counts,
        hot_scope="default:prod",
        model_stamp=1,
        model_env="prod",
        enforced={},
        route_reason=None,
        sources=(),
        data_age=None,
        region="default",
        time_travel=None,
        tables=[
            {"id": 7, "source_id": "sales-pg", "schema_name": "public", "table_name": "orders"}
        ],
        query_log=query_log,
        kind=kind,
    )


def _denial(n: int) -> AuditRecord:
    """A record that waits for room in a full queue: no level of REQ-2410 drops it."""
    return _record(n, status_code=403, kind="denial")


class _Store:
    """Stands in for the tenant database: records each INSERT (one list of rows per call)."""

    def __init__(self) -> None:
        self.calls: list[tuple[object, list[dict]]] = []
        self.gate = threading.Event()
        self.gate.set()
        self.entered = threading.Event()
        self.fail_next = 0
        self.thread_names: list[str] = []
        self.deadlines: list[object] = []

    async def insert(self, db: object, rows: list[dict]) -> None:
        self.entered.set()
        self.thread_names.append(threading.current_thread().name)
        self.deadlines.append(request_deadline.current())
        assert self.gate.wait(10), "test never released the insert"
        if self.fail_next:
            self.fail_next -= 1
            raise ConnectionError("store unreachable")
        self.calls.append((db, rows))

    def rows(self) -> list[dict]:
        return [row for _db, batch in self.calls for row in batch]


@pytest.fixture
def store():
    return _Store()


@pytest.fixture
def writer(store):
    w = AuditWriter(
        capacity=1000, batch_size=100, interval_s=0.05, retry_s=0.05, insert=store.insert
    ).start()
    yield w
    store.gate.set()
    w.close(5.0)


def test_the_request_does_not_wait_for_the_insert(writer, store):
    writer.enqueue(_record(0))  # the first record of a store starts its thread
    assert writer.flush(2.0)
    store.calls.clear()
    store.entered.clear()
    store.gate.clear()  # the INSERT cannot complete
    with heap_frozen_as_a_ready_worker_freezes_it():
        started = time.monotonic()
        writer.enqueue(_record(1))
        returned_in = time.monotonic() - started
    assert store.entered.wait(2), "the writer never attempted the insert"
    assert returned_in < 0.02
    assert writer.pending() == 1  # accepted, not yet written
    assert store.calls == []
    store.gate.set()
    assert writer.flush(2.0)
    assert [r["duration_ms"] for r in store.rows()] == [1]


def test_the_insert_runs_on_the_writer_thread_with_no_request_context(writer, store):
    with request_deadline.within(5.0) as asked:
        writer.enqueue(_record(1))
    assert writer.flush(2.0)
    assert store.thread_names == ["provisa-bg:audit-writer"]
    # Not the first caller's. The call's own time is no request's deadline (audit/store_call.py).
    assert asked is not None and store.deadlines == [None]


def test_records_land_in_a_batch_within_the_interval(writer, store):
    with heap_frozen_as_a_ready_worker_freezes_it():
        started = time.monotonic()
        for n in range(40):
            writer.enqueue(_record(n))
        assert writer.flush(2.0)
        elapsed = time.monotonic() - started
    assert [r["duration_ms"] for r in store.rows()] == list(range(40))  # each once, in order
    assert len(store.calls) <= 2  # one INSERT (two if the first record's window closed early)
    assert elapsed < 0.5


def test_a_batch_is_one_insert_per_tenant_database(writer, store):
    other = object()
    store.gate.clear()
    writer.enqueue(_record(0))
    assert store.entered.wait(2)  # the writer is busy: the next records gather behind it
    for n in range(1, 7):
        writer.enqueue(_record(n, db=other if n % 2 else _DB))
    store.gate.set()
    assert writer.flush(2.0)
    by_db = {id(db): [r["duration_ms"] for r in rows] for db, rows in store.calls[1:]}
    assert by_db == {id(other): [1, 3, 5], id(_DB): [2, 4, 6]}


def test_the_row_carries_the_statement_not_the_batch(writer, store):
    record = _record(3)
    writer.enqueue(record)
    assert writer.flush(2.0)
    (row,) = store.rows()
    assert row["logged_at"] == record.logged_at  # when the statement finished
    assert (row["tenant_id"], row["user_id"], row["role_id"]) == ("default", "alice", "analyst")
    assert (row["source"], row["status_code"], row["table_ids"]) == ("pgwire", 200, [7])
    assert row["query_text_enc"] == b"SELECT 3" and len(row["query_hash"]) == 64


def test_a_full_queue_makes_the_enqueue_wait_for_the_deadline_then_raise(store, deadline_clock):
    writer = AuditWriter(
        capacity=2, batch_size=1, interval_s=0.01, retry_s=0.01, insert=store.insert
    ).start()
    try:
        store.gate.clear()
        writer.enqueue(_record(0))
        assert store.entered.wait(2)  # record 0 is in the writer's hands, stuck
        writer.enqueue(_record(1))
        writer.enqueue(_record(2))  # the queue (capacity 2) is now full
        started = time.monotonic()
        with request_deadline.within(0.3):
            with pytest.raises(AuditQueueFull, match="audit queue full"):
                writer.enqueue(_denial(3))
        waited = time.monotonic() - started
        assert 0.25 <= waited < 1.0  # it waited for the request's budget, no longer
        assert writer.pending() == 3  # the refused record is not counted as accepted
        store.gate.set()
        assert writer.flush(2.0)
        # Nothing accepted was dropped to make room.
        assert [r["duration_ms"] for r in store.rows()] == [0, 1, 2]
    finally:
        store.gate.set()
        writer.close(5.0)


def test_a_waiting_enqueue_is_accepted_as_soon_as_there_is_room(store):
    writer = AuditWriter(
        capacity=1, batch_size=1, interval_s=0.01, retry_s=0.01, insert=store.insert
    ).start()
    try:
        store.gate.clear()
        writer.enqueue(_record(0))
        assert store.entered.wait(2)
        writer.enqueue(_record(1))  # queue full
        threading.Timer(0.1, store.gate.set).start()
        with request_deadline.within(5.0):
            writer.enqueue(_denial(2))  # waits ~0.1 s, then lands
        assert writer.flush(2.0)
        assert [r["duration_ms"] for r in store.rows()] == [0, 1, 2]
    finally:
        store.gate.set()
        writer.close(5.0)


def test_a_failed_insert_is_logged_at_error_and_retried_until_it_lands(writer, store, caplog):
    store.fail_next = 2
    with caplog.at_level(logging.ERROR, logger="provisa.audit.writer"):
        writer.enqueue(_record(1))
        writer.enqueue(_record(2))
        assert writer.flush(3.0)
    assert sorted(r["duration_ms"] for r in store.rows()) == [1, 2]  # each landed exactly once
    failures = [r for r in caplog.records if "audit batch insert failed" in r.getMessage()]
    assert len(failures) == 2 and all(r.levelno == logging.ERROR for r in failures)


# -- a record its store will never take -------------------------------------------------------------


def _not_null(*_args) -> Exception:
    from sqlalchemy.exc import IntegrityError

    return IntegrityError(
        "INSERT INTO query_audit_log",
        {},
        Exception(
            'null value in column "status_code" violates not-null constraint\n'
            "DETAIL:  Failing row contains (SELECT secret)."
        ),
    )


def _refusing(store: _Store):
    """``store.insert``, refusing as the database does any statement carrying a null status."""

    async def insert(db: object, rows: list[dict]) -> None:
        if any(row["status_code"] is None for row in rows):
            store.thread_names.append("refused")
            raise _not_null()
        await store.insert(db, rows)

    return insert


def _refusals(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "audit record refused" in r.getMessage()]


def test_a_record_the_store_refuses_is_named_and_the_rest_of_its_batch_lands(store, caplog):
    writer = AuditWriter(interval_s=0.05, retry_s=0.01, insert=_refusing(store)).start()
    try:
        with caplog.at_level(logging.ERROR, logger="provisa.audit.writer"):
            for n in range(9):
                writer.enqueue(_record(n, status_code=None if n == 4 else 200))
            assert writer.flush(3.0), writer.status()
            attempts = len(store.thread_names)
            time.sleep(0.1)
            assert len(store.thread_names) == attempts  # nothing is tried again
            writer.enqueue(_record(20))
            assert writer.flush(3.0), writer.status()
    finally:
        writer.close(5.0)
    assert [r["duration_ms"] for r in store.rows()] == [0, 1, 2, 3, 5, 6, 7, 8, 20]
    (said,) = _refusals(caplog)
    assert "alice" in said and "analyst" in said and "pgwire" in said and "status_code" in said
    assert "secret" not in said  # the store's copy of the row is not repeated in the log


def test_a_store_lost_while_a_refused_record_is_singled_out_lands_the_rest_once(store, caplog):
    calls = [0]
    refusing = _refusing(store)

    async def insert(db: object, rows: list[dict]) -> None:
        calls[0] += 1
        if calls[0] == 3:  # the whole batch, its first half, then the second half
            raise ConnectionError("store unreachable")
        await refusing(db, rows)

    writer = AuditWriter(interval_s=0.05, retry_s=0.01, insert=insert).start()
    try:
        with caplog.at_level(logging.ERROR, logger="provisa.audit.writer"):
            for n in range(4):
                writer.enqueue(_record(n, status_code=None if n == 3 else 200))
            assert writer.flush(3.0), writer.status()
    finally:
        writer.close(5.0)
    assert [r["duration_ms"] for r in store.rows()] == [0, 1, 2]
    assert len(_refusals(caplog)) == 1


def test_a_record_whose_row_cannot_be_made_is_named_and_the_rest_land(writer, store, caplog):
    import dataclasses

    with caplog.at_level(logging.ERROR, logger="provisa.audit.writer"):
        writer.enqueue(_record(1))
        writer.enqueue(dataclasses.replace(_record(2), table_ids=(8,)))  # not in the model
        writer.enqueue(_record(3))
        assert writer.flush(3.0), writer.status()
    assert [r["duration_ms"] for r in store.rows()] == [1, 3]
    (said,) = _refusals(caplog)
    assert "table id(s) 8" in said


def test_a_refused_record_is_still_metered(store, caplog):
    metered: list[str] = []

    async def meter(_pool: object, org_id: str) -> None:
        metered.append(org_id)

    async def no_commit(*_args) -> None:
        return None

    async def stage(*_args) -> str:
        return "production"

    writer = AuditWriter(
        interval_s=0.01,
        retry_s=0.01,
        insert=_refusing(store),
        meter=meter,
        deployed_commit=no_commit,
        env_stage=stage,
    ).start()
    try:
        writer.enqueue(_record(1, meter_pool=object(), status_code=None))
        assert writer.flush(3.0), writer.status()
    finally:
        writer.close(5.0)
    assert metered == ["default"]


def test_a_meter_its_store_refuses_is_named_and_not_tried_again(store, caplog):
    asked: list[str] = []

    async def meter(_pool: object, org_id: str) -> None:
        asked.append(org_id)
        raise _not_null()

    async def no_commit(*_args) -> None:
        return None

    async def stage(*_args) -> str:
        return "production"

    writer = AuditWriter(
        interval_s=0.01,
        retry_s=0.01,
        insert=store.insert,
        meter=meter,
        deployed_commit=no_commit,
        env_stage=stage,
    ).start()
    try:
        with caplog.at_level(logging.ERROR, logger="provisa.audit.writer"):
            writer.enqueue(_record(1, meter_pool=object()))
            assert writer.flush(3.0), writer.status()
    finally:
        writer.close(5.0)
    assert asked == ["default"]
    assert any("metering refused for org default" in r.getMessage() for r in caplog.records)


def test_a_record_whose_grants_cannot_be_read_does_not_stop_the_writer(writer, store, caplog):
    import dataclasses

    def unreadable() -> tuple[str, ...]:
        raise KeyError("orders")

    with caplog.at_level(logging.ERROR, logger="provisa.audit.writer"):
        writer.enqueue(dataclasses.replace(_record(1), usage_db=object(), used_roles=unreadable))
        assert writer.flush(3.0), writer.status()
        writer.enqueue(_record(2))
        assert writer.flush(3.0), writer.status()
    assert [r["duration_ms"] for r in store.rows()] == [1, 2]
    assert any("role grants used not known" in r.getMessage() for r in caplog.records)


def test_the_real_log_refuses_a_record_with_no_status_and_takes_the_others(control_plane, caplog):
    writer = AuditWriter(interval_s=0.05, retry_s=0.05).start()
    db = control_plane.org()
    try:
        with caplog.at_level(logging.ERROR, logger="provisa.audit.writer"):
            for n in range(5):
                writer.enqueue(_record(n, db=db, status_code=None if n == 2 else 200))
            assert writer.flush(10.0), writer.status()
    finally:
        writer.close(5.0)
    assert _logged(db, "duration_ms") == [(0,), (1,), (3,), (4,)]
    (said,) = _refusals(caplog)
    assert "status_code" in said


def test_flush_does_not_report_success_while_an_insert_keeps_failing(writer, store):
    store.fail_next = 10_000
    writer.enqueue(_record(1))
    assert writer.flush(0.3) is False
    assert writer.pending() == 1
    store.fail_next = 0
    assert writer.flush(2.0)


def test_a_failed_meter_is_retried_without_inserting_the_row_again(store):
    metered: list[str] = []
    fail = [1]

    async def meter(pool: object, org_id: str) -> None:
        if fail[0]:
            fail[0] -= 1
            raise ConnectionError("control plane unreachable")
        metered.append(org_id)

    async def no_commit(pool: object, org_id: str, env: str, stamp: int) -> None:
        return None  # no environment position: the row names no model commit

    async def stage(pool: object, org_id: str, env: str) -> str:
        return "production"

    writer = AuditWriter(
        interval_s=0.01,
        retry_s=0.01,
        insert=store.insert,
        meter=meter,
        deployed_commit=no_commit,
        env_stage=stage,
    ).start()
    try:
        writer.enqueue(_record(1, meter_pool=object()))
        assert writer.flush(2.0)
        assert [r["duration_ms"] for r in store.rows()] == [1]
        assert metered == ["default"]
    finally:
        writer.close(5.0)


# -- Hot counts (REQ-826): counted where the audit row is written, after it has landed -------------


class _Counts:
    """Stands in for the count store: records each batch it is handed."""

    def __init__(self, *, fail: Exception | None = None) -> None:
        self.added: list[tuple[dict, int]] = []
        self.fail = fail

    def add(self, hits: dict, interval: int) -> None:
        if self.fail is not None:
            raise self.fail
        self.added.append((dict(hits), interval))


def _counting_writer(store, **kw) -> AuditWriter:
    return AuditWriter(
        capacity=1000, batch_size=100, interval_s=0.05, retry_s=0.05, insert=store.insert, **kw
    ).start()


def test_a_landed_batch_is_counted_once_per_table_after_its_rows_are_inserted(store, monkeypatch):
    monkeypatch.setattr("provisa.core.settings_registry.value", lambda key: 60)
    counts = _Counts()
    order: list[str] = []
    insert = store.insert

    async def _insert(db, rows):
        await insert(db, rows)
        order.append("insert")

    add = counts.add
    counts.add = lambda hits, interval: (order.append("count"), add(hits, interval))[1]
    w = AuditWriter(
        capacity=1000, batch_size=100, interval_s=0.05, retry_s=0.05, insert=_insert
    ).start()
    try:
        for n in range(3):
            w.enqueue(_record(n, hot_counts=counts, route="engine"))
        w.enqueue(_record(9, hot_counts=counts, route="cache"))  # reached no data
        w.enqueue(_record(10, hot_counts=counts, route=None, status_code=403))  # refused
        assert w.flush(5.0)
    finally:
        w.close(5.0)
    assert len(store.rows()) == 5  # every statement is audited
    assert sum(hits[("default:prod", 7)] for hits, _ in counts.added if hits) == 3
    assert {interval for _hits, interval in counts.added} == {60}
    assert order[0] == "insert", "a batch was counted before its audit rows had landed"


def test_a_batch_whose_insert_failed_is_not_counted_until_it_lands(store, monkeypatch):
    monkeypatch.setattr("provisa.core.settings_registry.value", lambda key: 60)
    counts = _Counts()
    store.fail_next = 2
    w = _counting_writer(store)
    try:
        w.enqueue(_record(1, hot_counts=counts, route="direct"))
        assert w.flush(5.0)
    finally:
        w.close(5.0)
    assert [hits for hits, _ in counts.added] == [{("default:prod", 7): 1}]


def test_a_count_store_failure_loses_no_audit_row_and_is_logged(store, monkeypatch, caplog):
    """REQ-826 / REQ-1920: the count is derived state; the audit row is the record."""
    from redis.exceptions import ConnectionError as RedisConnectionError

    monkeypatch.setattr("provisa.core.settings_registry.value", lambda key: 60)
    counts = _Counts(fail=RedisConnectionError("redis unreachable"))
    w = _counting_writer(store)
    try:
        with caplog.at_level("ERROR", logger="provisa.audit.writer"):
            w.enqueue(_record(1, hot_counts=counts, route="engine"))
            w.enqueue(_record(2, hot_counts=counts, route="engine"))
            assert w.flush(5.0), "the writer held the batch for a count it could not record"
    finally:
        w.close(5.0)
    assert len(store.rows()) == 2
    assert w.pending() == 0 and w.last_error is None
    assert any(
        "Hot count not recorded for a batch of" in r.getMessage() and r.exc_info
        for r in caplog.records
    )


def test_a_record_with_no_count_store_is_not_counted(store, monkeypatch):
    monkeypatch.setattr("provisa.core.settings_registry.value", lambda key: 60)
    w = _counting_writer(store)
    try:
        w.enqueue(_record(1, route="engine"))
        assert w.flush(5.0)
    finally:
        w.close(5.0)
    assert len(store.rows()) == 1


def test_shutdown_writes_what_is_queued(store):
    writer = AuditWriter(batch_size=10, interval_s=5.0, retry_s=0.05, insert=store.insert).start()
    store.gate.clear()
    writer.enqueue(_record(0))
    assert store.entered.wait(10)  # the writer is mid-insert; 25 more queue behind it
    for n in range(1, 26):
        writer.enqueue(_record(n))
    threading.Timer(0.05, store.gate.set).start()
    writer.close(5.0)
    assert [r["duration_ms"] for r in store.rows()] == list(range(26))
    with pytest.raises(RuntimeError, match="not running"):
        writer.enqueue(_record(99))  # a writer that was shut down accepts nothing


def test_a_request_never_starts_the_writer():
    """The writer is started at application startup. An enqueue with no writer running raises —
    it does not start one from the request's thread."""
    writer = AuditWriter(insert=_Store().insert)
    before = {t.name for t in threading.enumerate()}
    with pytest.raises(RuntimeError, match="not running"):
        writer.enqueue(_record(1))
    assert {t.name for t in threading.enumerate()} == before
    assert writer.pending() == 0


def test_the_process_writer_must_be_started_before_it_accepts_a_record():
    from provisa.audit import writer as writer_mod

    assert writer_mod.shutdown_audit_writer(1.0) == 0
    try:
        assert not writer_mod.audit_writer_running()
        with pytest.raises(RuntimeError, match="application startup"):
            writer_mod.audit_writer()
    finally:
        started = writer_mod.start_audit_writer()
    assert writer_mod.start_audit_writer() is started  # idempotent
    assert writer_mod.audit_writer() is started


def test_shutdown_gives_up_on_a_store_that_is_gone_within_its_budget(store, caplog):
    """A writer being shut down retries a failing insert only for the shutdown budget, then
    reports the unwritten count and stops: its thread ends, nothing keeps retrying."""
    writer = AuditWriter(interval_s=0.01, retry_s=0.05, insert=store.insert).start()
    store.fail_next = 10_000_000  # the database is gone for good
    for n in range(3):
        writer.enqueue(_record(n))
    time.sleep(0.1)
    started = time.monotonic()
    with caplog.at_level(logging.ERROR, logger="provisa.audit.writer"):
        unwritten = writer.close(0.5)
    assert unwritten == 3
    assert time.monotonic() - started < 3.0
    assert any("3 record(s) unwritten" in r.getMessage() for r in caplog.records)
    assert writer.store(_DB)._thread.done()  # noqa: SLF001 - the thread ended
    attempts = len(store.thread_names)
    time.sleep(0.3)
    assert len(store.thread_names) == attempts  # and no insert is attempted after it


def test_the_application_lifespan_starts_and_stops_the_writer():
    import inspect

    import provisa.api.app as app_mod

    source = inspect.getsource(app_mod.lifespan)
    assert source.index("start_audit_writer()") < source.index("yield")
    assert source.index("yield") < source.index("shutdown_audit_writer")


def test_shutdown_reports_records_it_could_not_write(store, caplog):
    writer = AuditWriter(interval_s=0.01, retry_s=0.01, insert=store.insert).start()
    store.fail_next = 10_000
    writer.enqueue(_record(1))
    time.sleep(0.1)
    with caplog.at_level(logging.ERROR, logger="provisa.audit.writer"):
        writer.close(5.0)
    assert any("1 record(s) unwritten" in r.getMessage() for r in caplog.records)


# ------------------------------------------------------------------ against a real store


def test_hot_counts_straddle_bucket_boundary_gives_fractional_not_exact_count():
    """Regression: HotCounts without a fixed clock can return values < 1.0 when
    add() and counts() use different time buckets (bucket = int(t // interval)).

    This is the root cause of the non-deterministic failure in
    test_write_audit_lands_one_row_in_the_tenant_database: the writer thread calls
    add() using r.time(), and the test thread calls counts() with a later r.time().
    When those two calls straddle a 60-second boundary the carried fraction is
    1 - ε/interval rather than 1.0, so the assertion == {7: 1.0, 9: 1.0, ...} fails.
    """
    from provisa.federation.replica_hot import HotCounts

    interval = 60
    k = 150_001  # arbitrary bucket; boundary is at k * interval seconds
    boundary = k * interval

    t: list[float] = [boundary - 0.001]  # just before the boundary → bucket k-1
    counts = HotCounts(None, clock=lambda: t[0])

    counts.add({("seam-scope:prod", 7): 1, ("seam-scope:prod", 9): 1}, interval)
    t[0] = boundary + 0.001  # advance past the boundary → bucket k

    result = counts.counts("seam-scope:prod", [7, 9, 11], interval)

    # Both keys were written in bucket k-1 and are now read in bucket k as
    # "previous bucket" hits: value = carried * 1 where carried < 1.0.
    expected_carried = 1.0 - 0.001 / interval  # ≈ 0.9999833
    assert result[7] < 1.0, "boundary did not cause fractional value for table 7"
    assert result[9] < 1.0, "boundary did not cause fractional value for table 9"
    assert abs(result[7] - expected_carried) < 1e-9
    assert abs(result[9] - expected_carried) < 1e-9
    assert result[11] == 0.0


def _logged(db, *columns: str) -> list[tuple]:
    from sqlalchemy import select

    from provisa.core.schema_org import query_audit_log as log

    with db.engine.connect() as conn:
        rows = conn.execute(select(*(log.c[c] for c in columns)).order_by(log.c.id)).fetchall()
    return [tuple(row) for row in rows]


def test_write_audit_lands_one_row_in_the_tenant_database(
    control_plane, monkeypatch, caplog, bind_org
):
    """The whole seam: write_audit returns, the writer inserts through the real Database."""
    from types import SimpleNamespace

    from provisa.audit.pipeline import PendingAudit, write_audit
    from provisa.audit.writer import audit_writer, audit_writer_status, flush_audit

    from provisa.federation.replica_hot import HotCounts

    record_db = control_plane.org()

    org = f"audit-seam-{uuid.uuid4().hex}"
    bind_org(org)  # the statement's org, bound as its surface binds it (REQ-1266)
    # Pin the clock to a fixed value far from any 60-second boundary (bucket =
    # int(t // 60) = 150_000). Without this, add() on the writer thread and
    # counts() on the test thread can straddle a boundary and return < 1.0.
    counts = HotCounts(None, clock=lambda: 9_000_000.0)
    state = SimpleNamespace(
        record_db=record_db,
        model_db=record_db,  # REQ-2077: the org's grants, marked used
        org_id=org,
        admin_db=None,
        hot_counts=counts,
        tables=[
            {"id": 7, "source_id": "sales-pg", "schema_name": "public", "table_name": "orders"},
            {"id": 9, "source_id": "sales-pg", "schema_name": "public", "table_name": "customers"},
        ],
    )
    monkeypatch.setattr("provisa.encryption.runtime.encryption_service", NullEncryption)
    monkeypatch.setattr("provisa.core.settings_registry.value", lambda key: 60)
    # Started now, on the monotonic clock the duration is measured with: a start of 0.0 made the
    # duration the machine's uptime, past the INTEGER column after about 25 days up.
    pending = PendingAudit(
        "alice",
        "graphql",
        "analyst",
        "{ orders { id } }",
        [7, 9],
        time.monotonic(),
        1,
        {},
        language="graphql",
    )
    with caplog.at_level(logging.DEBUG, logger="provisa.audit"):
        asyncio.run(write_audit(pending, 200, state, route="engine"))
        flushed = flush_audit(5.0)
    # When it does not flush: the writer's own account, whether its thread is alive, and every
    # line it logged while this record was in its hands.
    assert flushed, (
        f"{audit_writer_status()}; writer running={audit_writer().running()}; "
        f"log={[f'{r.levelname} {r.name}: {r.getMessage()}' for r in caplog.records]}"
    )
    columns = ("tenant_id", "user_id", "role_id", "table_ids", "source", "status_code")
    assert _logged(record_db, *columns) == [(org, "alice", "analyst", [7, 9], "graphql", 200)]
    # REQ-826: and each table the statement read is counted once, in this org environment.
    assert counts.counts(f"{org}:prod", [7, 9, 11], 60) == {7: 1.0, 9: 1.0, 11: 0.0}


def test_a_logged_query_names_its_tables_as_they_were_when_it_ran(
    control_plane, monkeypatch, bind_org
):
    """The row carries each table's id and its qualified name (source.schema.table), in the same
    order; the names are the model's when the statement ran, so a table renamed before the
    writer gets to the row still reads as what was accessed."""
    from types import SimpleNamespace

    from provisa.audit.pipeline import PendingAudit, write_audit
    from provisa.audit.writer import flush_audit

    record_db = control_plane.org()
    org = f"audit-names-{uuid.uuid4().hex}"
    bind_org(org)
    state = SimpleNamespace(
        record_db=record_db,
        model_db=record_db,  # REQ-2077: the org's grants, marked used
        org_id=org,
        admin_db=None,
        hot_counts=None,
        tables=[
            {"id": 7, "source_id": "sales-pg", "schema_name": "public", "table_name": "orders"},
            {"id": 9, "source_id": "sales-pg", "schema_name": "public", "table_name": "customers"},
        ],
    )
    monkeypatch.setattr("provisa.encryption.runtime.encryption_service", NullEncryption)
    pending = PendingAudit(
        "alice",
        "graphql",
        "analyst",
        "{ c { id } o { id } }",
        [9, 7],
        time.monotonic(),
        1,
        {},
        language="graphql",
    )
    asyncio.run(write_audit(pending, 200, state, route="engine"))
    # The model changes (a rebuild publishes new tables) before the row is written.
    state.tables = [
        {"id": 7, "source_id": "sales-pg", "schema_name": "public", "table_name": "orders_v2"}
    ]
    assert flush_audit(5.0)
    ((ids, names),) = _logged(record_db, "table_ids", "table_names")
    assert ids == [9, 7]
    assert names == ["sales-pg.public.customers", "sales-pg.public.orders"]


def test_a_table_id_the_model_does_not_hold_is_refused_not_left_unnamed():
    from provisa.audit.query_log import qualified_table_names

    tables = [{"id": 7, "source_id": "s", "schema_name": "p", "table_name": "orders"}]
    assert qualified_table_names([7], tables) == ["s.p.orders"]
    with pytest.raises(ValueError, match="table id"):
        qualified_table_names([7, 99], tables)


def _worker(url: str, worker: int, count: int) -> None:
    """One worker process: its own writer, its own records, a clean shutdown -- on its own pool
    to the org's control plane at ``url``."""
    from provisa.core.database import Database, create_engine_from_url
    from provisa.core.environments import org_schema

    schema = org_schema("default")
    engine = create_engine_from_url(f"{url}?options=-csearch_path%3D{schema}")
    db = Database(engine, "audit-worker", search_path=schema)
    writer = AuditWriter(interval_s=0.01, retry_s=0.05).start()
    for n in range(count):
        writer.enqueue(
            AuditRecord(
                record_db=db,
                tenant_id="default",
                user_id=f"worker-{worker}",
                role_id="analyst",
                query_text=f"SELECT {n}",
                language="sql",
                table_ids=(),
                source="pgwire",
                status_code=200,
                duration_ms=n,
                logged_at=datetime.now(timezone.utc),
                trace_id=None,
                encryption=NullEncryption(),
                model_stamp=1,
                model_env="prod",
                enforced={},
                route_reason=None,
                sources=(),
                data_age=None,
                region="default",
                time_travel=None,
                tables=[],
                query_log=True,
            )
        )
    writer.close(20.0)
    engine.dispose()


def test_every_worker_process_lands_its_own_records_in_the_one_log(control_plane):
    ctx = multiprocessing.get_context("spawn")
    workers = [ctx.Process(target=_worker, args=(control_plane.url, w, 60)) for w in range(3)]
    for proc in workers:
        proc.start()
    for proc in workers:
        proc.join(60)
        assert proc.exitcode == 0
    users = [user for (user,) in _logged(control_plane.org(), "user_id")]
    assert {u: users.count(u) for u in set(users)} == {
        "worker-0": 60,
        "worker-1": 60,
        "worker-2": 60,
    }


def test_a_writer_whose_thread_was_stopped_from_outside_accepts_nothing(store):
    """Background shutdown (provisa.core.connection_loop.shutdown_background) cancels every
    long-lived thread, the writer's included. A writer whose thread has ended must refuse a
    record — accepting it would queue it for a thread that will never read it."""
    writer = AuditWriter(interval_s=0.01, retry_s=0.01, insert=store.insert).start()
    writer.enqueue(_record(1))
    assert writer.flush(2.0)
    thread = writer.store(_DB)._thread  # noqa: SLF001
    assert thread is not None
    thread.cancel()  # what shutdown_background does to it
    assert thread.join(5.0)
    assert not writer.running()
    with pytest.raises(RuntimeError, match="not running"):
        writer.enqueue(_record(2))
    assert writer.pending() == 0
    assert "stopped" in writer.store(_DB).status()


def test_an_idle_writer_stops_at_once_after_the_process_clock_was_set_ahead_and_back(
    store, monkeypatch
):
    """A test that replaced ``time.monotonic`` for the process moved the idle writer's clock too.
    Its wait, begun on a clock ahead of the real one, ended only when the real one caught up, and
    a background shutdown waited its whole bound for a thread that did not see its cancel."""
    writer = AuditWriter(insert=store.insert).start()
    thread = writer.store(_DB)._thread  # noqa: SLF001
    assert thread is not None
    real = time.monotonic
    with monkeypatch.context() as ahead:
        ahead.setattr(time, "monotonic", lambda: real() + 3600)
        time.sleep(1.2)  # some of the writer's waits begin on it
    thread.cancel()  # what shutdown_background does to it
    stopped = thread.join(5.0)
    writer.close(1.0)  # ends it either way
    assert stopped, "the idle writer did not see its cancel"


def test_start_replaces_a_process_writer_whose_thread_has_ended():
    from provisa.audit import writer as writer_mod
    from provisa.core.connection_loop import shutdown_background

    first = writer_mod.start_audit_writer()
    shutdown_background(timeout=5.0)  # stops every long-lived thread in the process
    assert not first.running()
    second = writer_mod.start_audit_writer()
    assert second is not first and second.running()
    assert writer_mod.audit_writer() is second


def test_the_role_grants_a_served_statement_used_are_recorded_once_a_day(store):  # REQ-2077
    import dataclasses

    marked: list[tuple[object, str, list[str]]] = []

    async def mark_used(db, user_id, role_ids):
        marked.append((db, user_id, sorted(role_ids)))

    usage_db = object()
    w = AuditWriter(
        capacity=100,
        batch_size=100,
        interval_s=0.05,
        retry_s=0.05,
        insert=store.insert,
        mark_used=mark_used,
    ).start()
    try:

        def used(n: int, roles: tuple[str, ...], status: int = 200) -> AuditRecord:
            return dataclasses.replace(
                _record(n, status_code=status), usage_db=usage_db, used_roles=lambda: roles
            )

        w.enqueue(used(1, ("analyst", "auditor")))
        w.enqueue(used(2, ("analyst",)))
        w.enqueue(used(3, ("steward",), status=403))  # refused: it used nothing
        assert w.flush(2.0)
        w.enqueue(used(4, ("analyst", "auditor")))  # already recorded today
        assert w.flush(2.0)
    finally:
        w.close(5.0)
    assert marked == [(usage_db, "alice", ["analyst", "auditor"])]


def test_the_writer_s_own_work_exports_no_trace(store, monkeypatch):
    """REQ-1910: the writer's inserts and Hot counts follow requests already answered; traced,
    each became a root of its own in whichever request's window it ran, so it is not traced."""
    from opentelemetry.instrumentation.utils import is_instrumentation_enabled

    monkeypatch.setattr("provisa.core.settings_registry.value", lambda key: 60)
    counts = _Counts()
    seen: list[bool] = []
    insert = store.insert

    async def _insert(db, rows):
        seen.append(is_instrumentation_enabled())
        await insert(db, rows)

    add = counts.add
    counts.add = lambda hits, interval: (
        seen.append(is_instrumentation_enabled()),
        add(hits, interval),
    )[1]
    w = AuditWriter(
        capacity=1000, batch_size=100, interval_s=0.05, retry_s=0.05, insert=_insert
    ).start()
    try:
        w.enqueue(_record(1, hot_counts=counts, route="engine"))
        assert w.flush(5.0)
    finally:
        w.close(5.0)
    assert seen and not any(seen), seen
