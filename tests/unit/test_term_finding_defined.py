# Copyright (c) 2026 Kenneth Stott
# Canary: 8e4b2d17-6a3c-4f59-b1e0-d27c9a5f3e84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Find terms tags each term it creates or matches Defined (REQ-2179, REQ-2208, amended
2026-12-16): one citation for each library section that defines the term; a section that only uses
it stays a supporting passage and is not cited. The assignment is a proposal (origin model) a
steward keeps, corrects or removes; one a person made stays theirs and gains the scan's sections.
A term's page lists its defining sections.

The library: a client policy with three sections. "Definitions" and "Onboarding" each define
client; "Payments" only uses it, and payment, which no section defines, gets a synthesized
definition.
"""

# Requirements: REQ-2179, REQ-2208

from __future__ import annotations

import json
import re

import pytest
from sqlalchemy import select

from provisa.api.admin import reference_library_router as library_api
from provisa.api.admin import term_finding_router as router
from provisa.core.models import DEFINED_TAG, SYSTEM_TAGS, TagAssignment
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import tag_assignments
from provisa.reference_library import store
from provisa.reference_library.citations import Place
from provisa.term_finding import defined
from tests.unit.gate_identity import grant
from tests.unit.test_term_finding import (  # noqa: F401 -- the api fixture, by name
    _Model,
    _by_name,
    _names,
    _request,
    _scanned,
    _upload,
    api,
)


DEFINITIONS = "Definitions"
ONBOARDING = "Onboarding"
PAYMENTS = "Payments"

POLICY = b"""# Definitions

"Client" means a party holding an account with the Bank.

# Onboarding

For onboarding, a client is a party whose identity checks are complete.

# Payments

