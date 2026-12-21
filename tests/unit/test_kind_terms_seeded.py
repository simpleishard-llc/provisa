# Copyright (c) 2026 Kenneth Stott
# Canary: c7c2d5f7-b54a-42fe-bc3f-ac500668cec4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2147 (amended 2026-12-21, A KIND'S TERM APPEARS WITH ITS FIRST COLUMN): a classification
kind's glossary term is created when a column of the org is first confirmed as that kind, or when
a steward adds it; a kind no column carries puts no term in the glossary. The term's definition is
written from the kind (its noun and its test in words), and a sensitive kind's term is marked pii.
A kind term already created that holds no column, and whose wording no steward has edited, is
deprecated by the sync. Disabling a kind keeps its term; deleting an added kind deprecates its term
unless a column still carries it; an edit of the kind rewrites the definition unless a steward has
edited the term.

REQ-2145: pii reaches a kind's term with its first column, so the term is a Property whenever it
carries it, and the tag_wrong_kind finding (``misplaced_tags``) flags no kind term."""

# Requirements: REQ-2147, REQ-2145

from __future__ import annotations

import datetime
import types
from typing import Any

import pytest
from sqlalchemy import select

from provisa.api.admin import profiler_classifications_router as router_mod
from provisa.core.glossary import term_status
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import glossary_terms, tag_assignments
from provisa.core.term_tags import TermTagRefused, effective_column_tags, refuse_term_tag
from provisa.profiler import classifications, kind_terms
from provisa.profiler.classify import Kind, catalogue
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

SSN = "us social security number"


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


@pytest.fixture
async def org(control_plane, monkeypatch, plane):
    """Three tables in ``sales``, each with a non-key ``note`` column, the kinds' routes bound to
    the same plane."""
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        yield db, ids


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


async def _confirm(db, table_id: int, kind_id: str) -> classifications.Accepted:
    """A steward accepts the kind on the table's ``note`` column."""
    async with db.acquire() as conn:
        kind = (await classifications.org_kinds_on(conn))[kind_id]
        async with conn.transaction():
            return await classifications.accept_effects(
                conn, table_id, "note", kind, "97% of sampled values pass"
            )


async def _create(**over: Any) -> dict:
    return await router_mod.create_kind(
        _request(), router_mod.CustomKind(**{**EMPLOYEE_ID, **over})
    )


async def _change(kind_id: str, **change: Any) -> dict:
    return await router_mod.change_kind(_request(), kind_id, router_mod.KindChange(**change))


async def _tags(db, name: str) -> list[str]:
    term = await _term(db, name)
    async with db.acquire() as conn:
        return [t["tag_id"] for t in await glossary_repo.term_tags(conn, term["id"])]


async def _misplaced(db) -> list[dict]:
    async with db.acquire() as conn:
        return await glossary_repo.misplaced_tags(conn)


async def _kind_term_as_the_2026_12_20_sync_left_it(
    db, name: str, *, definition: str, kinds: tuple[Kind, ...] | None = None
) -> int:
    """A kind's term the superseded rule created with no column: approved, adopted for its kinds,
    and, for a sensitive kind, marked pii while still a Concept."""
    if kinds is None:
        kinds = kind_terms.by_term(catalogue())[name]
    async with db.acquire() as conn:
        term_id = await glossary_repo.create_abstract_term(conn, name, domains=set())
        await glossary_repo.set_definition(conn, term_id, definition)
        await glossary_repo.approve_term(conn, term_id, by=None)
        await glossary_repo.add_term_source(
            conn,
            term_id,
            catalog=kind_terms.CATALOG,
            catalog_ref=" ".join(sorted(k.id for k in kinds)),
            at=datetime.datetime.now(datetime.UTC),
        )
        if any(k.sensitive for k in kinds):
            await kind_terms._set_pii(conn, term_id, carried=True)  # noqa: SLF001
    return term_id


