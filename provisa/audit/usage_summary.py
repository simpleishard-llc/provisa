# Copyright (c) 2026 Kenneth Stott
# Canary: 7d2f4a18-9c6e-4b31-a8d5-e3f1b6c09a72
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How an org is used over a period, for the Admin Dashboard's Use cards (REQ-2428 (4)).

Read from the org's query audit rows (``query_audit_log``), the record the service-level monitor
reads (:mod:`provisa.audit.sla_monitor`), so the dashboard and the service level cannot disagree.
Each measure is given for the period and for the period of the same length before it.

A row answered from the response cache has the route ``cache``; any other route is a miss. The
source a row read is each id in its ``sources``. An empty period has no rate and no percentile:
each is None, never 0.
"""

# Requirements: REQ-2428

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from provisa.audit.sla_monitor import _percentile_cont
from provisa.core.schema_org import query_audit_log

if TYPE_CHECKING:
    from collections.abc import Sequence

    from provisa.core.database import Connection

#: The dashboard's period switch, in hours.
PERIOD_HOURS: dict[str, int] = {"24h": 24, "7d": 168, "30d": 720}

CACHE_ROUTE = "cache"
_HOUR = timedelta(hours=1)
_P95 = 0.95


@dataclass(frozen=True)
class UsageRow:
    """The columns of one audit row the measures read."""

    id: int
    logged_at: datetime
    duration_ms: int
    route: str | None
    query_hash: str
    sources: list[str]


def _p95(rows: "Sequence[UsageRow]") -> float | None:
    if not rows:
        return None
    return _percentile_cont(sorted(float(r.duration_ms) for r in rows), _P95)


def _hit_rate(rows: "Sequence[UsageRow]") -> float | None:
    if not rows:
        return None
    return sum(1 for r in rows if r.route == CACHE_ROUTE) / len(rows)


def _most_missed(rows: "Sequence[UsageRow]") -> dict[str, Any] | None:
    """The statement that missed the cache most often, with its latest row's id (whose text the
    audit log's own gated read tells: ``/admin/audit/queries/{id}/text``)."""
    misses = [r for r in rows if r.route != CACHE_ROUTE]
    if not misses:
        return None
    counts = Counter(r.query_hash for r in misses)
    query_hash, count = max(counts.items(), key=lambda kv: (kv[1], kv[0]))
    latest = max((r for r in misses if r.query_hash == query_hash), key=lambda r: r.logged_at)
    return {"query_hash": query_hash, "misses": count, "audit_id": latest.id}


def _slowest_source(rows: "Sequence[UsageRow]") -> dict[str, Any] | None:
    """The source whose statements have the highest 95th-percentile time."""
    by_source: dict[str, list[UsageRow]] = defaultdict(list)
    for r in rows:
        for source in r.sources:
            by_source[source].append(r)
    if not by_source:
        return None
    timed = {source: _p95(source_rows) for source, source_rows in by_source.items()}
    source = max(timed, key=lambda s: (timed[s], s))
    return {"source": source, "p95_ms": timed[source]}


def summarize_usage(
    rows: "Sequence[UsageRow]", period: str, now: datetime
) -> dict[str, Any]:  # REQ-2428
    """The Use measures of ``period`` ending at ``now`` and of the period before it, from
    ``rows`` (any rows outside both are ignored)."""
    hours = PERIOD_HOURS[period]
    start = now - timedelta(hours=hours)
    prior_start = start - timedelta(hours=hours)
    current = [r for r in rows if start <= r.logged_at <= now]
    prior = [r for r in rows if prior_start <= r.logged_at < start]

    per_hour = [0] * hours
    for r in current:
        per_hour[min(int((r.logged_at - start) / _HOUR), hours - 1)] += 1

    return {
        "period": period,
        "window_start": start.isoformat(),
        "window_end": now.isoformat(),
        "queries": {
            "count": len(current),
            "prior_count": len(prior),
            "per_hour": [
                {"hour": (start + i * _HOUR).isoformat(), "count": n}
                for i, n in enumerate(per_hour)
            ],
        },
        "cache": {
            "hit_rate": _hit_rate(current),
            "prior_hit_rate": _hit_rate(prior),
            "most_missed": _most_missed(current),
        },
        "latency": {
            "p95_ms": _p95(current),
            "prior_p95_ms": _p95(prior),
            "slowest_source": _slowest_source(current),
        },
    }


async def read_usage(
    conn: "Connection", tenant_id: str, period: str, now: datetime
) -> dict[str, Any]:  # REQ-2428
    """:func:`summarize_usage` over ``tenant_id``'s audit rows of the period and the one before.
    The read is bounded by the audit table's ``(tenant_id, logged_at)`` index."""
    log = query_audit_log.c
    prior_start = now - timedelta(hours=2 * PERIOD_HOURS[period])
    result = await conn.execute_core(
        select(
            log.id, log.logged_at, log.duration_ms, log.route, log.query_hash, log.sources
        ).where(
            log.tenant_id == tenant_id,
            log.logged_at >= prior_start,
            log.logged_at <= now,
        )
    )
    rows = [
        UsageRow(
            id=r.id,
            logged_at=r.logged_at,
            duration_ms=r.duration_ms,
            route=r.route,
            query_hash=r.query_hash,
            # A row written before the statement's sources were recorded read none we know of.
            sources=list(r.sources or ()),
        )
        for r in result.fetchall()
    ]
    return summarize_usage(rows, period, now)