A client may send a payment to another account.
"""

MENTIONS = [
    {
        "section": DEFINITIONS,
        "name": "client",
        "quote": '"Client" means a party holding an account with the Bank.',
        "explicit": True,
    },
    {
        "section": ONBOARDING,
        "name": "client",
        "quote": "For onboarding, a client is a party whose identity checks are complete.",
        "explicit": True,
    },
    {
        "section": PAYMENTS,
        "name": "client",
        "quote": "A client may send a payment to another account.",
        "explicit": False,
    },
    {
        "section": PAYMENTS,
        "name": "payment",
        "quote": "A client may send a payment to another account.",
        "explicit": False,
    },
]
GROUPS = [
    {"name": "client", "sense": "a party", "mentions": [0, 1, 2]},
    {
        "name": "payment",
        "sense": "money sent",
        "mentions": [3],
        "definition": "Money a client sends to another account.",
        "uses": [3],
    },
]


def _answer(prompt: str) -> str:
    if "Group the mentions" in prompt:
        return json.dumps({"groups": GROUPS})
    ordinals = dict((s, int(n)) for n, s in re.findall(r"\[P(\d+)\] \(section '([^']+)'", prompt))
    return json.dumps(
        {
            "mentions": [
                {
                    "passage": ordinals[m["section"]],
                    "name": m["name"],
                    "category": "business concept",
                    "everyday": False,
                    "explained": True,
                    "sense": "",
                    "quote": m["quote"],
                    "explicit": m["explicit"],
                    "variants": [],
                }
                for m in MENTIONS
                if m["section"] in ordinals
            ]
        }
    )


@pytest.fixture
def scanning(api, monkeypatch):  # noqa: F811 -- the imported fixture
    async def _model(request):
        return _Model(_answer)

    monkeypatch.setattr(router, "_model", _model)
    monkeypatch.setattr(library_api, "_pool", lambda: api.db)
    return api


def _reader(monkeypatch):
    _info, request = grant(monkeypatch, "glossary_read")
    request.state.active_org_id = "default"
    return request


async def _assignment(on, term_id: int):
    async with on.db.acquire() as conn:
        return (
            await conn.execute_core(
                select(tag_assignments).where(
                    tag_assignments.c.base_tag_id == DEFINED_TAG,
                    tag_assignments.c.object_key == f"term:{term_id}",
                )
            )
        ).fetchone()


async def _cited(on, term_id: int) -> list[str | None]:
    async with on.db.acquire() as conn:
        return [c.section_heading for c in await defined.defining_sections(conn, term_id)]


# -- the tag ----------------------------------------------------------------------------------


def test_defined_is_a_system_tag_of_terms_whose_assignments_cite_a_section():
    [tag] = [t for t in SYSTEM_TAGS if t.id == DEFINED_TAG]
    assert tag.is_system
    assert tag.applies_to == ["term"]
    assert tag.requires_citation


def test_only_the_sections_whose_passages_define_the_term_are_its_places():
    passages = [
        {"section": DEFINITIONS, "page": 1, "explicit": True},
        {"section": DEFINITIONS, "page": 1, "explicit": True},
        {"section": PAYMENTS, "page": 3, "explicit": False},
        {"section": None, "page": 4, "explicit": True},
        {"section": None, "page": None, "explicit": True},
        {"section": ONBOARDING, "page": 2, "explicit": True},
    ]
    assert defined.defining_places(7, passages) == [
        Place(7, DEFINITIONS),
        Place(7, None, 4),
        Place(7),
        Place(7, ONBOARDING),
    ]


def test_a_term_only_used_has_no_defining_section():
    used = [{"section": PAYMENTS, "page": 3, "explicit": False}]
    assert defined.defining_places(7, used) == []


# -- Find terms -------------------------------------------------------------------------------


async def test_an_accepted_term_is_defined_by_each_section_that_defines_it(scanning, monkeypatch):
    found = await _scanned(scanning, _upload(POLICY, domains=["d"]))
    client = _by_name(found)["client"]
    assert [p["section"] for p in client["passages"]] == [DEFINITIONS, ONBOARDING, PAYMENTS]

    accepted = await router.accept_draft(client["id"], _request())
    term_id = accepted["term_id"]

    held = await _assignment(scanning, term_id)
    assert held is not None
    # Find terms' proposal: Provisa put it, a steward keeps, corrects or removes it.
    assert held.tag_origin == "model"
    # Payments only uses client: it stays a supporting passage, never a citation of the tag.
    assert await _cited(scanning, term_id) == [DEFINITIONS, ONBOARDING]

    async with scanning.db.acquire() as conn:
        [document] = await store.documents(conn)
    page = await library_api.term_defining_sections(term_id, _reader(monkeypatch))
    assert [(s["document_id"], s["section_heading"], s["state"]) for s in page["sections"]] == [
        (document.id, DEFINITIONS, "current"),
        (document.id, ONBOARDING, "current"),
    ]
    # The section that only uses it is still among the term's documents, as a scan's passage.
    cites = await library_api.term_citations(term_id, _reader(monkeypatch))
    assert PAYMENTS in {c["section_heading"] for c in cites["citations"]}


async def test_a_term_no_section_defines_is_not_tagged(scanning):
    found = await _scanned(scanning, _upload(POLICY, domains=["d"]))
    payment = _by_name(found)["payment"]
    assert payment["definition_kind"] == "synthesized"
    bulk = await router.bulk_accept(found["scan"]["id"], _request({"draft_ids": [payment["id"]]}))
    [decided] = bulk["decided"]
    assert await _assignment(scanning, decided["term_id"]) is None


async def test_a_matched_term_keeps_a_persons_assignment_and_gains_the_sections(scanning):
    async with scanning.db.acquire() as conn:
        held_id = await glossary_repo.create_abstract_term(conn, "client", domains={"d"})
    found = await _scanned(scanning, _upload(POLICY, domains=["d"]))
    async with scanning.db.acquire() as conn:
        [document] = await store.documents(conn)
        mine = TagAssignment(tag_id=DEFINED_TAG, object_type="term", term_id=held_id)
        await tag_repo.assign(conn, mine)
        await tag_repo.cite_assignment(conn, mine, Place(document.id, PAYMENTS), "steward")

    client = _by_name(found)["client"]
    assert client["proposal"] == "merge"
    merged = await router.merge_draft(client["id"], _request({}))
    assert merged["term_id"] == held_id

    held = await _assignment(scanning, held_id)
    assert held is not None and held.tag_origin == "person"
    # The steward's own section stays beside the two the scan found defining it.
    assert sorted(await _cited(scanning, held_id)) == [DEFINITIONS, ONBOARDING, PAYMENTS]


async def test_a_steward_removing_the_tag_takes_its_sections_with_it(scanning):
    found = await _scanned(scanning, _upload(POLICY, domains=["d"]))
    accepted = await router.accept_draft(_by_name(found)["client"]["id"], _request())
    term_id = accepted["term_id"]
    async with scanning.db.acquire() as conn:
        assert await tag_repo.unassign(conn, DEFINED_TAG, f"term:{term_id}", "term")
    assert await _cited(scanning, term_id) == []
    assert "client" in await _names(scanning)
