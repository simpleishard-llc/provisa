# Copyright (c) 2026 Kenneth Stott
# Canary: ce4a5bdd-145d-4be1-85cb-de1723376f05
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A table configured ``hot: true`` stays hot when the model changes (REQ-230, issue #436).

The hot tier holds only what was loaded under the model the runtime has: a new model stamp empties
it. The tables the config declares hot were loaded at boot alone, so from the first model change
after boot every read of one went to its source. The runtime's rebuild -- a build, or the watcher
finding the runtime already built at the stored stamp -- now loads them again under the new model.
"""

# Requirements: REQ-230, REQ-1914

from __future__ import annotations

import pytest

from provisa.api import rebuild_trace
from provisa.api.org_runtime import OrgRuntime
from provisa.cache import hot_tables
from provisa.cache.hot_tables import HOT_PREFIX, HotTableCandidate
from provisa.core import config_stamp
from provisa.executor.result import QueryResult
from provisa.transpiler.bind_style import BoundStatement
from tests.hot_rows import ProcessMarks

CONFIGURED = 11  # pg's public.currencies, declared hot: true
CANDIDATE = 12  # pg's public.regions, a candidate only

REGISTERED = [
    {
        "id": CONFIGURED,
        "source_id": "pg",
        "schema_name": "public",
        "table_name": "currencies",
        "columns": [],
    },
    {
        "id": CANDIDATE,
        "source_id": "pg",
        "schema_name": "public",
        "table_name": "regions",
        "columns": [],
    },
]
RAW = {
    "sources": [{"id": "pg", "type": "postgresql"}],
    "tables": [{"source_id": "pg", "schema": "public", "table": "currencies", "hot": True}],
}


class _Engine:
    """An engine whose whole-table read answers ``rows``; it records the statements it was sent."""

    def __init__(self) -> None:
        self.rows: list[tuple] = [("USD", "dollar")]
        self.sent: list[str] = []

    def engine_physical(self, tree) -> str:
        return tree.sql(dialect="postgres")

    def bound(self, physical: str, values) -> BoundStatement:
        return BoundStatement(physical, tuple(values), None)

    async def execute_engine(self, statement, *args, **kwargs):
        self.sent.append(statement.text)
        return QueryResult(rows=list(self.rows), column_names=["code", "name"])


@pytest.fixture
def state(monkeypatch):
    from provisa.api.app import AppState

    state = AppState()
    state.org_id = "default"
    state.org_registry.set("default", OrgRuntime(org_id="default"))
    monkeypatch.setattr("provisa.api.app.state", state)
    return state


@pytest.fixture
def stored(monkeypatch) -> dict[str, int]:
    """The stamps the control plane holds."""
    held = {config_stamp.MODEL: 9, config_stamp.BUILD: 4}

    async def _read(db):
        del db
        return dict(held)

    monkeypatch.setattr(config_stamp, "read", _read)
    return held


@pytest.fixture
def engine() -> _Engine:
    return _Engine()


@pytest.fixture
async def booted(monkeypatch, state, stored, model_builds, engine):
    """A runtime built at the stored stamps, whose hot tier the boot loaded from ``RAW``."""
    del stored, model_builds
    from provisa.api.app import _rebuild_schemas
    from provisa.core import settings_registry

    values = {
        "cache.enabled": True,
        "hot_tables.auto_threshold": 100,
        "hot_tables.max_bytes": 10_000_000,
        "hot_tables.max_rows": 1000,
        "hot_tables.refresh_interval": 300,
    }
    monkeypatch.setattr(settings_registry, "value", lambda key: values[key])
    monkeypatch.setattr("provisa.core.redis_location.redis_url", lambda: None)
    monkeypatch.setattr(hot_tables, "shared_marks", ProcessMarks)

    runtime = state.org_registry.get("default")
    runtime.model_db = object()
    await _rebuild_schemas()
    state.tables = REGISTERED
    state.source_catalogs = {"pg": "pg"}
    state.api_endpoints = {}
    state.api_sources = {}
    state.federation_engine = engine
    mgr = await hot_tables.init_hot_tables(
        RAW, engine, state.tables, state.api_endpoints, state.api_sources, state.source_catalogs
    )
    assert mgr is not None
    await mgr._connect()
    await mgr._redis.flushall()
    mgr.register_candidate(
        HotTableCandidate(CANDIDATE, "regions", "id", "pg", "public", column_types={})
    )
    state.hot_manager = mgr
    yield mgr
    await mgr._redis.flushall()
    await mgr.close()


async def test_boot_loads_the_configured_table(booted, state, engine) -> None:
    assert state.model_stamp == 9
    assert booted.get_entry(CONFIGURED).rows == [{"code": "USD", "name": "dollar"}]
    assert engine.sent == ['SELECT * FROM "pg"."public"."currencies"']


async def test_a_new_model_loads_the_configured_table_again(booted, state, stored, engine) -> None:
    """A build takes a new model stamp: the configured table is hot again under it, read afresh,
    and a table that is only a candidate is not loaded by it."""
    from provisa.api.app import _rebuild_schemas

    engine.rows = [("EUR", "euro")]
    stored[config_stamp.MODEL], stored[config_stamp.BUILD] = 10, 5
    await _rebuild_schemas()

    assert state.model_stamp == 10
    assert booted.is_hot(CONFIGURED)
    assert booted.get_entry(CONFIGURED).rows == [{"code": "EUR", "name": "euro"}]
    assert await booted.get_rows(CONFIGURED) == [{"code": "EUR", "name": "euro"}]
    assert not booted.is_hot(CANDIDATE)
    assert len(engine.sent) == 2
    keys = await booted._redis.keys(HOT_PREFIX + "*")
    assert [k for k in keys if k.endswith(f":m10:t{CONFIGURED}:blob")]


async def test_the_watcher_taking_a_newer_model_stamp_loads_it_again(
    booted, state, stored, engine
) -> None:
    """The watcher finds the runtime built at the stored build stamp and takes only the newer
    model stamp, with no build: that empties the hot tier too, and the configured table is loaded
    again under it."""
    from provisa.api.app import _rebuild_schemas

    stored[config_stamp.MODEL] = 11
    assert await _rebuild_schemas(announce=False, if_stale=True, cause=rebuild_trace.WATCHER)
    assert state.model_stamp == 11
    assert booted.is_hot(CONFIGURED)
    assert len(engine.sent) == 2


async def test_a_rebuild_under_the_same_model_does_not_read_the_table_again(
    booted, state, engine
) -> None:
    """Loaded once per model: a build that finds the same stamps leaves the rows as they are."""
    from provisa.api.app import _rebuild_schemas

    await _rebuild_schemas()
    assert state.model_stamp == 9
    assert booted.is_hot(CONFIGURED)
    assert len(engine.sent) == 1


async def test_a_configured_table_the_new_model_dropped_is_not_loaded(
    booted, state, stored, engine
) -> None:
    """The table was removed from the model after boot: the rebuild goes on, and it is not hot."""
    from provisa.api.app import _rebuild_schemas

    state.tables = [REGISTERED[1]]
    stored[config_stamp.MODEL], stored[config_stamp.BUILD] = 10, 5
    await _rebuild_schemas()
    assert state.model_stamp == 10
    assert not booted.is_hot(CONFIGURED)
    assert len(engine.sent) == 1


async def test_a_source_that_fails_does_not_fail_the_rebuild_and_is_tried_again(
    booted, state, stored, engine
) -> None:
    """The configured table's source is down at the model change: the save that rebuilt the model
    still succeeds, the table is not hot, and the next rebuild under the same model loads it."""
    from provisa.api.app import _rebuild_schemas

    down = RuntimeError("source unreachable")

    async def _unreachable(statement, *args, **kwargs):
        engine.sent.append(statement.text)
        raise down

    reachable = engine.execute_engine
    engine.execute_engine = _unreachable
    stored[config_stamp.MODEL], stored[config_stamp.BUILD] = 10, 5
    await _rebuild_schemas()
    assert state.model_stamp == 10
    assert not booted.is_hot(CONFIGURED)

    engine.execute_engine = reachable
    await _rebuild_schemas()
    assert state.model_stamp == 10
    assert booted.is_hot(CONFIGURED)
    assert len(engine.sent) == 3
