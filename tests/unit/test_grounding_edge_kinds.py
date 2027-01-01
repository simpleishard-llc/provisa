# Copyright (c) 2026 Kenneth Stott
# Canary: 5d1b7e04-3c92-4a6f-9e58-b20f6c7d8a13
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2141 (amended 2026-12-05, NAMED GROUNDING EDGES): every grounding edge is class (a table
grounding), own (a column of a table the term classes) or ref (a column of any other table),
derived and never stored. A column on a non-identity relationship back to its own table is ref; a
column of a one-to-one extension table on an identity relationship is own.

One model on the embedded control plane, read each way a grounding is listed: the term's detail,
the term list's groundings, the ontology view, and a commit's restatement of that view."""

# Requirements: REQ-2141

from __future__ import annotations

import pytest
from sqlalchemy import insert

from provisa.api._ontology_views import ONTOLOGY_TABLE_VIEWS
from provisa.core import env_files, term_history
from provisa.core.env_project import project
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_refs,
    glossary_term_value_refs,
    glossary_terms,
    registered_tables,
    relationships,
    sources,
    table_columns,
)

SCHEMA = "org_default"

TABLES = {
    1: ("employees", "employee"),
    2: ("customers", "customer"),
    3: ("customer_details", None),
    4: ("orders", None),
    5: ("mentorships", None),
    6: ("regions", "region"),
}
TERMS = {1: "employee", 2: "customer", 3: "email", 4: "region"}
KEYS = {
    (1, "id"),
    (2, "id"),
    (3, "customer_id"),
    (4, "id"),
    (6, "country"),
    (6, "code"),
}
#: Each column grounding: its term, its table and its column.
REFS = [
    (1, 1, "id"),
    (1, 1, "badge_no"),
    (1, 1, "manager_id"),
    (1, 1, "mentor_id"),
    (1, 1, "spouse_id"),
    (1, 1, "former_id"),
    (1, 1, "old_boss_id"),
    (1, 1, "managerXid"),
    (1, 5, "mentor"),
    (2, 2, "id"),
    (2, 3, "customer_id"),
    (2, 3, "referrer_id"),
    (2, 3, "billing_ref"),
    (2, 4, "customer_id"),
    (3, 2, "email"),
    (4, 6, "country"),
    (4, 6, "code"),
    (4, 6, "parent_code"),
]


def _link(source, source_column, target, target_column, cardinality, kind, **more) -> dict:
    return {
        "source_table_id": source,
        "source_column": source_column,
        "target_table_id": target,
        "target_column": target_column,
        "cardinality": cardinality,
        "relation_kind": kind,
        **more,
    }


LINKS = [
    # Back to its own table, not an identity: many-to-one, its inverse, one-to-one both ways.
    _link(1, "manager_id", 1, "id", "many-to-one", "hierarchical"),
    _link(1, "id", 1, "mentor_id", "one-to-many", "related"),
    _link(1, "spouse_id", 1, "id", "one-to-one", "related"),
    _link(1, "id", 1, "spouse_id", "one-to-one", "related"),
    # Back to its own table on an identity: the same employee under another number.
    _link(1, "former_id", 1, "id", "one-to-one", "identity"),
    # Retired, so it says nothing.
    _link(1, "old_boss_id", 1, "id", "many-to-one", "related", retired=True),
    # Through a junction: its columns are the tables' keys, no reference to either.
    _link(
        1,
        "badge_no",
        1,
        "badge_no",
        "one-to-many",
        "related",
        via_table_id=5,
        via_source_column="mentor",
        via_target_column="mentee",
        via_label_source="table",
    ),
    # A composite reference: the key column it shares is the table's own.
    _link(6, "country, parent_code", 6, "country, code", "many-to-one", "hierarchical"),
    # The one-to-one extension table, by its identity; not by the one-to-one that is none, nor by a
    # many-to-one that is.
    _link(3, "customer_id", 2, "id", "one-to-one", "identity"),
    _link(3, "referrer_id", 2, "id", "one-to-one", "related"),
    _link(3, "billing_ref", 2, "id", "many-to-one", "lookup"),
    _link(4, "customer_id", 2, "id", "many-to-one", "related"),
]

EXPECTED = {
    ("employee", "employees", "id"): "own",
    ("employee", "employees", "badge_no"): "own",
    ("employee", "employees", "manager_id"): "ref",
    ("employee", "employees", "mentor_id"): "ref",
    ("employee", "employees", "spouse_id"): "ref",
    ("employee", "employees", "former_id"): "own",
    ("employee", "employees", "old_boss_id"): "own",
    ("employee", "employees", "managerXid"): "own",
    ("employee", "mentorships", "mentor"): "ref",
    ("customer", "customers", "id"): "own",
    ("customer", "customer_details", "customer_id"): "own",
    ("customer", "customer_details", "referrer_id"): "ref",
    ("customer", "customer_details", "billing_ref"): "ref",
    ("customer", "orders", "customer_id"): "ref",
    ("email", "customers", "email"): "ref",
    ("region", "regions", "country"): "own",
    ("region", "regions", "code"): "own",
    ("region", "regions", "parent_code"): "ref",
}


async def _model(conn, links: list[dict]) -> None:
    await conn.execute_core(insert(domains).values(id="sales", description=""))
    await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
    for tid, name in TERMS.items():
        await conn.execute_core(
            insert(glossary_terms).values(id=tid, name=name, definition=f"{name}.", approved=True)
        )
    by_name = {name: tid for tid, name in TERMS.items()}
    for tid, (name, term) in TABLES.items():
        await conn.execute_core(
            insert(registered_tables).values(
                id=tid,
                source_id="pg",
                domain_id="sales",
                schema_name="public",
                table_name=name,
                class_term_id=None if term is None else by_name[term],
            )
        )
    for term_id, table_id, column in REFS:
        await conn.execute_core(
            insert(table_columns).values(
                table_id=table_id,
                column_name=column,
                data_type="integer",
                is_primary_key=(table_id, column) in KEYS,
            )
        )
        await conn.execute_core(
            insert(glossary_term_refs).values(
                term_id=term_id, table_id=table_id, column_name=column
            )
        )
    for i, link in enumerate(links):
        await conn.execute_core(insert(relationships).values(id=f"r{i}", **link))


async def _read(control_plane, links: list[dict]) -> dict[str, dict]:
    """Each way a grounding is listed: (term, table, column) to its edge's name."""
    db = control_plane.org()
    try:
        async with db.acquire() as conn:
            await _model(conn, links)
            details = {tid: await glossary_repo.get_term(conn, tid) for tid in TERMS}
            bindings = await glossary_repo.named_bindings(conn)
            for view in ("_domains", "_terms", "_term_refs"):
                await conn.execute(ONTOLOGY_TABLE_VIEWS[view])
            live = [dict(r) for r in await conn.fetch("SELECT * FROM _term_refs_ontology")]
            tree = env_files.load(env_files.dump(await project(conn, SCHEMA)))
    finally:
        await db.close()
    restated = term_history.ontology_rows(tree)
    names = {t["id"]: t["name"] for t in restated["_terms"]}
    return {
        "detail": {
            (TERMS[tid], r["table_name"], r["column_name"]): r["edge_kind"]
            for tid, term in details.items()
            for r in term["refs"]
        },
        "list": {
            (TERMS[b["term_id"]], b["table_name"], b["column_name"]): b["edge_kind"]
            for b in bindings
            if b["column_name"] is not None
        },
        "view": {
            (TERMS[r["term_id"]], r["table_name"], r["column_name"]): r["edge_kind"] for r in live
        },
        "commit": {
            (names[r["term_id"]], r["table_name"], r["column_name"]): r["edge_kind"]
            for r in restated["_term_refs"]
        },
    }


