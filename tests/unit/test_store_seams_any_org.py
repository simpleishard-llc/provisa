# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0c7a2e-91b4-4f6e-a8d3-2c7e40b1f9a6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1912, REQ-2281: on a DuckDB deployment, an org other than the deployment's own reaches the
engine's store without the attach walk.

Creating an org and adding a member to it rebuild that org's schema, and the build asks which
entity hubs and link tables stand in the store (``_entity_tables.entity_store`` and its
``exists``). Where an org's tables live in the store is a property of the engine and its store,
addressed by the org's own replicas schema, so it is answered from the store runtime alone, as the
store's catalog is (``NativeEngineBackend._store_catalog``). The native engines' single-org
refusal (REQ-1266) guards the attach of registered sources, whose aliases are not org-namespaced:
it stays on every read of a source.
"""

# Requirements: REQ-1266, REQ-1912, REQ-2281

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.federation.engine import build_engine
from provisa.federation.native_backend import NativeEngineBackend

_BROKER = object()


class _StoreRuntime:
    """The DuckDB runtime's store face: an embedded DuckDB-file store held through its broker."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []

    def mv_store_broker(self):
        return _BROKER

    def land_table(self, **_kw):  # an engine that lands through its own runtime
        raise AssertionError("not landed here")

    async def landed_table_exists(self, *, schema: str, table: str) -> bool:
        self.asked.append((schema, table))
        return False


@pytest.fixture
def acmeco_on_duckdb(monkeypatch):
    """A DuckDB deployment whose own org is ``default``, with ``acmeco`` bound: an org created on
    it, sharing the deployment's engine (no lane of its own)."""
    engine = build_engine("duckdb")
    monkeypatch.setattr(engine, "materialize_store", lambda: "duckdb:///store.duckdb")
    backend = NativeEngineBackend(engine)
    runtime = _StoreRuntime()
    backend._runtime = runtime
    state = SimpleNamespace(
        org_id="default",
        active_isolated_org=None,
        config=SimpleNamespace(sources=[], tables=[]),
    )
    token = set_current_org("acmeco")
    try:
        yield backend, runtime, state
    finally:
        reset_current_org(token)


def test_the_store_broker_is_answered_for_a_created_org(acmeco_on_duckdb):
    backend, _runtime, state = acmeco_on_duckdb
    assert backend.mv_store_broker(state) is _BROKER


async def test_whether_an_entity_table_stands_is_answered_for_a_created_org(acmeco_on_duckdb):
    backend, runtime, state = acmeco_on_duckdb
    assert (
        await backend.landed_table_exists(state, schema="org_acmeco_replicas", table="hub")
    ) is False
    assert runtime.asked == [("org_acmeco_replicas", "hub")]


def test_a_source_read_for_a_created_org_is_still_refused_by_name(acmeco_on_duckdb):
    """REQ-1266: the attach of registered sources is single-org on a native engine."""
    backend, _runtime, state = acmeco_on_duckdb
    with pytest.raises(RuntimeError, match="'duckdb' is single-org; org 'acmeco'"):
        backend._runtime_for(state)


async def test_the_entity_store_of_a_created_org_says_which_tables_stand(acmeco_on_duckdb):
    """Org creation and a member's addition rebuild the org's schema, which asks the entity store
    which hubs stand: answered, not refused."""
    from provisa.api._entity_tables import entity_store
    from provisa.entities.runner import BrokerStore

    backend, _runtime, state = acmeco_on_duckdb
    federation = SimpleNamespace(
        engine=backend.engine,
        mv_store_broker=lambda: backend.mv_store_broker(state),
    )
    store = entity_store(SimpleNamespace(federation_engine=federation), "built tables")
    assert isinstance(store, BrokerStore)
