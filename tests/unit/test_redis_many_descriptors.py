# Copyright (c) 2026 Kenneth Stott
# Canary: 8c41d2e7-93f5-4a1b-b6d0-2f7e19c5a364
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Redis in a worker that holds more descriptors than ``select()`` can take.

redis-py before 8.0.1 checked a pooled connection with ``select.select`` in its hiredis parser,
which refuses a descriptor numbered 1024 or higher. In a busy worker every Redis read and write
then raised ``ValueError: filedescriptor out of range in select()``: the response cache stopped
working, and the audit writer's Hot count failed after its rows had landed, so the batch was
reported as an insert that failed."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from provisa.audit.writer import AuditRecord, AuditWriter
from provisa.cache.store import RedisCacheStore
from provisa.core.port_lease import lease_ports
from provisa.core.redis_factory import make_redis
from provisa.encryption import NullEncryption
from provisa.federation.replica_hot import HotCounts
from tests.embedded_redis import start_local_redis

pytestmark = pytest.mark.unit


@pytest.fixture
def url():
    [port] = lease_ports(1)
    server = start_local_redis(port)
    yield server.url()
    server.stop()


def _record(n: int, counts: HotCounts) -> AuditRecord:
    return AuditRecord(
        record_db=object(),
        tenant_id="default",
        user_id="alice",
        role_id="analyst",
        query_text=f"SELECT {n}",
        language="sql",
        table_ids=(7,),
        source="pgwire",
        status_code=200,
        duration_ms=n,
        logged_at=datetime.now(timezone.utc),
        trace_id=None,
        encryption=NullEncryption(),
        meter_pool=None,
        meter_org="default",
        route="engine",
        hot_counts=counts,
        hot_scope="default:prod",
        model_stamp=1,
        model_env="prod",
        enforced={},
        route_reason=None,
        sources=(),
        data_age=None,
        region="default",
        time_travel=None,
        tables=[
            {"id": 7, "source_id": "sales-pg", "schema_name": "public", "table_name": "orders"}
        ],
        query_log=True,
        kind="query",
    )


async def test_the_shared_client_reads_and_writes_past_1024_descriptors(
    url, every_low_descriptor_taken
):
    redis = make_redis(url, decode_responses=False)
    try:
        for n in range(3):  # the second and third borrow the pooled connection again
            await redis.set(f"k{n}", b"v")
            assert await redis.get(f"k{n}") == b"v"
    finally:
        await redis.aclose()


async def test_the_response_cache_keeps_and_answers_past_1024_descriptors(
    url, every_low_descriptor_taken
):
    store = RedisCacheStore(url)
    try:
        assert await store.set("q1", b"rows", ttl=60, tenant_id="t1", table_ids={7})
        for _ in range(2):
            hit = await store.get("q1", tenant_id="t1")
            assert hit is not None and hit.data == b"rows"
        assert await store.invalidate_by_table(7, tenant_id="t1") == 1
        assert await store.get("q1", tenant_id="t1") is None
    finally:
        await store.close()


def test_audit_rows_land_once_and_are_counted_past_1024_descriptors(
    url, every_low_descriptor_taken, monkeypatch
):
    monkeypatch.setattr("provisa.core.settings_registry.value", lambda key: 60)
    counts = HotCounts(url, clock=lambda: 6000.0)  # one bucket for both batches
    inserted: list[dict] = []

    async def _insert(db: object, rows: list[dict]) -> None:
        inserted.extend(rows)

    writer = AuditWriter(
        capacity=1000, batch_size=100, interval_s=0.05, retry_s=0.05, insert=_insert
    ).start()
    try:
        for n in range(1, 4):
            writer.enqueue(_record(n, counts))
        assert writer.flush(5.0)
        writer.enqueue(_record(4, counts))  # a second batch, on the pooled connection again
        assert writer.flush(5.0)
    finally:
        writer.close(5.0)
    assert writer.last_error is None
    assert sorted(row["duration_ms"] for row in inserted) == [1, 2, 3, 4]  # each once
    assert counts.counts("default:prod", [7], 60) == {7: 4.0}
