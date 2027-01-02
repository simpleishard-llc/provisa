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
returns; one writer thread per record store (an org environment's log) inserts its queued records in
batches. The request no
longer pays the control-plane round trips (checkout, INSERT, COMMIT) for a row it never reads.

The queue between them is the compiled ``provisa._encoders.audit.Queue`` (REQ-2404): accepting a
record and gathering a batch need no GIL, so the writer's thread runs Python once a batch.

Each store has a queue, a thread and counts of its own (:class:`StoreWriter`), so an org whose store
is stuck or refuses holds up, drops and leaves uncounted its own records only. :class:`AuditWriter`
hands each record to its store's.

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
- a record of an org or environment that has been deleted is dropped with the rest of its log's:
  reported once, with how many.
- a call to a store ends when its time is up, a commit included (:mod:`provisa.audit.store_call`).
  A write whose commit went unanswered is not sent again until the store has said whether it was
  made (:func:`provisa.audit.query_log.log_landed`), so no record lands twice.
- shutdown (and a worker's exit, which runs the same lifespan shutdown) writes whatever is queued
  before the control-plane pools close. A failing insert is retried only for the shutdown budget;
  records still unwritten then are logged at error with their count and the writer stops — it
  does not outlive its application retrying a store that is gone. What the log then lacks is kept in
  this node's data folder and entered by a later process (:mod:`provisa.audit.gap_files`): a denial
  as its own row, anything else as a gap. It is kept from the moment the shutdown begins, before a
  step that can fail or wait, by threads that wait on no store (:meth:`AuditWriter.keep_from_now`,
  :meth:`AuditWriter.close`). It begins with the stop signal, for the shutdown itself waits for every
  open connection. Statements are accepted until then, and no more of them are held than the queue
  has room for (:meth:`StoreWriter._take_queued`).

The writer's lifetime is the application's: ``start_audit_writer`` at startup (the lifespan),
``shutdown_audit_writer`` at shutdown. The thread of an org's store starts when the org's runtime is
built. A request only enqueues; it never starts the writer, and an enqueue with no writer running
raises.

Durability: a record is in memory from the enqueue until its batch commits, so a hard crash
(SIGKILL, power loss) loses the records enqueued within the last batch window — at most
``batch_size`` per window while the writer keeps up, and never more than the queue's capacity --
and with them the count of what was dropped and not yet in a gap entry.

Each worker process has its own queues and writers; rows from every worker land in the same
``query_audit_log``, each stamped with the time its statement finished, not the time of its batch.
"""

# Requirements: REQ-074, REQ-689, REQ-1312, REQ-1386, REQ-1454, REQ-1882, REQ-2404, REQ-2410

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
import weakref
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from functools import partial, wraps
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import DataError, DBAPIError, IntegrityError

from provisa._encoders.audit import (  # pyright: ignore[reportMissingModuleSource]
    AuditQueueFull as AuditQueueFull,
    Event,
    Limits,
    Queue,
)
from provisa.audit import control_clock, gap_files as kept_files
from provisa.audit.control_clock import ControlClock
from provisa.audit.gaps import Drops, Gap
from provisa.audit.query_log import committing
from provisa.audit.store_call import CALL_S as _CALL_S, store_call
from provisa.core import request_deadline

if TYPE_CHECKING:
    from provisa.audit.gap_files import Denial, GapFiles, Left, OwnFile
    from provisa.audit.query_log import Written
    from provisa.core.connection_loop import LongLived
    from provisa.encryption import EncryptionService
    from provisa.security.redaction import StatementLanguage
    from provisa.usage.delivery import Answer

log = logging.getLogger(__name__)

#: The records the current request has enqueued, when something keeps the request's read for a
#: compiled adapter (provisa/api/http_graphql.py): what a later request of it is recorded with.
request_records: contextvars.ContextVar["list[AuditRecord] | None"] = contextvars.ContextVar(
    "provisa_request_records", default=None
)

# Records one org's queue holds before an enqueue has to wait.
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
# How often a writer that still has something to try again looks at it.
_STOP_POLL_S = 0.05
# How often one with nothing to write looks whether its thread has been cancelled, and for records it
# was not woken for: there is a writer for each org environment served, and each look takes the GIL.
_IDLE_POLL_S = 0.5
# How long a writer stays with nothing to write once its store is no longer served (its org was
# deleted, or its runtime rebuilt with another handle).
_STAY_S = 60.0
# How often the data folder is looked at for what other processes left there.
_LOOK_S = 5.0
# How often the control database's clock is read, and a file that waits is looked through for the
# accounts removed since; and how long such a call may take, for the folder is looked at after it.
_REMOVED_S = 60.0
_PLANE_S = 5.0
# A record older than this as its batch is written was held, and may be of an account removed
# meanwhile: that is asked before it is written. A read of the control plane for every batch would
# cost each batch about as much as its own (REQ-2403), so for the others it is asked after, for those
# of this many seconds together.
_FRESH_S = 1.0
_LANDED_S = 5.0
# Statements metered in one pass of the writer: each is a round trip, and a store that was away for
# long leaves many. The log's rows are not held up behind them.
_METERED_A_PASS = 2_000
# What a writer told to stop gives its last attempt, its budget being spent already.
_LAST_TRY_S = 1.0
# How long a stop lets a call to a store go on that was under way: a process has often 10 seconds to
# stop in, and what the log lacks is to be kept well within them.
_CALL_AT_STOP_S = 2.0
# How often what the log lacks is kept again while the application stops.
_KEEP_S = 0.5
# How long the last look at what the log lacks waits for its denials to be encrypted.
_KEY_S = 1.0


class RecordRefused(Exception):
    """A record no row can be made of, whenever it is tried: what it says of itself is wrong."""


class OrgNotKnown(Exception):
    """Whether a kept file's org still exists could not be asked."""


class EnvironmentGone(RecordRefused):
    """The control plane holds no such environment of the record's org."""


def store_refuses(exc: BaseException) -> bool:
    """Whether ``exc`` is the store refusing a value, not the store failing: the same write is
    refused the same way however often it is tried. TypeError: a value that has no JSON form."""
    return isinstance(exc, (RecordRefused, IntegrityError, DataError, TypeError))


def refusal(exc: BaseException) -> str:
    """Why a write was refused, on one line. The driver's further lines repeat the row itself, and
    SQLAlchemy's message its parameters: neither belongs in a log."""
    cause = exc.orig if isinstance(exc, DBAPIError) else exc
    return f"{type(cause).__name__}: {str(cause).partition(chr(10))[0]}"


# PostgreSQL's codes for a table and for a schema that is not there.
_NOT_THERE = frozenset({"42P01", "3F000"})


def names_no_log(exc: BaseException) -> bool:
    """Whether ``exc``, from a write to a log, says the log is not there: its org or environment may
    have been deleted, which :func:`schema_exists` tells."""
    orig = getattr(exc, "orig", None)
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return isinstance(exc, EnvironmentGone) or code in _NOT_THERE


async def schema_exists(record_db: Any) -> bool:
    from provisa.audit.query_log import log_schema_exists

    return await log_schema_exists(record_db)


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
    # REQ-1174: the bytes of its answer sent to the caller (query_audit_log.bytes_sent). None: it
    # has no answer of its own, or its answer is still being sent (``answer``).
    bytes_sent: int | None = field(default=None, kw_only=True)
    # REQ-1174: the answer the statement is part of (usage/delivery.py), which holds this record
    # until it has been sent. No part of the row.
    answer: "Answer | None" = field(default=None, kw_only=True, compare=False, repr=False)
    # REQ-2410: the id its statement's start was committed under, at Guaranteed; else None.
    start_id: int | None = field(default=None, kw_only=True)
    # REQ-1312: when a record that waits was made, by the control database's clock (ControlClock);
    # None: that is worked out from ``logged_at`` once it is needed.
    made_at: datetime | None = field(default=None, kw_only=True)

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

    def answered_age(
        self,
        cache_age: int | None,
        cache_reads: str | None,
        replicas: "Sequence[tuple[Sequence[str], int, bool]]",
    ) -> dict[str, Any] | None:
        """The ``data_age`` of a later request of this record's, answered from the response cache or
        from replicas. Called by the queue on the writer's thread, which makes that request's record
        of this one and its event. ``cache_age``: how old the rows are, in seconds, when the
        response cache answered it (``provenance.data_age``). ``cache_reads``: what each statement
        the record is of was read from for that answer, a list, as the JSON its entry keeps
        (``cache.store.CachedResult.reads``). ``replicas``: those the request was answered from
        (``provenance.answered_from``), in place of this record's."""
        from provisa.audit.provenance import answered_from, cached_age

        if cache_age is not None:
            assert cache_reads is not None  # the adapter gives both, or neither (hit.rs)
            return cached_age(cache_age, json.loads(cache_reads))
        return answered_from(self.data_age, replicas)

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
        enforced = _enforced_at(enforced, model_commit)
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
            "bytes_sent": self.bytes_sent,
        }


def _enforced_at(
    enforced: "dict[str, Any] | None", model_commit: str | None
) -> "dict[str, Any] | None":
    """What a row keeps of ``enforced``: the visible columns only without a commit to recover them
    from (:meth:`AuditRecord.row`)."""
    if model_commit is None or enforced is None:
        return enforced
    return {k: v for k, v in enforced.items() if k != "visible_columns"}


def _user_now(user_id: str, made_at: datetime | None, erased: dict[str, datetime]) -> str:
    """The user an entry made at ``made_at`` is to name: its own, or the tombstone when the account
    was removed (``erased``) after that. Both times are the control database's."""
    from provisa.core.org_membership import tombstone_id

    at = erased.get(user_id)
    # REQ-1312: one whose time by that clock is not known takes the tombstone. An id that was
    # removed is never written again on a guess.
    if at is not None and (made_at is None or made_at <= at):
        return tombstone_id(user_id)
    return user_id


def _users_now(denials: "Sequence[Denial]", erased: dict[str, datetime]) -> list[str]:
    return [_user_now(denied.row["user_id"], denied.made_at, erased) for denied in denials]


def _nothing() -> None:
    """What is left to do for a write that is done again, or found done, by itself."""


def _say_gap(gap: dict[str, Any]) -> None:
    log.warning(
        "audit log for org %s has a gap: %d record(s) dropped between %s and %s",
        gap["tenant_id"],
        gap["missing"],
        gap["started_at"].isoformat(),
        gap["ended_at"].isoformat(),
    )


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


async def _insert_kept(record_db: Any, rows: list[dict[str, Any]]) -> None:
    from provisa.audit.query_log import log_kept

    await log_kept(record_db, rows)


async def _log_landed(record_db: Any, written: "Written") -> bool | None:
    from provisa.audit.query_log import log_landed

    return await log_landed(record_db, written)


async def _erased(control_plane: Any, user_ids: "set[str]") -> dict[str, datetime]:
    from provisa.core.org_membership import erased_accounts

    return await erased_accounts(control_plane, user_ids)


def _control_plane() -> Any | None:
    """The application's. A process that never loaded it (a tool with a writer of its own) has none,
    and the thread that looks at the folder, which asks from its start, loads none."""
    state = kept_files.application_state()
    return None if state is None else state.admin_db


def _is_served(record_db: Any) -> bool:
    """Whether an org runtime of this process writes its log to ``record_db``."""
    state = kept_files.application_state()
    return state is not None and any(
        rt.record_db is record_db for rt in state.org_registry.every_runtime()
    )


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


#: Whom the log names, by org, and when the first and the last of those entries were made.
type _Names = dict[tuple[str | None, str], tuple[datetime, datetime]]


class StoreWriter:
    """A bounded queue of the finished audit records of one record store, and the one thread that
    inserts them."""

    def __init__(
        self,
        record_db: Any,  # Any: the org's record handle in this region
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
        insert_kept: "Callable[[Any, list[dict[str, Any]]], Awaitable[None]]" = _insert_kept,
        landed: "Callable[[Any, Written], Awaitable[bool | None]]" = _log_landed,
        erased: "Callable[[Any, set[str]], Awaitable[dict[str, datetime]]]" = _erased,
        # The control plane the kept denials of an earlier process name their stage and commit from.
        control_plane: "Callable[[], Any | None]" = _control_plane,
        # A time of this server's clock by the control database's (ControlClock.of).
        control_time: "Callable[[datetime], datetime | None]" = lambda _at: None,
        exists: "Callable[[Any], Awaitable[bool]]" = schema_exists,
        # When a gap entry is written: this long after the last record was dropped, or this long
        # after the first (gaps.Drops).
        gap_quiet_s: float = 1.0,
        gap_most_s: float = 60.0,
        # Where what a stop leaves unwritten is kept for a later process. None: nowhere, and it is
        # only reported (a writer that is not the application's own).
        gap_files: "GapFiles | None" = None,
        # Asked once it has had nothing to write for ``stay_s``: whether it is let go.
        leave: "Callable[[StoreWriter], bool]" = lambda _writer: False,
        stay_s: float = _STAY_S,
    ) -> None:
        self.record_db = record_db
        self._queue = Queue(
            Limits(
                capacity=capacity,
                batch=batch_size,
                batch_wait_s=interval_s,
                no_deadline_wait_s=_NO_DEADLINE_WAIT_S,
            )
        )
        self._capacity = capacity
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
        # Taken off the queue, not yet landed. Read and replaced, never changed, with ``_rows`` held,
        # which is held for no call to a store: any thread can say what the log lacks.
        self._held_rows: list[AuditRecord] = []
        self._rows = threading.RLock()
        # A write whose commit went unanswered, and what to do once it is known to have been made,
        # or not. Until then nothing else is written to the log.
        self._doubt: "tuple[Written, Callable[[], None], Callable[[], None]] | None" = None
        # A write whose commit is asked for and not answered yet.
        self._asked: "Written | None" = None
        # The last attempt to write the held rows failed: it is waited before the next.
        self._failed = False
        self._log_landed = landed
        self._erased = erased
        # Statements not yet metered, by (control plane, org).
        self._held_meters: dict[tuple[int, str], _Meter] = {}
        # Whom the landed rows name that were not yet asked about, and when they are.
        self._landed_names: _Names = {}
        self._names_at = 0.0
        # When metering and grant use are tried again after a failure, and a gap entry is.
        self._meters_at = 0.0
        self._usage_at = 0.0
        self._gaps_at = 0.0
        self._insert_gaps = insert_gaps
        self._insert_kept = insert_kept
        self._control_plane = control_plane
        self._control_time = control_time
        self._exists = exists
        # Records dealt with whose settling waits for the grants they used to be recorded.
        self._landed = 0
        self._drops = Drops(quiet_s=gap_quiet_s, most_s=gap_most_s)
        # Held while what an adapter dropped passes from the queue's count to ``_drops``, so the
        # records the log lacks are counted in one of the two, never in neither or both.
        self._handoff = threading.Lock()
        self._gap_files = gap_files
        # Its own file there, once it has something to keep.
        self._own_file: "OwnFile | None" = None
        self._file_turn = threading.Lock()
        # What it holds; and the held denials, by the id of each, as it holds them (None: no row can
        # be made of one).
        self._said: Any = None
        self._kept_denials: dict[int, tuple[AuditRecord, dict[str, Any] | None]] = {}
        # The thread that makes those.
        self._encrypting: threading.Thread | None = None
        # Nothing more is kept: another process may have taken the file up.
        self._finished = False
        #: The application is stopping: what the log lacks is asked for often (:meth:`keep`).
        self.keeping = False
        #: Given up by a stop while its thread still runs, which then lets the file go.
        self.given_up = False
        #: Why what the log lacks could not be kept, or a file not entered.
        self.file_error: str | None = None
        self.left_error: str | None = None
        # The files of this log that other processes left, to enter; and what those hold that could
        # not be entered.
        self.left: list[Path] = []
        self._left_missing = 0
        self._gone_said = False
        self._leave = leave
        self._stay_s = stay_s
        #: Let go: it takes no more records, and ends once what it has is written.
        self.leaving = False
        # The call to a store under way on the writer's thread, for a shutdown to end.
        self._call: request_deadline.Deadline | None = None
        # REQ-2077: grants a landed statement used, not yet recorded as used today, by
        # (store, user, role); and the day each was last recorded, so a grant is written once a day.
        self._held_usage: dict[tuple[int, str, str], tuple[Any, str, str]] = {}
        self._used_on: dict[tuple[int, str, str], date] = {}
        self._mark_used = mark_used
        self._thread: "LongLived | None" = None
        self._reading = threading.Event()
        self._stopping = threading.Event()
        # Why the writer is holding records, when it is: the most recent insert or meter failure.
        self.last_error: str | None = None
        # When a shutdown stops retrying a failing insert (set by close()).
        self._drain_until = 0.0

    # -- request side ---------------------------------------------------------------------------

    def put(self, record: AuditRecord, event: Event | None) -> bool:
        """Take ``record``, as :meth:`AuditWriter.enqueue` says. False: this writer was let go."""
        wake = record.appends_row
        # Few wait; the server's clock may be put right before it is written. An event has a time of
        # its own.
        if record.waits and event is None:
            record = replace(record, made_at=self._control_time(record.logged_at))
        shield = request_deadline.shielded()
        settled = False
        try:
            if self._queue.try_enqueue(record, event, wake=wake):
                settled = True
            elif record.waits:
                budget = request_deadline.remaining()
                wait_s = None if budget is None else max(budget, 0.0)
                self._queue.enqueue(record, event, wait_s, wake=wake)
                settled = True
        except RuntimeError as exc:  # AuditQueueFull is one too
            if self.leaving and not isinstance(exc, AuditQueueFull):
                settled = True
                return False
            raise
        finally:
            # The log will not hold it, whether or not its request fails for that: it is counted.
            with shield.lock:
                shield.settle()
                if not settled:
                    self._drops.add(record)
        return True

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

    def start(self) -> "StoreWriter":
        """Start the writer's thread and return once it reads the queue. Called once."""
        from provisa.core.connection_loop import spawn_long_lived

        # An EMPTY context: the writer serves many requests and must not carry the org binding, audit
        # identity or deadline of whatever context started it.
        self._thread = contextvars.Context().run(spawn_long_lived, self._run(), name="audit-writer")
        # The thread opens the queue, so the queue is never open with nothing to close it: a thread
        # cancelled before its first step leaves it refusing every record.
        while not self._reading.wait(_STOP_POLL_S) and not self._thread.done():
            pass
        return self

    def _take(self) -> bool:
        """Block for the next batch and hold it: up to ``batch_size`` records gathered over one
        interval from the first one's arrival. Fewer when rows are being held for retry. Returns
        early, with what it has, once shutdown is requested. Whether there were any."""
        room = self._batch_size - len(self._held_rows)
        if room <= 0:
            # While what the log lacks is kept, that many are held without a failure too.
            self._stopping.wait(_STOP_POLL_S if self.keeping else self._retry_s)
            return False
        waits = self._held_meters or self._held_usage or self._drops.records_missing
        idle = _STOP_POLL_S if waits else _IDLE_POLL_S
        if self.keeping:
            self._stopping.wait(_STOP_POLL_S)  # not while ``_rows`` is held
            idle = 0.0
        with self._rows:
            batch = self._queue.drain(room, idle)
            self._held_rows = [*self._held_rows, *batch]
        return bool(batch)

    @property
    def records_missing(self) -> int:
        """The records dropped that no gap entry holds yet, by this process, and what others left
        that could not be entered. What an adapter's requests dropped is counted as they drop it,
        before the writer's next pass takes it (REQ-2410)."""
        with self._handoff:
            return self._drops.records_missing + self._queue.dropped + self._left_missing

    @contextlib.contextmanager
    def _store_call(self, *further: Any) -> "Iterator[None]":
        """The block calls the store, and those of ``further``. Once the writer is told to stop, what
        is left of its budget bounds the call; one under way then is ended by :meth:`end_call`, and
        not by the stop signal, which ends the requests: what it writes is wanted."""
        seconds = _CALL_S
        if self._stopping.is_set():
            seconds = max(self._drain_until - time.monotonic(), 0.0)
        with store_call(seconds, self.record_db, *further, ends_at_stop=False) as call:
            self._call = call
            try:
                yield
            finally:
                self._call = None

    @contextlib.contextmanager
    def _write_known(
        self,
        landed: "Callable[[], None]",
        not_landed: "Callable[[], None]",
        name: "Callable[[Written], None] | None" = None,
    ) -> "Iterator[None]":
        """The block writes to the log. When it fails with its commit asked for, whatever it fails
        with, nothing else is written until the store has said whether it was made; then ``landed``
        or ``not_landed`` is called (:meth:`_doubt_settled`). ``name`` is told of each write before
        its commit is asked for, and what it raises keeps the write from being committed (None:
        :meth:`_name_commit`)."""
        asked: "list[Written]" = []
        tell = self._name_commit if name is None else name

        def commits(written: "Written") -> None:
            shield = request_deadline.shielded()
            with shield.lock:  # the file is written whole, whatever becomes of the call
                shield.settle()
                tell(written)
            asked.append(written)

        token = committing.set(commits)
        try:
            yield
        except BaseException:
            if asked:
                self._doubt = (asked[-1], landed, not_landed)
            raise
        finally:
            self._asked = None
            committing.reset(token)

    async def _write(self, batch: Sequence[AuditRecord] = (), *, draining: bool = False) -> bool:
        """Insert held + new rows, then meter each. Whatever fails stays held for the next attempt;
        returns whether everything landed."""
        # Everything is HELD until it lands, so an interruption mid-write loses nothing.
        with self._rows:
            self._held_rows = [*self._held_rows, *batch]
        self._env_rows = {}
        self._failed = not await self._doubt_settled()
        if not self._failed and self._held_rows:
            try:
                await self._append(self._held_rows)
            except Exception as exc:
                self._failed = True
                self.last_error = f"insert failed: {refusal(exc)}"
                log.error(
                    "audit batch insert failed: %d record(s) held and retried: %s",
                    len(self._held_rows),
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
        if self._landed_names and (draining or time.monotonic() >= self._names_at):
            await self._name_landed()
        return not (
            self._held_rows
            or self._held_meters
            or self._held_usage
            or self._drops.records_missing
            or (draining and self._landed_names)
        )

    async def _meter_held(self, most: int | None) -> None:
        """Meter up to ``most`` held statements. A call that fails leaves its org's to be tried
        again after the retry interval; the other orgs' are metered."""
        settled = 0
        try:
            for key, held in list(self._held_meters.items()):
                while held.count and (most is None or most > 0):
                    try:
                        with self._store_call(held.pool):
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

    async def _doubt_settled(self) -> bool:
        """Whether every write to the log is known to have been made or not. One whose commit went
        unanswered is asked about, and then dealt with as what it was."""
        if self._doubt is None:
            return True
        written, landed, not_landed = self._doubt
        try:
            with self._store_call():
                made = await self._log_landed(self.record_db, written)
        except Exception as exc:
            if await self._drop_gone(exc):
                self._doubt = None
                return True
            self.last_error = f"insert failed: {refusal(exc)}"
            log.error("whether an audit write was committed is not known yet: %s", refusal(exc))
            return False
        if made is None:
            self.last_error = "the audit store has not ended the commit of an earlier write"
            log.error("%s: %d record(s) held", self.last_error, len(self._held_rows))
            return False
        self._doubt = None
        (landed if made else not_landed)()
        return True

    def _count_dropped(self) -> None:
        """Count what a compiled adapter dropped since the last pass, which its queue holds."""
        # What is taken from the one is in the other when another thread looks.
        with self._rows, self._handoff:
            for record, user_id, served, count, first, last in self._queue.take_dropped():
                self._drops.add(
                    replace(record, user_id=user_id, status_code=200 if served else 500),
                    count,
                    first,
                    last,
                )

    def _absorb_drops(self) -> None:
        """Take what requests dropped since the last pass, and what is owed for each whatever became
        of its row, to be metered and marked."""
        self._count_dropped()
        owed = self._drops.take_owed()
        for pool, org_id, count in owed.meters:
            self._hold_meter(pool, org_id, count, pending=False)
        self._hold_used(owed.used)

    async def _write_gaps(self, draining: bool) -> None:
        """Write the gap entries that are due, once the store takes rows again. What is dropped
        while one is written is a gap of its own."""
        if self._held_rows or self._doubt or (time.monotonic() < self._gaps_at and not draining):
            return
        due = self._drops.due(everything=draining)
        while due:
            gap = due.pop(0)

            def written(gap: Gap = gap) -> None:
                self._drops.written(gap)
                _say_gap(gap.row())

            try:
                with self._write_known(written, partial(self._drops.not_written, gap)):
                    await self._insert_gap(gap.record_db, [gap.row()])
            except Exception as exc:
                if self._doubt:
                    self.last_error = f"gap entry not written: {refusal(exc)}"
                    for further in due:
                        self._drops.not_written(further)
                    return
                self._drops.not_written(gap)
                if await self._drop_gone(exc):
                    return
                self.last_error = f"gap entry not written: {refusal(exc)}"
                log.error(
                    "audit gap entry for org %s (%d record(s)) not written: tried again: %s",
                    gap.tenant_id,
                    gap.missing,
                    refusal(exc),
                )
                self._gaps_at = time.monotonic() + self._retry_s
                continue
            written()

    async def _insert_gap(self, record_db: Any, rows: list[dict[str, Any]]) -> None:
        with self._store_call():
            await self._insert_gaps(record_db, rows)

    async def _enter_left(self) -> None:
        """Enter in the log what other processes left of it. What cannot be entered now is found
        again with the next look at the folder."""
        paths, self.left = self.left, []
        self._env_rows = {}
        missing = 0
        error = None
        for path in paths:
            if not await self._doubt_settled():
                return
            try:
                with kept_files.taken(path) as left:
                    if left is not None:
                        missing += left.missing
                        if await self._still_running(left):
                            continue
                        left.running.clear()
                        # In doubt, it is entered again, or found entered, once the store has ended
                        # the commit: by this process, or by the next if this one is killed.
                        with self._write_known(
                            _nothing, _nothing, lambda w, left=left: left.commits(w.transaction)
                        ):
                            await self._enter(left)
                        missing -= left.missing
            except Exception as exc:
                self.last_error = f"gap entry not written: {refusal(exc)}"
                if isinstance(exc, (OSError, kept_files.NewerFile)):
                    error = f"{path}: {refusal(exc)}"
                log.error("audit records kept at a stop not entered: %s", refusal(exc))
        self._left_missing = missing
        self.left_error = error

    async def _still_running(self, left: "Left") -> bool:
        """Whether a transaction of the process that kept ``left`` may still commit some of it."""
        if not left.running:
            return False
        from provisa.audit.query_log import transactions_running

        with self._store_call():
            return await transactions_running(self.record_db, left.running)

    def nothing_left(self) -> None:
        """The folder holds no file of this log: what could not be entered has been, elsewhere."""
        self._left_missing = 0
        self.left_error = None

    async def _enter(self, left: "Left") -> None:
        try:
            await self._enter_rows(left.gaps, left.denials)
            await self._name_left(left)
        except Exception as exc:
            if await self._drop_gone(exc, left.missing):
                left.done = True
                return
            if not store_refuses(exc):
                raise
            refused = await self._enter_each(left)
            await self._name_left(left)
            if refused:
                left.set_aside(f"{len(refused)} of its entries refused: {refused[0]}")
                return
        left.done = True
        for gap in left.gaps:
            _say_gap(gap)
        if left.denials:
            log.warning(
                "%d denial(s) of org %s kept at an earlier stop are now in the audit log",
                len(left.denials),
                left.org_id,
            )

    async def _enter_rows(self, gaps: list[dict[str, Any]], denials: "list[Denial]") -> None:
        if gaps:
            await self._insert_gap(self.record_db, gaps)
        if denials:
            plane = self._control_plane()
            with self._store_call(plane):
                rows = [await self._named(denied.row, denied.env) for denied in denials]
                await self._insert_kept(self.record_db, await self._unnamed(plane, denials, rows))

    async def _name_left(self, left: "Left") -> None:
        """Take out of the log whom it names of the time ``left`` covers and was removed since: an
        account removed as these were entered looked for its rows before they were there, and one
        removed before for rows the process that kept ``left`` had not yet committed, of which it
        may hold no more than the count."""
        plane = self._control_plane()
        if plane is None or not left.missing:
            return
        from provisa.audit.query_log import users_named

        first, last = left.period
        with self._store_call(plane):
            users = await users_named(self.record_db, left.org_id, first, last)
            erased = await self._erased(plane, users)
            names = {(left.org_id, user_id): (first, last) for user_id in erased}
            ahead = left.ahead_as_made
            # Not known: a file of a version that did not say, or of a process that had not read the
            # control database's clock. The two clocks are taken for one, as that version took them:
            # to give the token whatever the time would take it from who registered again, for good.
            await self._name_removed(erased, names, timedelta(0) if ahead is None else ahead)

    async def _name_landed(self) -> None:
        """Take out of the log who was removed as rows of theirs were being written: the removal
        looked for them before they were there. A failed call is made again."""
        plane = self._control_plane()
        names, self._landed_names = self._landed_names, {}
        self._names_at = time.monotonic() + _LANDED_S
        if plane is None:
            return
        try:
            with self._store_call(plane):
                erased = await self._erased(plane, {user_id for _tenant, user_id in names})
                if erased:
                    await self._name_removed(erased, names, await self._ahead_by(plane))
        except Exception as exc:
            if await self._drop_gone(exc):
                return
            for (tenant_id, user_id), period in names.items():
                self._note_name(tenant_id, user_id, *period)
            self.last_error = f"removed accounts not looked for: {refusal(exc)}"
            log.error("audit rows not looked through for removed accounts: %s", refusal(exc))

    def _note_name(
        self, tenant_id: str | None, user_id: str, first: datetime, last: datetime
    ) -> None:
        noted = self._landed_names.get((tenant_id, user_id), (first, last))
        self._landed_names[tenant_id, user_id] = min(first, noted[0]), max(last, noted[1])

    def _ahead(self) -> timedelta | None:
        """How far the control database's clock is ahead of this server's; None: not known."""
        now = control_clock.server_now()
        there = self._control_time(now)
        return None if there is None else there - now

    async def _ahead_by(self, plane: Any) -> timedelta:
        """:meth:`_ahead`, asked of ``plane`` now when its clock has not been read yet."""
        ahead = self._ahead()
        if ahead is None:
            ahead = await control_clock.control_now(plane) - control_clock.server_now()
        return ahead

    async def _name_removed(
        self, erased: dict[str, datetime], names: _Names, ahead: timedelta
    ) -> None:
        """Give the log's entries of ``names`` the tombstones of the accounts removed (``erased``)
        after they were made. ``ahead``: how far the control database's clock is ahead of the one
        they were timed by."""
        from provisa.audit.query_log import name_erased

        for (tenant_id, user_id), (first, last) in names.items():
            at = erased.get(user_id)
            if at is None:
                continue
            until = min(last, at - ahead)
            if first <= until:
                await name_erased(self.record_db, tenant_id, user_id, first, until)

    async def _unnamed(
        self, plane: Any, denials: "list[Denial]", rows: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """``rows``, the log's of ``denials``, each with the user it is to name now (REQ-1312). A
        deployment without a control plane keeps no accounts."""
        if plane is None:
            return rows
        users = _users_now(denials, await self._erased(plane, {row["user_id"] for row in rows}))
        return [{**row, "user_id": user_id} for row, user_id in zip(rows, users, strict=True)]

    async def _enter_each(self, left: "Left") -> list[str]:
        """Enter each on its own, so one the store refuses keeps no other out: why each refused one
        was. One the log holds already is not entered again."""
        refused: list[str] = []
        alone = [([gap], []) for gap in left.gaps] + [([], [denied]) for denied in left.denials]
        for gaps, denials in alone:
            try:
                await self._enter_rows(gaps, denials)
            except Exception as exc:
                if not store_refuses(exc):
                    raise
                refused.append(refusal(exc))
        return refused

    async def _named(self, row: dict[str, Any], env: str | None) -> dict[str, Any]:
        """``row`` with its environment's stage, and the commit its model equals when proven."""
        if env is None:
            return row
        pool, org_id = self._control_plane(), row["tenant_id"]
        commit = None
        if row["model_stamp"] is not None:
            commit = await self._deployed_commit(pool, org_id, env, row["model_stamp"])
        return {
            **row,
            "stage": await self._env_stage(pool, org_id, env),
            "model_commit": commit,
            "enforced": _enforced_at(row["enforced"], commit),
        }

    async def _drop_gone(self, exc: BaseException, further: int = 0) -> bool:
        """Whether ``exc`` came of the log's org or environment having been deleted. Everything of
        that log is dropped then, and reported once with ``further`` records of a kept file."""
        if not names_no_log(exc):
            return False
        try:
            with self._store_call():
                if await self._exists(self.record_db):
                    return False
        except Exception as failed:  # asked again with the next failure
            log.error("whether an audit log still exists is not known: %s", refusal(failed))
            return False
        rows = [rec for rec in self._held_rows if rec.appends_row]
        self._doubt = None
        dropped = len(rows) + self._drops.forget_gaps() + further
        self._release(self._held_rows)
        self._held_usage.clear()
        self._landed_names.clear()
        if not self._gone_said:
            self._gone_said = True
            log.error(
                "the audit log in %s is gone: its organization or environment has been deleted. "
                "%d record(s) of it dropped; later ones are dropped too",
                self.record_db.search_path,
                dropped,
            )
        return True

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
                own = self._control_plane()
                named_there = [own, *(rec.meter_pool for rec in logged)]
                planes = {id(p): p for p in named_there if p is not None}.values()
                landed = partial(self._land, records)
                with self._write_known(landed, _nothing), self._store_call(*planes):
                    stages = await self._stages(logged)
                    commits = await self._commits(logged)
                    users = await self._users_of(own, logged)
                    rows = [
                        rec.row(
                            commits.get(self._commit_key(rec)), stages.get(self._stage_key(rec))
                        )
                        for rec in logged
                    ]
                    for row, user_id in zip(rows, users, strict=True):
                        row["user_id"] = user_id
                    await self._insert(self.record_db, rows)
        except Exception as exc:
            if self._doubt:
                raise
            if await self._drop_gone(exc):
                return
            if not store_refuses(exc):
                raise
            if len(records) > 1:
                half = len(records) // 2
                await self._append(records[:half])
                if self._held_rows:  # else the log was gone, and all of its records with it
                    await self._append(records[half:])
                return
            log.error(
                "audit record refused, not tried again (%s): %s", records[0].name, refusal(exc)
            )
            # The statement ran, so it is metered; it marks and counts nothing.
            self._release(records)
            return
        self._land(records)

    async def _users_of(self, plane: Any, records: list[AuditRecord]) -> list[str]:
        """The user each of ``records`` is to name now (REQ-1312): one may have been held for long
        while its store was away, and its account removed meanwhile."""
        users = [rec.user_id for rec in records]
        now = control_clock.server_now()
        # Either way: a clock that was put back makes a record that was held look new.
        age = max(abs((now - rec.logged_at).total_seconds()) for rec in records)
        if plane is None or age <= _FRESH_S:
            return users
        erased = await self._erased(plane, set(users))
        if not erased:
            return users
        ahead = await self._ahead_by(plane)
        return [
            _user_now(rec.user_id, rec.made_at or rec.logged_at + ahead, erased) for rec in records
        ]

    def _when_made(self, rec: AuditRecord) -> datetime | None:
        """When ``rec`` was made, by the control database's clock."""
        return self._control_time(rec.logged_at) if rec.made_at is None else rec.made_at

    def _land(self, records: list[AuditRecord]) -> None:
        """The log holds ``records``."""
        for rec in records:
            if rec.appends_row:
                self._note_name(rec.tenant_id, rec.user_id, rec.logged_at, rec.logged_at)
        self._release(records)
        self._count_landed(records)
        self._hold_usage(records)

    def _release(self, records: list[AuditRecord]) -> None:
        """Take ``records`` off the held rows, to be metered."""
        done = Counter(id(rec) for rec in records)
        held: list[AuditRecord] = []
        with self._rows:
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
                with self._store_call(db):
                    await self._mark_used(db, user_id, [self._held_usage[k][2] for k in keys])
            except Exception as exc:
                if await self._drop_gone(exc):
                    return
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
            raise EnvironmentGone(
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
            used = time.monotonic()
            while not self._stopping.is_set():
                taken = self._take()
                self._absorb_drops()
                if (
                    taken
                    or self._held_rows
                    or self._doubt
                    or self._held_meters
                    or self._held_usage
                    or self._drops.records_missing
                    or (self._landed_names and time.monotonic() >= self._names_at)
                ):
                    await self._write()
                    used = time.monotonic()
                    # Held rows alone are waited for: metering, grant use and gap entries are
                    # tried again by their own time, and none of them holds the log's rows.
                    if self._failed or self._doubt:
                        self._stopping.wait(self._retry_s)
                elif self.leaving and not self.pending():
                    return
                elif time.monotonic() - used >= self._stay_s and self._leave(self):
                    self.leaving = True
                    self._queue.close()  # what was accepted before is written first
                if self.leaving:
                    self._stopping.wait(_STOP_POLL_S)  # a closed queue is not waited on
                if self.left and not self._held_rows:
                    await self._enter_left()
                # A suspension point per pass, so a cancel of this thread's task is delivered here.
                await asyncio.sleep(0)
        finally:
            await self._drain()

    async def _drain(self) -> None:
        """Shutdown: write everything still queued, retrying a failed insert until the shutdown
        budget is spent; report what could not be written, and keep it for a later process."""
        self._queue.close()
        # Told to stop by a cancel, or with its budget spent: one attempt.
        self._stopping.set()
        self.keep(_KEY_S)  # which takes all that is queued, before the store is tried
        self._drain_until = max(self._drain_until, time.monotonic() + _LAST_TRY_S)
        while not await self._write(draining=True):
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
        missing, denials = self.keep(_KEY_S)
        if missing or denials:
            log.error(
                "audit writer shut down with %d record(s) missing from the log and %d denial(s) "
                "still to be written",
                missing,
                denials,
            )
        if self._held_usage:
            log.error(
                "audit writer shut down with %d role grant use(s) unrecorded",
                len(self._held_usage),
            )
        if self.leaving or self.given_up:
            self.finish()

    def keep(self, key_s: float = 0.0) -> tuple[int, int]:
        """Keep what the log lacks now for a later process to enter: how many records it is missing,
        and how many denials are kept whole. Called by the writer's thread and by a thread that stops
        the application: it asks nothing of a store and waits for no call to one. A denial is counted
        until its text is encrypted, which may ask a key service that does not answer; ``key_s``: how
        long to wait for that."""
        said = self._keep_now()
        encrypting = self._encrypting
        if encrypting is not None and key_s > 0:
            encrypting.join(key_s)
            said = self._keep_now()
        return said

    def _keep_now(self) -> tuple[int, int]:
        with self._file_turn:
            if self._finished:
                return 0, 0
            with self._rows:
                self._take_queued()
                self._count_dropped()
            said = self._save()
            if self._fresh() and (self._encrypting is None or not self._encrypting.is_alive()):
                thread = threading.Thread(target=self._encrypt, name="audit-denials", daemon=True)
                thread.start()
                self._encrypting = thread
            return said

    def _take_queued(self) -> None:
        """Hold what is queued, so that it can be said what it is. Called with ``_rows`` held.

        While the queue is open more can come, for as long as the application takes to stop. So no
        more than the queue's own capacity is held: a statement's record beyond it is dropped and
        counted, as a full queue drops it. A denial is not dropped: with as many of them held as the
        queue has room for the rest stay queued, and those that find no room there wait."""
        is_open = self._queue.is_open
        held = list(self._held_rows)
        whole = sum(rec.waits for rec in held)
        taken = dropped = 0
        while taken < self._capacity and not (is_open and whole >= self._capacity):
            batch = self._queue.drain(self._batch_size, 0.0)
            if not batch:
                break
            taken += len(batch)
            for rec in batch:
                if is_open and not rec.waits and len(held) >= self._capacity:
                    self._drops.add(rec)
                    dropped += 1
                else:
                    held.append(rec)
                    whole += rec.waits
        self._held_rows = held
        if dropped:
            self._queue.settle(dropped)

    def _fresh(self) -> list[AuditRecord]:
        """The held denials whose text is not encrypted for the file. ``_file_turn`` is held."""
        return [rec for rec in self._held_rows if rec.waits and id(rec) not in self._kept_denials]

    def _encrypt(self) -> None:
        """Make the file's row of each held denial, on a thread of its own that nothing waits for
        without a limit: a key service that does not answer holds up its own org's denials only."""
        while True:
            with self._file_turn:
                fresh = [] if self._finished else self._fresh()
                if not fresh:
                    self._encrypting = None
                    return
            for rec in fresh:
                said = self._denial(rec)
                with self._file_turn:
                    self._kept_denials[id(rec)] = (rec, said)
            with self._file_turn:
                if not self._finished:
                    self._save()

    def _denial(self, rec: AuditRecord) -> dict[str, Any] | None:
        """``rec`` as a file holds it; None when it can only be counted."""
        try:
            row = rec.row(None, None)
            env = None if rec.meter_pool is None else rec.model_env
            return kept_files.denial(row, env, self._when_made(rec))
        except Exception as exc:
            log.error("audit record not kept (%s): %s", rec.name, refusal(exc))
            return None

    def _queued(self) -> int:
        """How many accepted records are neither held nor dealt with."""
        metering = sum(held.pending for held in list(self._held_meters.values()))
        return max(self._queue.pending - len(self._held_rows) - self._landed - metering, 0)

    def _save(self) -> tuple[int, int]:
        """Save the held records and every gap no entry holds. Called with ``_file_turn`` held."""
        # The commit under way is read first: one that fails is in doubt before it is not under way.
        asked, doubt = self._asked, self._doubt
        named = [asked, None if doubt is None else doubt[0]]
        running = sorted({written.transaction for written in named if written is not None})
        with self._rows:
            held = self._held_rows
            behind = self._queued()
        waiting = [rec for rec in held if rec.waits]
        known = self._kept_denials
        self._kept_denials = {id(rec): known[id(rec)] for rec in waiting if id(rec) in known}
        whole = {key: said for key, (_rec, said) in self._kept_denials.items() if said is not None}
        denials = [whole[id(rec)] for rec in waiting if id(rec) in whole]
        counted = [rec for rec in held if id(rec) not in whole]
        if len(waiting) >= self._capacity:
            # What stays queued behind them (_take_queued) is not known one by one, but how many.
            counted += [waiting[-1]] * behind
        gaps = [gap.row() for gap in self._drops.left(counted)]
        self._save_file(gaps, denials, running)
        return sum(gap["missing"] for gap in gaps), len(denials)

    def _save_file(
        self, gaps: list[dict[str, Any]], denials: list[dict[str, Any]], running: list[int]
    ) -> None:
        something = bool(gaps or denials)
        if self._own_file is None:
            if self._gap_files is None or not something:
                return
            self._own_file = kept_files.OwnFile(self._gap_files.at, self.record_db.search_path)
        said = (gaps, denials, running)
        if said == self._said:
            return
        try:
            self._own_file.save(*said, self._ahead())
        except OSError as exc:
            if self.file_error is None:
                log.error("what the audit log lacks could not be kept for a later start: %s", exc)
            self.file_error = str(exc)
            return
        self._said, self.file_error = said, None
        if not something:
            # Its lock goes with it. What is kept later is a file of another name: a process that
            # looks at this one may still be about to remove its lock.
            self._own_file.release()
            self._own_file = self._said = None

    def _name_commit(self, written: "Written") -> None:
        """``written`` is about to be committed. A file that holds its records says so first: a
        process killed before the store has answered leaves it to the store to say."""
        self._asked = written
        if self.keeping or self._stopping.is_set():
            _kept(self)

    def finish(self) -> None:
        """Nothing more will be written or kept here: let another process take the file up."""
        with self._file_turn:
            self._finished = True
            if self._own_file is not None:
                self._own_file.release()

    def stop(self, until: float) -> None:
        """Stop accepting records and write what is queued, trying no longer than ``until``.

        The writer is asked to stop by a flag it checks, not by cancelling its task: a task
        cancelled before its first step never runs at all, and the records already queued behind a
        writer that had not started yet would be dropped without a word."""
        self._drain_until = until
        self._stopping.set()
        self._queue.close()

    def end_call(self) -> None:
        """End a call to a store that hangs, begun before the stop, so the drain can finish."""
        call = self._call
        if call is not None:
            call.expire("the audit writer is shutting down")

    def join(self, seconds: float) -> bool:
        return self._thread is None or self._thread.join(max(seconds, 0.0))


class AuditWriter:
    """This process's audit writer: a :class:`StoreWriter` for each record store that has records,
    and the thread that finds what earlier processes left (:mod:`provisa.audit.gap_files`)."""

    def __init__(
        self,
        *,
        gap_files: "GapFiles | None" = None,
        served: "Callable[[Any], bool]" = _is_served,
        look_s: float = _LOOK_S,
        retry_s: float = RETRY_INTERVAL_S,
        erased: "Callable[[Any, set[str]], Awaitable[dict[str, datetime]]]" = _erased,
        control_plane: "Callable[[], Any | None]" = _control_plane,
        clock: ControlClock | None = None,
        **options: Any,  # Any: each store writer's own (StoreWriter)
    ) -> None:
        self._gap_files = gap_files
        self._served = served
        self._look_s = look_s
        self._retry_s = retry_s
        self._erased = erased
        self._control_plane = control_plane
        self._clock = ControlClock() if clock is None else clock
        self._options = {
            "erased": erased,
            "control_plane": control_plane,
            "control_time": self._clock.of,
            **options,
        }
        # By the id of its record store, which the writer holds, so no id is reused meanwhile.
        self._stores: dict[int, StoreWriter] = {}
        # Those let go, until each has written what it still had.
        self._leaving: list[StoreWriter] = []
        self._lock = threading.Lock()
        self._open = False
        self._stopping = threading.Event()
        self._looker: "LongLived | None" = None
        # When a file whose org is not served here is next asked about; and those known to wait.
        self._ask_at: dict[Path, float] = {}
        self._waiting: set[Path] = set()
        # When the control database's clock is next read, and each file next looked through for
        # the accounts removed since (_name_removed).
        self._clock_at = 0.0
        self._removed_at: dict[Path, float] = {}
        # The locks found alone there at the last look (gap_files.clear_locks).
        self._alone: set[str] = set()
        # What is wrong with the folder itself, or with a lock left alone there; and with a file of
        # an org not served here.
        self._folder_error: str | None = None
        self._file_errors: dict[Path, str] = {}
        # Ends the thread that keeps what the logs lack while the application stops.
        self._closed = threading.Event()
        self._keeper: threading.Thread | None = None
        # REQ-1174: the answers being sent that hold records for this writer, by id. Read whole or
        # written at one key, each in one step of the interpreter: a finalizer may take no lock.
        self._answers: "dict[int, weakref.ref[Answer]]" = {}
        self._closing = False

    def start(self) -> "AuditWriter":
        """Accept records. Called once, at application startup — never by a request."""
        from provisa.core.connection_loop import spawn_long_lived

        if self._stopping.is_set():
            raise RuntimeError("audit writer is shut down; it cannot be started again")
        if not self._open:
            if self._gap_files is not None:
                self._looker = contextvars.Context().run(
                    spawn_long_lived, self._look(self._gap_files), name="audit-gap-files"
                )
            self._open = True
        return self

    def enqueue(self, record: AuditRecord, event: Event | None = None) -> None:
        """Hand ``record`` to its store's writer and return; a record nothing comes of
        (:attr:`AuditRecord.is_read` false) is not queued. When that store's queue is full, a record
        that :attr:`~AuditRecord.waits` does so for the request's remaining deadline and then raises
        :class:`AuditQueueFull`; any other is dropped and counted.
        Raises RuntimeError when the application has not started this writer, or has stopped it.
        ``event``: the outcome of a record made before it was known, joined to it on the writer's
        thread."""
        # REQ-1882 sanctioned hop: the INSERT of an audit row is the one piece of a request's
        # work nothing in the request reads back, so it is handed here to the writer's own thread
        # (maintainer decision 2026-10-01). The request does the queue put and nothing else: the
        # thread of an org served here was started when its runtime was built (provisa/api/app.py).
        # Only a store let go since (:meth:`_let_go`) has its thread started again by a record.
        # REQ-596: the writer's thread is not woken for a record that appends no row. What else
        # comes of it (a meter, a grant marked used, a Hot count) is the same a poll later.
        # REQ-2403: a record nothing comes of (no row, no meter, no grant to mark, no Hot count)
        # is never queued, so the writer's thread does no work for it. The request still notes it:
        # a compiled adapter keeps each of its records, owed or not (kept_reads.owed).
        answer = record.answer
        if answer is not None:
            record = replace(record, answer=None)
        if record.is_read and (answer is None or not self._held_by(answer, record, event)):
            self.hand_over(record, event)
        enqueued = request_records.get()
        if enqueued is not None:
            enqueued.append(record)

    def _held_by(self, answer: "Answer", record: AuditRecord, event: Event | None) -> bool:
        """Whether ``answer`` holds ``record`` until it has been sent (REQ-1174), known here so that
        a stop hands over what it finds held. None is held once this writer is closing."""
        if self._closing or not answer.hold(record, event, self):
            return False
        self._answers[id(answer)] = weakref.ref(answer)
        if self._closing:  # since it was asked above: the stop may have looked before this one
            answer.end()
        return True

    def released(self, answer: "Answer") -> None:
        """``answer`` held nothing when it said so. Called from a finalizer too, so it takes no
        lock."""
        self._answers.pop(id(answer), None)
        if answer.waits:  # it was given a record since, whose own entry this may have been
            self._answers[id(answer)] = weakref.ref(answer)

    def _end_answers(self, answers: "dict[int, weakref.ref[Answer]]") -> None:
        """Hand over what ``answers`` hold, each with the bytes sent so far."""
        for found in answers.values():
            answer = found()
            if answer is None:
                continue  # dropped since: its finalizer handed them over
            try:
                answer.end()
            except Exception:
                log.exception("the audit records of an answer being sent were not handed over")

    def hand_over(self, record: AuditRecord, event: Event | None) -> None:
        """Queue ``record`` now: as it is made, or once the answer that held it was sent
        (REQ-1174)."""
        while not self.store(record.record_db).put(record, event):
            pass  # let go as it was found: the next is a fresh one

    def store(self, record_db: Any) -> StoreWriter:
        """The writer of ``record_db``, running. The build of an org's runtime calls this, so no
        request for that org starts a thread (REQ-1882)."""
        found = self._stores.get(id(record_db))
        if found is not None:
            return found
        shield = request_deadline.shielded()
        with shield.lock:  # a request ended by its deadline leaves no thread half started
            shield.settle()
            with self._lock:
                if not self._open or self._stopping.is_set():
                    raise RuntimeError("audit writer is not running")
                found = self._stores.get(id(record_db))
                if found is None:
                    found = StoreWriter(
                        record_db,
                        gap_files=self._gap_files,
                        leave=self._let_go,
                        retry_s=self._retry_s,
                        **self._options,
                    ).start()
                    self._stores[id(record_db)] = found
        return found

    def _let_go(self, store: StoreWriter) -> bool:
        """Whether ``store`` is let go: nothing serves its org from it any more."""
        if self._served(store.record_db):
            return False
        with self._lock:
            if self._stopping.is_set():
                return False
            del self._stores[id(store.record_db)]
            self._leaving = [s for s in self._leaving if not s.join(0)] + [store]
        return True

    def queue_of(self, record_db: Any) -> Queue:
        """The queue of ``record_db``'s records, which a compiled adapter enqueues into without
        Python (REQ-2404)."""
        return self.store(record_db).queue

    def _all(self) -> list[StoreWriter]:
        with request_deadline.holding(self._lock.acquire, self._lock.release):
            return [*self._stores.values(), *self._leaving]

    def flush(self, timeout: float) -> bool:
        """Wait until every record accepted before this call is written. False on timeout."""
        ends = time.monotonic() + timeout
        return all(store.flush(ends - time.monotonic()) for store in self._all())

    def pending(self) -> int:
        return sum(store.pending() for store in self._all())

    @property
    def records_missing(self) -> int:
        return sum(store.records_missing for store in self._all())

    def running(self) -> bool:
        """Whether a record handed to this writer will be read: it has not been stopped, nor have its
        threads (a background shutdown stops every long-lived thread)."""
        return (
            self._open
            and not self._stopping.is_set()
            and (self._looker is None or not self._looker.done())
            and all(store.running() for store in list(self._stores.values()))
        )

    @property
    def last_error(self) -> str | None:
        """Why a writer is holding records, when one is."""
        return next((s.last_error for s in self._all() if s.last_error is not None), None)

    def status(self) -> str:
        """What the writers are holding and why — the text a failed flush is reported with."""
        holding = [store.status() for store in self._all() if store.pending()]
        return "; ".join(holding) or "audit writer: nothing pending"

    async def _look(self, files: "GapFiles") -> None:
        """Hand what other processes left to the writer of the log it is of, for as long as this one
        runs: a process that is being replaced may leave its file after its successor has started."""
        while not self._stopping.is_set():
            await self._read_clock()
            found: dict[str, list[Path]] = {}
            try:
                wrong = kept_files.clear_locks(files.at, self._alone)
                found, aside = kept_files.left_in(files.at)
                kept_files.try_folder(files.at)
                if aside:
                    wrong.append(
                        f"{aside} file(s) kept at a stop could not be entered and are set aside"
                    )
                error = "; ".join(wrong) or None
            except OSError as exc:
                # What cannot be removed once it is entered is not entered.
                error, found = f"the folder {files.at} cannot be used: {exc}", {}
            self._say_folder(error)
            here = {path for paths in found.values() for path in paths}
            self._ask_at = {path: at for path, at in self._ask_at.items() if path in here}
            self._removed_at = {p: at for p, at in self._removed_at.items() if p in here}
            self._file_errors = {p: why for p, why in self._file_errors.items() if p in here}
            self._waiting &= here
            await self._name_removed(here)
            for store in self._all():
                if store.records_missing and store.record_db.search_path not in found:
                    store.nothing_left()
            for schema, paths in found.items():
                try:
                    await self._hand_over(files, schema, paths)
                except Exception as exc:  # the other logs' files are handed over all the same
                    if not self._stopping.is_set():
                        log.error("audit records kept in %s not entered: %s", schema, refusal(exc))
            waited = time.monotonic() + self._look_s
            while time.monotonic() < waited and not self._stopping.wait(
                min(self._look_s, _IDLE_POLL_S)
            ):
                await asyncio.sleep(0)  # a cancel of this thread's task is delivered here

    async def _read_clock(self) -> None:
        plane = self._control_plane()
        if plane is None or time.monotonic() < self._clock_at:
            return
        self._clock_at = time.monotonic() + _REMOVED_S
        try:
            with store_call(_PLANE_S, plane):
                await self._clock.read(plane)
        except Exception as exc:  # carried on from when it was last read
            log.warning("the control database's clock could not be read: %s", refusal(exc))

    async def _name_removed(self, paths: "set[Path]") -> None:
        """Give the denials in ``paths`` the tombstones of the accounts removed since they were kept
        (REQ-1312): a file may wait long for its org's store, or for its org to be served."""
        plane = self._control_plane()
        if plane is None:
            return
        for path in sorted(paths):
            if self._stopping.is_set():
                return
            if time.monotonic() < self._removed_at.get(path, 0.0):
                continue
            self._removed_at[path] = time.monotonic() + _REMOVED_S
            answered = True
            try:
                with kept_files.taken(path) as left:
                    if left is None or not left.denials:
                        continue
                    users = {denied.row["user_id"] for denied in left.denials}
                    answered = False
                    with store_call(_PLANE_S, plane):
                        erased = await self._erased(plane, users)
                    answered = True
                    left.name(_users_now(left.denials, erased))
            except Exception as exc:
                log.error("%s not looked through for removed accounts: %s", path, refusal(exc))
                if not answered:
                    # The files after it are looked through with the next look: a control database
                    # that does not answer holds this one up once.
                    return

    def _say_folder(self, error: str | None) -> None:
        if error is not None and error != self._folder_error:
            log.error("ALERT: audit records a stop could not write are at risk: %s", error)
        self._folder_error = error

    @property
    def kept_error(self) -> str | None:
        """What is wrong with the records kept at a stop: they cannot be kept, or wait for something
        that does not come by itself."""
        if self._folder_error is not None:
            return self._folder_error
        if self._file_errors:
            return next(iter(self._file_errors.values()))
        if self._waiting:
            return f"{len(self._waiting)} file(s) are of an organization this server does not serve"
        errors = (s.file_error or s.left_error for s in self._all())
        return next((error for error in errors if error is not None), None)

    async def _hand_over(self, files: "GapFiles", schema: str, paths: "list[Path]") -> None:
        record_db = files.record_db_of(schema)
        if record_db is not None:
            self._waiting.difference_update(paths)
            for path in paths:
                self._file_errors.pop(path, None)  # its writer says (left_error)
            self.store(record_db).left = paths
            return
        # Its org is not served here, now or any more. One not yet served is asked about seldom.
        for path in paths:
            if time.monotonic() < self._ask_at.get(path, 0.0):
                continue
            try:
                await self._ask_gone(files, schema, path)
            except OrgNotKnown:
                raise  # as little known of the schema's other files: asked again with the next look
            except Exception as exc:  # this file's own: the others are asked about all the same
                if self._stopping.is_set():
                    return
                why = f"{path}: {refusal(exc)}"
                if self._file_errors.get(path) == why:
                    continue
                if isinstance(exc, (OSError, kept_files.NewerFile)):
                    self._file_errors[path] = why
                log.error("audit records kept in %s not entered: %s", schema, why)
            else:
                self._file_errors.pop(path, None)

    async def _ask_gone(self, files: "GapFiles", schema: str, path: Path) -> None:
        """Drop what ``path`` holds when its org was deleted, and say that it waits when not."""
        with kept_files.taken(path) as left:
            if left is None:
                return
            try:
                gone = await files.gone(schema, left)
            except Exception as exc:
                raise OrgNotKnown(refusal(exc)) from exc
            if gone is not None:
                self._ask_at[path] = time.monotonic() + _STAY_S
            if gone is False and path not in self._waiting:
                self._waiting.add(path)
                log.error(
                    "%d audit record(s) kept at a stop wait for the organization of %s to be "
                    "served here",
                    left.missing,
                    schema,
                )
            if gone:
                left.done = True
                log.error(
                    "the audit log in %s is gone: its organization or environment has been "
                    "deleted. %d record(s) kept for it at a stop dropped",
                    schema,
                    left.missing,
                )

    def keep_from_now(self) -> None:
        """The application is stopping: keep what each log lacks now, and again as that changes,
        until :meth:`close` is done. The steps of the stop before it may fail, or wait on a store or
        on a client until the process is killed. An answer that holds records from one look to the
        next is not waited for. The stop signal's thread and the shutdown's both
        call this."""
        with self._lock:
            if self._keeper is not None:
                return
            # A thread of its own: the threads the application starts for its work are being ended.
            self._keeper = threading.Thread(target=self._keep_on, name="audit-keeper", daemon=True)
            self._keeper.start()

    def _keep_on(self) -> None:
        before: "dict[int, weakref.ref[Answer]]" = {}
        while True:
            held = self._answers.copy()
            self._end_answers({at: ref for at, ref in held.items() if before.get(at) is ref})
            before = held
            stores = self._all()
            for store in stores:  # each thread waits for its queue as it was told before
                store.keeping = True
            for store in stores:
                _kept(store)
            if self._closed.wait(_KEEP_S):
                return

    def close(self, timeout: float) -> int:
        """Stop accepting records, write what is queued, stop the threads. Returns the number of
        records that could not be written within ``timeout`` (reported at error, then given up:
        a writer being shut down does not keep retrying a store that is gone). Every store's writer
        has the whole of ``timeout``: they stop side by side."""
        self._closing = True
        self._end_answers(self._answers.copy())
        with self._lock:
            self._stopping.set()
            stores = [*self._stores.values(), *self._leaving]
        begun = time.monotonic()
        ends = begun + timeout
        for store in stores:
            store.stop(ends)
        for store in stores:  # before anything here waits for a store
            _kept(store)
        patient = begun + min(timeout, _CALL_AT_STOP_S)
        for store in stores:
            if not store.join(patient - time.monotonic()):
                store.end_call()
        # The rest of the budget, the denials' encryption, the drain's last attempt, and what a
        # cancelled call takes to end.
        last = max(ends, time.monotonic()) + self._retry_s + _KEY_S + _LAST_TRY_S + 1.0
        self._closed.set()
        for store in stores:
            store.given_up = not store.join(last - time.monotonic())
        keys = time.monotonic() + _KEY_S  # for all of them together
        for store in stores:
            _kept(store, max(keys - time.monotonic(), 0.0))
            if not store.given_up:
                store.finish()
            else:
                log.error(
                    "audit writer did not finish within %.1fs: %d record(s) unwritten",
                    timeout,
                    store.pending(),
                )
        if self._looker is not None:
            self._looker.join(last - time.monotonic())
        return sum(store.pending() for store in stores)


def _kept(store: StoreWriter, key_s: float = 0.0) -> None:
    """Keep what ``store``'s log lacks (:meth:`StoreWriter.keep`); a failure of one keeps no other
    out."""
    try:
        store.keep(key_s)
    except Exception:
        log.exception("what the audit log in %s lacks was not kept", store.record_db.search_path)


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
            _writer = AuditWriter(gap_files=kept_files.GapFiles(kept_files.folder())).start()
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


def kept_error() -> str | None:
    """What is wrong with the records this node's folder keeps (:attr:`AuditWriter.kept_error`)."""
    writer = _writer
    return None if writer is None else writer.kept_error


def keep_audit_records() -> None:
    """The application begins to stop: what the audit log lacks is kept from now on, whatever
    becomes of the stop (:meth:`AuditWriter.keep_from_now`). Called at the stop signal, and again as
    the shutdown begins, for a stop that no signal began."""
    writer = _writer
    if writer is not None:
        writer.keep_from_now()


def audit_records_kept[**P](
    lifespan: "Callable[P, contextlib.AbstractAsyncContextManager[None]]",
) -> "Callable[P, contextlib.AbstractAsyncContextManager[None]]":
    """``lifespan``, an application's, with what the audit log lacks kept from the moment it ends,
    and the writer stopped whatever becomes of its own steps: one may fail, or wait, where the audit
    store does, for they are often in the same server."""

    @contextlib.asynccontextmanager
    @wraps(lifespan)
    async def kept(*args: P.args, **kwargs: P.kwargs) -> "AsyncIterator[None]":
        try:
            async with lifespan(*args, **kwargs):
                yield
                keep_audit_records()
        finally:
            # Nothing, when the lifespan's shutdown came to it.
            await asyncio.to_thread(shutdown_audit_writer)

    return kept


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

    keep_audit_records()
    with _writer_lock:
        # The lane first: a start it is committing may still leave an outcome with the writer.
        close_lane(min(timeout, _CALL_AT_STOP_S))
        writer, _writer = _writer, None
    return 0 if writer is None else writer.close(timeout)
