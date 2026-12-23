# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0c8a61-3e7b-4f29-9b14-6a2f7c1e8d35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The audit row's INSERT, taken off the request path (REQ-074/REQ-1386).

A request thread that finishes a governed statement ENQUEUES its finished audit record and
returns; one writer thread per process inserts the queued records in batches. The request no
longer pays the control-plane round trips (checkout, INSERT, COMMIT) for a row it never reads.

The queue between them is the compiled ``provisa._encoders.audit.Queue`` (REQ-2404): accepting a
record and gathering a batch need no GIL, so the writer's thread runs Python once a batch.

No record is lost quietly:

- the queue is bounded. What a full queue does with a record is the record's own
  (:attr:`AuditRecord.waits`, REQ-2410). A statement's record in the query audit log never holds
  its request: it is dropped, counted, and the log holds a gap entry for the period once the store
  is back (:mod:`provisa.audit.gaps`). At Guaranteed the statement's start is committed already
  (:mod:`provisa.audit.start`), and dropping its outcome leaves it "outcome unknown". A denial,
  with or without a start, and an admin's engine SQL WAIT, for the request's remaining deadline,
  and then raise :class:`AuditQueueFull`.
- the queue is open only while the writer's thread reads it: a record is either accepted before
  the writer's last look at the queue, and written, or refused.
- a batch whose insert fails is logged at error and retried until it lands; while it is held the
  writer takes no more than a batch's worth of further records, so a store that stays down fills
  the queue.
- metering and the grants a statement used are kept as counts, whatever became of its row, and
  tried again by themselves: a failure to save them stops neither a request nor the log's rows.
- a record its store will never take (a value a column refuses, a table the model does not hold)
  is singled out of its batch, logged at error by name with the reason, and not tried again: the
  rest of the batch lands, and neither it nor the queue waits on that record.
