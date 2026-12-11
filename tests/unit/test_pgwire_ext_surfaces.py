# Copyright (c) 2026 Kenneth Stott
# Canary: 73ee1f14-df77-415e-863b-8e081f163454
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-892 — pluggable pgwire extension surfaces over the federation engine.

Opt-in-per-deployment surfaces (pgvector / postgis / json-ops / compat-fns):
each enabled surface advertises in pg_extension, declares its types/OIDs in the
single normalization module, and maps operators/functions to engine equivalents
OR rejects loudly. No index-acceleration capability it does not implement."""

from __future__ import annotations

import duckdb
import pytest

from provisa.pgwire import catalog_data
from provisa.pgwire.ext_surfaces import (
    _ENV_VAR,
    enabled_surface_keys,
    extension_rows,
    rewrite_surface_operators,
    surface_typeinfo,
)
from provisa.pgwire.catalog_populate import _populate_pg_extension
from provisa.pgwire.system_tables import _populate_empty_system_tables
from provisa.pgwire.client_statement import ClientStatement


def _enable(monkeypatch, value: str) -> None:
    monkeypatch.setenv(_ENV_VAR, value)


# --- opt-in-per-deployment ---------------------------------------------------


def test_no_env_means_no_surfaces(monkeypatch) -> None:
    monkeypatch.delenv(_ENV_VAR, raising=False)
    assert enabled_surface_keys() == frozenset()
    assert extension_rows() == []
    assert surface_typeinfo() == {}


def test_unknown_surface_rejected_loudly(monkeypatch) -> None:
    _enable(monkeypatch, "pgvector,bogus")
    with pytest.raises(ValueError, match="unknown surface"):
        enabled_surface_keys()


# --- (a) advertises itself in pg_extension -----------------------------------


def test_enabled_surface_appears_in_pg_extension(monkeypatch) -> None:
    _enable(monkeypatch, "pgvector")
    names = {r[1] for r in extension_rows()}
    assert "vector" in names


def test_disabled_surface_is_absent_from_pg_extension(monkeypatch) -> None:
    _enable(monkeypatch, "json-ops")  # postgis NOT enabled
    names = {r[1] for r in extension_rows()}
    assert "postgis" not in names
    assert "vector" not in names


def test_pg_extension_table_populated_from_surfaces(monkeypatch) -> None:
    _enable(monkeypatch, "pgvector,compat-fns")
    db = duckdb.connect(":memory:")
    _populate_empty_system_tables(db)
    _populate_pg_extension(db)
    names = {row[0] for row in db.execute("SELECT extname FROM _pg_extension").fetchall()}
    db.close()
    assert {"vector", "pg_trgm", "pgcrypto"} <= names


# --- (b) declares its types/OIDs in the single normalization module ----------


def test_surface_type_declared_in_normalization_module(monkeypatch) -> None:
    _enable(monkeypatch, "pgvector")
    ti = catalog_data.typeinfo()
    # built-in types still present …
    assert ti[16][1] == "bool"
    # … and the surface vector type/OID now resolves through the one module.
    vector_oids = [oid for oid, info in ti.items() if info[1] == "vector"]
    assert vector_oids, "vector type not declared in normalization module"
    rows = catalog_data.pg_type_rows()
    assert any(r[1] == "vector" for r in rows)


def test_surface_types_absent_when_disabled(monkeypatch) -> None:
    monkeypatch.delenv(_ENV_VAR, raising=False)
    ti = catalog_data.typeinfo()
    assert not [oid for oid, info in ti.items() if info[1] == "vector"]


# --- (c) pgvector: distance operators + ORDER BY similarity ------------------


def test_pgvector_l2_distance_maps_to_engine_fn(monkeypatch) -> None:
    _enable(monkeypatch, "pgvector")
    out = rewrite_surface_operators(ClientStatement("SELECT emb <-> $1 FROM t")).text.upper()
    assert "ARRAY_DISTANCE" in out
    assert "<->" not in out


def test_pgvector_cosine_distance_is_the_governed_similarity_search(monkeypatch) -> None:
    # REQ-423: <=> is written as cosine_similarity, which governance completes with the model.
    _enable(monkeypatch, "pgvector")
    out = rewrite_surface_operators(ClientStatement("SELECT a <=> b FROM t")).text.upper()
    assert "(1 - COSINE_SIMILARITY(A, B))" in out
    assert "<=>" not in out


def test_ordering_by_cosine_distance_orders_by_similarity_the_other_way(monkeypatch) -> None:
    # REQ-424: a top-k search written with <=> is the one a replica's index answers.
    _enable(monkeypatch, "pgvector")
    nearest = rewrite_surface_operators(
        ClientStatement("SELECT id FROM t ORDER BY emb <=> $1 LIMIT 5")
    ).text.upper()
    assert "ORDER BY COSINE_SIMILARITY(EMB, $1) DESC NULLS LAST LIMIT 5" in nearest
    farthest = rewrite_surface_operators(
        ClientStatement("SELECT id FROM t ORDER BY emb <=> $1 DESC")
    ).text.upper()
    assert "ORDER BY COSINE_SIMILARITY(EMB, $1) ASC NULLS FIRST" in farthest


def test_pgvector_inner_product_maps(monkeypatch) -> None:
    _enable(monkeypatch, "pgvector")
    ip = rewrite_surface_operators(ClientStatement("SELECT a <#> b FROM t")).text.upper()
    assert "ARRAY_NEGATIVE_INNER_PRODUCT" in ip


def test_order_by_similarity_search_maps(monkeypatch) -> None:
    _enable(monkeypatch, "pgvector")
    out = rewrite_surface_operators(
        ClientStatement("SELECT id FROM t ORDER BY emb <-> $1 LIMIT 5")
    ).text.upper()
    assert "ORDER BY ARRAY_DISTANCE(EMB, $1)" in out


# --- convert-or-reject-loudly: a client creates no vector index ---------------


@pytest.mark.parametrize("am", ["hnsw", "ivfflat"])
def test_ann_index_rejected_loudly(monkeypatch, am: str) -> None:
    _enable(monkeypatch, "pgvector")
    with pytest.raises(ValueError, match=f"does not create a {am} index"):
        rewrite_surface_operators(
            ClientStatement(f"CREATE INDEX ON t USING {am} (emb vector_l2_ops)")
        )


def test_ann_method_read_on_the_index_not_the_text(monkeypatch) -> None:
    # REQ-913: the index's USING access method is read on the tree; a string saying it is no index.
    _enable(monkeypatch, "pgvector")
    assert (
        "USING hnsw"
        in rewrite_surface_operators(ClientStatement("SELECT 'USING hnsw' AS note")).text
    )
    with pytest.raises(ValueError, match="does not create a hnsw index"):
        rewrite_surface_operators(ClientStatement("CREATE INDEX i ON t USING HNSW (emb)"))


def test_ann_access_methods_not_advertised() -> None:
    # pg_am must never gain ivfflat/hnsw — index acceleration is not implemented.
    from provisa.pgwire import catalog_populate

    db = duckdb.connect(":memory:")
    catalog_populate._populate_pg_tables_and_am(db, catalog_populate.CatalogIndex("provisa"))
    ams = {row[0] for row in db.execute("SELECT amname FROM _pg_am").fetchall()}
    db.close()
    assert "hnsw" not in ams and "ivfflat" not in ams


def test_pg_am_amhandler_is_numeric_oid() -> None:
    # amhandler is regproc (an oid) in PG; DataGrip casts it numerically
    # (`amhandler::oid` → CAST AS BIGINT), so a VARCHAR handler name breaks
    # introspection with "Could not convert string ... to INT64".
    from provisa.pgwire import catalog_populate

    db = duckdb.connect(":memory:")
    catalog_populate._populate_pg_tables_and_am(db, catalog_populate.CatalogIndex("provisa"))
    rows = db.execute("SELECT amname, CAST(amhandler AS BIGINT) FROM _pg_am").fetchall()
    db.close()
    handlers = dict(rows)
    assert handlers["heap"] == 3
    assert all(isinstance(v, int) for v in handlers.values())


# --- json-ops: -> ->> #> #>> → JSON_QUERY / JSON_VALUE -----------------------


def test_json_operators_map_to_json_value_query(monkeypatch) -> None:
    _enable(monkeypatch, "json-ops")
    out = rewrite_surface_operators(
        ClientStatement("SELECT j -> 'k', j ->> 'k', j #> '{a,b}', j #>> '{a,b}' FROM t")
    ).text.upper()
    assert out.count("JSON_QUERY") == 2  # ->  and  #>
    assert out.count("JSON_VALUE") == 2  # ->> and  #>>
    assert "'$.K'" in out and "'$.A.B'" in out


# --- compat-fns: similarity(), gen_random_uuid(), digest() -------------------


def test_gen_random_uuid_answered(monkeypatch) -> None:
    _enable(monkeypatch, "compat-fns")
    assert (
        "UUID()"
        in rewrite_surface_operators(ClientStatement("SELECT gen_random_uuid()")).text.upper()
    )


def test_similarity_answered(monkeypatch) -> None:
    _enable(monkeypatch, "compat-fns")
    assert (
        "JACCARD"
        in rewrite_surface_operators(ClientStatement("SELECT similarity(a, b) FROM t")).text.upper()
    )


def test_digest_known_algo_maps(monkeypatch) -> None:
    _enable(monkeypatch, "compat-fns")
    assert (
        "SHA256"
        in rewrite_surface_operators(
            ClientStatement("SELECT digest(x, 'sha256') FROM t")
        ).text.upper()
    )


def test_digest_unknown_algo_rejected_loudly(monkeypatch) -> None:
    _enable(monkeypatch, "compat-fns")
    with pytest.raises(ValueError, match="not implemented"):
        rewrite_surface_operators(ClientStatement("SELECT digest(x, 'whirlpool') FROM t"))


# --- postgis-subset (partial) ------------------------------------------------


def test_postgis_geometry_type_and_operators(monkeypatch) -> None:
    _enable(monkeypatch, "postgis")
    ti = catalog_data.typeinfo()
    assert [oid for oid, info in ti.items() if info[1] == "geometry"]
    # && bbox overlap maps to ST_Intersects (partial: bbox ≈ geometry).
    out = rewrite_surface_operators(ClientStatement("SELECT a && b FROM t")).text.upper()
    assert "ST_INTERSECTS" in out


# --- passthrough when disabled -----------------------------------------------


def test_operators_passthrough_when_surface_disabled(monkeypatch) -> None:
    monkeypatch.delenv(_ENV_VAR, raising=False)
    statement = ClientStatement("SELECT emb <-> $1 FROM t")
    assert rewrite_surface_operators(statement) is statement


def test_operators_are_read_and_written_on_the_arrived_tree(monkeypatch) -> None:
    """REQ-913: the statement's tree, read where it arrived, is what is rewritten -- its text is
    never parsed again -- and the shared tree itself is left as it was read."""
    import sqlglot

    monkeypatch.setenv(_ENV_VAR, "pgvector")
    tree = sqlglot.parse_one("SELECT emb <-> $1 FROM held", read="postgres")
    arrived = ClientStatement("SELECT emb <-> $1 FROM t", tree)
    written = rewrite_surface_operators(arrived)
    assert written.text == "SELECT ARRAY_DISTANCE(emb, $1) FROM held"
    assert written.tree() is not tree
    assert tree.sql(dialect="postgres") == "SELECT emb <-> $1 FROM held"


def test_a_statement_with_no_surface_operator_is_the_arrived_one(monkeypatch) -> None:
    monkeypatch.setenv(_ENV_VAR, "pgvector")
    statement = ClientStatement("SELECT id FROM t")
    assert rewrite_surface_operators(statement) is statement
