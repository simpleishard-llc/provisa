# Copyright (c) 2026 Kenneth Stott
# Canary: 4d7b19e6-a025-4c3f-9e78-f16c83b5d240
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The audit records a full queue dropped (REQ-2410), and those whose request failed for want of
room in it (a denial's): counted as they are lost, and written as gap entries once the store is back.

A gap entry says that the log of one org lacks a number of records between two times. The counts
are in this process's memory until it is written. A process that stops in order keeps those not
written in a file (:mod:`provisa.audit.gap_files`); one killed before then leaves no entry.

What else was owed for a dropped record, its metering and the grants its statement used, is no
part of the log and is kept here too, as counts (:meth:`Drops.take_owed`), for the writer to save.
"""

# Requirements: REQ-2410

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from collections.abc import Iterable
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


type _Key = tuple[int, str | None, str]


def _key(gap: Gap) -> _Key:
    return (id(gap.record_db), gap.tenant_id, gap.region)


def _joined(one: Gap, other: Gap) -> Gap:
    return replace(
        one,
        missing=one.missing + other.missing,
        first=min(one.first, other.first),
        last=max(one.last, other.last),
        since=min(one.since, other.since),
        latest=max(one.latest, other.latest),
    )


class Owed(NamedTuple):
    """What dropped records still owe: (control plane, org, statements) to meter, and (store, user,
    role) grants used."""

    meters: list[tuple[Any, str, int]]
    used: list[tuple[Any, str, str]]


@dataclass
class _Tally:
    gaps: "dict[_Key, Gap]" = field(default_factory=dict)
    # Those whose entry is being written: what is dropped meanwhile is a gap of its own.
    writing: "dict[_Key, Gap]" = field(default_factory=dict)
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
        tally = self._tally
        return sum(gap.missing for gap in [*tally.gaps.values(), *tally.writing.values()])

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
        # A statement whose start is in the log is not missing from it: its outcome is. A denial is
        # missing all the same: its reports read outcomes.
        denied = record.status_code == 403  # noqa: PLR2004 - HTTP Forbidden
        missing = record.appends_row and (record.start_id is None or denied)
        outcome = record.appends_row and not missing
        now = time.monotonic()
        with self._held():
            tally = self._tally
            if missing:
                self._miss(
                    Gap(
                        record.record_db,
                        record.tenant_id,
                        record.region,
                        count,
                        first,
                        last,
                        now,
                        now,
                    )
                )
            if record.owes_meter:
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

    def _miss(self, gap: Gap) -> None:
        """Add ``gap`` to its org's. Called with the lock held."""
        key = _key(gap)
        held = self._tally.gaps.get(key)
        self._tally.gaps[key] = gap if held is None else _joined(held, gap)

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
        on for long; or all of them. Each is then :meth:`written` or :meth:`not_written`."""
        now = time.monotonic()
        with self._held():
            tally = self._tally
            due = [
                gap
                for gap in tally.gaps.values()
                if everything
                or now - gap.latest >= self._quiet_s
                or now - gap.since >= self._most_s
            ]
            for gap in due:
                tally.writing[_key(gap)] = tally.gaps.pop(_key(gap))
        return due

    def written(self, gap: Gap) -> None:
        """An entry holds ``gap``."""
        with self._held():
            del self._tally.writing[_key(gap)]

    def not_written(self, gap: Gap) -> None:
        """No entry holds ``gap`` yet: it is one with what has been dropped since."""
        with self._held():
            self._miss(self._tally.writing.pop(_key(gap)))

    def forget_gaps(self) -> int:
        """Their log is gone: no entry will hold these. How many records they count."""
        with self._held():
            missing = self.records_missing
            self._tally.gaps, self._tally.writing = {}, {}
        return missing

    def left(self, unwritten: "Iterable[AuditRecord]") -> list[Gap]:
        """What the log lacks if the process ends now: every gap no entry holds, and ``unwritten``,
        the records accepted and not in the log. A served or failed statement whose start is in the
        log is not missing from it; a denial is, for its reports read outcomes (one here could not be
        kept whole, ``StoreWriter._keep``)."""
        now = time.monotonic()
        with self._held():
            held = [*self._tally.gaps.values(), *self._tally.writing.values()]
        for rec in unwritten:
            if rec.appends_row and (rec.start_id is None or rec.status_code == 403):  # noqa: PLR2004
                at = rec.logged_at
                held.append(Gap(rec.record_db, rec.tenant_id, rec.region, 1, at, at, now, now))
        whole: dict[_Key, Gap] = {}
        for gap in held:
            other = whole.get(_key(gap))
            whole[_key(gap)] = gap if other is None else _joined(other, gap)
        return list(whole.values())
