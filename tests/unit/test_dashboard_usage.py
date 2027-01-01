# Copyright (c) 2026 Kenneth Stott
# Canary: 5b1e7c92-3a4d-4f08-9e61-c2d7a8f4b013
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Admin Dashboard's Use cards (REQ-2428 (4)): queries in the period with a per-hour count and
the change from the prior period; the cache hit rate with its change and the most-missed query;
the 95th-percentile query time with its change and the slowest source. Read from the org's query
audit rows, the same record the service-level monitor reads."""

# Requirements: REQ-2428

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from sqlalchemy import insert

from provisa.api.admin import dashboard_router as router
from provisa.api.errors import ApiError
from provisa.audit.usage_summary import PERIOD_HOURS, read_usage
from provisa.core.schema_org import query_audit_log

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)


def _row(
    hours_ago: float,
    duration_ms: int,
    *,
    route: str | None = "engine",
    query_hash: str = "h1",
    sources: list[str] | None = None,
    status_code: int = 200,
    tenant_id: str = "acme",
) -> dict:
    return {
        "tenant_id": tenant_id,
        "user_id": "alice",
        "role_id": "analyst",
        "query_hash": query_hash,
        "table_names": [],
        "source": "pgwire",
        "status_code": status_code,
        "duration_ms": duration_ms,
        "region": "default",
        "route": route,
        "sources": sources if sources is not None else ["pg"],
        "logged_at": NOW - timedelta(hours=hours_ago),
    }


async def _usage(control_plane, rows: list[dict], period: str = "24h") -> dict:
    db = control_plane.org()
    async with db.acquire() as conn:
        for row in rows:
            await conn.execute_core(insert(query_audit_log).values(**row))
        return await read_usage(conn, "acme", period, NOW)


def test_the_periods_are_24_hours_7_days_and_30_days():
    assert PERIOD_HOURS == {"24h": 24, "7d": 168, "30d": 720}


@pytest.mark.asyncio
async def test_queries_are_counted_per_hour_over_the_period_with_the_prior_periods_count(
    control_plane,
):
    usage = await _usage(
        control_plane,
        [
            _row(0.5, 10),
            _row(0.6, 10),
            _row(23.5, 10),
            _row(30, 10),  # prior period
            _row(1, 10, tenant_id="other"),  # another org's
        ],
    )
    assert usage["queries"]["count"] == 3
    assert usage["queries"]["prior_count"] == 1
    hours = usage["queries"]["per_hour"]
    assert len(hours) == 24
    assert hours[-1] == {"hour": (NOW - timedelta(hours=1)).isoformat(), "count": 2}
    assert hours[0] == {"hour": (NOW - timedelta(hours=24)).isoformat(), "count": 1}
    assert sum(h["count"] for h in hours) == 3


@pytest.mark.asyncio
async def test_the_seven_day_period_reads_seven_days_and_the_seven_before(control_plane):
    usage = await _usage(
        control_plane, [_row(24 * 3, 10), _row(24 * 10, 10), _row(24 * 20, 10)], "7d"
    )
    assert usage["queries"]["count"] == 1
    assert usage["queries"]["prior_count"] == 1
    assert len(usage["queries"]["per_hour"]) == 168


@pytest.mark.asyncio
async def test_cache_hit_rate_and_the_most_missed_query(control_plane):
    usage = await _usage(
        control_plane,
        [
            _row(1, 5, route="cache", query_hash="a"),
            _row(3, 50, route="engine", query_hash="b"),
            _row(1, 50, route="direct", query_hash="b"),
            _row(3, 50, route="engine", query_hash="c"),
            # not reads the cache could have answered: a command, a refusal, a failure
            _row(1, 50, route="command", query_hash="d"),
            _row(1, 50, route=None, query_hash="d", status_code=403),
            _row(1, 50, route="engine", query_hash="d", status_code=500),
            _row(30, 5, route="cache", query_hash="a"),
            _row(31, 50, route="engine", query_hash="a"),
        ],
    )
    assert usage["cache"]["hit_rate"] == pytest.approx(0.25)
    assert usage["cache"]["prior_hit_rate"] == pytest.approx(0.5)
    missed = usage["cache"]["most_missed"]
    assert (missed["query_hash"], missed["misses"]) == ("b", 2)
    # the latest of its rows, whose text the audit log's gated read tells
    async with control_plane.org().acquire() as conn:
        latest = (
            await conn.execute_core(
                query_audit_log.select()
                .with_only_columns(query_audit_log.c.id)
                .where(query_audit_log.c.query_hash == "b")
                .order_by(query_audit_log.c.logged_at.desc())
            )
        ).first()
    assert missed["audit_id"] == latest[0]


@pytest.mark.asyncio
async def test_p95_and_the_slowest_source(control_plane):
    rows = [_row(1, d, sources=["fast"]) for d in range(1, 21)] + [
        _row(2, 900, sources=["slow"]),
        _row(2, 1000, sources=["slow", "fast"]),
        _row(30, 10, sources=["fast"]),
    ]
    usage = await _usage(control_plane, rows)
    # 22 times, 1..20, 900 and 1000: rank 0.95 * 21 = 19.95, between 20 and 900
    assert usage["latency"]["p95_ms"] == pytest.approx(20 + 0.95 * 880)
    assert usage["latency"]["prior_p95_ms"] == pytest.approx(10.0)
    assert usage["latency"]["slowest_source"]["source"] == "slow"
    assert usage["latency"]["slowest_source"]["p95_ms"] == pytest.approx(900 + 0.95 * 100)


@pytest.mark.asyncio
async def test_a_cache_hit_read_no_source_so_names_no_slowest_source(control_plane):
    usage = await _usage(control_plane, [_row(1, 9000, route="cache", sources=["pg"])])
    assert usage["latency"]["slowest_source"] is None


@pytest.mark.asyncio
async def test_an_empty_period_has_no_rate_and_no_percentile_never_zero(control_plane):
    usage = await _usage(control_plane, [])
    assert usage["queries"]["count"] == 0
    assert usage["queries"]["prior_count"] == 0
    assert usage["cache"] == {"hit_rate": None, "prior_hit_rate": None, "most_missed": None}
    assert usage["latency"] == {"p95_ms": None, "prior_p95_ms": None, "slowest_source": None}


@pytest.mark.asyncio
async def test_the_window_is_reported(control_plane):
    usage = await _usage(control_plane, [], "30d")
    assert usage["period"] == "30d"
    assert usage["window_end"] == NOW.isoformat()
    assert usage["window_start"] == (NOW - timedelta(hours=720)).isoformat()
    assert len(usage["queries"]["per_hour"]) == 720


def _request():
    return SimpleNamespace(state=SimpleNamespace(identity=SimpleNamespace(user_id="alice")))


@pytest.mark.asyncio
async def test_the_usage_read_is_gated_on_observability(monkeypatch):
    asked: list[str] = []

    def _refuse(_request, capability):
        asked.append(capability)
        raise ApiError(403, "auth.missing_capability", f"Missing capability: {capability!r}")

    monkeypatch.setattr(router, "require_capability_request", _refuse)
    with pytest.raises(ApiError) as exc:
        await router.read_usage(_request(), "24h")
    assert exc.value.status_code == 403
    assert asked == ["observability"]


@pytest.mark.asyncio
async def test_an_unknown_period_is_refused(monkeypatch):
    monkeypatch.setattr(router, "require_capability_request", lambda _r, _c: None)
    with pytest.raises(ApiError) as exc:
        await router.read_usage(_request(), "1y")
    assert (exc.value.status_code, exc.value.code) == (400, "dashboard.unknown_period")


@pytest.mark.asyncio
async def test_with_the_audit_log_off_the_usage_is_refused_as_no_data(monkeypatch):
    monkeypatch.setattr(router, "require_capability_request", lambda _r, _c: None)
    monkeypatch.setattr(router, "query_log_on", lambda: False)
    with pytest.raises(ApiError) as exc:
        await router.read_usage(_request(), "24h")
    assert (exc.value.status_code, exc.value.code) == (409, "query.audit_log_off")


@pytest.mark.asyncio
async def test_the_usage_is_read_from_the_acting_orgs_audit_rows(control_plane, monkeypatch):
    from provisa.audit.query_log import log_query
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.encryption import NullEncryption

    db = control_plane.org()
    for tenant in ("acme", "other"):
        await log_query(
            db,
            tenant_id=tenant,
            user_id="alice",
            role_id="analyst",
            query_text="SELECT 1",
            language="sql",
            table_ids=[],
            table_names=[],
            source="pgwire",
            status_code=200,
            duration_ms=7,
            encryption=NullEncryption(),
            region="default",
        )
    monkeypatch.setattr(router, "require_capability_request", lambda _r, _c: None)
    monkeypatch.setattr(router, "query_log_on", lambda: True)
    monkeypatch.setattr(router, "_record_pool", lambda: db)
    token = set_current_org("acme")
    try:
        usage = await router.read_usage(_request(), "24h")
    finally:
        reset_current_org(token)
    assert usage["queries"]["count"] == 1
    assert usage["latency"]["p95_ms"] == pytest.approx(7.0)
