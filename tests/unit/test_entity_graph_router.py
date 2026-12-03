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
kept in the Entities domain (adding one is the entity steward's right there); edges follow from the
relationship kind (amended 2026-12-01, REQ-2371): an association whose ends resolve to entities
yields edges of the one type connecting them, or waits in the entity relationship review, decided
by an entity steward (accepted in bulk, rejected and reopened, an automatic application undone) and
judged by the org's thresholds; an edge exclusion is recorded with a reason and reversible."""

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
                    )
                )
        for rel_id, column, target in (
            ("level2_parent", "parent", "lei"),
            ("level2_region", "kind", "region"),
        ):
            await conn.execute_core(
                insert(relationships).values(
                    relation_kind="association",  # REQ-2371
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
    changes: list[str] = []

    async def after_change() -> dict:
        changes.append("refreshed")
        return {"state": "built", "refreshed_at": None, "domains": [], "error": None}

    monkeypatch.setattr(router, "_after_change", after_change)
    return ids["level2"], changes


_PARENT = {
    "name": "parent_of",
    "from_entity": "lei",
    "to_entity": "lei",
    "inverse_name": "child_of",
    "hierarchical": True,
}


async def _add_type(role: str = "entity_steward") -> dict:
    return await router.create_type(_request(role, _PARENT))  # type: ignore[arg-type]


_LOCATED = {
    "name": "located_in",
    "from_entity": "lei",
    "to_entity": "region",
    "inverse_name": "location_of",
}


async def _add_located() -> dict:
    return await router.create_type(_request("entity_steward", _LOCATED))  # type: ignore[arg-type]


async def _stating(role: str = "gleif_steward") -> list[tuple[str, str, str]]:
    listed = await router.list_stating(_request(role))  # type: ignore[arg-type]
    return [(r["relationship_id"], r["edge_type"], r["origin"]) for r in listed["relationships"]]


async def _review(role: str = "graph_steward") -> dict:
    return await router.get_review(_request(role))  # type: ignore[arg-type]


async def _waiting(rel_id: str) -> list[dict]:
    """The review's waiting items of relationship ``rel_id``."""
    return [i for i in (await _review())["items"] if i["relationship_id"] == rel_id]


async def _set_kind(rel_id: str, kind: str) -> None:
    from sqlalchemy import update

    async with appmod.state.model_db.acquire() as conn:
        await conn.execute_core(
            update(relationships).where(relationships.c.id == rel_id).values(relation_kind=kind)
        )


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


async def test_the_one_type_connecting_two_entities_types_an_associations_edges_by_rule(plane):
    await _add_located()
    assert await _stating() == [("level2_region", "located_in", "rule")]
    # A reader of the Entities domain alone sees no gleif relationship, only how many there are.
    hidden = await router.list_stating(_request("entity_steward"))  # type: ignore[arg-type]
    assert (hidden["relationships"], hidden["hidden_count"]) == ([], 1)


async def test_the_stating_list_needs_the_entities_domain(plane):
    """A caller without the Entities domain is refused the stating relationships."""
    with pytest.raises(ApiError) as refused:
        await router.list_stating(_request("gleif_reader"))  # type: ignore[arg-type]
    assert (refused.value.status_code, refused.value.code) == (403, "auth.domain_denied")


async def test_an_identity_relationship_yields_no_edges_and_a_changed_kind_rederives(plane):
    await _add_located()
    await _set_kind("level2_region", "identity")
    assert await _stating() == []
    await _set_kind("level2_region", "association")
    assert await _stating() == [("level2_region", "located_in", "rule")]


async def test_a_type_relating_an_entity_to_itself_waits_in_review_for_its_direction(plane):
    await _add_type()
    review = await _review()
    [item] = await _waiting("level2_parent")
    assert (item["relationship_id"], item["options"], item["state"]) == (
        "level2_parent",
        ["parent_of", "child_of"],
        "review",
    )
    assert review["can_decide"] is True and await _stating() == []


async def test_a_steward_accepts_types_in_bulk_and_the_edges_follow(plane):
    _table_id, changes = plane
    await _add_type()
    await _add_located()
    done = await router.accept(
        _request("entity_steward", {"choices": {"level2_parent": "child_of"}})  # type: ignore[arg-type]
    )
    assert done["accepted"] == ["level2_parent"] and changes == ["refreshed"]
    assert await _stating() == [
        ("level2_parent", "child_of", "accepted"),
        ("level2_region", "located_in", "rule"),
    ]
    assert (await _review())["items"] == []


async def test_accepting_needs_the_entity_stewards_right(plane):
    await _add_type()
    with pytest.raises(ApiError) as refused:
        await router.accept(
            _request("gleif_steward", {"choices": {"level2_parent": "child_of"}})  # type: ignore[arg-type]
        )
    assert refused.value.status_code == 403


async def test_a_type_outside_a_relationships_options_is_refused_by_name(plane):
    await _add_type()
    await _add_located()
    with pytest.raises(ApiError) as refused:
        await router.accept(
            _request("entity_steward", {"choices": {"level2_parent": "located_in"}})  # type: ignore[arg-type]
        )
    assert refused.value.code == "entity.edge_type_not_connecting"
    assert await _stating() == [("level2_region", "located_in", "rule")]


async def test_a_rejected_relationship_yields_no_edges_until_reopened(plane):
    await _add_located()
    with pytest.raises(ApiError) as refused:
        await router.reject(
            _request("entity_steward", {"relationship_ids": ["level2_region"]})  # type: ignore[arg-type]
        )
    assert refused.value.code == "entity.reason_required"
    await router.reject(
        _request(  # type: ignore[arg-type]
            "entity_steward", {"relationship_ids": ["level2_region"], "reason": "not a location"}
        )
    )
    assert await _stating() == []
    [rejected] = (await _review())["rejected"]
    assert (rejected["relationship_id"], rejected["reason"]) == ("level2_region", "not a location")
    await router.reopen(_request("entity_steward"), "level2_region")  # type: ignore[arg-type]
    assert await _stating() == [("level2_region", "located_in", "rule")]


async def test_a_type_whose_edges_follow_stays_on_the_list(plane):
    await _add_located()
    with pytest.raises(ApiError) as refused:
        await router.remove_type(_request("entity_steward"), "located_in")  # type: ignore[arg-type]
    assert refused.value.code == "entity.edge_type_in_use"
    await _set_kind("level2_region", "identity")
    assert await router.remove_type(_request("entity_steward"), "located_in") == {  # type: ignore[arg-type]
        "removed": "located_in"
    }


async def test_the_thresholds_are_an_org_setting_saved_by_its_administrators(plane):
    shown = await router.get_thresholds(_request("entity_steward"))  # type: ignore[arg-type]
    assert shown == {"auto_threshold": 0.9, "floor": 0.3, "can_edit": False}
    with pytest.raises(ApiError) as refused:
        await router.put_thresholds(
            _request("entity_steward", {"auto_threshold": 0.8, "floor": 0.2})  # type: ignore[arg-type]
        )
    assert refused.value.status_code == 403
    with pytest.raises(ApiError) as refused:
        await router.put_thresholds(
            _request("org_admin", {"auto_threshold": 0.5, "floor": 0.6})  # type: ignore[arg-type]
        )
    assert refused.value.code == "entity.edge_threshold_order"
    saved = await router.put_thresholds(
        _request("org_admin", {"auto_threshold": 0.8, "floor": 0.2})  # type: ignore[arg-type]
    )
    assert saved == {"auto_threshold": 0.8, "floor": 0.2, "can_edit": True}
    again = await router.get_thresholds(_request("entity_steward"))  # type: ignore[arg-type]
    assert (again["auto_threshold"], again["floor"]) == (0.8, 0.2)


async def test_a_relationships_form_reads_its_kind_and_the_edges_it_yields(plane):
    await _add_located()
    shown = await router.relationship_edges(_request("gleif_steward"), "level2_region")  # type: ignore[arg-type]
    assert (shown["relation_kind"], shown["edges"]["state"], shown["edges"]["edge_type"]) == (
        "association",
        "rule",
        "located_in",
    )
    await _set_kind("level2_region", "identity")
    shown = await router.relationship_edges(_request("gleif_steward"), "level2_region")  # type: ignore[arg-type]
    assert (shown["relation_kind"], shown["edges"]) == ("identity", None)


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


# -- the hybrid score ------------------------------------------------------------------------------


def _guesser(choice: str | None, confidence: float, calls: list | None = None):
    from provisa.entities.edge_derivation import Guess

    async def guess(ask):
        if calls is not None:
            calls.append(ask)
        return Guess(choice, confidence)

    return guess


async def _score(guesser, measured: Any = None) -> Any:
    """Score the waiting relationships; the engine's measurements are ``measured`` (none taken:
    the serving engine's own are tested on DuckDB in test_entity_edge_derivation)."""
    from provisa.entities.edge_derivation import Measured, score_pending

    async def measure(_derived):
        return measured or Measured()

    async with appmod.state.model_db.acquire() as conn:
        return await score_pending(conn, guesser, measure=measure)


async def _thresholds(auto: float, floor: float) -> None:
    await router.put_thresholds(
        _request("org_admin", {"auto_threshold": auto, "floor": floor})  # type: ignore[arg-type]
    )


async def test_a_guess_scored_at_the_auto_threshold_is_applied_logged_and_undoable(plane):
    from provisa.entities.edge_derivation import edge_log

    await _add_type()
    # child_of: confidence 0.95, it connects the two LEIs (1.0), level 2 to level 1 is no
    # self-reference so a hierarchical type fits its shape poorly (0.25): (0.95 x 0.25)^(1/3).
    await _thresholds(0.6, 0.3)
    calls: list = []
    done = await _score(_guesser("child_of", 0.95, calls))
    assert done.applied == ["level2_parent"]
    assert calls[0].options == ("parent_of", "child_of")
    assert await _stating() == [("level2_parent", "child_of", "auto")]
    [applied] = (await _review())["applied"]
    assert applied["score"] == pytest.approx(0.6193, abs=1e-4)
    assert applied["signals"]["shape_fit"] == 0.25
    await router.undo(_request("entity_steward"), "level2_parent")  # type: ignore[arg-type]
    assert await _stating() == []
    [item] = await _waiting("level2_parent")
    assert (item["relationship_id"], item["guess"], item["auto_undone"]) == (
        "level2_parent",
        "child_of",
        True,
    )
    # Its guess stands against the same options: scored again, it is never applied again.
    assert (await _score(_guesser("child_of", 0.95))).applied == []
    async with appmod.state.model_db.acquire() as conn:
        assert [r["action"] for r in await edge_log(conn)] == ["auto", "undo"]


async def test_a_guess_between_the_thresholds_waits_and_one_below_the_floor_is_not_proposed(
    plane,
):
    await _add_type()
    await _score(_guesser("child_of", 0.95))  # 0.6193, under the default auto threshold
    [item] = await _waiting("level2_parent")
    assert (item["state"], item["guess"]) == ("review", "child_of")
    await _thresholds(0.9, 0.7)
    assert await _waiting("level2_parent") == []
    # Level 2's kind references a region no type connects a LEI to: it waits for a type to be
    # added, whatever the floor.
    [typeless] = await _waiting("level2_region")
    assert typeless["options"] == []


async def test_a_guess_the_model_could_not_give_is_listed_with_its_error_and_retried(plane):
    await _add_type()

    async def failing(ask):
        raise RuntimeError("anthropic:claude cannot run: no key")

    assert "level2_parent" in (await _score(failing)).failed
    [item] = await _waiting("level2_parent")
    assert (item["guess_error"], item["score"]) == ("anthropic:claude cannot run: no key", None)
    assert "level2_parent" in (await _score(_guesser("child_of", 0.95))).proposed


async def test_the_measured_resolution_weighs_into_the_stored_score(plane):
    from provisa.entities.edge_derivation import Measured

    await _add_type()
    # (0.95 x 1.0 x 0.25 x 0.5)^(1/4): the resolution is the fourth signal.
    await _score(_guesser("child_of", 0.95), Measured(resolution=0.5))
    [item] = await _waiting("level2_parent")
    assert item["signals"]["resolution"] == 0.5
    assert item["score"] == pytest.approx((0.95 * 0.25 * 0.5) ** 0.25, abs=1e-4)


async def test_a_measurement_the_engine_could_not_take_is_listed_with_its_error(plane):
    from provisa.entities.edge_derivation import score_pending

    await _add_type()

    async def failing(_derived):
        raise RuntimeError("engine unreachable")

    async with appmod.state.model_db.acquire() as conn:
        done = await score_pending(conn, _guesser("child_of", 0.95), measure=failing)
    assert "level2_parent" in done.failed
    [item] = await _waiting("level2_parent")
    assert (item["guess_error"], item["score"]) == ("engine unreachable", None)


# -- REQ-2281: an acceptance the schema build would refuse is refused before it is stored ---------


@pytest.fixture
def build_check(monkeypatch):
    """The schema build's dry run, as the change's own transaction holds the model: refuses
    (``RelationshipHidesColumn``) once an acceptance states level 2's edges, as when the edge
    table's generated relationship takes a field a column already is. Counts what it saw."""
    from provisa.api import apply_dry_run
    from provisa.compiler.context import RelationshipHidesColumn

    seen: list[int] = []

    async def check_model_build(conn, config) -> None:
        assert config is None, "an entity change judges the store alone"
        seen.append(await _accepted_count(conn))
        if seen[-1]:
            raise RelationshipHidesColumn("Level1", "parentOf", "entity:lei:edges")

    monkeypatch.setattr(apply_dry_run, "check_model_build", check_model_build)
    return seen


async def _accepted_count(conn) -> int:
    from provisa.core.schema_org import entity_relationship_edges as edges

    rows = await conn.execute_core(
        select(edges.c.relationship_id).where(edges.c.state == "accepted")
    )
    return len(rows.fetchall())


async def test_an_acceptance_the_build_would_refuse_is_answered_409_and_not_stored(
    plane, build_check
):
    _table_id, changes = plane
    await _add_type()
    with pytest.raises(ApiError) as refused:
        await router.accept(
            _request("entity_steward", {"choices": {"level2_parent": "child_of"}})  # type: ignore[arg-type]
        )
    assert (refused.value.status_code, refused.value.code) == (
        409,
        "model.relationship_hides_column",
    )
    assert refused.value.params == {
        "type": "Level1",
        "field": "parentOf",
        "refused": "entity:lei:edges",
    }
    # The build saw the acceptance inside the change's transaction; nothing of it is stored.
    assert build_check == [1]
    assert await _stating() == [] and changes == []
    async with appmod.state.model_db.acquire() as conn:
        assert await _accepted_count(conn) == 0


async def test_a_servable_acceptance_is_stored_after_the_build_judges_it(plane, monkeypatch):
    from provisa.api import apply_dry_run

    _table_id, changes = plane
    await _add_type()
    judged: list[int] = []

    async def check_model_build(conn, config) -> None:
        judged.append(await _accepted_count(conn))

    monkeypatch.setattr(apply_dry_run, "check_model_build", check_model_build)
    done = await router.accept(
        _request("entity_steward", {"choices": {"level2_parent": "child_of"}})  # type: ignore[arg-type]
    )
    assert done["accepted"] == ["level2_parent"] and judged == [1]
    assert await _stating() == [("level2_parent", "child_of", "accepted")]
    assert changes == ["refreshed"]
