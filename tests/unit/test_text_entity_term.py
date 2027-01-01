# Copyright (c) 2026 Kenneth Stott
# Canary: aaec29cf-fc04-4808-a191-f2e40cf00fdf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-27) A TEXT ENTITY IS A TERM, and REQ-2281 (amended 2026-12-27) ONE KIND
OF ENTITY: the first name added to a type of name found in text, by a scan or by a steward, makes a
glossary Concept for the type and makes it an entity, listed as any other."""

# Requirements: REQ-2282, REQ-2281

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select
from sqlglot import exp

import provisa.api.app as appmod
from provisa.api import _entity_text
from provisa.api.admin import entities_router, entity_text_router
from provisa.api.errors import ApiError
from provisa.core.models import EntityBlockConfig
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import entities, glossary_terms, org_settings
from provisa.entities import declared, store
from provisa.entities.plans import load_plans
from provisa.entities.text import decisions, found
from provisa.entities.text.analyzer import Analyzer
from provisa.entities.text.matcher import MODEL, Detected
from provisa.entities.text.ner import ADD, IGNORE, REVIEW, SETTINGS_KEY, Proposal
from provisa.entities.text.patterns import ENTITY, TABLE, TERM
from provisa.entities.text.scope import ScanTarget
from tests.role_state import RoleState
from tests.unit.test_entities_router import (  # noqa: F401
    _create,
    _request,
    ground_name,
    plane,
)

pytestmark = pytest.mark.asyncio

_ORG = "text_organization"
_NORTHGATE = "Northgate Veterinary"


@pytest.fixture
async def notes(plane, monkeypatch):  # noqa: F811
    """A text column, scanned; no hub is built, so none holds a row yet."""
    _term, ids = plane
    target = ScanTarget(ids["customers"], "pg", "public", "customers", "crm", "email")

    async def load_targets(_conn):
        return [target]

    async def hub_rows(_state, name):
        return HUBS.get(name, ((), ()))

    async def quiet(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr("provisa.entities.text.scope.load_targets", load_targets)
    monkeypatch.setattr(_entity_text, "_hub_rows", hub_rows)
    monkeypatch.setattr("provisa.api.admin.reference_library_router.embed_terms", quiet)
    monkeypatch.setattr("provisa.api.metadata_export.publishing.notify_model_changed", quiet)
    HUBS.clear()
    return target


#: The hub rows and names each entity holds, as a build left them.
HUBS: dict[str, tuple] = {}


async def _set(**handling: str) -> None:
    block = {"types": {t: {"handling": h, "resolve_against": []} for t, h in handling.items()}}
    async with appmod.state.model_db.acquire() as conn:
        await conn.upsert(
            org_settings, {"key": SETTINGS_KEY, "value": block}, index_elements=["key"]
        )


async def _found(target: ScanTarget, entity: str, *names: str, handling: str = ADD) -> list:
    source = _entity_text.EngineTextSource(appmod.state)
    return await source.settle(
        target, [Proposal(entity, n, 0.9, handling, (0, len(n))) for n in names]
    )


async def _handling(key: str) -> str:
    async with appmod.state.model_db.acquire() as conn:
        return (await _entity_text.load_settings(conn)).types[key].handling


async def _follow() -> set[str]:
    async with appmod.state.model_db.acquire() as conn:
        return await decisions.follow(conn, await _entity_text.load_settings(conn))


async def _listed(role: str = "entity_steward") -> dict[str, dict]:
    out = await entities_router.list_entities(_request(role))
    return {e["name"]: e for e in out["entities"]}


async def _term(name: str) -> Any:
    async with appmod.state.model_db.acquire() as conn:
        return (
            await conn.execute_core(select(glossary_terms).where(glossary_terms.c.name == name))
        ).fetchone()


async def _rows(entity: str) -> list[str]:
    async def node(row: dict) -> exp.Table:
        return exp.table_(row["table_name"])

    async with appmod.state.model_db.acquire() as conn:
        plans = [p for p in await load_plans(conn, node) if p.entity.name == entity]
    return [display for p in plans for _norm, display in p.found]


async def _waiting() -> list[str]:
    async with appmod.state.model_db.acquire() as conn:
        return [
            v["display_value"]
            for v in await found.found_values(conn)
            if not (v["approved"] or v["rejected"] or v["resolved_to"])
        ]


async def _decide(decision: str, *names: tuple[str, str], **more: Any) -> dict:
    items = [{"entity": e, "norm_value": n} for e, n in names]
    return await entity_text_router.decide_found_values(
        _request("entity_steward", {"items": items, "decision": decision, **more})
    )


async def _choose(entity: str, term_id: int | None) -> dict:
    return await entity_text_router.choose_type_entity(
        _request("entity_steward", {"entity": entity, "term_id": term_id})
    )


async def _concept(name: str, domain: str = "crm") -> int:
    async with appmod.state.model_db.acquire() as conn:
        return await glossary_repo.create_abstract_term(conn, name, domains={domain})


async def _retire(name: str) -> None:
    async with appmod.state.model_db.acquire() as conn:
        await glossary_repo.retire_term(
            conn, (await _term(name)).id, reason="not ours", successor=None, by="s"
        )


# --- the first name added makes the term and its entity -------------------------------------------


async def test_the_first_name_a_scan_adds_makes_a_concept_and_its_entity(notes):
    [mention] = await _found(notes, _ORG, _NORTHGATE)
    assert (mention.key.entity, mention.found_by) == ("organization", MODEL)
    entity = (await _listed())["organization"]
    assert await _rows("organization") == [_NORTHGATE]
    term = await _term("organization")
    assert entity["term_id"] == term.id and term.definition
    async with appmod.state.model_db.acquire() as conn:
        assert await glossary_repo.term_role(conn, term.id) == "concept"
        assert (await glossary_repo.terms_named(conn, "organization")) == {term.id: {"*"}}
        # Names found in text are a source of it, so the concept is grounded.
        assert term.id in await glossary_repo.grounded_ids(conn)


async def test_its_standard_definition_is_marked_as_generated_until_it_is_edited(notes):
    await _found(notes, _ORG, _NORTHGATE)
    entity = (await _listed())["organization"]
    assert (entity["text_type"], entity["definition_generated"]) == ("organization", True)
    async with appmod.state.model_db.acquire() as conn:
        await glossary_repo.set_definition(conn, entity["term_id"], "A client practice.")
    assert (await _listed())["organization"]["definition_generated"] is False


async def test_mcp_lists_it_as_any_other_entity(notes, monkeypatch):
    from provisa.api.mcp import entity_tools

    async def no_types(_conn, _request):
        return []

    monkeypatch.setattr(entity_tools, "_types_read", no_types)
    await _found(notes, _ORG, _NORTHGATE)
    state = RoleState(contexts={"entity_steward": object()}, model_db=appmod.state.model_db)
    listed = await entity_tools.list_entities(state, "entity_steward", _request("entity_steward"))
    [entity] = [e for e in listed["entities"] if e["name"] == "organization"]
    assert entity["text_type"] == "organization" and entity["definition"]


async def test_the_first_name_a_steward_approves_makes_a_concept_and_its_entity(notes):
    await _set(group=REVIEW)
    assert await _found(notes, "text_group", "Quakers", handling=REVIEW) == []
    assert "group" not in await _listed()
    await _decide("keep", ("text_group", "quakers"))
    assert "group" in await _listed("entity_reader")
    assert await _rows("group") == ["Quakers"]


async def test_names_approved_before_their_type_had_an_entity_make_it_at_the_next_scan(notes):
    # What an org held before a text entity was a term: approved, on no entity.
    await _set(organization=REVIEW)
    await _found(notes, _ORG, _NORTHGATE, handling=REVIEW)
    async with appmod.state.model_db.acquire() as conn:
        await found.decide_value(conn, _ORG, "northgate veterinary", approve=True, by="s")
    assert await _follow() == {"organization"}
    assert await _rows("organization") == [_NORTHGATE]
    assert await _follow() == set()


async def test_a_type_with_no_name_added_makes_nothing(notes):
    await _set(organization=REVIEW)
    await _found(notes, _ORG, _NORTHGATE, handling=REVIEW)
    await _decide("reject", (_ORG, "northgate veterinary"))
    await _follow()
    assert await _term("organization") is None and "organization" not in await _listed()


async def test_the_names_are_judged_by_the_texts_they_came_from(notes):
    await _found(notes, _ORG, _NORTHGATE)
    async with appmod.state.model_db.acquire() as conn:
        entity = await store.get_entity(conn, "organization")
    assert entity is not None
    assert [(s["table_id"], s["column_name"]) for s in entity["value_sources"]] == [
        (notes.table_id, "email")
    ]


async def test_an_entity_with_no_grounding_is_declared_and_loaded_again(notes):
    await _found(notes, _ORG, _NORTHGATE)
    term = await _term("organization")
    async with appmod.state.model_db.acquire() as conn:
        block = (await declared.declared(conn, {term.id: "organization"}))[term.id]
        await conn.execute_core(entities.delete().where(entities.c.name == "organization"))
        await declared.declare(conn, "organization", EntityBlockConfig(**block))
    assert await _rows("organization") == [_NORTHGATE]


# --- the name is taken ----------------------------------------------------------------------------


async def test_a_term_of_the_name_makes_the_names_wait_for_a_choice(notes):
    # A term of another domain holds it too: entity names are the organization's.
    term_id = await _concept("place")
    assert await _found(notes, "text_place", "US") == []
    assert await _waiting() == ["US"] and "place" not in await _listed()
    out = await entity_text_router.list_found_values(_request("entity_steward"))
    [pending] = out["undecided"]
    assert (pending["type"], pending["separate"]) == ("place", "place (from text)")
    assert [t["term_id"] for t in pending["terms"]] == [term_id]
    with pytest.raises(ApiError) as refused:
        await _decide("keep", ("text_place", "us"))
    assert refused.value.code == "entity_text.type_undecided"
    assert await _follow() == set() and await _waiting() == ["US"]


async def test_a_steward_uses_the_existing_term(notes):
    term_id = await _concept("place")
    await _found(notes, "text_place", "US")
    assert await _choose("text_place", term_id) == {"entity": "place"}
    assert (await _listed())["place"]["term_id"] == term_id
    assert await _rows("place") == ["US"]
    with pytest.raises(ApiError) as refused:
        await _choose("text_place", None)
    assert refused.value.code == "entity.text_type_taken"


async def test_a_steward_makes_a_separate_term(notes):
    await _concept("place")
    await _found(notes, "text_place", "US")
    assert await _choose("text_place", None) == {"entity": "place (from text)"}
    assert "place" not in await _listed()
    assert await _rows("place (from text)") == ["US"]
    [mention] = await _found(notes, "text_place", "France")
    assert mention.key.entity == "place (from text)"


async def test_a_closed_entitys_term_can_not_be_chosen(notes, monkeypatch):
    term_id = await _concept("place")
    async with appmod.state.model_db.acquire() as conn:
        await conn.execute_core(
            entities.insert().values(name="place", term_id=term_id, closed=True)
        )
    await _found(notes, "text_place", "US")
    with pytest.raises(ApiError) as refused:
        await _choose("text_place", term_id)
    assert refused.value.code == "entity_text.entity_closed"
    assert await _waiting() == ["US"]


# --- retiring -------------------------------------------------------------------------------------


async def test_retiring_the_term_ignores_its_type_and_the_next_name_restores_it(notes):
    await _found(notes, _ORG, _NORTHGATE)
    first = await _term("organization")
    await _retire("organization")  # the org set no text_scan: every type is at its default
    assert await _handling("organization") == IGNORE and await _handling("person") == ADD
    assert await _follow() == set() and "organization" not in await _listed()
    await _set(organization=ADD)
    assert await _follow() == set() and "organization" not in await _listed()
    await _found(notes, _ORG, "Globex")
    assert (await _listed())["organization"]["term_id"] == first.id
    assert not (await _term("organization")).retired
    assert await _rows("organization") == ["Globex", _NORTHGATE]


async def test_a_name_of_an_ignored_type_restores_no_retired_term(notes):
    await _found(notes, _ORG, _NORTHGATE)
    await _found(notes, _ORG, "Globex", handling=REVIEW)
    await _retire("organization")
    with pytest.raises(ApiError) as refused:
        await _decide("keep", (_ORG, "globex"))
    assert refused.value.code == "entity_text.type_ignored"


# --- scanning -------------------------------------------------------------------------------------


class _Model:
    fingerprint = "m"

    def __init__(self, *spans: tuple[str, str]) -> None:
        self.spans = spans

    def detect(self, text: str) -> list[Detected]:
        return [
            Detected(label, s, 0.9, (text.index(s), text.index(s) + len(s)))
            for s, label in self.spans
            if s in text
        ]


async def _scan(text: str, *spans: tuple[str, str]) -> Any:
    async with appmod.state.model_db.acquire() as conn:
        settings = await _entity_text.load_settings(conn)
        patterns = await _entity_text.load_patterns(appmod.state, conn)
    return Analyzer(patterns, _Model(*spans), settings)(text, None)


@pytest.fixture
def no_store(monkeypatch):
    """The entities' own tables, none of which a build wrote."""

    class _Store:
        async def exists(self, _table) -> bool:
            return False

    async def no_columns(*_args) -> dict:
        return {}

    monkeypatch.setattr("provisa.api._entity_tables.entity_store", lambda *_a: _Store())
    monkeypatch.setattr("provisa.entities.runner.read_column_aliases", no_columns)


