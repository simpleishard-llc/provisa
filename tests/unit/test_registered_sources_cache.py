# Copyright (c) 2026 Kenneth Stott
# Canary: 5e2a7c1e-9d4a-4f2b-8a7d-6c1e2f5b9a3d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1892: `registered_sources`' per-instance, generation-keyed cache.

Confirms `registered_sources` (provisa.federation.registry_view) no longer re-runs
`source_repo.list_in_production` on every call for the same schema generation, does invalidate on a
schema_version bump, and never lets one `state` instance's cache leak into another's -- mirrors
tests/unit/test_registered_tables_cache.py, REQ-1882's equivalent suite for `registered_tables`.
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from provisa.federation import registered_sources_cache, registered_tables_cache, registry_view


class _NoApiRows:
    """A connection that holds no ``api_sources`` row (registry_view._attach_api_places)."""

    async def execute_core(self, _stmt):
        return SimpleNamespace(fetchall=lambda: [])


class _Acquire:
    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *exc):
        return False


def _state(schema_boot_id="boot-1", schema_version=1):
    conn = _NoApiRows()
    db = SimpleNamespace(acquire=lambda: _Acquire(conn))
    return SimpleNamespace(
        config=SimpleNamespace(sources=[], tables=[]),
        model_db=db,
        tenant_db=db,
        schema_boot_id=schema_boot_id,
        schema_version=schema_version,
    )


_ROW = {
    "id": "src1",
    "type": "postgresql",
    "host": "h",
    "port": 5432,
    "password_ref": "",
}


@pytest.mark.asyncio
async def test_second_call_same_generation_is_a_cache_hit_and_skips_fetch(monkeypatch):
    state = _state()
    calls = {"n": 0}

    async def _list_all(conn):
        calls["n"] += 1
        return [_ROW]

    monkeypatch.setattr("provisa.core.repositories.source.list_in_production", _list_all)

    first = await registry_view.registered_sources(state)
    second = await registry_view.registered_sources(state)

    assert calls["n"] == 1  # source_repo.list_all ran only once -- the second call was a cache hit
    assert first == second


@pytest.mark.asyncio
async def test_schema_version_bump_invalidates(monkeypatch):
    state = _state(schema_version=1)
    calls = {"n": 0}

    async def _list_all(conn):
        calls["n"] += 1
        return [_ROW]

    monkeypatch.setattr("provisa.core.repositories.source.list_in_production", _list_all)

    await registry_view.registered_sources(state)
    state.schema_version = 2
    await registry_view.registered_sources(state)

    assert calls["n"] == 2  # the generation moved, so the second call was a real re-fetch


@pytest.mark.asyncio
async def test_explicit_conn_bypasses_cache(monkeypatch):
    state = _state()
    calls = {"n": 0}

    async def _list_all(conn):
        calls["n"] += 1
        return [_ROW]

    monkeypatch.setattr("provisa.core.repositories.source.list_in_production", _list_all)

    explicit_conn = _NoApiRows()
    await registry_view.registered_sources(state, conn=explicit_conn)
    await registry_view.registered_sources(state, conn=explicit_conn)

    assert calls["n"] == 2  # never cached: a caller-supplied conn always re-fetches


@pytest.mark.unbound  # the cache generation of work bound to no org
@pytest.mark.asyncio
async def test_two_state_instances_never_share_a_cache(monkeypatch):
    """Guards the cross-instance-pollution risk a naive module-global cache would have had: two
    unrelated `state` objects (e.g. two orgs, or two tests) must never see each other's rows."""
    state_a = _state()
    state_b = _state()

    async def _list_all(conn):
        return [_ROW]

    monkeypatch.setattr("provisa.core.repositories.source.list_in_production", _list_all)

    await registry_view.registered_sources(state_a)
    cache_a = registered_sources_cache.get_cache_for(state_a)
    cache_b = registered_sources_cache.get_cache_for(state_b)
    generation = registry_view.registry_generation(state_a)

    assert cache_a is not cache_b
    assert cache_a.get(generation) is not None  # state_a's own call populated its own cache
    assert cache_b.get(generation) is None  # state_b's cache was never touched


@pytest.mark.unbound  # the cache generation of work bound to no org
@pytest.mark.asyncio
async def test_sources_cache_and_tables_cache_never_collide_on_same_state(monkeypatch):
    """`registered_sources` and `registered_tables` each cache onto the same `state` instance under
    distinct attributes -- confirms they never share or clobber each other's cached entries."""
    state = _state()

    async def _list_all(conn):
        return [_ROW]

    async def _fetch_tables(conn, **_kw):
        return []

    monkeypatch.setattr("provisa.core.repositories.source.list_in_production", _list_all)
    monkeypatch.setattr("provisa.api.admin.db_queries.fetch_tables", _fetch_tables)

    await registry_view.registered_sources(state)
    await registry_view.registered_tables(state)

    sources_cache = registered_sources_cache.get_cache_for(state)
    tables_cache = registered_tables_cache.get_cache_for(state)
    assert sources_cache is not tables_cache

    generation = registry_view.registry_generation(state)
    assert sources_cache.get(generation) is not None
    assert tables_cache.get(generation) is not None


@pytest.mark.asyncio
async def test_a_read_long_after_the_last_on_the_same_generation_lists_nothing(monkeypatch):
    """REQ-2403: the copy has no expiry, as the registered tables' has none."""
    state = _state()
    calls = {"n": 0}

    async def _list_all(conn):
        calls["n"] += 1
        return [_ROW]

    monkeypatch.setattr("provisa.core.repositories.source.list_in_production", _list_all)
    first = await registry_view.registered_sources(state)
    real, here = time.monotonic, threading.get_ident()
    # An hour on, for this thread alone: a wait another thread began on that clock would last it.
    monkeypatch.setattr(time, "monotonic", lambda: real() + 3600 * (threading.get_ident() == here))

    assert await registry_view.registered_sources(state) is first
    assert calls["n"] == 1
