# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0c7e92-1f3d-4a68-9c47-e2d16a8b3f05
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2247, REQ-2355: a term only the catalog holds is a difference, to accept or to merge.

The review lists each in its own kind, with the existing terms it may duplicate. Accepting it makes
a draft of the entry's domains, with its definition, its place in the hierarchy and its provenance;
merging it records the provenance on a proposed term. The catalog's standing choice for the kind
takes new terms as drafts on a run nobody watches, holding one that may duplicate a term.

What is asserted is what a wrong list gets wrong silently: listing the glossary Provisa published,
listing a decided term again, an approved rather than a draft term, a duplicate made by a run, a
publish started by a decision no catalog can take, and a listing that failed read as no new terms.
"""

# Requirements: REQ-2247, REQ-2355, REQ-2144

from __future__ import annotations

import pytest

from provisa.api.admin import syncing_import as si
from provisa.api.catalog_import.reader import CatalogTerm, GlossaryListingFailed
from provisa.api.errors import ApiError
from provisa.api.metadata_export import sync_values as sv
from provisa.core.repositories import catalog_standing_choice, catalog_sync_run
from provisa.core.repositories import glossary as glossary_repo
from tests.unit.test_syncing_admin_surface import (  # noqa: F401 - the shared fixtures
    ORG_ID,
    _catalog,
    _request,
    _served,
    surface,
)
from tests.unit.test_syncing_review import (  # noqa: F401 - the shared fixtures
    _apply,
    _conn,
    _latest,
    _review,
    entry,
)

CUSTOMER = CatalogTerm("Customer", "A buyer.", (), "om-1")
ENTERPRISE = CatalogTerm("Enterprise Customer", "A large buyer.", ("Customer",), "om-2")
REGION = CatalogTerm("Region", None, (), "om-3")


@pytest.fixture
def new_terms(entry):  # noqa: F811 - the imported fixture, requested
    """The entry with the org's domains, its catalog holding three terms of its own and one that
    Provisa published."""
    entry.catalog.glossary = [
        ENTERPRISE,
        CUSTOMER,
        REGION,
        CatalogTerm("Order", "A purchase", (), f"{ORG_ID}:order"),
    ]
    return entry


@pytest.fixture(autouse=True)
async def _domains(surface):  # noqa: F811 - the imported fixture, requested
    from sqlalchemy import insert

    from provisa.core.schema_org import domains

    async with _conn() as conn:
        for name in ("sales", "finance"):
            await conn.execute_core(insert(domains).values(id=name))


async def _term(name: str) -> dict | None:
    async with _conn() as conn:
        return next((t for t in await glossary_repo.list_terms(conn) if t["name"] == name), None)


async def _held_term(name: str, definition: str | None = None, domain: str = "sales") -> int:
    async with _conn() as conn:
        return await glossary_repo.create_abstract_term(
            conn, name, definition=definition, domains={domain}
        )


async def _choose(choice: str) -> None:
    async with _conn() as conn:
        await catalog_standing_choice.set_choice(
            conn, "mz", "import", sv.NEW_TERM, choice, decided_by="alice"
        )


def _rows(body: dict) -> dict[str, dict]:
    """The new-term rows of a review, by the catalog's name."""
    return {
        group["group"]: row
        for kind in body["kinds"]
        if kind["kind"] == sv.NEW_TERM
        for group in kind["groups"]
        for row in group["rows"]
    }


def _take(ref: str, **extra) -> dict:
    return {"side": "catalog", "kind": sv.NEW_TERM, "object": ref, **extra}


# --- the list ----------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_term_only_the_catalog_holds_is_listed_with_the_terms_it_may_duplicate(new_terms):
    customer = await _held_term("customer")
    body = await _review()

    (kind,) = body["kinds"]
    assert (kind["kind"], kind["count"]) == (sv.NEW_TERM, 3)
    rows = _rows(body)
    # The term Provisa published is not among them; one without a definition is.
    assert set(rows) == {"Customer", "Enterprise Customer", "Region"}
    assert (rows["Customer"]["object"], rows["Customer"]["catalog"]) == ("om-1", "A buyer.")
    assert rows["Customer"]["new_term"] == {
        "broader": [],
        "matches": [{"term_id": customer, "name": "customer", "rel_type": "SAME_AS"}],
        "name_taken": True,
    }
    assert rows["Enterprise Customer"]["new_term"] == {
        "broader": ["Customer"],
        "matches": [{"term_id": customer, "name": "customer", "rel_type": "KIND_OF"}],
        "name_taken": False,
    }
    assert rows["Region"]["new_term"] == {"broader": [], "matches": [], "name_taken": False}


