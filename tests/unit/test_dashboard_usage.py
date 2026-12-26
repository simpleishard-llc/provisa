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

from provisa.api.admin import dashboard_router as router
from provisa.api.errors import ApiError
from provisa.audit.usage_summary import PERIOD_HOURS, UsageRow, summarize_usage

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)


def _row(
    hours_ago: float,
    duration_ms: int,
    *,
    route: str | None = "engine",
    query_hash: str = "h1",
    audit_id: int = 1,
    sources: list[str] | None = None,
) -> UsageRow:
    return UsageRow(
        id=audit_id,
        logged_at=NOW - timedelta(hours=hours_ago),
        duration_ms=duration_ms,
        route=route,
        query_hash=query_hash,
        sources=sources if sources is not None else ["pg"],
    )


def test_the_periods_are_24_hours_7_days_and_30_days():
    assert PERIOD_HOURS == {"24h": 24, "7d": 168, "30d": 720}


def test_queries_are_counted_per_hour_over_the_period_with_the_prior_periods_count():
    rows = [
        _row(0.5, 10),
        _row(0.6, 10),
        _row(23.5, 10),
        _row(30, 10),  # prior period
    ]
    usage = summarize_usage(rows, "24h", NOW)
    assert usage["queries"]["count"] == 3
    assert usage["queries"]["prior_count"] == 1
    hours = usage["queries"]["per_hour"]
    assert len(hours) == 24
    assert hours[-1] == {"hour": (NOW - timedelta(hours=1)).isoformat(), "count": 2}
    assert hours[0] == {"hour": (NOW - timedelta(hours=24)).isoformat(), "count": 1}
    assert sum(h["count"] for h in hours) == 3


def test_the_seven_day_period_reads_seven_days_and_the_seven_before():
    rows = [_row(24 * 3, 10), _row(24 * 10, 10), _row(24 * 20, 10)]
    usage = summarize_usage(rows, "7d", NOW)
    assert usage["queries"]["count"] == 1
    assert usage["queries"]["prior_count"] == 1
    assert len(usage["queries"]["per_hour"]) == 168


def test_cache_hit_rate_and_the_most_missed_query():
    rows = [
        _row(1, 5, route="cache", query_hash="a", audit_id=1),
        _row(1, 50, route="engine", query_hash="b", audit_id=2),
        _row(2, 50, route="direct", query_hash="b", audit_id=3),
        _row(3, 50, route="engine", query_hash="c", audit_id=4),
        _row(30, 5, route="cache", query_hash="a", audit_id=5),
        _row(31, 50, route="engine", query_hash="a", audit_id=6),
    ]
    usage = summarize_usage(rows, "24h", NOW)
    assert usage["cache"]["hit_rate"] == pytest.approx(0.25)
    assert usage["cache"]["prior_hit_rate"] == pytest.approx(0.5)
    # the latest row of the hash missed most often, so its text can be read by its id
    assert usage["cache"]["most_missed"] == {"query_hash": "b", "misses": 2, "audit_id": 2}


def test_p95_and_the_slowest_source():
    rows = [_row(1, d, sources=["fast"]) for d in range(1, 21)] + [
        _row(2, 900, sources=["slow"]),
        _row(2, 1000, sources=["slow", "fast"]),
    ]
    rows += [_row(30, 10, sources=["fast"])]
    usage = summarize_usage(rows, "24h", NOW)
    # 22 times, 1..20, 900 and 1000: rank 0.95 * 21 = 19.95, between 20 and 900
    assert usage["latency"]["p95_ms"] == pytest.approx(20 + 0.95 * 880)
    assert usage["latency"]["prior_p95_ms"] == pytest.approx(10.0)
    assert usage["latency"]["slowest_source"]["source"] == "slow"


def test_a_cache_hit_reads_no_source_so_names_no_slowest_source():
    usage = summarize_usage([_row(1, 9000, route="cache", sources=[])], "24h", NOW)
    assert usage["latency"]["slowest_source"] is None


def test_an_empty_period_has_no_rate_and_no_percentile_never_zero():
    usage = summarize_usage([], "24h", NOW)
    assert usage["queries"]["count"] == 0
    assert usage["queries"]["prior_count"] == 0
    assert usage["cache"] == {"hit_rate": None, "prior_hit_rate": None, "most_missed": None}
    assert usage["latency"] == {"p95_ms": None, "prior_p95_ms": None, "slowest_source": None}


def test_the_window_is_reported():
    usage = summarize_usage([], "30d", NOW)
    assert usage["period"] == "30d"
    assert usage["window_end"] == NOW.isoformat()
    assert usage["window_start"] == (NOW - timedelta(hours=720)).isoformat()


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
