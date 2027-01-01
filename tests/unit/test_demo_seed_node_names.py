# Copyright (c) 2026 Kenneth Stott
# Canary: a9469189-1bb8-4fd8-a1d7-4ecf1f446a0c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006 (amended 2026-11-30): a bundle's seed is adopted by a node whose stores name the demo's
data with its version's suffix. Run 46423385171's reviews walk: the bundle build seeded the replica
of the Elasticsearch index ``reviews``; the node registers that table as ``reviews<suffix>``
(``table: reviews${env:REVIEWS_ES_NS}``, its stores.env), so the template's preparation failed
"sbxtplreviews has no buildable definition for reviews.default.reviews"."""

# Requirements: REQ-2006, REQ-2487

from __future__ import annotations

import shutil
from pathlib import Path

import duckdb
import pytest

pytestmark = pytest.mark.unit

_REVIEWS = Path(__file__).resolve().parents[2] / "demo" / "named" / "reviews"
_SUFFIX = "_reviews_6ac065b6"


def _key(table) -> tuple[str, str, str]:
    return (table.source_id, table.schema_name, table.table_name)


@pytest.fixture
def node_bundle(tmp_path, monkeypatch):
    """The reviews demo as a node serves it: its bundle's directory, with the stores.env the node
    wrote for its shared stores, every store's data suffixed."""
    from provisa.api import demo_templates
    from provisa.core.demo_bundles import store_namespaces

    directory = tmp_path / "reviews"
    shutil.copytree(_REVIEWS, directory)
    names = store_namespaces(directory)
    assert "REVIEWS_ES_NS" in names, names
    (directory / "stores.env").write_text(
        "".join(f"{name}={_SUFFIX}\n" for name in names)
        + "REVIEWS_ES_HOST=es\nREVIEWS_ES_PORT=9200\n"
        + "REVIEWS_MONGO_HOST=mongo\nREVIEWS_MONGO_PORT=27017\n"
        + "REVIEWS_NEO4J_HOST=neo4j\nREVIEWS_NEO4J_HTTP_PORT=7474\n"
    )
    demo = demo_templates.PublishedDemo(name="reviews", title="Reviews", directory=directory)
    monkeypatch.setattr(demo_templates, "demo_of_template", lambda _org: demo)
    monkeypatch.setattr(demo_templates, "bundled_demos", lambda: ("reviews",))
    return demo


def test_the_node_names_the_seeded_index_with_its_suffix(node_bundle):
    from provisa.api.demo_templates import seed_identities

    renamed = seed_identities(node_bundle.template_org)
    assert renamed[("reviews", "default", "reviews")] == ("reviews", "default", f"reviews{_SUFFIX}")


def test_every_seeded_replica_names_a_table_the_node_replicates(node_bundle, monkeypatch):
    """The seed records the replicas the build's template landed (replicated_tables, by the build's
    names); adopted on the node, each is the replica of a table the node's template replicates. The
    MongoDB ratings pipeline is one the node renames (its schema carries the store's suffix); the
    Elasticsearch reviews are read live on DuckDB (REQ-2487), so no replica of them is seeded."""
    from provisa.api import demo_templates
    from provisa.api.demo_replicas import adopted_rows

    org = node_bundle.template_org
    served = {_key(t) for t in demo_templates.replicated_tables(demo_templates.template_seed(org))}
    monkeypatch.setattr(demo_templates, "bundled_demos", lambda: ())
    built = [
        {"source_id": s, "schema_name": n, "table_name": t}
        for s, n, t in (
            _key(t) for t in demo_templates.replicated_tables(demo_templates.template_seed(org))
        )
    ]
    ratings = ("catalog", "catalog", "ratings_by_product")
    assert ratings in {tuple(r.values()) for r in built}, built
    monkeypatch.setattr(demo_templates, "bundled_demos", lambda: ("reviews",))
    renamed = demo_templates.seed_identities(org)
    assert renamed[ratings] == ("catalog", f"catalog{_SUFFIX}", "ratings_by_product"), renamed
    adopted = adopted_rows(built, renamed)
    assert {(r["source_id"], r["schema_name"], r["table_name"]) for r in adopted} == served


def test_a_table_the_node_names_alike_keeps_its_record():
    from provisa.api.demo_replicas import adopted_rows

    builtin = {"source_id": "meta", "schema_name": "public", "table_name": "x", "rows_copied": 3}
    moved = {
        "source_id": "reviews",
        "schema_name": "default",
        "table_name": "reviews",
        "rows_copied": 5,
    }
    out = adopted_rows(
        [builtin, moved], {("reviews", "default", "reviews"): ("reviews", "default", "reviews_s")}
    )
    assert out == [builtin, {**moved, "table_name": "reviews_s"}]


def test_a_copy_takes_the_names_it_is_given(tmp_path):
    from provisa.federation.materialize_broker import copy_schema

    src, dst = tmp_path / "a.duckdb", tmp_path / "b.duckdb"
    con = duckdb.connect(str(src))
    try:
        con.execute('CREATE SCHEMA "s"')
        con.execute('CREATE TABLE "s"."moved" AS SELECT 1 AS n')
        con.execute('CREATE TABLE "s"."kept" AS SELECT 2 AS n')
    finally:
        con.close()
    copy_schema(str(src), "s", str(dst), "t", renamed={"moved": "moved_s"})
    con = duckdb.connect(str(dst), read_only=True)
    try:
        held = con.execute(
            "SELECT table_name FROM duckdb_tables() WHERE schema_name = 't' ORDER BY 1"
        ).fetchall()
        assert [r[0] for r in held] == ["kept", "moved_s"]
        assert con.execute('SELECT n FROM "t"."moved_s"').fetchall() == [(1,)]
    finally:
        con.close()