@pytest.mark.asyncio
async def test_an_entry_that_does_not_import_lists_none_and_never_reads_the_glossary(new_terms):
    new_terms.settings["catalogs"] = [
        _catalog(provider="openmetadata", role="steward", direction="export")
    ]
    assert (await _review())["total"] == 0
    assert new_terms.catalog.listed == 0


@pytest.mark.asyncio
async def test_new_terms_are_of_the_entrys_domains_under_the_navbar_filter(new_terms):
    from provisa.api.admin.syncing_router import review_entry

    (domain,) = new_terms.settings["catalogs"][0]["domains"]
    other = next(d for d in ("sales", "finance") if d != domain)
    assert (await review_entry(_request(), "mz", [domain]))["total"] == 3
    assert (await review_entry(_request(), "mz", [other]))["total"] == 0


@pytest.mark.asyncio
async def test_a_glossary_listing_that_failed_is_refused_never_read_as_no_new_terms(
    new_terms, monkeypatch
):
    async def _failed():
        raise GlossaryListingFailed("DataHub glossary listing failed: Unauthorized")

    monkeypatch.setattr(new_terms.catalog, "list_glossary", _failed)
    with pytest.raises(ApiError) as caught:
        await _review()
    assert (caught.value.status_code, caught.value.code) == (502, "syncing.read_failed")

    with pytest.raises(ApiError):
        await si.import_job(ORG_ID, "mz")
    async with _conn() as conn:
        (run,) = await catalog_sync_run.runs(conn, "mz", "import")
    assert run.outcome == catalog_sync_run.FAILED


# --- accepting as a draft ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_accepting_makes_a_draft_and_the_term_leaves_the_list(new_terms):
    body = await _apply(_take("om-2"), _take("om-1"))

    assert body["applied"] == {"provisa": 0, "catalog": 2}
    assert new_terms.catalog.published == 0
    customer, enterprise = await _term("customer"), await _term("enterprise customer")
    assert customer is not None and enterprise is not None
    assert (enterprise["status"], enterprise["definition"]) == ("draft", "A large buyer.")
    assert enterprise["domains"] == new_terms.settings["catalogs"][0]["domains"]
    async with _conn() as conn:
        assert (enterprise["id"], customer["id"], "KIND_OF") in await glossary_repo.term_edges(conn)
        (source,) = await glossary_repo.term_sources(conn, enterprise["id"])
    assert (source["catalog"], source["catalog_ref"]) == ("mz", "om-2")
    last = (await _latest())[(sv.NEW_TERM, "om-2")]
    assert (last.direction, last.decided_by) == ("import", "alice")
    assert set(_rows(await _review())) == {"Region"}


@pytest.mark.asyncio
async def test_a_deleted_draft_is_not_offered_again(new_terms):
    await _apply(_take("om-3"))
    region = await _term("region")
    assert region is not None
    async with _conn() as conn:
        await glossary_repo.delete_term(conn, region["id"])
    assert "Region" not in _rows(await _review())


@pytest.mark.asyncio
async def test_a_draft_of_a_name_a_term_holds_is_refused_and_nothing_is_written(new_terms):
    await _held_term("customer")
    with pytest.raises(ApiError) as caught:
        await _apply(_take("om-3"), _take("om-1"))
    assert (caught.value.status_code, caught.value.code) == (409, "syncing.term_name_taken")
    assert await _term("region") is None
    assert await _latest() == {}


@pytest.mark.asyncio
async def test_two_catalog_terms_of_one_name_cannot_both_become_drafts(new_terms):
    new_terms.catalog.glossary = [CUSTOMER, CatalogTerm("customer", "Another.", (), "om-7")]
    with pytest.raises(ApiError) as caught:
        await _apply(_take("om-1"), _take("om-7"))
    assert caught.value.code == "syncing.term_name_taken"
    assert await _term("customer") is None


