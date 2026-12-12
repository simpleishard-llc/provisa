# Copyright (c) 2026 Kenneth Stott
# Canary: 4b8e2f19-6c3a-4d71-a5e0-9f2d7c1b8e46
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-595 / REQ-544: a write invalidates the ACTING org's response-cache entries — and only them.

Every entry is stored under the acting org's prefix (``cache.tenancy.cache_tenant``: the bound
``current_org``, else the deployment's own org). The GraphQL mutation, Cypher write, raw-SQL write
and admin purge paths used to call ``invalidate_by_table(table_id)`` with no tenant, which targets
the UNPREFIXED index — so an org's entry for the written table survived the write and was served
stale until its TTL ran out. One helper now invalidates, under the same tenant the entries were
written with, and nothing else calls the store directly.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import fakeredis
import pytest

from provisa.cache.store import RedisCacheStore
from provisa.core.redis_factory import SharedRedis

_PROVISA = Path(__file__).resolve().parents[2] / "provisa"


def _store() -> RedisCacheStore:
    store = RedisCacheStore("redis://unused")
    # A real Redis protocol, in memory, behind the client every store holds.
    store._redis = SharedRedis(fakeredis.FakeRedis(server=fakeredis.FakeServer()))
    return store


@pytest.mark.asyncio
async def test_a_write_in_org_a_drops_org_as_entry_and_leaves_org_bs():
    from provisa.cache.tenancy import invalidate_tables
    from provisa.core.request_context import reset_current_org, set_current_org

    store = _store()
    await store.set("q1", b"a-rows", 60, tenant_id="org-a:m1", table_ids={7})
    await store.set("q1", b"b-rows", 60, tenant_id="org-b:m1", table_ids={7})
    state = SimpleNamespace(response_cache_store=store, org_id="default", model_stamp=1)
    token = set_current_org("org-a")
    try:
        await invalidate_tables(state, [7])
    finally:
        reset_current_org(token)
    assert await store.get("q1", tenant_id="org-a:m1") is None
    b = await store.get("q1", tenant_id="org-b:m1")
    assert b is not None and b.data == b"b-rows"


@pytest.mark.asyncio
async def test_an_unbound_request_invalidates_the_deployments_own_org():
    from provisa.cache.tenancy import cache_tenant, invalidate_tables

    store = _store()
    state = SimpleNamespace(response_cache_store=store, org_id="default", model_stamp=1)
    assert cache_tenant(state) == "default:m1"
    await store.set("q1", b"rows", 60, tenant_id="default:m1", table_ids={7})
    await invalidate_tables(state, [7])
    assert await store.get("q1", tenant_id="default:m1") is None


def test_every_invalidation_goes_through_the_tenant_helper():
    """No module calls ``invalidate_by_table`` itself — a direct call is how the tenant got
    dropped (#128-class regression guard). Only the helper and the store define/call it."""
    allowed = {_PROVISA / "cache" / "tenancy.py", _PROVISA / "cache" / "store.py"}
    offenders = [
        f"{p.relative_to(_PROVISA.parent)}:{n}"
        for p in _PROVISA.rglob("*.py")
        if p not in allowed
        for n, line in enumerate(p.read_text().splitlines(), 1)
        if re.search(r"\.invalidate_by_table\(", line)
    ]
    assert offenders == []


@pytest.mark.asyncio
async def test_an_answer_stored_under_one_model_is_not_served_under_the_next():
    """REQ-1914, REQ-1961: every entry is written under the acting place AND the model the
    runtime has loaded (``cache_tenant`` ends ``:m<model stamp>``). The control plane advances
    that stamp, by trigger, in the transaction of any write to the model — a table update, a
    registration, a configuration apply, an MCP table tool — so once the runtime has reloaded,
    an answer stored before the change is under a prefix nothing reads. A column whose
    precision was changed is therefore never replayed with the type it was stored as, whether
    the entry holds rows or a serialized Arrow table."""
    from provisa.cache import raw_sql
    from provisa.cache.tenancy import cache_tenant
    from provisa.core.request_context import reset_current_org, set_current_org

    import pyarrow as pa

    store = _store()
    before = SimpleNamespace(response_cache_store=store, org_id="default", model_stamp=7)
    after = SimpleNamespace(response_cache_store=store, org_id="default", model_stamp=8)
    stored_as = pa.table({"amount": pa.array([1.5], type=pa.float64())})  # the old declaration
    entries = {
        "rows": raw_sql.encode_rows_entry([(1.5,)], ["amount"], None),
        "arrow": raw_sql.encode_arrow_entry(stored_as.schema, stored_as.to_batches(), None),
    }
    token = set_current_org("org-a")
    try:
        assert cache_tenant(before) != cache_tenant(after)
        assert cache_tenant(before).endswith(":m7") and cache_tenant(after).endswith(":m8")
        for key, entry in entries.items():
            await store.set(key, entry, 60, tenant_id=cache_tenant(before), table_ids={7})
        for key, entry in entries.items():
            held = await store.get(key, tenant_id=cache_tenant(before))
            assert held is not None and held.data == entry
            assert await store.get(key, tenant_id=cache_tenant(after)) is None, key
    finally:
        reset_current_org(token)
