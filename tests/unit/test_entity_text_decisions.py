# Copyright (c) 2026 Kenneth Stott
# Canary: 2166ef97-7d52-4561-b9d3-78d651d7f007
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-26): a name found in text that matches no row. An add type gives it to
the one open entity it resolves against with no review; where several are listed and one is open it
waits, and a steward makes it a row of one or more of them, an alias of a row, a name of its own
type, or none. The decision holds for every later scan, and each entity given a name is judged by
the texts it came from."""

# Requirements: REQ-2282, REQ-2281

from __future__ import annotations

import pytest
from sqlalchemy import update
from sqlglot import exp

import provisa.api.app as appmod
from provisa.api import _entity_text
from provisa.core.schema_org import entities, org_settings
from provisa.entities import store
from provisa.entities.build import FOUND_SOURCE
from provisa.entities.model import EntityRefused
from provisa.entities.plans import load_plans
from provisa.entities.text import decisions, found
from provisa.entities.text.matcher import MODEL
from provisa.entities.text.ner import ADD, REVIEW, SETTINGS_KEY, Proposal
from provisa.entities.text.scope import ScanTarget
from tests.unit.test_entities_router import _create, ground_name, plane  # noqa: F401

_PERSON = "text_person"
_ADA = (_PERSON, "ada lovelace")


@pytest.fixture
async def party(plane, monkeypatch):  # noqa: F811
    """Entity party, open, which Person resolves against alone; the text its names come from."""
    term, ids = plane
    await ground_name(ids["customers"])
    await _create(term)
    target = ScanTarget(ids["customers"], "pg", "public", "customers", "crm", "email")

    async def load_targets(_conn):
        return [target]

    monkeypatch.setattr("provisa.entities.text.scope.load_targets", load_targets)
    await _set(ADD, "party")
    held: dict[str, tuple] = {"party": ((), ()), "person": ((), ())}

    async def hub_rows(_state, name):
        return held[name]

    monkeypatch.setattr(_entity_text, "_hub_rows", hub_rows)
    return target


async def _set(handling: str, *against: str) -> None:
    block = {"types": {"person": {"handling": handling, "resolve_against": list(against)}}}
    async with appmod.state.model_db.acquire() as conn:
        await conn.upsert(
            org_settings,
            {"key": SETTINGS_KEY, "value": block},
            index_elements=["key"],
            update_columns=["value"],
        )


async def _close() -> None:
    async with appmod.state.model_db.acquire() as conn:
        await conn.execute_core(
            update(entities).where(entities.c.name == "party").values(closed=True)
        )


async def _found(target: ScanTarget, *names: str, handling: str = REVIEW, given=None) -> list:
    source = _entity_text.EngineTextSource(appmod.state)
    return await source.settle(
        target,
        [Proposal(_PERSON, n, 0.9, handling, (0, len(n)), given) for n in names],
    )


async def _names() -> dict[str, tuple]:
    async with appmod.state.model_db.acquire() as conn:
        return {
            r["norm_value"]: (r["approved"], r["alias_of"], r["resolved_to"])
            for r in await found.found_values(conn)
        }


async def _node(row: dict) -> exp.Table:
    return exp.table_(row["table_name"])


async def _party_found(name: str = "party") -> tuple:
    async with appmod.state.model_db.acquire() as conn:
        [plan] = [p for p in await load_plans(conn, _node) if p.entity.name == name]
    return plan.found


async def _sources() -> list[dict]:
    async with appmod.state.model_db.acquire() as conn:
        entity = await store.get_entity(conn, "party")
    assert entity is not None
    return [s for s in entity["value_sources"] if s["ref"] == FOUND_SOURCE]


@pytest.mark.asyncio
async def test_a_new_name_is_a_row_of_the_one_open_entity_with_no_review(party):
    async with appmod.state.model_db.acquire() as conn:
        settings = await _entity_text.load_settings(conn)
    assert settings.given_to(settings.types["person"]) == "party"
    [mention] = await _found(party, "Ada Lovelace", handling=ADD, given="party")
    assert (mention.key.entity, mention.found_by) == ("party", MODEL)
    assert await _names() == {"ada lovelace": (False, None, [{"entity": "party"}])}
    assert [display for _norm, display in await _party_found()] == ["Ada Lovelace"]
    # The entity's rows are judged by the text the name was found in.
    assert await _sources() == [
        {"ref": FOUND_SOURCE, "table_id": party.table_id, "column_name": "email"}
    ]
    # Found again before its row is a pattern, it links to the same row.
    [again] = await _found(party, "Ada Lovelace", handling=ADD, given="party")
    assert again.key == mention.key


@pytest.mark.asyncio
async def test_a_closed_entity_is_given_no_name(party):
    await _close()
    async with appmod.state.model_db.acquire() as conn:
        settings = await _entity_text.load_settings(conn)
        assert settings.given_to(settings.types["person"]) is None
        await found.record_proposals(
            conn,
            [Proposal(*_PERSON_ADA, REVIEW, (0, 3))],
            {(_PERSON, "Ada Lovelace"): _ADA[1]},
            party,
        )
        with pytest.raises(EntityRefused) as refused:
            await decisions.add_to(conn, settings, [_ADA], ["party"], by="s")
    assert refused.value.code == "entity_text.entity_closed"


_PERSON_ADA = (_PERSON, "Ada Lovelace", 0.9)


@pytest.mark.asyncio
async def test_a_name_the_entity_excludes_waits_for_a_steward(party):
    async with appmod.state.model_db.acquire() as conn:
        await store.add_negative_alias(conn, "party", "Ada Lovelace", reason="a pet", by="s")
    assert await _found(party, "Ada Lovelace", handling=ADD, given="party") == []
    assert await _names() == {"ada lovelace": (False, None, [])}


@pytest.mark.asyncio
async def test_names_added_before_the_type_had_an_entity_follow_its_setting(party):
    await _found(party, "Ada Lovelace", "Grace Hopper", handling=ADD)
    async with appmod.state.model_db.acquire() as conn:
        # A steward kept one: it stays a person.
        await found.decide_value(conn, _PERSON, "grace hopper", approve=True, by="s")
        changed = await decisions.follow(conn, await _entity_text.load_settings(conn))
        assert changed == {"person", "party"}
        assert await decisions.follow(conn, await _entity_text.load_settings(conn)) == set()
    assert await _names() == {
        "ada lovelace": (False, None, [{"entity": "party"}]),
        "grace hopper": (True, None, []),
    }


async def _follow() -> set[str]:
    async with appmod.state.model_db.acquire() as conn:
        return await decisions.follow(conn, await _entity_text.load_settings(conn))


@pytest.mark.asyncio
async def test_a_waiting_name_no_steward_decided_follows_a_type_set_to_add(party):
    await _set(REVIEW, "party")
    await _found(party, "Ada Lovelace")
    assert await _follow() == set()  # it waits, with party suggested
    await _set(ADD, "party")
    assert await _follow() == {"party"}
    assert await _names() == {"ada lovelace": (False, None, [{"entity": "party"}])}


@pytest.mark.asyncio
async def test_a_waiting_name_is_its_types_row_once_no_entity_could_take_it(party):
    await _set(REVIEW, "party")
    await _found(party, "Ada Lovelace")
    await _set(ADD)
    assert await _follow() == {"person"}
    assert await _names() == {"ada lovelace": (True, None, [])}


@pytest.mark.asyncio
async def test_a_name_added_to_its_type_waits_where_a_review_type_expects_another(party):
    await _set(ADD)
    await _found(party, "Ada Lovelace", handling=ADD)
    await _set(REVIEW)
    assert await _follow() == set()  # its type is what is expected of it
    await _set(REVIEW, "party")
    assert await _follow() == {"person"}
    assert await _names() == {"ada lovelace": (False, None, [])}
    # Its hub is built again without it.
    assert await _party_found("person") == ()


@pytest.mark.asyncio
async def test_a_name_an_entity_can_not_hold_stays_waiting(party):
    async with appmod.state.model_db.acquire() as conn:
        await store.add_negative_alias(conn, "party", "Ada Lovelace", reason="a pet", by="s")
    await _found(party, "Ada Lovelace", handling=ADD, given="party")
    assert await _follow() == set()
    assert await _names() == {"ada lovelace": (False, None, [])}


@pytest.mark.asyncio
async def test_a_name_folded_onto_a_row_an_identifier_keys_links_to_that_row(party, monkeypatch):
    async def hub_rows(_state, _name):
        return (("k-by-lei", "globex", "Globex"),), (("k-by-lei", "globex"),)

    monkeypatch.setattr(_entity_text, "_hub_rows", hub_rows)
    [mention] = await _found(party, "Globex, Inc.", handling=ADD, given="party")
    assert (mention.key.entity, mention.key.key) == ("party", "k-by-lei")


@pytest.mark.asyncio
async def test_a_steward_adds_a_waiting_name_and_can_take_it_back(party):
    await _set(REVIEW, "party")
    assert await _found(party, "Ada Lovelace") == []
    async with appmod.state.model_db.acquire() as conn:
        settings = await _entity_text.load_settings(conn)
        assert await decisions.add_to(conn, settings, [_ADA], ["party"], by="s") == {"party"}
    assert len(await _party_found()) == 1
    async with appmod.state.model_db.acquire() as conn:
        changed = await decisions.settle_as_type(conn, [_ADA], keep=False, by="s")
    assert changed == {"party"} and await _party_found() == ()


@pytest.mark.asyncio
async def test_a_waiting_name_becomes_an_alias_of_a_closed_entitys_row(party):
    await _set(REVIEW, "party")
    await _close()
    await _found(party, "Ada Lovelace")
    async with appmod.state.model_db.acquire() as conn:
        settings = await _entity_text.load_settings(conn)
        await decisions.alias_of(conn, settings, [_ADA], "party", "Ada King", by="s")
        built = await store.entity_for_build(conn, "party")
        assert len(built.aliases) == 1
        assert await _party_found() == ()
        # Kept as a person instead, it is no alias there any more.
        await decisions.settle_as_type(conn, [_ADA], keep=True, by="s")
        assert (await store.entity_for_build(conn, "party")).aliases == {}


@pytest.mark.asyncio
async def test_a_name_given_to_an_entity_its_type_does_not_list_is_refused(party):
    await _set(REVIEW)
    await _found(party, "Ada Lovelace")
    async with appmod.state.model_db.acquire() as conn:
        settings = await _entity_text.load_settings(conn)
        with pytest.raises(EntityRefused) as refused:
            await decisions.add_to(conn, settings, [_ADA], ["party"], by="s")
    assert refused.value.code == "entity_text.entity_not_listed"


@pytest.mark.asyncio
async def test_names_of_one_type_collapse_and_later_scans_follow(party):
    await _set(ADD)
    await _found(party, "Dr Ada Lovelace", "Ada Lovelace", "A Lovelace", handling=ADD)
    async with appmod.state.model_db.acquire() as conn:
        settings = await _entity_text.load_settings(conn)

        async def alias(norm: str, of: str) -> None:
            await decisions.alias_of(conn, settings, [(_PERSON, norm)], _PERSON, of, by="s")

        await alias("a lovelace", "ada lovelace")
        # The name it stands for becomes an alias itself, and takes it along.
        await alias("ada lovelace", "dr ada lovelace")
        with pytest.raises(EntityRefused) as refused:
            await alias("dr ada lovelace", "ada lovelace")
        assert refused.value.code == "entity_text.alias_of_no_row"
        person = await store.entity_for_build(conn, "person")
    assert person.aliases == {
        "a lovelace": "dr ada lovelace",
        "ada lovelace": "dr ada lovelace",
    }
    first, second = await _found(party, "Dr Ada Lovelace", "A Lovelace", handling=ADD)
    assert first.key == second.key