@pytest.mark.asyncio
async def test_provisas_side_of_a_new_term_is_refused_and_publishes_nothing(new_terms):
    with pytest.raises(ApiError) as caught:
        await _apply({"side": "provisa", "kind": sv.NEW_TERM, "object": "om-1"})
    assert caught.value.code == "syncing.new_term_not_exported"
    assert new_terms.catalog.published == 0


# --- merging -----------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_merging_keeps_one_term_and_fills_only_an_empty_definition(new_terms):
    customer = await _held_term("customer")
    await _apply(_take("om-1", into=customer))
    # A second term of the catalog merged into the same one replaces its provenance, and its
    # definition is not taken over the one now held; neither is offered again.
    await _apply(_take("om-2", into=customer))

    async with _conn() as conn:
        assert [t["name"] for t in await glossary_repo.list_terms(conn)] == ["customer"]
        merged = await glossary_repo.get_term(conn, customer)
        (source,) = await glossary_repo.term_sources(conn, customer)
    assert merged is not None and merged["definition"] == "A buyer."
    assert (source["catalog"], source["catalog_ref"]) == ("mz", "om-2")
    assert set(_rows(await _review())) == {"Region"}


@pytest.mark.asyncio
async def test_a_term_is_merged_only_into_one_proposed_for_it(new_terms):
    other = await _held_term("invoice")
    with pytest.raises(ApiError) as caught:
        await _apply(_take("om-1", into=other))
    assert caught.value.code == "syncing.merge_not_proposed"
    assert await _latest() == {}


# --- the standing choice -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_run_takes_new_terms_as_drafts_where_the_standing_choice_says_so(new_terms):
    await _held_term("region")
    await _choose(catalog_standing_choice.CATALOG)

    body = await si.import_job(ORG_ID, "mz")

    assert body is not None
    assert body["applied"] == [
        {"kind": sv.NEW_TERM, "object": "Customer"},
        {"kind": sv.NEW_TERM, "object": "Enterprise Customer"},
    ]
    # Region may duplicate the term of its name, which only a steward decides.
    assert body["held"] == [
        {
            "kind": sv.NEW_TERM,
            "object": "Region",
            "reason_code": si.MATCHES_TERM,
            "params": {"term": "region"},
        }
    ]
    customer = await _term("customer")
    assert customer is not None and customer["status"] == "draft"
    assert (await _latest())[(sv.NEW_TERM, "om-1")].decided_by == si.STANDING_CHOICE
    # The next run finds nothing more to take.
    again = await si.import_job(ORG_ID, "mz")
    assert again is not None and again["applied"] == []


@pytest.mark.asyncio
async def test_a_run_makes_one_draft_of_two_catalog_terms_of_one_name(new_terms):
    new_terms.catalog.glossary = [CUSTOMER, CatalogTerm("customer", "Another.", (), "om-7")]
    await _choose(catalog_standing_choice.CATALOG)
    body = await si.import_job(ORG_ID, "mz")
    assert body is not None
    assert (len(body["applied"]), [h["reason_code"] for h in body["held"]]) == (
        1,
        [si.MATCHES_TERM],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("choice", "reason"), [(None, si.NO_CHOICE), (catalog_standing_choice.HOLD, si.HELD_BY_CHOICE)]
)
async def test_a_run_holds_new_terms_without_a_choice_to_take_them(new_terms, choice, reason):
    if choice is not None:
        await _choose(choice)
    body = await si.import_job(ORG_ID, "mz")
    assert body is not None
    assert body["applied"] == []
    assert {h["reason_code"] for h in body["held"]} == {reason}
    assert await _term("customer") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("direction", "choice", "code"),
    [
        ("export", "catalog", "syncing.unknown_direction"),
        ("import", "provisa", "syncing.unknown_choice"),
    ],
)
async def test_the_kind_takes_only_an_import_choice_of_draft_or_hold(
    new_terms, direction, choice, code
):
    from provisa.api.admin.syncing_router import set_standing_choice

    request = _request({"direction": direction, "kind": sv.NEW_TERM, "choice": choice})
    with pytest.raises(ApiError) as caught:
        await set_standing_choice(request, "mz")
    assert caught.value.code == code
