# Copyright (c) 2026 Kenneth Stott
# Canary: 9c4e2a71-5b38-4f06-8d1e-a7f3c26b0e95
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-11-30): the entity graph's endpoints. Edges follow from the relationship
kind (amended 2026-12-01, REQ-2371): an association whose ends resolve to entities yields edges
under its own type; an edge exclusion is recorded with a reason and reversible. REQ-2281 rule 11
(amended 2026-12-03): the relationship types list, the review and its thresholds are retired."""

# Requirements: REQ-2281

from __future__ import annotations

import types
from typing import Any

import pytest
from sqlalchemy import insert, select

import provisa.api.app as appmod
from provisa.api.admin import entity_graph_router as router
from provisa.api.errors import ApiError
from provisa.core import domain_policy
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_refs,
    registered_tables,
    relationships,
    sources,
    table_columns,
)
from provisa.entities import groundings, store

ROLES = {
    "entity_steward": {
        "id": "entity_steward",
        "capabilities": ["table_registration"],
        "domain_access": ["entities"],
    },
    "gleif_steward": {
        "id": "gleif_steward",
        "capabilities": ["create_relationship"],
        "domain_access": ["gleif", "entities"],
    },
    "gleif_tagger": {
        "id": "gleif_tagger",
        "capabilities": ["table_registration"],
        "domain_access": ["gleif"],
    },
    "gleif_reader": {"id": "gleif_reader", "capabilities": [], "domain_access": ["gleif"]},
    "graph_steward": {
        "id": "graph_steward",
        "capabilities": ["table_registration"],
        "domain_access": ["gleif", "entities"],
    },
    "org_admin": {
        "id": "org_admin",
        "capabilities": ["org_settings"],
        "domain_access": ["entities"],
    },
}


def _request(role_id: str, body: dict | None = None) -> Any:
    identity = types.SimpleNamespace(
        user_id=f"u-{role_id}", roles=[role_id], acting_roles=[role_id]
    )

    async def _json() -> dict:
        return body or {}

    return types.SimpleNamespace(
        state=types.SimpleNamespace(identity=identity, active_org_id="acme", role=role_id),
        json=_json,
    )


#: The declared key columns of the test tables.
KEYS = {("level1", "lei"), ("level2", "child"), ("level2", "parent")}


@pytest.fixture
async def plane(monkeypatch, control_plane):
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        # Seeded in every org: the source the entities' hubs and edge tables are tables of.
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="derived"))
        await conn.execute_core(insert(domains).values(id="gleif"))
        ids = {}
        for table, columns in (
            ("level1", (("lei", "varchar"), ("legal_name", "varchar"), ("region", "varchar"))),
            (
                "level2",
                (
                    ("child", "varchar"),
                    ("parent", "varchar"),
                    ("kind", "varchar"),
                    ("rank", "integer"),
                ),
            ),
        ):
            await conn.execute_core(
                insert(registered_tables).values(
                    source_id="pg", domain_id="gleif", schema_name="public", table_name=table
                )
            )
            ids[table] = (
                await conn.execute_core(
                    select(registered_tables.c.id).where(registered_tables.c.table_name == table)
                )
            ).scalar_one()
            for column, data_type in columns:
                await conn.execute_core(
                    insert(table_columns).values(
                        table_id=ids[table],
                        domain_id="gleif",
                        column_name=column,
                        data_type=data_type,
                        # Each table's key locates its rows (REQ-2281 amended 2026-12-02).
                        is_primary_key=(table, column) in KEYS,
                    )
                )
        for rel_id, column, target in (
            ("level2_parent", "parent", "lei"),
            ("level2_region", "kind", "region"),
        ):
            await conn.execute_core(
                insert(relationships).values(
                    relation_kind="related",  # REQ-2371
                    id=rel_id,
                    source_table_id=ids["level2"],
                    target_table_id=ids["level1"],
                    source_column=column,
                    target_column=target,
                    cardinality="many-to-one",
                    # Two relationships of level 2 to level 1: each its own field, or the build
                    # refuses the model (RelationshipFieldTaken) before any declaration is judged.
                    graphql_alias=rel_id,
                )
            )
        term_id = await glossary_repo.create_abstract_term(
            conn, "lei", definition="A Legal Entity Identifier", domains={"entities"}
        )
        for table, column, role, space in (
            ("level1", "lei", "identifier", "lei"),
            ("level1", "legal_name", "name", None),
            ("level2", "child", "identifier", "lei"),
        ):
            await conn.execute_core(
                insert(glossary_term_refs).values(
                    term_id=term_id, table_id=ids[table], column_name=column
                )
            )
            await groundings.confirm_role(
                conn, ids[table], column, role=role, key_space=space, by="s"
            )
        await store.create_entity(conn, term_id, by="u-entity_steward")
        # A second entity, grounded on level 1's region: level 2's kind references it.
        region = await glossary_repo.create_abstract_term(
            conn, "region", definition="A region", domains={"entities"}
        )
        await conn.execute_core(
            insert(glossary_term_refs).values(
                term_id=region, table_id=ids["level1"], column_name="region"
            )
        )
        await groundings.confirm_role(
            conn, ids["level1"], "region", role="name", key_space=None, by="s"
        )
        await store.create_entity(conn, region, by="u-entity_steward")
    monkeypatch.setattr(appmod.state, "model_db", db, raising=False)
    monkeypatch.setattr(appmod.state, "roles", ROLES, raising=False)
    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)
    return ids["level2"]


async def _stating(role: str = "gleif_steward") -> list[tuple[str, str, str]]:
    listed = await router.list_stating(_request(role))  # type: ignore[arg-type]
    return [(r["relationship_id"], r["edge_type"], r["origin"]) for r in listed["relationships"]]


async def _set_kind(rel_id: str, kind: str) -> None:
    from sqlalchemy import update

    async with appmod.state.model_db.acquire() as conn:
        await conn.execute_core(
            update(relationships).where(relationships.c.id == rel_id).values(relation_kind=kind)
        )


async def test_every_grounded_association_is_an_edge_under_its_own_name(plane):
    # REQ-2371 (amended 2026-12-02): each association whose ends ground entities states edges
    # under the name Cypher serves it by.
    assert await _stating() == [
        ("level2_parent", "BELONGS_TO_PARENT", "own"),
        ("level2_region", "BELONGS_TO_KIND", "own"),
    ]
    # A reader of the Entities domain alone sees no gleif relationship, only how many there are.
    hidden = await router.list_stating(_request("entity_steward"))  # type: ignore[arg-type]
    assert (hidden["relationships"], hidden["hidden_count"]) == ([], 2)


async def test_the_stating_list_needs_the_entities_domain(plane):
    """A caller without the Entities domain is refused the stating relationships."""
    with pytest.raises(ApiError) as refused:
        await router.list_stating(_request("gleif_reader"))  # type: ignore[arg-type]
    assert (refused.value.status_code, refused.value.code) == (403, "auth.domain_denied")


async def test_an_identity_relationship_yields_no_edges_and_a_changed_kind_rederives(plane):
    await _set_kind("level2_region", "identity")
    assert await _stating() == [("level2_parent", "BELONGS_TO_PARENT", "own")]
    await _set_kind("level2_region", "related")
    assert await _stating() == [
        ("level2_parent", "BELONGS_TO_PARENT", "own"),
        ("level2_region", "BELONGS_TO_KIND", "own"),
    ]


async def test_a_relationships_form_reads_its_kind_and_the_edges_it_yields(plane):
    shown = await router.relationship_edges(_request("gleif_steward"), "level2_region")  # type: ignore[arg-type]
    assert (shown["relation_kind"], shown["edges"]["state"], shown["edges"]["edge_type"]) == (
        "related",
        "own",
        "BELONGS_TO_KIND",
    )
    await _set_kind("level2_region", "identity")
    shown = await router.relationship_edges(_request("gleif_steward"), "level2_region")  # type: ignore[arg-type]
    assert (shown["relation_kind"], shown["edges"]) == ("identity", None)


async def test_an_edge_exclusion_is_recorded_with_a_reason_and_reversible(plane):
    steward = "entity_steward"
    with pytest.raises(ApiError) as refused:
        await router.exclude(
            _request(  # type: ignore[arg-type]
                steward, {"edge_type": "PARENT_OF", "from_key": "a", "to_key": "b", "reason": "x"}
            )
        )
    assert (refused.value.status_code, refused.value.code) == (404, "entity.edge_type_not_found")
    with pytest.raises(ApiError) as refused:
        await router.exclude(
            _request(steward, {"edge_type": "BELONGS_TO_PARENT", "from_key": "a", "to_key": "b"})  # type: ignore[arg-type]
        )
    assert refused.value.code == "entity.reason_required"
    made = await router.exclude(
        _request(  # type: ignore[arg-type]
            steward,
            {"edge_type": "BELONGS_TO_PARENT", "from_key": "a", "to_key": "b", "reason": "ended"},
        )
    )
    await router.reverse(_request(steward, {"reason": "resumed"}), made["id"])  # type: ignore[arg-type]
    [e] = (await router.list_exclusions(_request(steward)))["exclusions"]  # type: ignore[arg-type]
    assert (e["reason"], e["reversed"], e["reversal_reason"]) == ("ended", True, "resumed")
