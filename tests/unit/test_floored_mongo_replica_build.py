# Copyright (c) 2026 Kenneth Stott
# Canary: 8e4b2d19-6c7a-4f30-b5e1-2a9d7c40f6b3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A MongoDB source floored to its replica has no live attach on any engine (REQ-1912), so on an
engine that attaches MongoDB in place (DuckDB) its replica is built by reading the collection
over its own driver -- never by the engine's read of the attach the floor removed ("Table with
name order_docs does not exist")."""

from __future__ import annotations

from types import SimpleNamespace

import provisa.api.app  # noqa: F401 -- the API layer says whether the deployment holds many orgs, which reading a source's secrets asks
from provisa.core.operator_floor import floor_setting
from provisa.events import source_loader as sl
from provisa.federation.replica_source import BlockingCursorSource, EngineTableSource

COLUMNS = [("order_id", "integer"), ("status", "varchar")]


def _table():
    return SimpleNamespace(
        schema_name="provisa_bench",
        table_name="order_docs",
        columns=[SimpleNamespace(name=c, native_filter_type=None, path=None) for c, _ in COLUMNS],
        landing_filter=None,
        query_template=None,
    )


def _source(replicate):
    return SimpleNamespace(
        id="bench-mongodb",
        type="mongodb",
        host="localhost",
        port=27017,
        database="provisa_bench",
        username=None,
        password=None,
        federation_hints={},
        replicate=replicate,
    )


def _loader():
    # An engine that attaches MongoDB in place registers no MongoDB adapter loader.
    return sl.SourceRowLoader(object(), adapter_loaders={})


def test_a_floored_mongodb_source_builds_its_replica_over_its_driver():
    source = _source(0)
    assert floor_setting(source) is not None
    reader = _loader().replica_source(SimpleNamespace(source_pools=None), source, _table(), COLUMNS)
    assert not isinstance(reader, EngineTableSource)  # not the attach the floor removed
    assert isinstance(reader, BlockingCursorSource)


def test_a_mongodb_source_not_floored_keeps_the_engines_read_of_its_attach():
    source = _source(None)
    assert floor_setting(source) is None
    reader = _loader().replica_source(SimpleNamespace(source_pools=None), source, _table(), COLUMNS)
    assert isinstance(reader, EngineTableSource)


# The reviews demo's ratings_by_product (demo/named/reviews/config.yaml): the source's database
# is written with an env reference, which the build resolves where it uses it.
_REVIEWS_PIPELINE = (
    '{"inputCollection": "ratings", "pipeline": [{"$group": {"_id": "$product_id", '
    '"ratings": {"$sum": 1}, "avg_stars": {"$avg": "$stars"}}}, {"$project": {"_id": 0, '
    '"product_id": "$_id", "ratings": 1, "avg_stars": {"$round": ["$avg_stars", 2]}}}]}'
)


def _pipeline_table():
    cols = [
        SimpleNamespace(name=n, data_type=t, native_filter_type=None, path=None)
        for n, t in [("product_id", "integer"), ("ratings", "integer"), ("avg_stars", "double")]
    ]
    return SimpleNamespace(
        schema_name="catalog${env:REVIEWS_MONGO_NS}",
        table_name="ratings_by_product",
        columns=cols,
        landing_filter=None,
        query_template=_REVIEWS_PIPELINE,
    )


def test_a_pipeline_replica_reads_the_sources_resolved_database(monkeypatch):
    import asyncio

    from provisa.mongodb import fetch

    monkeypatch.setenv("REVIEWS_MONGO_NS", "_ns7")
    seen = {}

    def _aggregate(conn, database, collection, pipeline, batch_rows):
        seen.update(database=database, collection=collection, pipeline=pipeline)
        yield [{"product_id": 1, "ratings": 2, "avg_stars": 4.5}]

    monkeypatch.setattr(fetch, "aggregate_row_batches", _aggregate)
    source = _source(0)
    source.database = "catalog${env:REVIEWS_MONGO_NS}"
    cols = [("product_id", "integer"), ("ratings", "integer"), ("avg_stars", "double")]
    reader = _loader().replica_source(
        SimpleNamespace(source_pools=None), source, _pipeline_table(), cols
    )

    async def _drain():
        return [b async for b in reader.batches(100)]

    batches = asyncio.run(_drain())
    assert seen["database"] == "catalog_ns7"
    assert seen["collection"] == "ratings"
    assert "$group" in seen["pipeline"][0]
    assert sum(b.num_rows for b in batches) == 1