# -- a kind no column carries ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_kind_no_column_carries_has_no_term(plane):
    await _seed(plane)
    for name in kind_terms.by_term(catalogue()):
        assert await _terms(plane, name) == [], name
    listed = await router_mod.list_kinds(_request())
    assert all(k["termIds"] == [] for k in listed["kinds"])


@pytest.mark.asyncio
async def test_an_added_kind_has_no_term_until_a_column_is_confirmed_as_it(plane):
    await _seed(plane)
    doc = await _create()
    assert await _terms(plane, "employee id") == []
    (kind,) = [k for k in doc["kinds"] if k["id"] == doc["id"]]
    assert kind["termIds"] == []


# -- the first column -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_confirming_the_first_column_creates_the_term_defined_approved_and_pii(org):
    db, ids = org
    await _seed(db)
    accepted = await _confirm(db, ids["notes"], "us_ssn")
    assert accepted.term == SSN
    term = await _term(db, SSN)
    assert term_status(term) == "approved"
    assert term["definition"] == (
        "A US social security number. A column's values are recognised as a US social security"
        " number when they pass the SSN rules."
    )
    assert await _tags(db, SSN) == ["pii"]
    async with db.acquire() as conn:
        assert await glossary_repo.term_role(conn, term["id"]) == "property"
    listed = await router_mod.list_kinds(_request())
    (ssn,) = [k for k in listed["kinds"] if k["id"] == "us_ssn"]
    assert ssn["termIds"] == [term["id"]]


@pytest.mark.asyncio
async def test_a_column_linked_to_a_sensitive_kinds_term_carries_pii_through_it(org):
    db, ids = org
    await _confirm(db, ids["notes"], "us_ssn")
    async with db.acquire() as conn:
        tags = (await effective_column_tags(conn, {ids["notes"]}))[(ids["notes"], "note")]
    assert {"tag_id": "pii", "base_tag_id": "pii", "via": "term"}.items() <= next(
        t for t in tags if t["via"] == "term"
    ).items()


@pytest.mark.asyncio
async def test_two_kinds_naming_one_term_define_it_together(org):
    db, ids = org
    await _confirm(db, ids["notes"], "ipv4_address")
    ip = await _term(db, "ip address")
    assert ip["definition"] == (
        "An IPv4 address or an IPv6 address. A column's values are recognised as an IPv4 address"
        " when they are IPv4 addresses. A column's values are recognised as an IPv6 address when"
        " they are IPv6 addresses."
    )


@pytest.mark.asyncio
async def test_seeding_again_changes_nothing(org):
    db, ids = org
    await _confirm(db, ids["notes"], "us_ssn")
    await _seed(db)
    async with db.acquire() as conn:
        before = (await conn.execute_core(select(glossary_terms))).fetchall()
        tags_before = (await conn.execute_core(select(tag_assignments))).fetchall()
    await _seed(db)
    async with db.acquire() as conn:
        after = (await conn.execute_core(select(glossary_terms))).fetchall()
        tags_after = (await conn.execute_core(select(tag_assignments))).fetchall()
    assert [dict(r._mapping) for r in after] == [dict(r._mapping) for r in before]
    assert [dict(r._mapping) for r in tags_after] == [dict(r._mapping) for r in tags_before]


@pytest.mark.asyncio
async def test_a_term_a_steward_added_is_the_one_the_first_column_takes(org):
    db, ids = org
    async with db.acquire() as conn:
        held = await glossary_repo.create_abstract_term(conn, "email address", domains={"sales"})
    await _seed(db)
    (term,) = await _terms(db, "email address")
    assert term["id"] == held and term_status(term) == "draft"  # the sync leaves it alone
    await _confirm(db, ids["notes"], "email_address")
    (term,) = await _terms(db, "email address")
    assert term["id"] == held and term_status(term) == "approved"
    assert term["definition"].startswith("An email address.")


