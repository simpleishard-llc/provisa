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
Each measure is given for the period and for the period of the same length before it, and each is
aggregated in the audit store: a 30-day period is never read into the server row by row. The audit
table is PostgreSQL's alone (its DDL, ``query_log.AUDIT_SCHEMA_SQL``, and the writer's
``json_to_recordset`` batches), so the aggregates use PostgreSQL's ``percentile_cont`` and
``jsonb_array_elements_text``.

- Queries: every statement the log holds.
- Cache hit rate: of the reads that could have been answered from the cache (a statement that
  succeeded, ran a route, and was not a command), those answered from it (route ``cache``). The
  most-missed query is the statement that missed it most often, with its latest row's id.
- 95th-percentile time: of every statement, as the service level reads it; the slowest source is
  the one whose statements that read it (not from the cache) have the highest.

An empty period has no rate and no percentile: each is None, never 0.
"""

# Requirements: REQ-2428

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import Float, and_, cast, desc, func, literal, select, true
from sqlalchemy.dialects.postgresql import JSONB

from provisa.core.schema_org import query_audit_log

if TYPE_CHECKING:
    from sqlalchemy import ColumnElement

    from provisa.core.database import Connection

#: The dashboard's period switch, in hours.
PERIOD_HOURS: dict[str, int] = {"24h": 24, "7d": 168, "30d": 720}

CACHE_ROUTE = "cache"
COMMAND_ROUTE = "command"
_HOUR = timedelta(hours=1)
_P95 = 0.95
_HTTP_CLIENT_ERROR = 400

_log = query_audit_log.c


def _cacheable() -> "ColumnElement[bool]":
    """A read the cache could have answered: it succeeded, ran a route, and was not a command."""
    return and_(
        _log.status_code < _HTTP_CLIENT_ERROR,
        _log.route.is_not(None),
        _log.route != COMMAND_ROUTE,
    )


def _within(tenant_id: str, lo: datetime, hi: datetime, *, upper_inclusive: bool) -> Any:
    upper = _log.logged_at <= hi if upper_inclusive else _log.logged_at < hi
    return and_(_log.tenant_id == tenant_id, _log.logged_at >= lo, upper)


async def _window(conn: "Connection", where: Any) -> dict[str, Any]:
    """The count, the cache hit rate and the 95th-percentile time of the rows ``where`` selects."""
    cacheable, hit = _cacheable(), _log.route == CACHE_ROUTE
    row = (
        await conn.execute_core(
            select(
                func.count().label("n"),
                func.count().filter(cacheable).label("reads"),
                func.count().filter(and_(cacheable, hit)).label("hits"),
                cast(func.percentile_cont(_P95).within_group(_log.duration_ms), Float).label("p95"),
            ).where(where)
        )
    ).one()
    return {
        "count": int(row.n),
        "hit_rate": row.hits / row.reads if row.reads else None,
        "p95_ms": row.p95,
    }


async def _per_hour(conn: "Connection", where: Any, start: datetime, hours: int) -> list[int]:
    bucket = func.floor(func.extract("epoch", _log.logged_at - literal(start)) / 3600).label("b")
    counts = [0] * hours
    for row in (
        await conn.execute_core(
            select(bucket, func.count().label("n")).where(where).group_by(bucket)
        )
    ).fetchall():
        # A row logged at the window's very end falls in its last hour.
        counts[min(int(row.b), hours - 1)] += int(row.n)
    return counts


async def _most_missed(conn: "Connection", where: Any) -> dict[str, Any] | None:
    """The statement that missed the cache most often, with its latest row's id (whose text the
    audit log's own gated read tells: ``/admin/audit/queries/{id}/text``)."""
    n = func.count().label("n")
    row = (
        await conn.execute_core(
            select(_log.query_hash, n, func.max(_log.id).label("latest"))
            .where(where, _cacheable(), _log.route != CACHE_ROUTE)
            .group_by(_log.query_hash)
            .order_by(desc(n), desc(_log.query_hash))
            .limit(1)
        )
    ).first()
    if row is None:
        return None
    return {"query_hash": row.query_hash, "misses": int(row.n), "audit_id": int(row.latest)}


async def _slowest_source(conn: "Connection", where: Any) -> dict[str, Any] | None:
    """The source whose statements that read it have the highest 95th-percentile time."""
    source = (
        func.jsonb_array_elements_text(cast(_log.sources, JSONB))
        .table_valued("value")
        .alias("read_source")
    )
    p95 = cast(func.percentile_cont(_P95).within_group(_log.duration_ms), Float).label("p95")
    row = (
        await conn.execute_core(
            select(source.c.value, p95)
            .select_from(query_audit_log.join(source, true()))
            .where(where, _log.route.is_distinct_from(CACHE_ROUTE))
            .group_by(source.c.value)
            .order_by(desc(p95), desc(source.c.value))
            .limit(1)
        )
    ).first()
    if row is None:
        return None
    return {"source": row.value, "p95_ms": row.p95}


async def read_usage(
    conn: "Connection", tenant_id: str, period: str, now: datetime
) -> dict[str, Any]:  # REQ-2428
    """The Use measures of ``tenant_id`` over ``period`` ending at ``now`` and over the period
    before it. Each read is bounded by the audit table's ``(tenant_id, logged_at)`` index."""
    hours = PERIOD_HOURS[period]
    start = now - timedelta(hours=hours)
    prior_start = start - timedelta(hours=hours)
    current = _within(tenant_id, start, now, upper_inclusive=True)
    prior = _within(tenant_id, prior_start, start, upper_inclusive=False)
    this, before = await _window(conn, current), await _window(conn, prior)
    per_hour = await _per_hour(conn, current, start, hours)
    return {
        "period": period,
        "window_start": start.isoformat(),
        "window_end": now.isoformat(),
        "queries": {
            "count": this["count"],
            "prior_count": before["count"],
            "per_hour": [
                {"hour": (start + i * _HOUR).isoformat(), "count": n}
                for i, n in enumerate(per_hour)
            ],
        },
        "cache": {
            "hit_rate": this["hit_rate"],
            "prior_hit_rate": before["hit_rate"],
            "most_missed": await _most_missed(conn, current),
        },
        "latency": {
            "p95_ms": this["p95_ms"],
            "prior_p95_ms": before["p95_ms"],
            "slowest_source": await _slowest_source(conn, current),
        },
    }