- shutdown (and a worker's exit, which runs the same lifespan shutdown) writes whatever is queued
  before the control-plane pools close. A failing insert is retried only for the shutdown budget;
  records still unwritten then are logged at error with their count and the writer stops — it
  does not outlive its application retrying a store that is gone. What the log then lacks, dropped
  or unwritten, is kept in this node's data folder and entered as a gap by the next process
  (:mod:`provisa.audit.gap_files`).

The writer's lifetime is the application's: ``start_audit_writer`` at startup (the lifespan),
``shutdown_audit_writer`` at shutdown. A request only enqueues; it never starts the writer, and an
enqueue with no writer running raises.

Durability: a record is in memory from the enqueue until its batch commits, so a hard crash
(SIGKILL, power loss) loses the records enqueued within the last batch window — at most
``batch_size`` per window while the writer keeps up, and never more than the queue's capacity --
and with them the count of what was dropped and not yet in a gap entry.

Each worker process has its own queue and writer; rows from every worker land in the same
``query_audit_log``, each stamped with the time its statement finished, not the time of its batch.
"""

# Requirements: REQ-074, REQ-689, REQ-1386, REQ-1454, REQ-1882, REQ-2404, REQ-2410

from __future__ import annotations

import asyncio
import atexit
import contextlib
import contextvars
import hashlib
import json
import logging
import os
import threading
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import DataError, DBAPIError, IntegrityError

from provisa._encoders.audit import (  # pyright: ignore[reportMissingModuleSource]
    AuditQueueFull as AuditQueueFull,
    Event,
    Limits,
    Queue,
)
from provisa.audit.gaps import Drops
from provisa.core import request_deadline

if TYPE_CHECKING:
    from provisa.audit.gap_files import GapFiles
    from provisa.core.connection_loop import LongLived
    from provisa.encryption import EncryptionService
    from provisa.security.redaction import StatementLanguage

log = logging.getLogger(__name__)

#: The records the current request has enqueued, when something keeps the request's read for a
#: compiled adapter (provisa/api/http_graphql.py): what a later request of it is recorded with.
request_records: contextvars.ContextVar["list[AuditRecord] | None"] = contextvars.ContextVar(
    "provisa_request_records", default=None
)

# Records the queue holds before an enqueue has to wait.
QUEUE_CAPACITY = 10_000
# Records one INSERT carries. A batch costs the writer a read of its environment row and one
# INSERT, and under load each of their round trips waits for the GIL the request threads hold: a
# batch took 164 ms of wall time against 9 ms of the writer's CPU (the competitor rerun's observed
# stage, reproduced 2026-12-18). At 500 records a batch that capped the writer near 2,900 records
# a second, and a 64-client step left a worker 8,128 records behind for the next step to pay for.
# Half the queue a batch: a full queue lands in two batches, so a backlog is taken in a few round
# trips and the writer keeps up (REQ-2403, REQ-2404). The batch window still closes after
# ``BATCH_INTERVAL_S``, so a writer that keeps up writes small batches.
BATCH_SIZE = 5_000
# How long the writer gathers a batch after its first record arrives: the longest a record waits
# in memory while the writer is keeping up.
BATCH_INTERVAL_S = 0.05
# Pause before a failed batch is tried again.
RETRY_INTERVAL_S = 1.0
# The enqueue's wait on a full queue when the caller has no request deadline bound (a denial
# written by a scheduled job): the deployment's control-plane pool wait, the same bound an
# unbudgeted synchronous INSERT waited for a connection.
_NO_DEADLINE_WAIT_S = 30.0
# How often a writer with nothing to write looks whether its thread has been cancelled, and for
# records it was not woken for.
_STOP_POLL_S = 0.05
# Statements metered in one pass of the writer: each is a round trip, and a store that was away for
# long leaves many. The log's rows are not held up behind them.
_METERED_A_PASS = 2_000
# One call of the writer to a store has no bound of its own while the writer runs: this only keeps
# it where a shutdown can end it (AuditWriter.close).
_CALL_S = 86_400.0
# What a writer told to stop gives its last attempt, its budget being spent already.
_LAST_TRY_S = 1.0
# How long a stop lets a call to a store go on that was under way: a process has often 10 seconds to
# stop in, and what the log lacks is to be kept well within them.
_CALL_AT_STOP_S = 2.0


class RecordRefused(Exception):
    """A record no row can be made of, whenever it is tried: what it says of itself is wrong."""


def store_refuses(exc: BaseException) -> bool:
    """Whether ``exc`` is the store refusing a value, not the store failing: the same write is
    refused the same way however often it is tried. TypeError: a value that has no JSON form."""
    return isinstance(exc, (RecordRefused, IntegrityError, DataError, TypeError))


def refusal(exc: BaseException) -> str:
    """Why a write was refused, on one line. The driver's further lines repeat the row itself, and
    SQLAlchemy's message its parameters: neither belongs in a log."""
    cause = exc.orig if isinstance(exc, DBAPIError) else exc
    return f"{type(cause).__name__}: {str(cause).partition(chr(10))[0]}"


@dataclass(frozen=True)
class AuditRecord:
    """One finished statement's audit row, plus where it goes and what it meters."""

    record_db: Any  # Any: the org's record handle in this region (query_audit_log, REQ-1922)
    tenant_id: str | None
    user_id: str
    role_id: str
    query_text: str
    # Resolved ids, or a resolver the writer thread calls (see PendingAudit.table_ids).
    table_ids: "tuple[int | str, ...] | Callable[[], tuple[int, ...]]"
    source: str
    status_code: int
    duration_ms: int
    logged_at: datetime
    trace_id: str | None
    encryption: "EncryptionService"
    # How the statement was answered (cache | direct | engine) and the rows it delivered; None
    # for a refused statement, which reached neither.
    route: str | None = None
    row_count: int | None = None
    # Provenance (provisa/audit/provenance.py). ``enforced`` may be a resolver the writer thread
    # calls, like ``table_ids``.
    # Required, by keyword: every record says what it knows of these, None included.
    model_stamp: int | None = field(kw_only=True)
    # The language ``query_text`` is written in: only SQL's literals are read when it is redacted.
    language: StatementLanguage = field(kw_only=True)
    # The environment the statement ran in: with ``meter_pool`` (the control plane) and the org,
    # where the writer looks up the commit the model at ``model_stamp`` equals (see _model_commit).
    model_env: str = field(kw_only=True)
    enforced: "dict[str, Any] | Callable[[], dict[str, Any]] | None" = field(kw_only=True)
    route_reason: str | None = field(kw_only=True)
    sources: tuple[str, ...] = field(kw_only=True)
    data_age: dict[str, Any] | None = field(kw_only=True)
    # REQ-1922: the region whose data answered the statement (query_audit_log.region).
    region: str = field(kw_only=True)
    # REQ-1163: the time travel the statement read with, canonical (AsOf.key); None: read now.
    time_travel: str | None = field(kw_only=True)
    # The model's registered tables as they were when the statement ran: what ``table_ids`` are
    # named by (query_audit_log.table_names), so a table renamed or deleted later still reads as
    # what was accessed.
    tables: "Sequence[dict]" = field(kw_only=True)
    # The control plane and org that hold the environment the statement ran in (its stage, and
    # the commit its model equals); no pool = a deployment without a control plane.
    meter_pool: Any = None  # Any: the control-plane Database handle
    meter_org: str = ""
    # REQ-1454: whether the statement is metered there. Off without the commercial plugin.
    metered: bool = True
    # REQ-826: where this statement's tables are counted toward Hot replication — the
    # deployment's count store and the org environment the table ids belong to
    # (federation/replica_hot.py). No store = a caller that counts nothing (a denial).
    hot_counts: Any = None  # Any: replica_hot.HotCounts
    hot_scope: str = ""
    # REQ-2077: the org's model store holding the user's role grants, and the roles a served
    # statement depended on (auth.role_grants.used_roles), resolved on the writer's thread. None:
    # a record that marks no grant used.
    usage_db: Any = None  # Any: the org's model store Database handle
    used_roles: "Callable[[], tuple[str, ...]] | None" = None
    # REQ-596 (amended 2026-12-11): the ``audit.query_log`` setting as the statement was governed.
    # Off, the record appends no row unless it is a denial; it is still metered, counted toward
    # Hot replication and, when a role sets inactivity_days (REQ-2077), marks its grants used
    # (see :attr:`appends_row`).
    query_log: bool = field(kw_only=True)
    # REQ-2410: what the record is of. "query": a statement's own record in the query audit log,
    # the one kind a full queue may drop. "denial": a statement refused (403). "admin": engine SQL
    # run for an acting admin.
    kind: str = field(default="query", kw_only=True)
    # REQ-2410: the id its statement's start was committed under, at Guaranteed; else None.
    start_id: int | None = field(default=None, kw_only=True)

    @property
    def waits(self) -> bool:
        """Whether a full queue holds this record's caller, and then fails it: a denial's always,
        and an admin's engine SQL's unless its start is in the log. Otherwise the record is
        dropped: a statement's own, whose start holds it at Guaranteed, and one that appends no row
        (what else comes of it is kept as counts)."""
        if self.status_code == 403:  # noqa: PLR2004 - HTTP Forbidden
            return True
        return self.appends_row and self.start_id is None and self.kind != "query"

    @property
    def owes_meter(self) -> bool:
        """Whether the statement is metered (REQ-1454)."""
        return self.metered and self.meter_pool is not None

    @property
    def appends_row(self) -> bool:
        """Whether this record lands in ``query_audit_log``: always for a denial (403), which the
        policy_denials report reads; otherwise only while the query audit log is on."""
        return self.query_log or self.status_code == 403

    @property
    def is_read(self) -> bool:
        """Whether anything comes of this record: a row, a metered hour, a grant marked used, or a
        Hot count. Nothing is enqueued for a compiled adapter's request when nothing does."""
        from provisa.core.boot_lock import expected_workers
        from provisa.federation.replica_hot import promotion_runs

        return (
            self.appends_row
            or self.owes_meter
            or (self.usage_db is not None and self.used_roles is not None)
            or (
                self.hot_counts is not None
                and self.route is not None
                and promotion_runs(self.hot_counts, expected_workers())
            )
        )

    def with_event(
        self,
        user_id: str,
        status_code: int,
        duration_ms: int,
        logged_at: datetime,
        trace_id: str | None,
        row_count: int | None,
        region: str | None,
        cache_age: int | None,
        cache_reads: str | None,
        replicas: "Sequence[tuple[Sequence[str], int, bool]]",
    ) -> "AuditRecord":
        """This record, made before its request's outcome was known, with that outcome. Called by
        the queue on the writer's thread. ``region`` None: the region this record names.
        ``cache_age``: how old the rows are, in seconds, when the response cache answered it
        (``provenance.data_age``); None: what this record says. ``cache_reads``: what each
        statement the record is of was read from for that answer, a list, as the JSON its entry
        keeps (``cache.store.CachedResult.reads``). ``replicas``: those the request was answered
        from (``provenance.answered_from``), in place of this record's; none: it reads none."""
        from provisa.audit.provenance import answered_from, cached_age

        data_age = self.data_age
        if cache_age is not None:
            assert cache_reads is not None  # the adapter gives both, or neither (hit.rs)
            data_age = cached_age(cache_age, json.loads(cache_reads))
        elif replicas:
            data_age = answered_from(data_age, replicas)
        return replace(
            self,
            user_id=user_id,
            status_code=status_code,
            duration_ms=duration_ms,
            logged_at=logged_at,
            trace_id=trace_id,
            row_count=row_count,
            region=self.region if region is None else region,
            data_age=data_age,
        )

    @property
    def name(self) -> str:
        """Which record this is, for a log: never its query text, which is kept encrypted."""
        return (
            f"org {self.tenant_id}, user {self.user_id}, role {self.role_id}, "
            f"source {self.source}, status {self.status_code}, at {self.logged_at.isoformat()}"
        )

    def _resolved(self) -> "tuple[dict[str, Any] | None, list[int | str], list[str]]":
        """What the statement enforced, its tables' ids and their names. Each is worked out from
        what the record itself holds, so one that cannot be is refused for good."""
        from provisa.audit.query_log import qualified_table_names

        try:
            enforced = self.enforced() if callable(self.enforced) else self.enforced
            table_ids = list(self.table_ids() if callable(self.table_ids) else self.table_ids)
            return enforced, table_ids, qualified_table_names(table_ids, self.tables)
        except Exception as exc:
            raise RecordRefused(f"{type(exc).__name__}: {exc}") from exc

    def row(self, model_commit: str | None, stage: str | None) -> dict[str, Any]:
        """The ``query_audit_log`` row: query text encrypted (REQ-689), its plaintext hash kept.

        ``model_commit``: the environment repository's commit the model at ``model_stamp`` equals,
        when that is proven (None otherwise). With a commit, the columns each role could see are
        recoverable from it; without one the row keeps the visible columns it was given.

        ``stage``: the stage ``model_env`` declares as the row is written (REQ-2261); None only
        for a deployment without a control plane, which has no environment registry."""
        enforced, table_ids, table_names = self._resolved()
        if model_commit is not None and enforced is not None:
            enforced = {k: v for k, v in enforced.items() if k != "visible_columns"}
        # REQ-2087: redacted by the deployment's and the org's rules before it is hashed or
        # encrypted, so neither the text nor its hash can disclose a matched value.
        from provisa.security.redaction import redact_statement

        text = redact_statement(self.query_text, self.tenant_id, self.language)
        return {
            "id": self.start_id,
            "tenant_id": self.tenant_id,
            "user_id": self.user_id,
            "role_id": self.role_id,
            "query_hash": hashlib.sha256(text.encode()).hexdigest(),
            "query_text_enc": self.encryption.encrypt(text.encode("utf-8")),
            "table_ids": table_ids,
            "table_names": table_names,
            "source": self.source,
            "status_code": self.status_code,
            "duration_ms": self.duration_ms,
            "route": self.route,
            "row_count": self.row_count,
            "model_stamp": self.model_stamp,
            "model_commit": model_commit,
            "enforced": enforced,
            "route_reason": self.route_reason,
            "sources": sorted(self.sources),
            "data_age": self.data_age,
            "region": self.region,
            **_time_travel_columns(self.time_travel),
            "trace_id": self.trace_id,
            "logged_at": self.logged_at,
            "stage": stage,
        }


def _time_travel_columns(time_travel: str | None) -> dict[str, str | None]:
    """``query_audit_log.as_of`` and ``.as_recorded`` (REQ-1163): the times the statement read
    bitemporal views as of and as recorded at, ISO 8601 (an as-of range as ``start/end``); None
    where it gave none."""
    if time_travel is None:
        return {"as_of": None, "as_recorded": None}
    from provisa.mv.bitemporal import AsOf

    travel = AsOf.from_key(time_travel)

    def iso(instant: datetime) -> str:
        # Its time, ISO, at the microsecond precision its canonical form carries.
        return instant.strftime("%Y-%m-%dT%H:%M:%S.%f")

    as_of = None
    if travel.start is not None:
        as_of = iso(travel.start)
        if travel.end is not None:
            as_of = f"{as_of}/{iso(travel.end)}"
    recorded = None if travel.recorded is None else iso(travel.recorded)
    return {"as_of": as_of, "as_recorded": recorded}


async def _insert_rows(record_db: Any, rows: list[dict[str, Any]]) -> None:
    from provisa.audit.query_log import log_queries

    await log_queries(record_db, rows)


async def _insert_gaps(record_db: Any, rows: list[dict[str, Any]]) -> None:
    from provisa.audit.query_log import log_gaps

    await log_gaps(record_db, rows)


async def _mark_used(db: Any, user_id: str, role_ids: list[str]) -> None:
    from provisa.auth.role_grants import mark_used

    await mark_used(db, user_id, role_ids)


async def _meter(pool: Any, org_id: str) -> None:
    from provisa.core.commerce import meter_op

    await meter_op(pool, org_id)


def _count(records: "list[AuditRecord]") -> None:
    """Add a landed batch to its tables' Hot counts (REQ-826), one round trip per org environment
    of a count store: each is counted in buckets of that org's interval (REQ-1327), the same the
    promotion judge reads them with."""
    from provisa.core import settings_registry
    from provisa.core.request_context import (
        reset_current_env,
        reset_current_org,
        set_current_env,
        set_current_org,
    )
    from provisa.federation.replica_hot import batch_hits

    by_store: dict[tuple[int, str, str], list[AuditRecord]] = {}
    for rec in records:
        if rec.hot_counts is not None:
            by_store.setdefault((id(rec.hot_counts), rec.meter_org, rec.model_env), []).append(rec)
    for (_, org, env), group in by_store.items():
        org_token = set_current_org(org)
        env_token = set_current_env(env)
        try:
            interval = settings_registry.value("replication.hot_interval")
        finally:
            reset_current_env(env_token)
            reset_current_org(org_token)
        group[0].hot_counts.add(batch_hits(group), interval)


@dataclass
class _Meter:
    """The statements of one org not yet metered: how many, and how many of them the queue counts
    as pending until they are."""

    pool: Any  # Any: the control-plane Database handle
    org_id: str
    count: int = 0
    pending: int = 0


class AuditWriter:
    """A bounded queue of finished audit records and the one thread that inserts them."""

    def __init__(
        self,
        *,
        capacity: int = QUEUE_CAPACITY,
        batch_size: int = BATCH_SIZE,
        interval_s: float = BATCH_INTERVAL_S,
        retry_s: float = RETRY_INTERVAL_S,
        insert: Callable[[Any, list[dict[str, Any]]], Awaitable[None]] = _insert_rows,
        meter: Callable[[Any, str], Awaitable[None]] = _meter,
        # None: read from the environment's own row (_env_row).
        deployed_commit: "Callable[[Any, str, str, int], Awaitable[str | None]] | None" = None,
        env_stage: "Callable[[Any, str, str], Awaitable[str]] | None" = None,
        count: "Callable[[list[AuditRecord]], None]" = _count,
        mark_used: "Callable[[Any, str, list[str]], Awaitable[None]]" = _mark_used,
        insert_gaps: "Callable[[Any, list[dict[str, Any]]], Awaitable[None]]" = _insert_gaps,
        # When a gap entry is written: this long after the last record was dropped, or this long
        # after the first (gaps.Drops).
        gap_quiet_s: float = 1.0,
        gap_most_s: float = 60.0,
        # Where the gaps open at a stop are kept for the next process. None: nowhere, and they
        # are only reported (a writer that is not the application's own).
        gap_files: "GapFiles | None" = None,
    ) -> None:
        self._queue = Queue(
            Limits(
                capacity=capacity,
                batch=batch_size,
                batch_wait_s=interval_s,
                no_deadline_wait_s=_NO_DEADLINE_WAIT_S,
            )
        )
        self._batch_size = batch_size
        self._retry_s = retry_s
        self._insert = insert
        self._meter = meter
        self._deployed_commit = self._row_commit if deployed_commit is None else deployed_commit
        self._env_stage = self._row_stage if env_stage is None else env_stage
        # (control plane, org, env) → its environments row, as the batch being written read it.
        self._env_rows: dict[tuple[int, str, str], dict[str, Any] | None] = {}
        # (control plane, org, env, stamp) → the commit proven for that stamp. A stamp names one
        # model, so once proven it does not change; an unproven stamp is asked once a batch.
        self._proven_commits: dict[tuple[int, str, str, int], str] = {}
        self._count = count
        # Taken off the queue, not yet landed: rows whose insert failed.
        self._held_rows: list[AuditRecord] = []
        # Statements not yet metered, by (control plane, org).
        self._held_meters: dict[tuple[int, str], _Meter] = {}
        # When metering and grant use are tried again after a failure, and a gap entry is.
        self._meters_at = 0.0
        self._usage_at = 0.0
        self._gaps_at = 0.0
        self._insert_gaps = insert_gaps
        # Records dealt with whose settling waits for the grants they used to be recorded.
        self._landed = 0
        self._drops = Drops(quiet_s=gap_quiet_s, most_s=gap_most_s)
        self._gap_files = gap_files
        self._gap_files_at = 0.0
        # The call to a store under way on the writer's thread, for a shutdown to end.
        self._call: request_deadline.Deadline | None = None
        # REQ-2077: grants a landed statement used, not yet recorded as used today, by
        # (store, user, role); and the day each was last recorded, so a grant is written once a day.
        self._held_usage: dict[tuple[int, str, str], tuple[Any, str, str]] = {}
        self._used_on: dict[tuple[int, str, str], date] = {}
        self._mark_used = mark_used
        self._thread_lock = threading.Lock()
        self._thread: "LongLived | None" = None
        self._closed = False
        self._reading = threading.Event()
        self._stopping = threading.Event()
        # Why the writer is holding records, when it is: the most recent insert or meter failure.
        self.last_error: str | None = None
        # When a shutdown stops retrying a failing insert (set by close()).
        self._drain_until = 0.0

    # -- request side ---------------------------------------------------------------------------

    def enqueue(self, record: AuditRecord, event: Event | None = None) -> None:
        """Hand ``record`` to the writer and return; a record nothing comes of
        (:attr:`AuditRecord.is_read` false) is not queued. When the queue is full, a record that
        :attr:`~AuditRecord.waits` does so for the request's remaining deadline and then raises
        :class:`AuditQueueFull`; any other is dropped and counted.
        Raises RuntimeError when no thread is reading the queue. ``event``: the outcome of a record made
        before it was known, joined to it on the writer's thread."""
        # REQ-1882 sanctioned hop: the INSERT of an audit row is the one piece of a request's
        # work nothing in the request reads back, so it is handed here to the writer's own thread
        # (maintainer decision 2026-10-01). The request thread does the queue put and nothing
        # else — it never starts the writer (see ``start``).
        # REQ-596: the writer's thread is not woken for a record that appends no row. What else
        # comes of it (a meter, a grant marked used, a Hot count) is the same a poll later.
        # REQ-2403: a record nothing comes of (no row, no meter, no grant to mark, no Hot count)
        # is never queued, so the writer's thread does no work for it. The request still notes it:
        # a compiled adapter keeps each of its records, owed or not (kept_reads.owed).
        if record.is_read:
            wake = record.appends_row
            if self._queue.try_enqueue(record, event, wake=wake):
                pass
            elif not record.waits:
                self._drops.add(record)
            else:
                budget = request_deadline.remaining()
                wait_s = None if budget is None else max(budget, 0.0)
                self._queue.enqueue(record, event, wait_s, wake=wake)
        enqueued = request_records.get()
        if enqueued is not None:
            enqueued.append(record)

    @property
    def queue(self) -> Queue:
        """The queue itself, which a compiled adapter enqueues into without Python (REQ-2404)."""
        return self._queue

    def flush(self, timeout: float) -> bool:
        """Wait until every record accepted before this call is written. False on timeout."""
        return self._queue.flush(max(timeout, 0.0))

    def pending(self) -> int:
        return self._queue.pending

    def running(self) -> bool:
        """Whether a record handed to this writer will be read: its thread is reading the queue,
        and has not ended (shutdown, or a background shutdown that stopped every long-lived
        thread)."""
        return self._queue.is_open

    def status(self) -> str:
        """What the writer is holding and why — the text a failed flush is reported with."""
        pending = self.pending()
        if self._thread is not None and self._thread.done():
            return f"audit writer: its thread has stopped with {pending} record(s) unwritten"
        if not pending:
            return "audit writer: nothing pending"
        why = self.last_error or "no insert has failed; the writer has not reached them yet"
        return f"audit writer: {pending} record(s) unwritten — {why}"

    # -- writer side ----------------------------------------------------------------------------

    def start(self) -> "AuditWriter":
        """Start the writer's thread and return once it reads the queue. Called once, at
        application startup — never by a request."""
        with self._thread_lock:
            if self._closed:
                raise RuntimeError("audit writer is shut down; it cannot be started again")
            if self._thread is None:
                from provisa.core.connection_loop import spawn_long_lived

                # An EMPTY context: the writer serves every request and must not carry the org
                # binding, audit identity or deadline of whatever context started it.
                self._thread = contextvars.Context().run(
                    spawn_long_lived, self._run(), name="audit-writer"
                )
                # The thread opens the queue, so the queue is never open with nothing to close
                # it: a thread cancelled before its first step leaves it refusing every record.
                while not self._reading.wait(_STOP_POLL_S) and not self._thread.done():
                    pass
        return self

    def _take(self) -> list[AuditRecord]:
        """Block for the next batch: up to ``batch_size`` records gathered over one interval from
        the first one's arrival. Fewer when rows are being held for retry. Returns early, with what
        it has, once shutdown is requested."""
        room = self._batch_size - len(self._held_rows)
        if room <= 0:
            self._stopping.wait(self._retry_s)
            return []
        return self._queue.drain(room, _STOP_POLL_S)

    @property
    def records_missing(self) -> int:
        """The records dropped that no gap entry holds yet, by this process or, where their org is
        served, by one before it."""
        files = self._gap_files
        return self._drops.records_missing + (0 if files is None else files.records_missing)

    @contextlib.contextmanager
    def _store_call(self) -> "Iterator[None]":
        """The block calls a store. Once the writer is told to stop, what is left of its budget
        bounds the call; one under way when the budget ends is ended by :meth:`close`."""
        seconds = _CALL_S
        if self._stopping.is_set():
            seconds = max(self._drain_until - time.monotonic(), 0.0)
        with request_deadline.within(seconds) as call:
            self._call = call
            try:
                yield
            finally:
                self._call = None

    async def _write(self, batch: list[AuditRecord], *, draining: bool = False) -> bool:
        """Insert held + new rows (one INSERT per tenant database), then meter each. Whatever fails
        stays held for the next attempt; returns whether everything landed."""
        # Everything is HELD until it lands, so an interruption mid-write loses nothing.
        self._held_rows = self._held_rows + batch
        self._env_rows = {}
        by_db: dict[int, list[AuditRecord]] = {}
        for rec in self._held_rows:
            by_db.setdefault(id(rec.record_db), []).append(rec)
        for group in by_db.values():
            try:
                await self._append(group)
            except Exception as exc:
                held = {id(rec) for rec in self._held_rows}
                self.last_error = f"insert failed: {refusal(exc)}"
                log.error(
                    "audit batch insert failed: %d record(s) held and retried: %s",
                    sum(id(rec) in held for rec in group),
                    refusal(exc),
                )
        # Before the batch settles, so a flush covers it.
        if self._held_usage and (draining or time.monotonic() >= self._usage_at):
            await self._record_usage()
        landed, self._landed = self._landed, 0
        self._queue.settle(landed)
        if self._held_meters and (draining or time.monotonic() >= self._meters_at):
            await self._meter_held(None if draining else _METERED_A_PASS)
        self._absorb_drops()
        await self._write_gaps(draining)
        return not (
            self._held_rows or self._held_meters or self._held_usage or self._drops.records_missing
        )

    async def _meter_held(self, most: int | None) -> None:
        """Meter up to ``most`` held statements. A call that fails leaves its org's to be tried
        again after the retry interval; the other orgs' are metered."""
        settled = 0
        try:
            for key, held in list(self._held_meters.items()):
                while held.count and (most is None or most > 0):
                    try:
                        with self._store_call():
                            await self._meter(held.pool, held.org_id)
                    except Exception as exc:
                        if not store_refuses(exc):
                            self.last_error = f"metering failed: {refusal(exc)}"
                            log.error(
                                "audit metering failed for org %s: held and retried: %s",
                                held.org_id,
                                refusal(exc),
                            )
                            self._meters_at = time.monotonic() + self._retry_s
                            break
                        log.error(
                            "audit metering refused for org %s, not tried again: %s",
                            held.org_id,
                            refusal(exc),
                        )
                    held.count -= 1
                    if held.pending:
                        held.pending -= 1
                        settled += 1
                    if most is not None:
                        most -= 1
                if not held.count:
                    del self._held_meters[key]
        finally:
            self._queue.settle(settled)

    def _hold_meter(self, pool: Any, org_id: str, count: int, *, pending: bool) -> None:
        held = self._held_meters.setdefault((id(pool), org_id), _Meter(pool, org_id))
        held.count += count
        if pending:
            held.pending += count

    def _absorb_drops(self) -> None:
        """Take what requests dropped since the last pass: a compiled adapter's from the queue; and
        what is owed for each whatever became of its row, to be metered and marked."""
        for record, user_id, served, count, first, last in self._queue.take_dropped():
            self._drops.add(
                replace(record, user_id=user_id, status_code=200 if served else 500),
                count,
                first,
                last,
            )
        owed = self._drops.take_owed()
        for pool, org_id, count in owed.meters:
            self._hold_meter(pool, org_id, count, pending=False)
        self._hold_used(owed.used)

    async def _write_gaps(self, draining: bool) -> None:
        """Write the gap entries that are due, once the store takes rows again. What is dropped
        while one is written is a gap of its own."""
        if self._held_rows or (time.monotonic() < self._gaps_at and not draining):
            return
        for gap in self._drops.due(everything=draining):
            try:
                await self._insert_gap(gap.record_db, [gap.row()])
            except Exception as exc:
                self._drops.not_written(gap)
                self.last_error = f"gap entry not written: {refusal(exc)}"
                log.error(
                    "audit gap entry for org %s (%d record(s)) not written: tried again: %s",
                    gap.tenant_id,
                    gap.missing,
                    refusal(exc),
                )
                self._gaps_at = time.monotonic() + self._retry_s
                continue
            self._drops.written(gap)
            log.warning(
                "audit log for org %s has a gap: %d record(s) dropped between %s and %s",
                gap.tenant_id,
                gap.missing,
                gap.first.isoformat(),
                gap.last.isoformat(),
            )

    async def _insert_gap(self, record_db: Any, rows: list[dict[str, Any]]) -> None:
        with self._store_call():
            await self._insert_gaps(record_db, rows)

    async def _write_gap_files(self) -> None:
        """Write the entries of the gaps that were open when an earlier process stopped."""
        files = self._gap_files
        if files is None or not files.waiting or time.monotonic() < self._gap_files_at:
            return
        failed = await files.write(self._insert_gap)
        if failed is not None:
            self.last_error = f"gap entry not written: {refusal(failed)}"
            log.error("audit gap entries kept at a stop not written: %s", refusal(failed))
        self._gap_files_at = time.monotonic() + self._retry_s

    async def _append(self, records: list[AuditRecord]) -> None:
        """Insert ``records`` in one statement, and take each off the held rows as it is dealt
        with. When the store refuses the statement, it is halved until the record at fault stands
        alone: that one is reported by name and let go, the others land. Any other failure is
        raised with whatever has not landed still held."""
        # REQ-596: a record that appends no row (the query audit log is off) lands with the batch;
        # it is still counted, marks its grants used and is metered.
        logged = [rec for rec in records if rec.appends_row]
        try:
            if logged:
                with self._store_call():
                    stages = await self._stages(logged)
                    commits = await self._commits(logged)
                    rows = [
                        rec.row(
                            commits.get(self._commit_key(rec)), stages.get(self._stage_key(rec))
                        )
                        for rec in logged
                    ]
                    await self._insert(logged[0].record_db, rows)
        except Exception as exc:
            if not store_refuses(exc):
                raise
            if len(records) > 1:
                half = len(records) // 2
                await self._append(records[:half])
                await self._append(records[half:])
                return
            log.error(
                "audit record refused, not tried again (%s): %s", records[0].name, refusal(exc)
            )
            # The statement ran, so it is metered; it marks and counts nothing.
            self._release(records)
            return
        self._release(records)
        self._count_landed(records)
        self._hold_usage(records)

    def _release(self, records: list[AuditRecord]) -> None:
        """Take ``records`` off the held rows, to be metered."""
        done = Counter(id(rec) for rec in records)
        held: list[AuditRecord] = []
        for rec in self._held_rows:
            if done[id(rec)]:
                done[id(rec)] -= 1
            else:
                held.append(rec)
        self._held_rows = held
        settled = 0
        for rec in records:
            if rec.owes_meter:
                self._hold_meter(rec.meter_pool, rec.meter_org, 1, pending=True)
            else:
                settled += 1
        self._landed += settled

    def _hold_usage(self, group: list[AuditRecord]) -> None:
        """The grants each served statement of a landed batch used, not yet recorded today."""
        used: list[tuple[Any, str, str]] = []
        for rec in group:
            if rec.used_roles is None or rec.usage_db is None or rec.status_code >= 400:
                continue
            try:
                used += [(rec.usage_db, rec.user_id, role_id) for role_id in rec.used_roles()]
            except Exception:
                # The row has landed; which grants it used is the record's own to say, and asking
                # again answers the same.
                log.exception("role grants used not known for an audit record (%s)", rec.name)
        self._hold_used(used)

    def _hold_used(self, used: "Iterable[tuple[Any, str, str]]") -> None:
        today = datetime.now(timezone.utc).date()
        for db, user_id, role_id in used:
            key = (id(db), user_id, role_id)
            if self._used_on.get(key) != today:
                self._held_usage[key] = (db, user_id, role_id)

    async def _record_usage(self) -> None:
        """Record the held grants as used today, one call per (store, user); a failed call is
        held and tried again with the next batch."""
        today = datetime.now(timezone.utc).date()
        by_user: dict[tuple[int, str], list[tuple[int, str, str]]] = {}
        for key in self._held_usage:
            by_user.setdefault(key[:2], []).append(key)
        for keys in by_user.values():
            db, user_id, _ = self._held_usage[keys[0]]
            try:
                with self._store_call():
                    await self._mark_used(db, user_id, [self._held_usage[k][2] for k in keys])
            except Exception as exc:
                self.last_error = f"role grant use not recorded: {refusal(exc)}"
                log.error(
                    "role grant use for %s not recorded: held and retried: %s",
                    user_id,
                    refusal(exc),
                )
                self._usage_at = time.monotonic() + self._retry_s
                continue
            for k in keys:
                del self._held_usage[k]
                self._used_on[k] = today

    async def _env_row(self, pool: Any, org_id: str, env: str) -> dict[str, Any] | None:
        """The environment's control-plane row, read once per batch: its stage and the commit its
        model equals both come from it (REQ-2403). Never kept for the next batch: a stage change
        applies to the next statement's row (REQ-2261)."""
        from provisa.core.env_store import get_env

        key = (id(pool), org_id, env)
        if key not in self._env_rows:
            self._env_rows[key] = await get_env(pool, org_id, env)
        return self._env_rows[key]

    async def _row_commit(self, pool: Any, org_id: str, env: str, stamp: int) -> str | None:
        """The commit the environment's model equals at ``stamp``, or None when that is not
        proven: the environment stands at a commit recorded at exactly this stamp, and has not
        drifted."""
        row = await self._env_row(pool, org_id, env)
        if row is None or row["drifted"] or row["deployed_stamp"] != stamp:
            return None
        return row["deployed_sha"]

    async def _row_stage(self, pool: Any, org_id: str, env: str) -> str:
        """The stage ``env`` declares as the batch is written (REQ-2261)."""
        row = await self._env_row(pool, org_id, env)
        if row is None:
            raise RecordRefused(
                f"audit row names environment {env!r}, which org {org_id!r} does not hold"
            )
        return row["stage"]

    @staticmethod
    def _stage_key(rec: AuditRecord) -> tuple[int, str, str]:
        return (id(rec.meter_pool), rec.meter_org, rec.model_env)

    async def _stages(self, group: list[AuditRecord]) -> dict[tuple[int, str, str], str]:
        """Each environment's stage, one read per environment in the group (REQ-2261). A record
        without a control plane (``meter_pool`` None) has no registry and is absent here."""
        stages: dict[tuple[int, str, str], str] = {}
        for rec in group:
            key = self._stage_key(rec)
            if rec.meter_pool is None or key in stages:
                continue
            stages[key] = await self._env_stage(rec.meter_pool, rec.meter_org, rec.model_env)
        return stages

    @staticmethod
    def _commit_key(rec: AuditRecord) -> tuple[int, str, str, int | None]:
        return (id(rec.meter_pool), rec.meter_org, rec.model_env, rec.model_stamp)

    async def _commits(
        self, group: list[AuditRecord]
    ) -> dict[tuple[int, str, str, int | None], str]:
        """Each model position's proven commit, one lookup per position in the group: the
        statements of a batch mostly ran under one model, and an unproven stamp was asked once per
        record (REQ-2403: a control-plane round trip per audited request). Positions with no
        proven commit are absent."""
        commits: dict[tuple[int, str, str, int | None], str] = {}
        asked: set[tuple[int, str, str, int | None]] = set()
        for rec in group:
            key = self._commit_key(rec)
            if key in asked:
                continue
            asked.add(key)
            sha = await self._model_commit(rec)
            if sha is not None:
                commits[key] = sha
        return commits

    async def _model_commit(self, rec: AuditRecord) -> str | None:
        """The commit ``rec``'s model equals, when proven. A deployment without a control plane,
        or a record without a stamp, has no environment position to prove one against."""
        if rec.meter_pool is None or rec.model_stamp is None:
            return None
        key = (id(rec.meter_pool), rec.meter_org, rec.model_env, rec.model_stamp)
        known = self._proven_commits.get(key)
        if known is not None:
            return known
        sha = await self._deployed_commit(
            rec.meter_pool, rec.meter_org, rec.model_env, rec.model_stamp
        )
        if sha is not None:
            self._proven_commits[key] = sha
        return sha

    def _count_landed(self, group: list[AuditRecord]) -> None:
        """Count a batch whose rows have landed toward Hot replication. Runs after the insert,
        so nothing here can cost an audit row."""
        from provisa.core.redis_factory import redis_error

        try:
            self._count(group)
        except redis_error():
            # REQ-826 / REQ-1920: Hot-N is best effort and the count is derived state — it may be
            # lost without loss of information (the audit rows just landed are the record). The
            # batch is not held or retried for it; the failure is logged with what it missed.
            log.exception(
                "Hot count not recorded for a batch of %d audit record(s); their statements are "
                "not counted toward replication",
                len(group),
            )

    async def _run(self) -> None:
        from opentelemetry.instrumentation.utils import suppress_instrumentation

        # REQ-1910: what the writer does follows requests already answered. Traced, its inserts
        # and Hot counts were each a root of its own, inside whichever request's window it ran.
        with suppress_instrumentation():
            await self._serve()

    async def _serve(self) -> None:
        try:
            self._queue.open()
            self._reading.set()
            if self._gap_files is not None:
                try:
                    self._gap_files.look()
                except OSError as exc:  # the log is written all the same
                    log.error("the gaps kept at the last stop cannot be read: %s", exc)
            while not self._stopping.is_set():
                batch = self._take()
                self._absorb_drops()
                if (
                    batch
                    or self._held_rows
                    or self._held_meters
                    or self._held_usage
                    or self._drops.records_missing
                ):
                    await self._write(batch)
                    # Held rows alone are waited for: metering, grant use and gap entries are
                    # tried again by their own time, and none of them holds the log's rows.
                    if self._held_rows:
                        self._stopping.wait(self._retry_s)
                await self._write_gap_files()
                # A suspension point per pass, so a cancel of this thread's task is delivered here.
                await asyncio.sleep(0)
        finally:
            await self._drain()

    async def _drain(self) -> None:
        """Shutdown: write everything still queued, retrying a failed insert until the shutdown
        budget is spent; report what could not be written, and keep the count of what the log
        lacks for the next process."""
        self._queue.close()
        # Told to stop by a cancel, or with its budget spent: one attempt.
        self._stopping.set()
        self._drain_until = max(self._drain_until, time.monotonic() + _LAST_TRY_S)
        remaining: list[AuditRecord] = []
        while batch := self._queue.drain(self._batch_size, 0.0):
            remaining += batch
        self._keep_gaps([*self._held_rows, *remaining])  # before a store that may hang is tried
        while not await self._write(remaining, draining=True):
            remaining = []
            if time.monotonic() + self._retry_s >= self._drain_until:
                break
            time.sleep(self._retry_s)
        meters = sum(held.count for held in self._held_meters.values())
        if self._held_rows or meters:
            log.error(
                "audit writer shut down with %d record(s) unwritten (%d row(s), %d meter(s))",
                len(self._held_rows) + meters,
                len(self._held_rows),
                meters,
            )
        missing = self._keep_gaps(self._held_rows)
        if missing:
            log.error("audit writer shut down with %d record(s) missing from the log", missing)
        if self._held_usage:
            log.error(
                "audit writer shut down with %d role grant use(s) unrecorded",
                len(self._held_usage),
            )

    def _keep_gaps(self, unwritten: list[AuditRecord]) -> int:
        """Keep what the log lacks, ``unwritten`` included, for the next process to enter. How many
        records that is."""
        gaps = self._drops.left(unwritten)
        if self._gap_files is not None:
            try:
                self._gap_files.save(gaps)
            except OSError as exc:
                log.error("the audit log's gaps could not be kept for the next start: %s", exc)
        return sum(gap.missing for gap in gaps)

    def close(self, timeout: float) -> int:
        """Stop accepting records, write what is queued, stop the thread. Returns the number of
        records that could not be written within ``timeout`` (reported at error, then given up:
        a writer being shut down does not keep retrying a store that is gone).

        The writer is asked to stop by a flag it checks, not by cancelling its task: a task
        cancelled before its first step never runs at all, and the records already queued behind a
        writer that had not started yet would be dropped without a word."""
        with self._thread_lock:
            self._closed = True
            thread = self._thread
        if thread is None:
            return 0
        self._drain_until = time.monotonic() + timeout
        self._stopping.set()
        self._queue.close()
        if not thread.join(min(timeout, _CALL_AT_STOP_S)):
            # A call to a store that hangs, begun before the stop: ended, so the drain can finish.
            call = self._call
            if call is not None:
                call.expire("the audit writer is shutting down")
        # The rest of the budget, the drain's last attempt, and what a cancelled call takes to end.
        left = max(self._drain_until - time.monotonic(), 0.0)
        if not thread.join(left + self._retry_s + _LAST_TRY_S + 1.0):
            log.error(
                "audit writer did not finish within %.1fs: %d record(s) unwritten",
                timeout,
                self.pending(),
            )
        return self.pending()


_writer_lock = threading.Lock()
_writer: AuditWriter | None = None
_exit_hook_registered = False
# The budget an interpreter that exits without the application's own shutdown gives the writer.
_EXIT_BUDGET_S = 5.0


def _forget_parents_writer() -> None:
    """A forked child has the parent's writer without its thread, and copies of records the
    parent writes: it starts with no writer, and one of its own when its application starts."""
    global _writer, _writer_lock
    from provisa.audit.start import forget_parents_lane

    _writer, _writer_lock = None, threading.Lock()
    forget_parents_lane()


os.register_at_fork(after_in_child=_forget_parents_writer)


def start_audit_writer() -> AuditWriter:
    """Start this process's writer (application startup; each worker process has its own).
    Idempotent: a writer already running is returned as it is."""
    global _writer, _exit_hook_registered
    with _writer_lock:
        if _writer is not None and not _writer.running():
            # Its thread ended without the writer being shut down (a background shutdown stopped
            # every long-lived thread): report what it still held and start a fresh one.
            _writer.close(0.0)
            _writer = None
        if _writer is None:
            from provisa.audit import gap_files

            _writer = AuditWriter(gap_files=gap_files.GapFiles(gap_files.folder())).start()
        # REQ-2410: what commits a statement's start before it runs, at Guaranteed.
        from provisa.audit.start import open_lane

        open_lane()
        if not _exit_hook_registered:
            # A process that exits without running the application's shutdown (a test session, a
            # tool) still writes what is queued — bounded, and then it exits.
            atexit.register(shutdown_audit_writer, _EXIT_BUDGET_S)
            _exit_hook_registered = True
        return _writer


def audit_writer() -> AuditWriter:
    """This process's running writer. Raises when the application has not started one: a record
    must not be accepted by a writer nothing will ever drain."""
    writer = _writer
    if writer is None:
        raise RuntimeError(
            "audit writer is not running: start_audit_writer() is called at application startup"
        )
    return writer


def records_missing() -> int:
    """The records this process dropped that no gap entry holds yet (REQ-2410)."""
    writer = _writer
    return 0 if writer is None else writer.records_missing


def audit_writer_running() -> bool:
    return _writer is not None


def flush_audit(timeout: float = 10.0) -> bool:
    """Wait until every audit record this process has accepted is written. False on timeout."""
    with _writer_lock:
        writer = _writer
    return True if writer is None else writer.flush(timeout)


def audit_writer_status() -> str:
    """Why a flush did not complete: how many records are unwritten and the last failure."""
    with _writer_lock:
        writer = _writer
    return "audit writer: not running" if writer is None else writer.status()


def shutdown_audit_writer(timeout: float = 10.0) -> int:
    """Application shutdown / worker exit: write what is queued and stop the writer. Returns the
    number of records left unwritten when the budget ran out (0 when there was no writer)."""
    global _writer
    from provisa.audit.start import close_lane

    with _writer_lock:
        # The lane first: a start it is committing may still leave an outcome with the writer.
        close_lane(min(timeout, _CALL_AT_STOP_S))
        writer, _writer = _writer, None
    return 0 if writer is None else writer.close(timeout)
