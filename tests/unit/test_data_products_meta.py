# Copyright (c) 2026 Kenneth Stott
# Canary: d2c3bbc4-24a6-4855-8d30-32fd753a827e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2125: data products in the meta domain.

data_products_meta holds one row per product and only its own fields; every section of the
product -- its domain, member tables (checkers told apart by dq_contract, each reaching the
table its contract scans), commands, tags,
glossary terms and profile results -- is reached from that row over the seeded meta
relationships alone. The views run on the real control plane, and each hop joins on the columns
the seeded relationship row names, so what is tested is the edge a GraphQL, Cypher or SQL client
follows.
"""

# Requirements: REQ-2125, REQ-2219

from __future__ import annotations

import pytest

from provisa.api._meta_seed import META_JUNCTION_RELATIONSHIPS, META_RELATIONSHIPS
from provisa.api._meta_views import _META_TABLE_VIEWS
from provisa.api._ontology_views import ONTOLOGY_TABLE_ALIAS, ONTOLOGY_TABLE_VIEWS
from provisa.api.app_loaders import _META_TABLE_ALIAS, _META_TABLES
from provisa.dq.registration import write_checker_targets
from provisa.security.rights import GOVERNANCE_META_COLUMNS

# The fields REQ-2125 lists, in order: nothing flattened, no arrays, no counts.
PRODUCT_FIELDS = [
    "id",
    "domain_id",
    "name",
    "team_role",
    "purpose",
    "limitations",
    "usage",
    "version",
    "status",
    "status_reason",
    "retire_on",
    "successor_id",
    "support",
    "support_contact",
    "custom_properties",
    "created_at",
]

_VIEWS = (
    "data_products",
    "data_product_tables",
    "data_product_commands",
    "registered_tables",
    "table_columns",
    "tracked_functions",
    "tag_objects",
    "tag_assignments",
    "domains",  # REQ-2248: domains_meta, a product's domain read through its relationship
    "_domains",  # _term_refs_ontology reads each term's domains from it
    "_term_refs",
)


# REQ-2163: the glossary's views are the ontology schema's.
_VIEW_DDL = {**_META_TABLE_VIEWS, **ONTOLOGY_TABLE_VIEWS}


def _relation(name: str) -> str:
    """The relation a meta table is read from: its curated view, else the table itself."""
    return {**_META_TABLE_ALIAS, **ONTOLOGY_TABLE_ALIAS}.get(name, name)


def _edge(rel_id: str) -> tuple[str, str, str, str]:
    """(source table, source column, target column, target table) of a seeded meta edge."""
    for row in META_RELATIONSHIPS:
        if row[0] == rel_id:
            return row[2], row[3], row[4], row[7]
    raise AssertionError(f"no seeded meta relationship {rel_id!r}")


async def _follow(conn, rel_id: str, keys: list, column: str = "id") -> list[dict]:
    """The rows of an edge's target reached from source rows whose join column is in ``keys``:
    the join the seeded relationship row declares, nothing else."""
    from sqlalchemy import bindparam, text

    src, src_col, tgt_col, tgt = _edge(rel_id)
    rows = await conn.execute_core(
        text(
            f"SELECT t.* FROM {_relation(src)} s JOIN {_relation(tgt)} t "
            f"ON t.{tgt_col} = s.{src_col} WHERE s.{column} IN :keys"
        ).bindparams(bindparam("keys", value=keys, expanding=True))
    )
    return [dict(r._mapping) for r in rows.fetchall()]


def _junction(rel_id: str) -> tuple[str, str, str, str, str, str, str]:
    """(source, source column, target column, target, junction, junction's source end, junction's
    target end) of a seeded junction-backed meta edge (REQ-1634: membership)."""
    for row in META_JUNCTION_RELATIONSHIPS:
        if row[0] == rel_id:
            return row[2], row[3], row[4], row[7], row[8], row[9], row[10]
    raise AssertionError(f"no seeded junction meta relationship {rel_id!r}")


async def _follow_via(conn, rel_id: str, keys: list, column: str = "id") -> list[dict]:
    """The rows a junction-backed edge reaches from source rows whose ``column`` is in ``keys``:
    through the junction the seeded row names, nothing else."""
    from sqlalchemy import bindparam, text

    src, src_col, tgt_col, tgt, via, via_src, via_tgt = _junction(rel_id)
    rows = await conn.execute_core(
        text(
            f"SELECT t.* FROM {_relation(src)} s JOIN {_relation(via)} j ON j.{via_src} = s.{src_col} "
            f"JOIN {_relation(tgt)} t ON t.{tgt_col} = j.{via_tgt} WHERE s.{column} IN :keys"
        ).bindparams(bindparam("keys", value=keys, expanding=True))
    )
    return [dict(r._mapping) for r in rows.fetchall()]


async def _seed(conn) -> None:
    """customer_360 in sales: a member table, a member checker table with a dq_contract, a
    member command, a tag on the product, a term bound to a member column, and the member table
    profiled with a result table registered on its profiler source. Plus a table that is in no
    product and a withdrawn member, which are reached by nothing."""
    from sqlalchemy import insert

    from provisa.core.schema_org import (
        data_product_commands,
        data_product_tables,
        data_products,
        domains,
        glossary_term_refs,
        glossary_terms,
        registered_tables,
        sources,
        table_columns,
        tag_assignments,
        tracked_functions,
    )

    await conn.execute_core(insert(domains).values(id="sales", description="sales"))
    for sid, kind in (("crm", "postgres"), ("dq", "soda"), ("prof", "data_profiler")):
        await conn.execute_core(insert(sources).values(id=sid, type=kind))
    await conn.execute_core(
        insert(data_products).values(
            id="customer_360",
            domain_id="sales",
            name="Customer 360",
            purpose="One view of each customer",
            status="live",
            custom_properties={"tier": "gold"},
        )
    )
    tables = [
        dict(
            id=1,
            source_id="crm",
            table_name="customers",
            profiler_source_id="prof",
        ),
        dict(
            id=2,
            source_id="dq",
            table_name="customers_checks",
            dq_contract="checks for customers:\n  - row_count > 0",
        ),
        dict(id=3, source_id="crm", table_name="regions"),
        dict(id=4, source_id="prof", table_name="customers_1_profile_runs"),
        dict(id=5, source_id="crm", table_name="withdrawn_member", withdrawn=True),
    ]
    for t in tables:
        await conn.execute_core(
            insert(registered_tables).values(domain_id="sales", schema_name="public", **t)
        )
    for column in ("id", "email"):
        await conn.execute_core(
            insert(table_columns).values(
                table_id=1, domain_id="sales", column_name=column, data_type="varchar"
            )
        )
    await conn.execute_core(
        insert(tracked_functions).values(name="refresh_customer", domain_id="sales")
    )
    # REQ-1634: membership is its own relation, one row per product and member.
    for table_id in (1, 2, 5):
        await conn.execute_core(
            insert(data_product_tables).values(product_id="customer_360", table_id=table_id)
        )
    await conn.execute_core(
        insert(data_product_commands).values(
            product_id="customer_360", command_name="refresh_customer"
        )
    )
    await conn.execute_core(
        insert(tag_assignments).values(
            tag_id="certified",
            base_tag_id="certified",
            object_type="product",
            product_id="customer_360",
            object_key="product:customer_360",
        )
    )
    await conn.execute_core(insert(glossary_terms).values(id=10, name="Customer email"))
    await conn.execute_core(
        insert(glossary_term_refs).values(term_id=10, table_id=1, column_name="email")
    )


@pytest.mark.asyncio
async def test_a_product_and_every_part_of_it_are_reached_by_relationships(control_plane):
    from sqlalchemy import text

    from provisa.api.startup_seed import _adapt_view_ddl

    db = control_plane.org()
    try:
        async with db.acquire() as conn:
            await _seed(conn)
            for name in _VIEWS:
                await conn.execute(_adapt_view_ddl(_VIEW_DDL[name]))
            # The model build's own step: the checker's contract scans customers (id 1).
            await write_checker_targets(conn, {2: 1})

            # The product's own fields, and nothing else.
            rows = (await conn.execute_core(text("SELECT * FROM data_products_meta"))).fetchall()
            assert [list(r._mapping) for r in rows] == [PRODUCT_FIELDS]
            product = dict(rows[0]._mapping)
            assert (product["name"], product["status"]) == ("Customer 360", "live")
            assert product["custom_properties"] == {"tier": "gold"}
            key = [product["id"]]

            # Its domain.
            domain = await _follow(conn, "meta:data_products:domains", key)
            assert [d["id"] for d in domain] == ["sales"]

            # Every member table, the checker told apart by its contract and the withdrawn one by
            # its flag; the table in no product is reached by nothing. REQ-1921: the withdrawn
            # table's row is the model's; a statement's governance reads it to its stewards only
            # (test_withdrawn_row_read_by_steward.py).
            members = await _follow_via(conn, "meta:data_products:member_tables", key)
            assert {
                m["table_name"]: (m["dq_contract"] is not None, m["withdrawn"]) for m in members
            } == {
                "customers": (False, False),
                "customers_checks": (True, False),
                "withdrawn_member": (False, True),
            }
            member_ids = [m["id"] for m in members]

            # The checker reaches the table it checks, and that table its checker.
            checker = [m for m in members if m["dq_contract"] is not None]
            assert [c["checked_table_id"] for c in checker] == [1]
            checks = await _follow(
                conn, "meta:registered_tables:checks", [c["id"] for c in checker]
            )
            assert [t["table_name"] for t in checks] == ["customers"]
            checked_by = await _follow(conn, "meta:registered_tables:checked_by", [1])
            assert [t["table_name"] for t in checked_by] == ["customers_checks"]

            # Back from a member to its products.
            back = await _follow_via(conn, "meta:registered_tables:products", member_ids)
            assert {b["id"] for b in back} == {"customer_360"}

            # The command and the tag.
            commands = await _follow_via(conn, "meta:data_products:commands", key)
            assert [c["name"] for c in commands] == ["refresh_customer"]
            back = await _follow_via(
                conn, "meta:tracked_functions:products", ["refresh_customer"], column="name"
            )
            assert [b["id"] for b in back] == ["customer_360"]
            tags = await _follow(conn, "meta:data_products:tag_assignments", key)
            assert [(t["tag_id"], t["object_type"]) for t in tags] == [("certified", "product")]

            # The term: member table -> its columns -> the refs bound to them -> the term.
            columns = await _follow(conn, "meta:registered_tables:table_columns", member_ids)
            refs = await _follow(
                conn,
                "meta:table_columns:_term_refs",
                [c["column_key"] for c in columns],
                column="column_key",
            )
            assert [(r["term_id"], r["column_name"]) for r in refs] == [(10, "email")]

            # The profile results registered for the profiled member on its profiler source.
            results = await _follow(conn, "meta:registered_tables:profile_results", member_ids)
            assert [(r["table_name"], r["profiled_table_id"]) for r in results] == [
                ("customers_1_profile_runs", 1)
            ]
            profiled = await _follow(
                conn, "meta:registered_tables:profiled_table", [r["id"] for r in results]
            )
            assert [p["table_name"] for p in profiled] == ["customers"]
    finally:
        await db.close()


def test_the_product_view_is_a_meta_table_whose_relationships_are_all_seeded():
    """Every edge REQ-2125 names is seeded between registered meta tables, both ways, so a
    traversal reaches each section and comes back."""
    assert "data_products" in _META_TABLES
    for rel_id in (
        "meta:data_products:domains",
        "meta:domains:data_products",
        "meta:data_products:tag_assignments",
        "meta:tag_assignments:data_products",
        "meta:registered_tables:profile_results",
        "meta:registered_tables:profiled_table",
        "meta:registered_tables:checks",
        "meta:registered_tables:checked_by",
    ):
        src, *_, tgt = _edge(rel_id)
        assert {src, tgt} <= set(_META_TABLES), rel_id
    # REQ-1634: membership, many-to-many, through its own relation, both ways.
    for rel_id in (
        "meta:data_products:member_tables",
        "meta:registered_tables:products",
        "meta:data_products:commands",
        "meta:tracked_functions:products",
    ):
        src, _sc, _tc, tgt, via, _vs, _vt = _junction(rel_id)
        assert {src, tgt, via} <= set(_META_TABLES), rel_id


# REQ-2219 (amended 2026-11-24): each kind's owners view, its key column, and the edges from its
# object to it and back.
_OWNER_VIEWS = (
    (
        "data_product_owners",
        "product_id",
        "meta:data_products:owners",
        "meta:data_product_owners:data_products",
    ),
    ("domain_stewards", "domain_id", "meta:domains:stewards", "meta:domain_stewards:domains"),
    (
        "relationship_owners",
        "relationship_id",
        "meta:relationships:owners",
        "meta:relationship_owners:relationships",
    ),
)


@pytest.mark.asyncio
async def test_owners_are_rows_of_their_own_view_reached_by_relationship(control_plane):
    """REQ-2219 (amended 2026-11-24, per REQ-2125): no object's view holds its owners or stewards;
    each kind's owners view holds one row per object and principal, computed from object_owners,
    and the object reaches its rows, and each row its object, over the seeded meta edges."""
    from sqlalchemy import insert, text

    from provisa.api.startup_seed import _adapt_view_ddl
    from provisa.core.schema_org import object_owners, relationships

    db = control_plane.org()
    try:
        async with db.acquire() as conn:
            await _seed(conn)
            await conn.execute_core(
                insert(relationships).values(
                    relation_kind="identity",  # REQ-2371
                    id="customers_regions",
                    source_table_id=1,
                    target_table_id=3,
                    source_column="region_id",
                    target_column="id",
                    cardinality="many-to-one",
                )
            )
            # Amended 2026-11-24: each principal with its kind, whether its field names it as
            # entered (named) and whether it holds the capability (holds).
            owned = {
                "data_product": (
                    "customer_360",
                    (
                        ("person", "alice", True, True),
                        ("person", "bob", False, True),
                        ("role", "data_steward", True, False),
                    ),
                ),
                "domain": ("sales", (("person", "carol", True, True),)),
                "relationship": (
                    "customers_regions",
                    (("person", "dave", True, True), ("person", "erin", True, True)),
                ),
            }
            await conn.execute_core(
                insert(object_owners).values(
                    [
                        {
                            "object_kind": kind,
                            "object_id": oid,
                            "principal_kind": pk,
                            "principal": who,
                            "named": named,
                            "holds": holds,
                        }
                        for kind, (oid, principals) in owned.items()
                        for pk, who, named, holds in principals
                    ]
                )
            )
            for name in (*_VIEWS, "relationships", *(v for v, *_ in _OWNER_VIEWS)):
                await conn.execute(_adapt_view_ddl(_VIEW_DDL[name]))

            # The objects' own views carry no owners or stewards.
            for view, gone in (
                ("data_products_meta", "owners"),
                ("domains_meta", "stewards"),
                ("relationships_meta", "owners"),
            ):
                row = (await conn.execute_core(text(f"SELECT * FROM {view}"))).fetchone()
                assert row is not None and gone not in row._mapping, view

            for (view, key, to_owners, to_object), (oid, principals) in zip(
                _OWNER_VIEWS, owned.values(), strict=True
            ):
                rows = (
                    await conn.execute_core(text(f"SELECT * FROM {_relation(view)} ORDER BY id"))
                ).fetchall()
                assert [dict(r._mapping) for r in rows] == sorted(
                    (
                        {
                            "id": f"{oid}:{pk}:{who}",
                            key: oid,
                            "principal": who,
                            "principal_kind": pk,
                            "named": named,
                            "holds": holds,
                        }
                        for pk, who, named, holds in principals
                    ),
                    key=lambda r: r["id"],
                ), view
                reached = await _follow(conn, to_owners, [oid])
                assert sorted(r["principal"] for r in reached) == sorted(
                    who for _pk, who, _n, _h in principals
                ), to_owners
                back = await _follow(conn, to_object, [r["id"] for r in reached])
                assert {r["id"] for r in back} == {oid}, to_object
    finally:
        await db.close()


def test_the_owners_views_are_meta_tables_reached_both_ways():
    """Each owners view is a registered meta table read as its view, and its edges are seeded
    one-to-many from its object and many-to-one back."""
    from provisa.api._catalog_descriptions import COLUMN_DESCRIPTIONS, TABLE_DESCRIPTIONS

    for view, key, to_owners, to_object in _OWNER_VIEWS:
        assert view in _META_TABLES
        assert _META_TABLE_ALIAS[view] == f"{view}_meta"
        src, src_col, tgt_col, tgt = _edge(to_owners)
        assert (tgt, src_col, tgt_col) == (view, "id", key)
        assert _edge(to_object) == (view, key, "id", src)
        assert set(COLUMN_DESCRIPTIONS[view]) == {
            "id",
            key,
            "principal",
            "principal_kind",
            "named",
            "holds",
        }
        assert TABLE_DESCRIPTIONS[view]
    assert not {"principal", "product_id", "relationship_id"} & GOVERNANCE_META_COLUMNS


def test_each_view_keeps_its_own_tiers():
    """A product's fields and the parts REQ-2125 adds are discovery (CORE) columns; what a
    member's registration hides from a caller without view_governance stays hidden however the
    member is reached, because the tier is the target view's own."""
    assert not set(PRODUCT_FIELDS) & GOVERNANCE_META_COLUMNS
    assert (
        not {
            "dq_contract",
            "checked_table_id",
            "profiled_table_id",
            "product_id",
        }
        & GOVERNANCE_META_COLUMNS
    )
    assert "view_sql" in GOVERNANCE_META_COLUMNS  # registered_tables_meta's governance column


@pytest.mark.asyncio
async def test_each_build_replaces_the_checker_targets(control_plane):
    """The table is the last build's resolution and nothing else: a contract that scans another
    table, or a checker that is gone, leaves no row of the build before."""
    from sqlalchemy import text

    db = control_plane.org()
    try:
        async with db.acquire() as conn:
            await write_checker_targets(conn, {2: 1, 5: 3})
            await write_checker_targets(conn, {2: 4})
            rows = (
                await conn.execute_core(
                    text("SELECT table_id, checked_table_id FROM checker_targets")
                )
            ).fetchall()
    finally:
        await db.close()
    assert [tuple(r) for r in rows] == [(2, 4)]
