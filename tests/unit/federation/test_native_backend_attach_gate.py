# Copyright (c) 2026 Kenneth Stott
# Canary: 97f2d805-052a-4cdb-ab2d-12cdb3de1da8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""The native engine's registry walk attaches only sources it reads LIVE in place (REQ-947/951).

A FETCH/DIRECT source (rss, sparql, the dq sources) is read from its replica or the API
cache, never attached. The walk must decide that up front from the connector's declared reach, not
attempt an attach the connector has no face for and swallow the KeyError as "table not queryable"
for every such table at startup.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.federation.replica_address import ReplicaRoutes

from provisa.federation.engine import build_duckdb_engine

pytestmark = pytest.mark.unit


class _RecordingRuntime:
    """Records every attach_source call by source type; never raises (the point under test is
    WHETHER attach is attempted, not how it fails)."""

    def __init__(self) -> None:
        self.attached: list[str] = []

    def attach_source(self, merged) -> None:  # noqa: ANN001
        self.attached.append(merged.type.value)

    def detach_source(self, *_a) -> None:
        pass

    def attach_region_ops(self, catalog, schema, stores, views) -> None:  # noqa: ANN001
        """The ops views a native walk defines (the engine's landed traces, REQ-862)."""

    def hold_reads(self, key, hold) -> None:  # noqa: ANN001
        """The lease on the landed traces' folder every query holds (native_traces.ReadLease)."""


def _source(sid: str, type_value: str):
    return SimpleNamespace(
        id=sid,
        type=SimpleNamespace(value=type_value),
        replicate=None,
        load_protected=False,
        host="h",
        port=None,
        base_url=None,
        database=None,
        username=None,
        password=None,
        path=None,
        federation_hints={},
        mapping={},
        max_live_concurrency=None,  # REQ-1909: a source always carries its cap
        pool_max=10,  # REQ-1909: a source always carries its pool
        download_from=None,  # REQ-1997: a source always carries it
        cache_ttl=None,
    )


def _table(sid: str, table: str):
    return SimpleNamespace(
        source_id=sid, schema_name="api", table_name=table, region=None, cache_ttl=None
    )


def test_the_walk_skips_fetch_sources_and_attaches_live_ones():
    engine = build_duckdb_engine()
    backend = engine.backend
    backend._runtime = _RecordingRuntime()  # noqa: SLF001

    config = SimpleNamespace(
        sources=[
            _source("orders-rss", "rss"),  # FETCH: read from its replica, never attached
            _source("kg-sparql", "sparql"),  # FETCH
            _source("pg", "postgresql"),  # the engine attaches this live
        ],
        tables=[
            _table("orders-rss", "list_orders"),
            _table("kg-sparql", "widgets"),
            _table("pg", "orders"),
        ],
    )
    state = SimpleNamespace(
        replica_routes=ReplicaRoutes(),
        runtime_sources={},
        tables=[],
        source_catalogs={
            "orders-rss": "orders_rss",
            "kg-sparql": "kg_sparql",
            "pg": "pg",
        },
    )

    complete = backend._walk_registry(state, config)  # noqa: SLF001

    # The FETCH sources were skipped (no attach attempted); only the live-in-place one was attached.
    assert backend._runtime.attached == ["postgresql"]  # noqa: SLF001
    assert complete is True
    # The skipped FETCH tables are not recorded as refused — they are simply not attached here.
    assert not any(  # noqa: SLF001
        key[1:] == ("orders-rss", "api", "list_orders")
        for walk in backend._walks.values()  # noqa: SLF001
        for key in walk.refused
    )


def test_the_walk_does_not_attach_a_table_provisa_reads_itself(monkeypatch):
    """A MongoDB pipeline table is run by Provisa's native reader and its rows landed: no
    collection of its name exists to attach. Its attach failed ("Table ... does not exist") and
    left the walk incomplete, retried on every statement, in the reviews demo's sandbox."""
    # Its other collections are attached on a DuckDB that has a build of the mongo extension.
    monkeypatch.setattr("provisa.federation.duckdb_extensions.NO_BUILD_FROM", {})
    engine = build_duckdb_engine()
    backend = engine.backend
    backend._runtime = _RecordingRuntime()  # noqa: SLF001
    pipeline = {
        "source_id": "catalog",
        "schema_name": "api",
        "table_name": "ratings_by_product",
        "query_template": '{"inputCollection": "ratings", "pipeline": []}',
        "region": None,
        "cache_ttl": None,
        "columns": [],
    }
    config = SimpleNamespace(
        sources=[_source("catalog", "mongodb")],
        tables=[_table("catalog", "products"), _table("catalog", "ratings_by_product")],
    )
    state = SimpleNamespace(
        replica_routes=ReplicaRoutes(),
        runtime_sources={},
        tables=[pipeline],
        source_types={"catalog": "mongodb"},
        source_catalogs={"catalog": "catalog"},
    )

    assert backend._walk_registry(state, config) is True  # noqa: SLF001
    assert backend._runtime.attached == ["mongodb"]  # noqa: SLF001 -- products only
