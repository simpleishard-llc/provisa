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
import contextvars
import dataclasses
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
from tests.unit.test_audit_writer import _denial, _record, _Store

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

    small._insert_gaps = failing  # noqa: SLF001
    store.gate.set()
    _until(lambda: small.records_missing == 0)
    assert [row["missing"] for row in gaps.rows] == [1]


def test_a_denial_and_an_admins_statement_are_not_dropped(small, store):
    _fill(small, store)
    for record in (_denial(3), _record(4, kind="admin")):
        with request_deadline.within(0.2), pytest.raises(AuditQueueFull):
            small.enqueue(record)
    assert small.records_missing == 0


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

    small._queue = Queue(small._queue)  # noqa: SLF001
    small.enqueue(_record(1))
    _until(lambda: gaps.rows)
    assert [row["missing"] for row in gaps.rows] == [5]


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


@pytest.fixture
def lane(starts, monkeypatch):
    lane = StartLane(insert=starts.insert, commit_s=0.3, probe_s=0.2).start()
    monkeypatch.setattr(start_mod, "_lane", lane)
    yield lane
    starts.gate.set()
    starts.hang = False
    lane.close(5.0)


@pytest.fixture
def guaranteed(monkeypatch):
    from provisa.encryption import NullEncryption

    monkeypatch.setenv("PROVISA_AUDIT_FAILURE_LEVEL", "guaranteed")
    monkeypatch.setattr("provisa.encryption.runtime.encryption_service", NullEncryption)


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


def test_requests_that_wait_together_share_a_commit(guaranteed, lane, starts, state):
    starts.gate.clear()
    first = _asking(lambda: commit_start(_begin(state)))
    first.start()
    assert starts.entered.wait(2)
    others = [_asking(lambda: commit_start(_begin(state))) for _ in range(30)]
    for thread in others:
        thread.start()
    _until(lambda: lane._waiting.qsize() == 30)  # noqa: SLF001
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
    plan = SimpleNamespace(audit=SimpleNamespace(start=object() if started else None), scratch=[])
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
