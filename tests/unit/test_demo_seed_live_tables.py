# Copyright (c) 2026 Kenneth Stott
# Canary: 3c0f6e1a-9b7d-4f52-8a1e-5d2c7b4e9f60
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006: a template reads its own sources live from the stores the tier's node runs, and a
demo's bundle is published some time after the code that opens it lands. A seed built by code that
replicated a table the model now reads live (the reviews demo's Elasticsearch index, read live
since REQ-2487) carries a replica of it: the template is still landed from that seed, the table's
replica neither copied nor recorded. Docker Image run 52135734900 of main at 5291181fec: "sbxtplreviews
has no buildable definition for reviews.default.reviews_reviews_f5eae406"."""

# Requirements: REQ-2006, REQ-2487

from __future__ import annotations

import contextlib
import json
from types import SimpleNamespace

import pytest

from provisa.api import demo_region_seed, demo_replicas
from provisa.core.models import Source, SourceType
from provisa.federation import replica_converge, replica_routing, replica_state
from provisa.federation.engine import UnreachableSource, build_engine
from provisa.federation.replica_address import replica_table_name
from provisa.federation.replica_routing import _Registry

pytestmark = pytest.mark.unit

_ENGINE = build_engine("trino")

_LIVE = ("pg", "public", "reviews")  # Trino reads a PostgreSQL source in place
_REPLICATED = ("api", "default", "orders")  # Trino reaches an RSS feed only by its replica


def _sources() -> dict[str, Source]:
    return {
        "pg": Source(
            id="pg",
            type=SourceType.postgresql,
            host="h",
            port=5432,
            database="d",
            username="u",
            cache_ttl=300,
        ),
        "api": Source(id="api", type=SourceType.rss, base_url="https://x.test/feed.xml"),
    }


def _reg(table_id: int, key: tuple[str, str, str]) -> dict:
    source_id, schema_name, table_name = key
    return {
        "id": table_id,
        "source_id": source_id,
        "schema_name": schema_name,
        "table_name": table_name,
        "replicate": None,
        "load_protected": None,
        "cache_ttl": None,
        "log": None,
    }


def _row(key: tuple[str, str, str]) -> dict:
    source_id, schema_name, table_name = key
    return {
        "source_id": source_id,
        "schema_name": schema_name,
        "table_name": table_name,
        "rows_copied": 3,
        "completed_rows": 3,
        "content_hash": "c",
        "built_columns": [["id", "INTEGER"]],
        "build_method": "full",
        "load_kind": "full",
    }


@pytest.fixture
def template(monkeypatch, tmp_path):
    """A template whose model reads ``_LIVE`` in place and builds ``_REPLICATED``; its seed
    carries a replica of each. What it copies and records."""
    registry = _Registry(
        [_reg(1, _LIVE), _reg(2, _REPLICATED)], _sources(), frozenset(), frozenset(), {}
    )

    async def _registry(_state):
        return registry

    async def _wanted(_state, whole=None, *, address_org=None):
        return {_REPLICATED: ("hash-orders", [("id", "INTEGER")])}

    copied: list = []
    recorded: list = []

    def _copy(src, src_schema, dst, dst_schema, tables=None, renamed=None):
        copied.append(tables)
        return tables

    async def _record(_conn, rows):
        recorded.extend(rows)

    class _Db:
        @contextlib.asynccontextmanager
        async def acquire(self):
            yield None

    monkeypatch.setattr(replica_routing, "_registry", _registry)
    monkeypatch.setattr(replica_converge, "wanted_shapes", _wanted)
    monkeypatch.setattr(
        "provisa.api.app.state", SimpleNamespace(federation_engine=SimpleNamespace(engine=_ENGINE))
    )
    monkeypatch.setattr("provisa.federation.materialize_broker.copy_schema", _copy)
    monkeypatch.setattr("provisa.api.demo_templates.seed_identities", lambda _org: {})
    monkeypatch.setattr(demo_region_seed, "regional", lambda: False)
    monkeypatch.setattr(demo_replicas, "_state_db", lambda _org: _Db())
    monkeypatch.setattr(demo_replicas, "_store_path", lambda _org: "/store")
    monkeypatch.setattr(replica_state, "record_adopted", _record)
    monkeypatch.setattr(
        "provisa.api.demo_replicas.store_identity", lambda org_id, store=None: f"store-{org_id}"
    )

    def _seed(keys: list[tuple[str, str, str]]) -> None:
        directory = tmp_path / demo_replicas.SEED_DIR
        directory.mkdir()
        tables = [replica_table_name(*key) for key in keys] + ["entity_stage"]
        (directory / demo_replicas.SEED_RECORD).write_text(
            json.dumps({"schema": "s", "tables": tables, "replicas": [_row(key) for key in keys]})
        )

    return SimpleNamespace(seed=_seed, directory=tmp_path, copied=copied, recorded=recorded)