# -- a kind term holding no column ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_kind_term_holding_no_column_is_deprecated_and_loses_its_pii(org):
    db, ids = org
    words = kind_terms.definition_of(kind_terms.by_term(catalogue())[SSN])
    term_id = await _kind_term_as_the_2026_12_20_sync_left_it(db, SSN, definition=words)
    assert [t["term_id"] for t in await _misplaced(db)] == [term_id]
    await _seed(db)
    term = await _term(db, SSN)
    assert term_status(term) == "deprecated"
    assert term["status_reason"] == kind_terms.NO_COLUMN_REASON
    assert await _tags(db, SSN) == []
    assert await _misplaced(db) == []
    # Its first column brings it back, defined and pii again.
    await _confirm(db, ids["notes"], "us_ssn")
    term = await _term(db, SSN)
    assert term["id"] == term_id and term_status(term) == "approved"
    assert await _tags(db, SSN) == ["pii"]
    assert await _misplaced(db) == []


@pytest.mark.asyncio
async def test_a_kind_term_a_steward_worded_is_left_alone(org):
    db, _ids = org
    term_id = await _kind_term_as_the_2026_12_20_sync_left_it(
        db, "city", definition="A city our stores ship to."
    )
    await _seed(db)
    term = await _term(db, "city")
    assert term["id"] == term_id and term_status(term) == "approved"
    assert term["definition"] == "A city our stores ship to."


@pytest.mark.asyncio
async def test_a_kind_term_whose_last_column_moves_away_loses_its_pii_and_is_not_flagged(org):
    db, ids = org
    await _confirm(db, ids["notes"], "us_ssn")
    async with db.acquire() as conn:  # the column moves to another meaning
        await glossary_repo.move_ref(conn, ids["notes"], "note", ids["party"])
    await _seed(db)
    assert term_status(await _term(db, SSN)) == "deprecated"
    assert await _tags(db, SSN) == []
    assert await _misplaced(db) == []
    await _confirm(db, ids["customers"], "us_ssn")
    assert term_status(await _term(db, SSN)) == "approved"
    assert await _tags(db, SSN) == ["pii"]


@pytest.mark.asyncio
async def test_a_sensitive_kind_term_a_steward_worded_holding_no_column_is_not_flagged(org):
    db, _ids = org
    term_id = await _kind_term_as_the_2026_12_20_sync_left_it(
        db, SSN, definition="The number the payroll team files."
    )
    await _seed(db)
    term = await _term(db, SSN)
    assert term["id"] == term_id and term_status(term) == "approved"
    assert term["definition"] == "The number the payroll team files."
    assert await _misplaced(db) == []


@pytest.mark.asyncio
async def test_no_kind_term_is_flagged_for_a_tag_on_the_wrong_kind(org):
    db, ids = org
    await _seed(db)
    await _confirm(db, ids["notes"], "us_ssn")
    await _confirm(db, ids["customers"], "ipv4_address")
    await _confirm(db, ids["accounts"], "email_address")
    await _seed(db)
    assert await _tags(db, SSN) == ["pii"]
    assert await _misplaced(db) == []


# -- the kinds' routes ----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_added_kinds_term_is_defined_from_its_test_in_words(org):
    db, ids = org
    created = await _create(
        label="Card",
        pattern=r"\d{16}",
        check="payment_card",
        ignore=r"[\s-]",
        sensitive=True,
        maskPreset="card_last4",
        term="staff card",
    )
    await _confirm(db, ids["notes"], created["id"])
    term = await _term(db, "staff card")
    assert term["definition"] == (
        r"Card. A column's values are recognised as Card when they match the pattern \d{16} once"
        r" the characters matching [\s-] are removed, and pass the Luhn check."
    )
    assert await _tags(db, "staff card") == ["pii"]


@pytest.mark.asyncio
async def test_editing_a_kind_rewrites_its_terms_definition(org):
    db, ids = org
    created = await _create()
    await _confirm(db, ids["notes"], created["id"])
    await _change(created["id"], pattern=r"EMP-\d{8}")
    assert (await _term(db, "employee id"))["definition"].endswith(r"match the pattern EMP-\d{8}.")


