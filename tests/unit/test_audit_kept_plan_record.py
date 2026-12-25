# Copyright (c) 2026 Kenneth Stott
# Canary: 7b0c2f6e-91d4-4a58-8e3f-c4d6a1f05b27
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The queue makes the record of a kept plan's request, its constant part and the request's event,
in compiled code (REQ-2403, REQ-2442).

``dataclasses.replace`` made it, on the writer's thread and with the GIL held: 18 µs of CPU a record
on a Linux server, the dearest thing the writer did for one record. The CPU is compared with
``dataclasses.replace``'s beside it in one process, round by round, so a host's speed is no part of
the bound. The record stays what it was.
"""

# Requirements: REQ-1386, REQ-2403, REQ-2442

from __future__ import annotations

import dataclasses
import json
import statistics
import time
from collections.abc import Callable
from datetime import UTC, datetime

from provisa._encoders.audit import Event, Limits, Queue
from provisa.audit.writer import AuditRecord
from tests.unit.test_audit_writer_batch_cost import _record

RECORDS, ROUNDS = 500, 21
ENDED = datetime(2026, 12, 24, 10, 30, 1, 250, tzinfo=UTC)

#: Of the CPU ``dataclasses.replace`` takes for the same record, enqueue and drain included: 1.16
#: when the queue called it, 0.18 since (Apple silicon; the same 0.18 on a Linux server).
JOINED_SHARE = 0.5


def _event(**over) -> Event:
    given = {
        "user_id": "alice",
        "status_code": 200,
        "duration_ms": 4,
        "logged_at": ENDED,
        "trace_id": "0" * 32,
        "row_count": 3,
    }
    return Event(**{**given, **over})


def _open_queue() -> Queue:
    queue = Queue(Limits(capacity=1000, batch=1000, batch_wait_s=0.0, no_deadline_wait_s=1.0))
    assert queue.open()
    return queue


def _drained(constant: AuditRecord, event: Event) -> AuditRecord:
    queue = _open_queue()
    assert queue.try_enqueue(constant, event)
    [record] = queue.drain(1000, 0.0)
    return record


def _share(ours: Callable[[], object], python: Callable[[], object]) -> float:
    """The median, over the rounds, of ``ours``' CPU as a share of ``python``'s beside it."""

    def cpu(work: Callable[[], object]) -> float:
        began = time.thread_time()
        work()
        return time.thread_time() - began

    ours(), python()
    return statistics.median(cpu(ours) / cpu(python) for _ in range(ROUNDS))


def test_a_kept_plans_record_is_made_for_a_share_of_what_replacing_its_fields_costs():
    constant, event, queue = _record(1, object(), object()), _event(), _open_queue()

    def drained() -> None:
        for _ in range(RECORDS):
            queue.try_enqueue(constant, event)
        assert len(queue.drain(RECORDS, 0.0)) == RECORDS

    def replaced() -> None:
        for _ in range(RECORDS):
            dataclasses.replace(
                constant,
                user_id="alice",
                status_code=200,
                duration_ms=4,
                logged_at=ENDED,
                trace_id="0" * 32,
                row_count=3,
            )

    share = _share(drained, replaced)
    print(f"a kept plan's record: {share:.2f} of dataclasses.replace")
    assert share < JOINED_SHARE


def test_a_kept_plans_record_is_the_one_replacing_its_fields_makes():
    constant = _record(1, object(), object())
    given = {
        "user_id": "alice",
        "status_code": 500,
        "duration_ms": 4,
        "logged_at": ENDED,
        "trace_id": None,
        "row_count": None,
    }
    before = dict(vars(constant))

    record = _drained(constant, _event(**given))
    assert type(record) is AuditRecord
    assert vars(record) == vars(dataclasses.replace(constant, **given))
    assert _drained(constant, _event(region="eu")).region == "eu"
    # The constant part is every request's of its plan: no event is written into it.
    assert vars(constant) == before


def test_a_cached_answers_record_says_how_old_its_rows_are():
    reads = [{"region": "eu", "replicas": [], "views": [], "in_memory": []}]
    record = _drained(
        _record(1, object(), object()), _event(cache_age=7, cache_reads=json.dumps(reads))
    )
    assert record.data_age == {"cache_age_seconds": 7, "cached_region": "eu"}