async def test_a_seeds_replica_of_a_table_the_model_reads_live_is_not_adopted(template):
    template.seed([_LIVE, _REPLICATED])
    assert await demo_replicas.adopt_seed("sbxtplreviews", template.directory) is True
    assert template.copied == [[replica_table_name(*_REPLICATED), "entity_stage"]]
    assert [demo_replicas._key(row) for row in template.recorded] == [_REPLICATED]
    assert template.recorded[0]["definition_hash"] == "hash-orders"


async def test_a_seeds_replica_of_no_registered_table_is_still_refused_by_name(template):
    gone = ("pg", "public", "dropped")
    template.seed([gone, _REPLICATED])
    with pytest.raises(RuntimeError, match=r"no buildable definition for pg\.public\.dropped"):
        await demo_replicas.adopt_seed("sbxtplreviews", template.directory)
    assert template.recorded == []


async def test_a_replicated_table_with_no_definition_is_still_refused_by_name(
    template, monkeypatch
):
    """A table the model keeps a replica of, whose columns are not all resolved, is no table read
    live: its seed's replica is refused as before."""

    async def _unresolved(_state, whole=None, *, address_org=None):
        return {}

    monkeypatch.setattr(replica_converge, "wanted_shapes", _unresolved)
    template.seed([_LIVE, _REPLICATED])
    with pytest.raises(RuntimeError, match=r"no buildable definition for api\.default\.orders"):
        await demo_replicas.adopt_seed("sbxtplreviews", template.directory)


async def test_a_regions_seed_drops_its_replica_of_a_table_read_live_the_same_way(template):
    store = demo_region_seed.RegionStore("us", "duckdb:///r", "duckdb:///v", "duckdb:///s")
    rows = await demo_region_seed._as_built_here(
        "sbxtplreviews", "sbxtplreviews", [_row(_LIVE), _row(_REPLICATED)], store, bound=True
    )
    assert [demo_replicas._key(row) for row in rows] == [_REPLICATED]


def test_a_table_is_read_in_place_only_where_the_engine_reaches_its_source():
    sources = _sources()
    assert (
        replica_routing.reads_in_place(sources["pg"], _reg(1, _LIVE), _ENGINE, promoted=False)
        is True
    )
    assert (
        replica_routing.reads_in_place(
            sources["api"], _reg(2, _REPLICATED), _ENGINE, promoted=False
        )
        is False
    )
    floored = {**_reg(1, _LIVE), "replicate": 0}
    assert replica_routing.reads_in_place(sources["pg"], floored, _ENGINE, promoted=False) is False


def test_a_source_the_engine_cannot_reach_is_refused_not_taken_for_read_live(monkeypatch):
    def _unreachable(*_a, **_k):
        raise UnreachableSource("trino", "postgresql")

    monkeypatch.setattr("provisa.federation.strategy.federate", _unreachable)
    with pytest.raises(UnreachableSource):
        replica_routing.reads_in_place(_sources()["pg"], _reg(1, _LIVE), _ENGINE, promoted=False)


def test_an_elasticsearch_index_is_read_live_on_the_sandbox_engine():
    """REQ-2487: the reviews demo's index, which its bundle's seed carries a replica of, is read
    live on DuckDB (the sandbox tier's engine) through its built-in code source."""
    engine = build_engine("duckdb")
    source = Source(id="reviews", type=SourceType.elasticsearch, host="h", port=9200, cache_ttl=300)
    index = _reg(1, ("reviews", "default", "reviews_reviews_f5eae406"))
    assert replica_routing.reads_in_place(source, index, engine, promoted=False) is True
    assert replica_routing.reads_replica(source, index, engine, promoted=False) is False