@pytest.mark.asyncio
async def test_each_column_grounding_is_own_or_ref_wherever_it_is_listed(control_plane):
    read = await _read(control_plane, LINKS)
    for where, kinds in read.items():
        assert kinds == EXPECTED, where


@pytest.mark.asyncio
async def test_an_extension_table_is_own_with_the_relationship_declared_from_the_other_side(
    control_plane,
):
    read = await _read(control_plane, [_link(2, "id", 3, "customer_id", "one-to-one", "identity")])
    for where, kinds in read.items():
        assert kinds[("customer", "customer_details", "customer_id")] == "own", where
        assert kinds[("customer", "customer_details", "referrer_id")] == "ref", where


@pytest.mark.asyncio
async def test_a_table_grounding_is_class_and_a_value_binding_is_named_by_its_column(control_plane):
    db = control_plane.org()
    try:
        async with db.acquire() as conn:
            await _model(conn, [])
            await conn.execute_core(
                insert(glossary_term_value_refs).values(
                    term_id=3, table_id=4, column_name="customer_id", value="7"
                )
            )
            tables = await glossary_repo.term_tables(conn, 2)
            bindings = await glossary_repo.named_bindings(conn)
    finally:
        await db.close()
    assert [(t["table_name"], t["edge_kind"]) for t in tables] == [("customers", "class")]
    assert {b["table_name"]: b["edge_kind"] for b in bindings if b["column_name"] is None} == {
        "employees": "class",
        "customers": "class",
        "regions": "class",
    }
    assert [
        b["edge_kind"] for b in bindings if b["term_id"] == 3 and b["table_name"] == "orders"
    ] == ["ref"]
