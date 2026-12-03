# Copyright (c) 2026 Kenneth Stott
# Canary: 7f42d1c8-9e30-4a6b-b851-f1c8d6e09a3f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Concurrent cold reads of the same whole-table API endpoint make one REST call.

Bug: at boot, two concurrent cold readers of ``bought_together`` each saw a cache miss
and each fetched the full table from the REST API — 2 × 2.9 s, 2 × 16052 rows.

Fix (single-flight): one fetch per cache-table key at a time; a concurrent reader
awaits the in-flight fetch's result instead of calling the API again.
"""

# Requirements: REQ-318, REQ-1661

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock

import pytest

from provisa.api_source.engine_cache import CacheLocation
from provisa.api_source.models import ApiColumn, ApiColumnType, ApiEndpoint, ApiSource


@dataclass
class _FakeAnswer:
    pages: list = field(default_factory=list)
    rows: list = field(default_factory=list)


def _make_endpoint() -> ApiEndpoint:
    return ApiEndpoint(
        source_id="shop",
        path="/products/bought_together",
        table_name="bought_together",
        columns=[
            ApiColumn(name="id", type=ApiColumnType.string),
            ApiColumn(name="name", type=ApiColumnType.string),
        ],
    )


def _make_source() -> ApiSource:
    return ApiSource(id="shop", type="openapi", base_url="https://api.shop.test")


def _make_loc() -> CacheLocation:
    return CacheLocation(catalog="shop", schema="org_1_api_cache", backend="relational")


@pytest.mark.asyncio
async def test_concurrent_cold_reads_make_one_rest_call(monkeypatch):
    """Two concurrent cold reads of the same whole-table API endpoint call REST exactly once."""
    from provisa.api_source import router_integration

    endpoint = _make_endpoint()
    source = _make_source()
    loc = _make_loc()
    rows = [{"id": str(i), "name": f"item {i}"} for i in range(5)]

    # Every call to table_exists returns False (cache miss) for both concurrent reads.
    monkeypatch.setattr(router_integration, "table_exists", AsyncMock(return_value=False))

    # Synchronisation: the first REST call signals when it starts; the second call must
    # arrive before the first call finishes, so we hold the first call until both are waiting.
    first_started = asyncio.Event()
    both_waiting = asyncio.Event()
    fetch_count = 0

    async def _slow_call_endpoint(ep, src, params):
        nonlocal fetch_count
        fetch_count += 1
        first_started.set()
        await both_waiting.wait()  # hold until the second coroutine is also in-flight
        return _FakeAnswer(pages=[], rows=rows)

    # call_endpoint is imported inside the function body, so patch it on its source module.
    import provisa.api_source.contract as _contract

    monkeypatch.setattr(_contract, "call_endpoint", _slow_call_endpoint)
    # answer_rows is a module-level import in router_integration.
    monkeypatch.setattr(router_integration, "answer_rows", lambda ep, ans: (ans.rows, None))

    engine = MagicMock()

    async def _first():
        return await router_integration.handle_api_query(
            endpoint, {}, engine, source=source, ttl=300, loc=loc
        )

    async def _second():
        # Wait until the first call has started its REST fetch, then join in.
        await first_started.wait()
        both_waiting.set()
        return await router_integration.handle_api_query(
            endpoint, {}, engine, source=source, ttl=300, loc=loc
        )

    r1, r2 = await asyncio.gather(_first(), _second())

    assert fetch_count == 1, (
        f"expected 1 REST call for concurrent cold reads of the same table; got {fetch_count}"
    )
    # Both readers get the rows.
    assert r1.rows == rows
    assert r2.rows == rows
    assert not r1.from_cache
    assert not r2.from_cache
