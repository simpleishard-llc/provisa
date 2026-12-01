# Copyright (c) 2026 Kenneth Stott
# Canary: 9c4e2a71-5b38-4f06-8d1e-a7f3c26b0e95
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-11-30): the entity graph's endpoints. The list of relationship types is
kept in the Entities domain (adding one is the entity steward's right there); a declaration is
made by a steward of the table's own domain with the same right and request flow as an entity
tag; an edge exclusion is recorded with a reason and reversible."""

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
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import domains, registered_tables, sources, table_columns
from provisa.entities import store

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


@pytest.fixture
async def plane(monkeypatch, control_plane):
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        await conn.execute_core(insert(domains).values(id="gleif"))
        await conn.execute_core(
            insert(registered_tables).values(
                source_id="pg", domain_id="gleif", schema_name="public", table_name="level2"
            )
        )
        table_id = (
            await conn.execute_core(
                select(registered_tables.c.id).where(registered_tables.c.table_name == "level2")
            )
        ).scalar_one()
        for column, data_type in (
            ("child", "varchar"),
            ("parent", "varchar"),
            ("kind", "varchar"),
            ("rank", "integer"),
        ):
            await conn.execute_core(
                insert(table_columns).values(
                    table_id=table_id, domain_id="gleif", column_name=column, data_type=data_type
                )
            )
        term_id = await glossary_repo.create_abstract_term(
            conn, "lei", definition="A Legal Entity Identifier", domains={"entities"}
        )
        await store.create_entity(conn, term_id, by="u-entity_steward")
    monkeypatch.setattr(appmod.state, "model_db", db, raising=False)
    monkeypatch.setattr(appmod.state, "roles", ROLES, raising=False)
    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)
    changes: list[str] = []

    async def after_change() -> dict:
        changes.append("refreshed")
        return {"state": "built", "refreshed_at": None, "domains": [], "error": None}

    monkeypatch.setattr(router, "_after_change", after_change)
    return table_id, changes


_PARENT = {
    "name": "parent_of",
    "from_entity": "lei",
    "to_entity": "lei",
    "inverse_name": "child_of",
    "hierarchical": True,
}


async def _add_type(role: str = "entity_steward") -> dict:
    return await router.create_type(_request(role, _PARENT))  # type: ignore[arg-type]


def _declaration(table_id: int, **over) -> dict:
    return {
        "table_id": table_id,
        "from_column": "parent",
        "to_column": "child",
        "kind_column": "kind",
        "kind_map": {"IS_DIRECTLY_CONSOLIDATED_BY": "parent_of"},
        **over,
    }


async def test_an_entity_steward_adds_a_type_and_a_reader_of_the_domain_lists_it(plane):
    assert await _add_type() == {"name": "parent_of"}
    listed = await router.list_types(_request("gleif_steward"))  # type: ignore[arg-type]
    assert listed["can_create"] is False
    [parent] = listed["types"]
    assert (parent["inverse_name"], parent["hierarchical"], parent["cypher_type"]) == (
        "child_of",
        True,
        "PARENT_OF",
    )


async def test_adding_a_type_needs_the_stewards_right_in_the_entities_domain(plane):
    with pytest.raises(ApiError) as refused:
        await _add_type("gleif_steward")
    assert refused.value.status_code == 403


async def test_a_type_the_rules_refuse_is_refused_by_name(plane):
    await _add_type()
    with pytest.raises(ApiError) as refused:
        await _add_type()
    assert (refused.value.status_code, refused.value.code) == (409, "entity.edge_type_name_taken")


async def test_a_steward_of_the_tables_domain_declares_its_edges(plane):
    table_id, changes = plane
    await _add_type()
    made = await router.declare(_request("gleif_steward", _declaration(table_id)))  # type: ignore[arg-type]
    assert made["scan"]["state"] == "built" and changes == ["refreshed"]
    listed = await router.list_declarations(_request("gleif_steward"))  # type: ignore[arg-type]
    [d] = listed["declarations"]
    assert (d["table_name"], d["kind_map"], d["can_withdraw"]) == (
        "level2",
        {"IS_DIRECTLY_CONSOLIDATED_BY": "parent_of"},
        True,
    )
    assert [t["table_name"] for t in listed["tables"]] == ["level2"]


async def test_a_holder_of_the_tag_right_alone_asks_the_domains_stewards(plane, monkeypatch):
    table_id, changes = plane
    await _add_type()
    raised: list[tuple[str, dict]] = []

    async def raise_request(conn, kind, payload, by, *, state):
        raised.append((kind, payload))
        return 17

    from provisa.api.admin import request_queue

    monkeypatch.setattr(request_queue, "raise_request", raise_request)
    answer = await router.declare(_request("gleif_tagger", _declaration(table_id)))  # type: ignore[arg-type]
    assert answer == {"requested": 17}
    assert [k for k, _ in raised] == ["entity_edge"] and changes == []
    listed = await router.list_declarations(_request("gleif_steward"))  # type: ignore[arg-type]
    assert listed["declarations"] == []


async def test_with_neither_right_there_is_nothing_to_ask_for(plane):
    table_id, _changes = plane
    await _add_type()
    with pytest.raises(ApiError) as refused:
        await router.declare(_request("gleif_reader", _declaration(table_id)))  # type: ignore[arg-type]
    assert refused.value.code == "entity.edge_request_needs_tag_right"


@pytest.mark.parametrize(
    "over, code",
    [
        ({"from_column": "rank"}, "entity.tag_not_varchar"),
        ({"to_column": "nope"}, "entity.edge_column_not_found"),
        ({"kind_map": {"X": "sibling_of"}}, "entity.edge_type_not_found"),
    ],
)
async def test_a_declaration_is_refused_by_name(plane, over, code):
    table_id, _changes = plane
    await _add_type()
    with pytest.raises(ApiError) as refused:
        await router.declare(_request("gleif_steward", _declaration(table_id, **over)))  # type: ignore[arg-type]
    assert refused.value.code == code


async def test_a_type_a_declaration_states_stays_on_the_list(plane):
    table_id, _changes = plane
    await _add_type()
    made = await router.declare(_request("gleif_steward", _declaration(table_id)))  # type: ignore[arg-type]
    with pytest.raises(ApiError) as refused:
        await router.remove_type(_request("entity_steward"), "parent_of")  # type: ignore[arg-type]
    assert refused.value.code == "entity.edge_type_in_use"
    await router.withdraw(_request("gleif_steward"), made["id"])  # type: ignore[arg-type]
    assert await router.remove_type(_request("entity_steward"), "parent_of") == {  # type: ignore[arg-type]
        "removed": "parent_of"
    }


async def test_an_edge_exclusion_is_recorded_with_a_reason_and_reversible(plane):
    await _add_type()
    steward = "entity_steward"
    with pytest.raises(ApiError) as refused:
        await router.exclude(
            _request(steward, {"edge_type": "parent_of", "from_key": "a", "to_key": "b"})  # type: ignore[arg-type]
        )
    assert refused.value.code == "entity.reason_required"
    made = await router.exclude(
        _request(  # type: ignore[arg-type]
            steward,
            {"edge_type": "parent_of", "from_key": "a", "to_key": "b", "reason": "ended"},
        )
    )
    await router.reverse(_request(steward, {"reason": "resumed"}), made["id"])  # type: ignore[arg-type]
    [e] = (await router.list_exclusions(_request(steward)))["exclusions"]  # type: ignore[arg-type]
    assert (e["reason"], e["reversed"], e["reversal_reason"]) == ("ended", True, "resumed")
