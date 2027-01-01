# Copyright (c) 2026 Kenneth Stott
# Canary: 5d1fe53c-6c9c-4933-b9fe-1b9772a1e011
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2492: each source type's reach on an engine is LIVE (read in place, always current),
PUSH (written by its own process) or PULL (a copy Provisa refreshes), computed by one function
from the existing sets (engine live_source_types, change_signal PUSH_SOURCE_TYPES,
replica_routing NO_REPLICA_TYPES) and returned by the API."""

# Requirements: REQ-2492, REQ-947

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.federation.engine import (
    ENGINE_REGISTRY,
    REACH_LIVE,
    REACH_PULL,
    REACH_PUSH,
    dev_live_source_types,
    engine_registry,
    live_source_types,
    pushed_source_types,
    reachable_source_types,
    source_type_reach,
)

PUSHED = (
    "ingest",
    "data_profiler",
    "soda",
    "great_expectations",
    "kafka",
    "rss",
    "websocket",
    "logs",
)


def _buildable_engines() -> list[str]:
    keys = []
    for e in ENGINE_REGISTRY:
        try:
            reachable_source_types(e["key"])
        except ImportError:  # an engine whose optional driver extra is not installed here
            continue
        keys.append(e["key"])
    return keys


ENGINES = _buildable_engines()


def test_the_pushed_set_is_exactly_the_written_by_its_own_process_types():
    assert pushed_source_types() == frozenset(PUSHED)


@pytest.mark.parametrize("engine_key", ENGINES)
def test_every_pushed_type_is_push_on_every_engine(engine_key):
    reach = source_type_reach(engine_key)
    for t in PUSHED:
        if t in reachable_source_types(engine_key):
            assert reach[t] == REACH_PUSH, (engine_key, t)


def test_kafka_is_push_on_trino_although_trino_reads_it_in_place():
    """The engine's in-place read does not outrank the type's own writer (REQ-2492, the fourth
    and later amendments): Kafka is PUSH on every engine."""
    assert "kafka" in live_source_types("trino")
    assert source_type_reach("trino")["kafka"] == REACH_PUSH


@pytest.mark.parametrize("engine_key", ENGINES)
def test_a_type_the_engine_reads_in_place_is_live(engine_key):
    reach = source_type_reach(engine_key)
    for t in set(live_source_types(engine_key)) - pushed_source_types():
        assert reach[t] == REACH_LIVE, (engine_key, t)


@pytest.mark.parametrize("engine_key", ENGINES)
def test_a_live_only_type_is_live_never_pull(engine_key):
    """Correction: qdrant is live-only (REQ-2000: read live, never replicated) yet no engine
    lists it in live_source_types, so the picker labelled it REPLICA, a copy it can never have."""
    reach = source_type_reach(engine_key)
    assert reach["qdrant"] == REACH_LIVE, engine_key


@pytest.mark.parametrize("engine_key", ENGINES)
def test_any_other_reachable_type_is_pull(engine_key):
    reach = source_type_reach(engine_key)
    live = set(live_source_types(engine_key)) | set(dev_live_source_types(engine_key))
    for t in reachable_source_types(engine_key):
        if t in pushed_source_types() or t in live or t == "qdrant":
            continue
        assert reach[t] == REACH_PULL, (engine_key, t)


def test_files_are_live_on_duckdb_and_pull_on_snowflake():
    assert source_type_reach("duckdb")["files"] == REACH_LIVE
    assert source_type_reach("snowflake")["files"] == REACH_PULL
    assert source_type_reach("duckdb")["postgresql"] == REACH_LIVE


@pytest.mark.parametrize("engine_key", ENGINES)
def test_the_map_covers_every_reachable_type_and_nothing_else(engine_key):
    reach = source_type_reach(engine_key)
    known = (
        set(reachable_source_types(engine_key))
        | set(live_source_types(engine_key))
        | set(dev_live_source_types(engine_key))
    )
    assert set(reach) == known


def test_each_registry_entry_carries_its_reach_map():
    for e in engine_registry():
        if e["unavailable"] is None:
            assert e["source_type_reach"] == source_type_reach(e["key"]), e["key"]
        else:
            assert e["source_type_reach"] == {}, e["key"]


@pytest.mark.asyncio
async def test_the_source_kinds_api_returns_the_reach_map_and_each_kinds_reach(monkeypatch):
    import provisa.api.app as appmod
    from provisa.api.admin import source_kinds_router as kinds
    from provisa.federation.engine import build_engine

    monkeypatch.setattr(kinds, "require_capability_request", lambda request, cap: None)
    monkeypatch.setattr(appmod.state, "federation_engine", build_engine("duckdb"), raising=False)
    answer = await kinds.source_reach(SimpleNamespace())
    duckdb = next(e for e in answer["engines"] if e["key"] == "duckdb")
    assert duckdb["source_type_reach"] == source_type_reach("duckdb")

    rss = await kinds.source_kind(SimpleNamespace(), "rss")
    assert rss["reach"] == REACH_PUSH
    # rss lands by its build on its Cache TTL: that is its cadence, shown in freshness's place.
    assert rss["push_cadence"] == "cache_ttl"
    kafka = await kinds.source_kind(SimpleNamespace(), "kafka")
    assert kafka["reach"] == REACH_PUSH
    assert kafka["push_cadence"] is None
    pg = await kinds.source_kind(SimpleNamespace(), "postgresql")
    assert pg["reach"] == REACH_LIVE
    assert pg["push_cadence"] is None
