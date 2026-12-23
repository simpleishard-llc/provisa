# Copyright (c) 2026 Kenneth Stott
# Canary: 4d7b19e6-a025-4c3f-9e78-f16c83b5d240
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The audit records a full queue dropped (REQ-2410): counted as they are dropped, and written as
gap entries once the store is back.

A gap entry says that the log of one org lacks a number of records between two times. The counts
are in this process's memory until it is written: a process killed before then leaves no entry.

What else was owed for a dropped record, its metering and the grants its statement used, is no
part of the log and is kept here too, as counts (:meth:`Drops.take_owed`), for the writer to save.
"""

# Requirements: REQ-2410

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, NamedTuple

from provisa.audit.alerts import count_dropped
from provisa.core import request_deadline

if TYPE_CHECKING:
    from provisa.audit.writer import AuditRecord

log = logging.getLogger(__name__)

#: How often a store that keeps dropping records is reported again.
_ALERT_EVERY_S = 60.0


@dataclass(frozen=True)
class Gap:
    """What one org's log lacks: how many records, and between when."""

    record_db: Any
    tenant_id: str | None
    region: str
    missing: int
    first: datetime
    last: datetime
    # When the first and the last of them were dropped, on the monotonic clock.
    since: float
    latest: float

    def row(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "region": self.region,
            "started_at": self.first,
            "ended_at": self.last,
            "missing": self.missing,
        }


class Owed(NamedTuple):
    """What dropped records still owe: (control plane, org, statements) to meter, and (store, user,
    role) grants used."""

    meters: list[tuple[Any, str, int]]
    used: list[tuple[Any, str, str]]


@dataclass
class _Tally:
    gaps: dict[tuple[int, str | None, str], Gap] = field(default_factory=dict)
    meters: "Counter[tuple[int, str]]" = field(default_factory=Counter)
    pools: dict[int, Any] = field(default_factory=dict)
    used: dict[tuple[int, str, str], tuple[Any, str, str]] = field(default_factory=dict)


class Drops:
    """The dropped records of one process, by org. Any thread adds; the writer's takes."""

    def __init__(self, *, quiet_s: float, most_s: float) -> None:
        self._quiet_s = quiet_s
        self._most_s = most_s
        self._lock = threading.Lock()
        self._tally = _Tally()
        self._alert_at = 0.0

    def _held(self) -> Any:
        return request_deadline.holding(self._lock.acquire, self._lock.release)

    @property
    def records_missing(self) -> int:
        """The records dropped that no gap entry holds yet."""
        return sum(gap.missing for gap in list(self._tally.gaps.values()))

    def add(
        self,
        record: "AuditRecord",
        count: int = 1,
        first: datetime | None = None,
        last: datetime | None = None,
    ) -> None:
        """Count ``count`` records like ``record`` as dropped, the first and the last of them made
        at ``first`` and ``last`` (None: ``record``'s own time)."""
        first = record.logged_at if first is None else first
        last = record.logged_at if last is None else last
        used: tuple[str, ...] = ()
        if record.usage_db is not None and record.used_roles and record.status_code < 400:  # noqa: PLR2004 - HTTP errors
            try:
                used = record.used_roles()
            except Exception:
                # REQ-2410: what a statement used is counted, and never stops it.
                log.exception("role grants used not known for an audit record (%s)", record.name)
        # A statement whose start is in the log is not missing from it: its outcome is.
        missing = record.appends_row and record.start_id is None
        outcome = record.appends_row and record.start_id is not None
        now = time.monotonic()
        with self._held():
            tally = self._tally
            if missing:
                key = (id(record.record_db), record.tenant_id, record.region)
                gap = tally.gaps.get(key)
                if gap is None:
                    gap = Gap(
                        record.record_db, record.tenant_id, record.region, 0, first, last, now, now
                    )
                tally.gaps[key] = replace(
                    gap,
                    missing=gap.missing + count,
                    first=min(gap.first, first),
                    last=max(gap.last, last),
                    latest=now,
                )
            if record.meter_pool is not None:
                tally.pools[id(record.meter_pool)] = record.meter_pool
                tally.meters[(id(record.meter_pool), record.meter_org)] += count
            for role_id in used:
                tally.used[(id(record.usage_db), record.user_id, role_id)] = (
                    record.usage_db,
                    record.user_id,
                    role_id,
                )
            alert = (missing or outcome) and now >= self._alert_at
            if alert:
                self._alert_at = now + _ALERT_EVERY_S
        count_dropped(count if missing else 0, count if outcome else 0)
        if alert:
            log.error(
                "ALERT: the audit queue is full: %s of org %s dropped. The audit store is "
                "unreachable or not keeping up",
                "a statement's audit record" if missing else "the outcome of a recorded statement",
                record.tenant_id,
            )

    def take_owed(self) -> Owed:
        tally = self._tally
        if not tally.meters and not tally.used:
            return Owed([], [])
        with self._held():
            meters, used, pools = tally.meters, tally.used, tally.pools
            tally.meters, tally.used, tally.pools = Counter(), {}, {}
        return Owed([(pools[p], org, n) for (p, org), n in meters.items()], list(used.values()))

    def due(self, *, everything: bool) -> list[Gap]:
        """The gaps to write now: those nothing was added to for a while, and those that have gone
        on for long; or all of them."""
        now = time.monotonic()
        return [
            gap
            for gap in list(self._tally.gaps.values())
            if everything or now - gap.latest >= self._quiet_s or now - gap.since >= self._most_s
        ]

    def written(self, gap: Gap) -> None:
        """An entry holds ``gap``: what has been dropped since it was read stays, as a gap of its
        own that begins where the entry ends."""
        key = (id(gap.record_db), gap.tenant_id, gap.region)
        with self._held():
            now = self._tally.gaps[key]
            if now.missing == gap.missing:
                del self._tally.gaps[key]
            else:
                self._tally.gaps[key] = replace(
                    now, missing=now.missing - gap.missing, first=gap.last, since=gap.latest
                )