@pytest.mark.asyncio
async def test_a_stewards_wording_wins_over_an_edit_of_the_kind(org):
    db, ids = org
    created = await _create()
    await _confirm(db, ids["notes"], created["id"])
    term = await _term(db, "employee id")
    async with db.acquire() as conn:
        await glossary_repo.set_definition(conn, term["id"], "The badge number HR issues.")
    await _change(created["id"], pattern=r"EMP-\d{8}")
    assert (await _term(db, "employee id"))["definition"] == "The badge number HR issues."


@pytest.mark.asyncio
async def test_renaming_an_added_kinds_term_keeps_the_old_term_its_column_carries(org):
    db, ids = org
    created = await _create()
    await _confirm(db, ids["notes"], created["id"])
    await _change(created["id"], term="staff id")
    assert await _terms(db, "staff id") == []
    assert term_status(await _term(db, "employee id")) == "approved"


@pytest.mark.asyncio
async def test_disabling_a_kind_keeps_its_term(org):
    db, ids = org
    await _confirm(db, ids["notes"], "us_ssn")
    await _change("us_ssn", enabled=False)
    assert term_status(await _term(db, SSN)) == "approved"


@pytest.mark.asyncio
async def test_deleting_an_added_kind_deprecates_its_term_and_its_next_column_restores_it(org):
    db, ids = org
    created = await _create()
    async with db.acquire() as conn:
        kind = (await classifications.org_kinds_on(conn))[created["id"]]
    term_id = await _kind_term_as_the_2026_12_20_sync_left_it(
        db, "employee id", definition="A staff badge number.", kinds=(kind,)
    )
    await router_mod.delete_kind(_request(), created["id"])
    gone = await _term(db, "employee id")
    assert gone["id"] == term_id
    assert term_status(gone) == "deprecated" and gone["status_reason"] == kind_terms.UNNAMED_REASON
    again = await _create()
    await _confirm(db, ids["notes"], again["id"])
    (back,) = await _terms(db, "employee id")
    assert back["id"] == term_id and term_status(back) == "approved"


@pytest.mark.asyncio
async def test_deleting_an_added_kind_keeps_its_term_while_a_column_carries_it(org):
    db, ids = org
    created = await _create()
    await _confirm(db, ids["notes"], created["id"])
    await router_mod.delete_kind(_request(), created["id"])
    assert term_status(await _term(db, "employee id")) == "approved"


# -- pii on a sensitive kind's term (REQ-2145) ----------------------------------------------------


@pytest.mark.asyncio
async def test_a_kind_no_longer_sensitive_takes_pii_off_its_term(org):
    db, ids = org
    await _confirm(db, ids["notes"], "us_ssn")
    await _change("us_ssn", sensitive=False, maskPreset=None)
    assert await _tags(db, SSN) == []
    await _change("us_ssn", sensitive=True, maskPreset="ssn_last4")
    assert await _tags(db, SSN) == ["pii"]


@pytest.mark.asyncio
async def test_an_added_kind_made_sensitive_tags_its_term_pii(org):
    db, ids = org
    created = await _create()
    await _confirm(db, ids["notes"], created["id"])
    assert await _tags(db, "employee id") == []
    await _change(created["id"], sensitive=True, maskPreset="all_but_last4")
    assert await _tags(db, "employee id") == ["pii"]


@pytest.mark.asyncio
async def test_pii_goes_on_a_kinds_concept_term_but_not_on_any_other_concept(org):
    db, _ids = org
    words = kind_terms.definition_of(kind_terms.by_term(catalogue())[SSN])
    term_id = await _kind_term_as_the_2026_12_20_sync_left_it(db, SSN, definition=words)
    async with db.acquire() as conn:
        await refuse_term_tag(conn, term_id, "pii")
        other = await glossary_repo.create_abstract_term(conn, "badge", domains=set())
        await glossary_repo.set_definition(conn, other, "A badge.")
        with pytest.raises(TermTagRefused) as refused:
            await refuse_term_tag(conn, other, "pii")
    assert refused.value.code == "tag.term_not_property"
