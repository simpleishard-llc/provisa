# Copyright (c) 2026 Kenneth Stott
# Canary: c7c2d5f7-b54a-42fe-bc3f-ac500668cec4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2147 (amended 2026-12-20, EVERY CLASSIFICATION KIND IS A TERM IN THE ONTOLOGY): each kind,
shipped or added by the org, has its glossary term from the moment the kind exists -- approved,
defined from the kind's noun and test -- not only once a column is confirmed. Disabling a kind
keeps its term; deleting an added kind deprecates its term unless a column still carries it; an
edit of the kind rewrites the definition unless a steward has edited the term.

REQ-2145 (amended 2026-12-20, A CLASSIFICATION KIND'S TERM MAY CARRY PII): the sync tags the term of
every sensitive kind pii, while it is still a Concept holding no column, and takes the tag off when
the kind is no longer sensitive; the tag flows to each column once one is linked."""

# Requirements: REQ-2147, REQ-2145

from __future__ import annotations

import types
from typing import Any

import pytest
from sqlalchemy import select

from provisa.api.admin import profiler_classifications_router as router_mod
from provisa.core.glossary import term_status
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import glossary_terms, tag_assignments
from provisa.core.term_tags import TermTagRefused, effective_column_tags, refuse_term_tag
from provisa.profiler import kind_terms
from provisa.profiler.classify import catalogue
from tests.unit.test_glossary_class_grounding import _surface

EMPLOYEE_ID = {
    "label": "Employee ID",
    "pattern": r"EMP-\d{6}",
    "check": None,
    "ignore": None,
    "threshold": 0.8,
    "sensitive": False,
    "maskPreset": None,
    "term": "employee id",
}


def _request() -> Any:
    return types.SimpleNamespace(
        state=types.SimpleNamespace(
            identity=types.SimpleNamespace(user_id="sam", roles=[], acting_roles=[]),
            active_org_id="acme",
        )
    )


@pytest.fixture
def plane(control_plane, monkeypatch):
    """The kinds' routes bound to the test's own plane, the caller holding sensitive_data."""
    db = control_plane.org()
    monkeypatch.setattr(router_mod, "_db", lambda: db)
    monkeypatch.setattr(router_mod, "require_capability_request", lambda request, cap: None)
    return db


async def _terms(db, name: str) -> list[dict]:
    async with db.acquire() as conn:
        rows = (
            await conn.execute_core(select(glossary_terms).where(glossary_terms.c.name == name))
        ).fetchall()
    return [dict(r._mapping) for r in rows]


async def _term(db, name: str) -> dict:
    (term,) = await _terms(db, name)
    return term


async def _seed(db) -> None:
    async with db.acquire() as conn:
        await kind_terms.seed(conn)


async def _create(**over: Any) -> dict:
    return await router_mod.create_kind(
        _request(), router_mod.CustomKind(**{**EMPLOYEE_ID, **over})
    )


async def _change(kind_id: str, **change: Any) -> dict:
    return await router_mod.change_kind(_request(), kind_id, router_mod.KindChange(**change))


# -- a fresh org ----------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_fresh_org_has_an_approved_defined_term_for_every_shipped_kind(plane):
    await _seed(plane)
    for name, kinds in kind_terms.by_term(catalogue()).items():
        term = await _term(plane, name)
        assert term_status(term) == "approved", name
        assert term["definition"] == kind_terms.definition_of(kinds)
    ssn = await _term(plane, "us social security number")
    assert ssn["definition"] == (
        "A US social security number. A column's values are recognised as a US social security"
        " number when they pass the SSN rules."
    )


@pytest.mark.asyncio
async def test_two_kinds_naming_one_term_define_it_together(plane):
    await _seed(plane)
    ip = await _term(plane, "ip address")
    assert ip["definition"] == (
        "An IPv4 address or an IPv6 address. A column's values are recognised as an IPv4 address"
        " when they are IPv4 addresses. A column's values are recognised as an IPv6 address when"
        " they are IPv6 addresses."
    )


@pytest.mark.asyncio
async def test_seeding_again_changes_nothing(plane):
    await _seed(plane)
    async with plane.acquire() as conn:
        before = (await conn.execute_core(select(glossary_terms))).fetchall()
        tags_before = (await conn.execute_core(select(tag_assignments))).fetchall()
    await _seed(plane)
    async with plane.acquire() as conn:
        after = (await conn.execute_core(select(glossary_terms))).fetchall()
        tags_after = (await conn.execute_core(select(tag_assignments))).fetchall()
    assert [dict(r._mapping) for r in after] == [dict(r._mapping) for r in before]
    assert [dict(r._mapping) for r in tags_after] == [dict(r._mapping) for r in tags_before]


@pytest.mark.asyncio
async def test_a_term_of_the_kinds_name_already_there_is_adopted_not_duplicated(
    control_plane, monkeypatch, plane
):
    async with _surface(control_plane, monkeypatch) as (db, _ids, _notified):
        async with db.acquire() as conn:
            held = await glossary_repo.create_abstract_term(
                conn, "email address", domains={"sales"}
            )
        await _seed(db)
        (term,) = await _terms(db, "email address")
        assert term["id"] == held and term_status(term) == "approved"
        assert term["definition"].startswith("An email address.")


# -- the kinds' routes ----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_added_kind_has_its_term_and_the_kinds_page_links_it(plane):
    await _seed(plane)
    doc = await _create()
    term = await _term(plane, "employee id")
    assert term_status(term) == "approved"
    assert term["definition"] == (
        r"Employee ID. A column's values are recognised as Employee ID when they match the"
        r" pattern EMP-\d{6}."
    )
    (kind,) = [k for k in doc["kinds"] if k["id"] == doc["id"]]
    assert kind["termIds"] == [term["id"]]
    listed = await router_mod.list_kinds(_request())
    assert all(len(k["termIds"]) == 1 for k in listed["kinds"])


@pytest.mark.asyncio
async def test_an_added_kinds_test_in_words_names_its_check_and_ignored_characters(plane):
    await _seed(plane)
    await _create(
        label="Card",
        pattern=r"\d{16}",
        check="payment_card",
        ignore=r"[\s-]",
        sensitive=True,
        maskPreset="card_last4",
        term="staff card",
    )
    term = await _term(plane, "staff card")
    assert term["definition"] == (
        r"Card. A column's values are recognised as Card when they match the pattern \d{16} once"
        r" the characters matching [\s-] are removed, and pass the Luhn check."
    )


@pytest.mark.asyncio
async def test_editing_a_kind_rewrites_its_terms_definition(plane):
    await _seed(plane)
    created = await _create()
    await _change(created["id"], pattern=r"EMP-\d{8}")
    assert (await _term(plane, "employee id"))["definition"].endswith(
        r"match the pattern EMP-\d{8}."
    )


@pytest.mark.asyncio
async def test_a_stewards_wording_wins_over_an_edit_of_the_kind(plane):
    await _seed(plane)
    created = await _create()
    term = await _term(plane, "employee id")
    async with plane.acquire() as conn:
        await glossary_repo.set_definition(conn, term["id"], "The badge number HR issues.")
    await _change(created["id"], pattern=r"EMP-\d{8}")
    assert (await _term(plane, "employee id"))["definition"] == "The badge number HR issues."


@pytest.mark.asyncio
async def test_renaming_an_added_kinds_term_moves_it_to_the_new_term(plane):
    await _seed(plane)
    created = await _create()
    await _change(created["id"], term="staff id")
    assert term_status(await _term(plane, "staff id")) == "approved"
    assert term_status(await _term(plane, "employee id")) == "deprecated"


@pytest.mark.asyncio
async def test_disabling_a_kind_keeps_its_term(plane):
    await _seed(plane)
    await _change("us_ssn", enabled=False)
    assert term_status(await _term(plane, "us social security number")) == "approved"


@pytest.mark.asyncio
async def test_deleting_an_added_kind_deprecates_its_term_and_adding_it_again_restores_it(plane):
    await _seed(plane)
    created = await _create()
    await router_mod.delete_kind(_request(), created["id"])
    gone = await _term(plane, "employee id")
    assert term_status(gone) == "deprecated" and gone["status_reason"] == kind_terms.UNNAMED_REASON
    await _create()
    (back,) = await _terms(plane, "employee id")
    assert back["id"] == gone["id"] and term_status(back) == "approved"


@pytest.mark.asyncio
async def test_deleting_an_added_kind_keeps_its_term_while_a_column_carries_it(
    control_plane, monkeypatch, plane
):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        await _seed(db)
        created = await _create()
        term = await _term(db, "employee id")
        async with db.acquire() as conn:
            await glossary_repo.move_ref(conn, ids["notes"], "note", term["id"])
        await router_mod.delete_kind(_request(), created["id"])
        assert term_status(await _term(db, "employee id")) == "approved"


# -- pii on a sensitive kind's term (REQ-2145, amended 2026-12-20) --------------------------------


async def _tags(db, name: str) -> list[str]:
    term = await _term(db, name)
    async with db.acquire() as conn:
        return [t["tag_id"] for t in await glossary_repo.term_tags(conn, term["id"])]


@pytest.mark.asyncio
async def test_a_sensitive_kinds_term_carries_pii_while_it_is_still_a_concept(plane):
    await _seed(plane)
    term = await _term(plane, "us social security number")
    async with plane.acquire() as conn:
        assert await glossary_repo.term_role(conn, term["id"]) == "concept"
    assert await _tags(plane, "us social security number") == ["pii"]
    for name, kinds in kind_terms.by_term(catalogue()).items():
        sensitive = any(k.sensitive for k in kinds)
        assert ("pii" in await _tags(plane, name)) == sensitive, name


@pytest.mark.asyncio
async def test_a_kind_no_longer_sensitive_takes_pii_off_its_term(plane):
    await _seed(plane)
    await _change("us_ssn", sensitive=False, maskPreset=None)
    assert await _tags(plane, "us social security number") == []
    await _change("us_ssn", sensitive=True, maskPreset="ssn_last4")
    assert await _tags(plane, "us social security number") == ["pii"]


@pytest.mark.asyncio
async def test_an_added_kind_made_sensitive_tags_its_term_pii(plane):
    await _seed(plane)
    created = await _create()
    assert await _tags(plane, "employee id") == []
    await _change(created["id"], sensitive=True, maskPreset="all_but_last4")
    assert await _tags(plane, "employee id") == ["pii"]


@pytest.mark.asyncio
async def test_a_column_linked_to_a_sensitive_kinds_term_carries_pii_through_it(
    control_plane, monkeypatch, plane
):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        await _seed(db)
        term = await _term(db, "us social security number")
        async with db.acquire() as conn:
            await glossary_repo.move_ref(conn, ids["notes"], "note", term["id"])
            tags = (await effective_column_tags(conn, {ids["notes"]}))[(ids["notes"], "note")]
        assert {"tag_id": "pii", "base_tag_id": "pii", "via": "term"}.items() <= next(
            t for t in tags if t["via"] == "term"
        ).items()


@pytest.mark.asyncio
async def test_pii_goes_on_a_kinds_concept_term_but_not_on_any_other_concept(plane):
    await _seed(plane)
    term = await _term(plane, "us social security number")
    async with plane.acquire() as conn:
        await refuse_term_tag(conn, term["id"], "pii")
        other = await glossary_repo.create_abstract_term(conn, "badge", domains=set())
        await glossary_repo.set_definition(conn, other, "A badge.")
        with pytest.raises(TermTagRefused) as refused:
            await refuse_term_tag(conn, other, "pii")
    assert refused.value.code == "tag.term_not_property"
