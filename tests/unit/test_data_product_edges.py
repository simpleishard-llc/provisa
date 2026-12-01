# Copyright (c) 2026 Kenneth Stott
# Canary: 59261064-2259-4c83-9a32-2d3187eb2990
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2126: data_product_edges, a data product's links to the rest of the model.

Relationship edges walk from a product's members through tables that belong to no product and stop
at another product's member; every path to one target is one row. A product's lineage is no row
here: it is the product lineage endpoint's, cut to its reader (REQ-2156). The view runs on the real
control plane.
"""

# Requirements: REQ-2126

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.api._meta_views import _META_TABLE_VIEWS
from provisa.compiler.sql_types import CompilationContext, TableMeta
from provisa.compiler.stage2 import build_governance_context
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.security.rights import META_DOMAIN_ID

# Table ids: P1's member A and its view V, P2's member B, C and E in no product, D read by V.
A, B, C, D, E, V = 1, 2, 3, 4, 5, 6


async def _seed(
    conn, *, dead_end: bool = False, domain: str = "sales", view_alias: str | None = None
) -> None:
    from sqlalchemy import insert

    from provisa.compiler.naming import domain_to_sql_name

    from provisa.core.schema_org import (
        data_product_tables,
        data_products,
        domains,
        registered_tables,
        relationships,
        sources,
        table_columns,
    )

    await conn.execute_core(insert(domains).values(id=domain, description=domain))
    await conn.execute_core(insert(sources).values(id="crm", type="postgres"))
    await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="postgres"))
    for pid in ("p1", "p2"):
        await conn.execute_core(insert(data_products).values(id=pid, domain_id=domain, name=pid))
    tables = [
        dict(id=A, table_name="a"),
        dict(id=B, table_name="b"),
        dict(id=C, table_name="c"),
        dict(id=D, table_name="d"),
        dict(id=E, table_name="e"),
        dict(
            id=V,
            table_name="v",
            source_id=DERIVED_SOURCE_ID,
            alias=view_alias,
            view_sql=f"SELECT d.amount AS amount FROM {domain_to_sql_name(domain)}.d d",
        ),
    ]
    for t in tables:
        await conn.execute_core(
            insert(registered_tables).values(
                **{"source_id": "crm", "domain_id": domain, "schema_name": "public", **t}
            )
        )
    # REQ-1634: membership is its own relation.
    for product_id, table_id in (("p1", A), ("p2", B), ("p1", V)):
        await conn.execute_core(
            insert(data_product_tables).values(product_id=product_id, table_id=table_id)
        )
    for table_id, column in ((D, "amount"), (V, "amount"), (A, "id"), (B, "id")):
        await conn.execute_core(
            insert(table_columns).values(
                table_id=table_id, domain_id=domain, column_name=column, data_type="varchar"
            )
        )
    links = [("a_b", A, B, "toB"), ("a_c", A, C, None), ("c_b", C, B, "viaC")]
    if dead_end:
        links.append(("a_e", A, E, "toE"))
    for rid, src, tgt, alias in links:
        await conn.execute_core(
            insert(relationships).values(
                relation_kind="identity",  # REQ-2371
                id=rid,
                source_table_id=src,
                target_table_id=tgt,
                source_column="id",
                target_column="id",
                cardinality="many-to-one",
                alias=alias,
            )
        )


async def _edges(conn, product_id: str) -> list[dict]:
    from sqlalchemy import text

    from provisa.api.admin.lineage_router import write_lineage_edges
    from provisa.api.startup_seed import _adapt_view_ddl

    # The model build's own step: this model's lineage, written to the edge table.
    await write_lineage_edges(conn, SimpleNamespace(tracked_functions={}))
    for name in ("table_inputs", "data_product_edges"):
        await conn.execute(_adapt_view_ddl(_META_TABLE_VIEWS[name]))
    rows = await conn.execute_core(
        text("SELECT * FROM data_product_edges WHERE product_id = :p ORDER BY kind, id").bindparams(
            p=product_id
        )
    )
    return [dict(r._mapping) for r in rows.fetchall()]


@pytest.mark.asyncio
async def test_two_paths_to_another_product_are_one_direct_edge(control_plane):
    db = control_plane.org()
    try:
        async with db.acquire() as conn:
            await _seed(conn)
            rows = await _edges(conn, "p1")
    finally:
        await db.close()

    relationship = [r for r in rows if r["kind"] == "relationship"]
    lineage = [r for r in rows if r["kind"] == "lineage"]

    # One edge P1 -> P2, direct, both paths counted on it; C only supports the indirect one.
    assert len(relationship) == 1
    (edge,) = relationship
    assert (edge["target_product_id"], edge["target_table_id"]) == ("p2", None)
    assert (edge["direct"], edge["hops"], edge["path_count"]) == (True, 1, 2)
    assert edge["aliases"] == "toB, viaC"
    assert edge["relationship_ids"] == "a_b, a_c, c_b"
    assert edge["supporting_tables"] == "sales.c"

    # No lineage row: a product's lineage is the product lineage endpoint's (REQ-2156).
    assert lineage == []

    # Related: every table one declared relationship from a member, whatever it leads on to.
    related = sorted(
        (r["target_table_id"], r["target_product_id"], r["aliases"])
        for r in rows
        if r["kind"] == "related"
    )
    assert related == [(B, "p2", "toB"), (C, None, None)]


@pytest.mark.asyncio
async def test_a_related_table_in_two_other_products_is_one_row_for_each(control_plane):
    """REQ-1634: a table may be a member of several products; the related row it is for one
    product names each other product it is in, one row each, each its own id."""
    from sqlalchemy import insert

    from provisa.core.schema_org import data_product_tables, data_products

    db = control_plane.org()
    try:
        async with db.acquire() as conn:
            await _seed(conn)
            await conn.execute_core(
                insert(data_products).values(id="p3", domain_id="sales", name="p3")
            )
            await conn.execute_core(insert(data_product_tables).values(product_id="p3", table_id=B))
            rows = await _edges(conn, "p1")
    finally:
        await db.close()

    related = sorted(
        (r["id"], r["target_product_id"])
        for r in rows
        if r["kind"] == "related" and r["target_table_id"] == B
    )
    assert related == [(f"p1:related:{B}:product:p2", "p2"), (f"p1:related:{B}:product:p3", "p3")]
    # The relationship edge reaches each product B is a member of.
    reached = sorted(r["target_product_id"] for r in rows if r["kind"] == "relationship")
    assert reached == ["p2", "p3"]


@pytest.mark.asyncio
async def test_every_table_a_row_names_is_named_as_the_model_names_it(control_plane):
    """A supporting table is named by its domain and its alias (or name), as the Data Products
    panel names every table."""
    db = control_plane.org()
    try:
        async with db.acquire() as conn:
            await _seed(conn, domain="sales-ops", view_alias="revenue")
            rows = await _edges(conn, "p1")
    finally:
        await db.close()

    (edge,) = [r for r in rows if r["kind"] == "relationship"]
    assert edge["supporting_tables"] == "sales-ops.c"


@pytest.mark.asyncio
async def test_a_table_in_no_product_is_a_target_only_as_a_dead_end(control_plane):
    db = control_plane.org()
    try:
        async with db.acquire() as conn:
            await _seed(conn, dead_end=True)
            rows = await _edges(conn, "p1")
    finally:
        await db.close()

    tables = {
        r["target_table_id"]: (r["direct"], r["path_count"])
        for r in rows
        if r["kind"] == "relationship" and r["target_table_id"] is not None
    }
    # E leads nowhere: it is P1's related table. C leads on to P2: it is not.
    assert tables == {E: (True, 1)}


def _edges_ctx() -> CompilationContext:
    ctx = CompilationContext()
    ctx.tables["data_product_edges"] = TableMeta(
        table_id=200,
        field_name="data_product_edges",
        type_name="DataProductEdges",
        source_id="provisa-admin",
        catalog_name="main",
        schema_name="public",
        table_name="data_product_edges",
        domain_id=META_DOMAIN_ID,
    )
    return ctx


def _gov(capabilities: list[str]):
    role = {"id": "analyst", "capabilities": capabilities, "domain_access": [META_DOMAIN_ID]}
    tables = [{"id": 200, "columns": [{"column_name": "kind", "data_type": "varchar"}]}]
    return build_governance_context(
        "analyst", SimpleNamespace(rules={}, write_rules={}), {}, _edges_ctx(), tables, role
    )


def test_every_row_is_discovery_read_without_view_governance():
    """The view holds relationship rows only, so no row of it is kept from a reader (REQ-2156)."""
    assert 200 not in _gov([]).rls_rules
    assert 200 not in _gov(["view_governance"]).rls_rules


@pytest.mark.asyncio
async def test_the_cost_grows_with_the_model_not_with_the_routes(control_plane):
    """60 tables and 120 relationships between two products, and a lineage graph of 60 relations
    and 120 derivations into a member: enumerating routes took over a minute here; reachability
    answers in a fraction of the statement timeout."""
    import random
    import time

    from sqlalchemy import insert, text

    from provisa.api.startup_seed import _adapt_view_ddl
    from provisa.core.schema_org import (
        data_product_tables,
        data_products,
        domains,
        lineage_edges,
        registered_tables,
        relationships,
        sources,
    )

    rnd = random.Random(7)
    tables, rels = 60, 120
    db = control_plane.org()
    try:
        async with db.acquire() as conn:
            await conn.execute_core(insert(domains).values(id="s", description="s"))
            await conn.execute_core(insert(sources).values(id="x", type="postgres"))
            for pid in ("p1", "p2"):
                await conn.execute_core(
                    insert(data_products).values(id=pid, domain_id="s", name=pid)
                )
            await conn.execute_core(
                insert(registered_tables).values(
                    [
                        dict(
                            id=i,
                            source_id="x",
                            domain_id="s",
                            schema_name="public",
                            table_name=f"t{i}",
                        )
                        for i in range(1, tables + 1)
                    ]
                )
            )
            await conn.execute_core(
                insert(data_product_tables).values(
                    [dict(product_id="p1", table_id=1), dict(product_id="p2", table_id=2)]
                )
            )
            pairs = set()
            while len(pairs) < rels:
                a, b = rnd.sample(range(1, tables + 1), 2)
                pairs.add((a, b))
            await conn.execute_core(
                insert(relationships).values(
                    [
                        dict(
                            relation_kind="identity",  # REQ-2371
                            id=f"r{k}",
                            source_table_id=a,
                            target_table_id=b,
                            source_column="id",
                            target_column="id",
                            cardinality="many-to-one",
                        )
                        for k, (a, b) in enumerate(sorted(pairs))
                    ]
                )
            )
            # A layered derivation graph whose routes into t1 multiply at every layer.
            derivations = set()
            while len(derivations) < rels:
                a, b = sorted(rnd.sample(range(1, tables + 1), 2), reverse=True)
                derivations.add((a, b))
            await conn.execute_core(
                insert(lineage_edges).values(
                    [
                        dict(
                            source_relation=f"s.t{a}",
                            source_column="id",
                            target_relation=f"s.t{b}",
                            target_column="id",
                            via=f"s.t{b}",
                            via_kind="view",
                            source_table_id=a,
                            source_column_name="id",
                            target_table_id=b,
                            target_column_name="id",
                        )
                        for a, b in sorted(derivations)
                    ]
                )
            )
            for name in ("table_inputs", "data_product_edges"):
                await conn.execute(_adapt_view_ddl(_META_TABLE_VIEWS[name]))
            await conn.execute("SET statement_timeout = '60s'")
            started = time.perf_counter()
            rows = (
                await conn.execute_core(
                    text("SELECT kind, COUNT(*) FROM data_product_edges GROUP BY kind")
                )
            ).fetchall()
            took = time.perf_counter() - started
    finally:
        await db.close()

    counts = dict(rows)
    assert counts.get("relationship") and not counts.get("lineage"), counts
    assert took < 10, (
        f"data_product_edges took {took:.2f}s over {tables} tables, {rels} relationships"
    )