async def test_the_created_terms_name_is_not_searched_for_and_its_names_are(notes, no_store):
    from provisa.core.schema_org import registered_tables
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.entities.served import hub_table

    await _concept("invoice")
    await _found(notes, _ORG, _NORTHGATE)
    hub = hub_table("organization")
    async with appmod.state.model_db.acquire() as conn:
        await conn.execute_core(
            registered_tables.insert().values(
                source_id=DERIVED_SOURCE_ID,
                domain_id="crm",
                schema_name=hub.schema_name,
                table_name=hub.table_name,
                alias=hub.alias,
            )
        )
    HUBS["organization"] = (
        (("k1", "northgate veterinary", _NORTHGATE),),
        (("k1", "northgate veterinary"),),
    )
    found_in = await _scan(f"An invoice of the organization {_NORTHGATE}")
    assert {(m.key.kind, m.surface) for m in found_in.mentions if m.key.kind != TABLE} == {
        (TERM, "invoice"),
        (ENTITY, _NORTHGATE),
    }
    assert not [m for m in found_in.mentions if m.surface == "organization"]


async def test_a_name_only_a_scan_added_is_a_guess_until_a_steward_keeps_it(notes, no_store):
    await _found(notes, _ORG, "Smith Farm")
    HUBS["organization"] = ((("k1", "smith farm", "Smith Farm"),), (("k1", "smith farm"),))

    async def guesses() -> set[bool]:
        async with appmod.state.model_db.acquire() as conn:
            listed = await _entity_text.load_patterns(appmod.state, conn)
        return {p.guess for p in listed.patterns if p.key.entity == "organization"}

    assert await guesses() == {True}
    await _decide("keep", (_ORG, "smith farm"))
    assert await guesses() == {False}
