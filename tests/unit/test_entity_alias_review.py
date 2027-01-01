# Copyright (c) 2026 Kenneth Stott
# Canary: 9d3e71b4-8c05-4f2a-a6d7-5b1e0c94f382
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2281 rule 12 (ALIAS SUGGESTIONS): fuzzy-match candidates, text mentions near a canonical
name and conflicting column aliases are one scored review. Accepting one makes it a steward's
alias; declining one makes it a negative alias, never suggested again; reading the review applies
nothing. The reads run on DuckDB over the tables a refresh builds."""

# Requirements: REQ-2281, REQ-2282

from __future__ import annotations

from typing import Any

import pytest
from sqlglot import exp

import provisa.api.app as appmod
from provisa.api import _entity_tables
from provisa.api.admin import entity_alias_review_router as router
from provisa.api.errors import ApiError
from provisa.entities import alias_review, store
from provisa.entities.alias_review import Evidence
from provisa.entities.build import transpiled
from provisa.entities.model import Entity
from tests.unit.test_entities_build import _refresh, blocked, con  # noqa: F401  (fixtures)
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.entities.served import HUB, LINKS, hub_table
from tests.unit.test_entities_router import _create, _request, ground_name, plane, serve_as  # noqa: F401

PARTY = Entity(name="party", fuzzy_threshold=0.8)


class _DuckStore:
    """The entity store over the DuckDB tables a test's refresh wrote (``TARGETS``)."""

    def __init__(self, held) -> None:
        self._con = held

    def table(self, schema: str, name: str) -> exp.Table:
        return exp.table_("hub_party" if name == "party" else f"links_{schema}", quoted=True)

    def node(self, view) -> exp.Table:
        """An entity view (REQ-2281, amended 2026-12-01) at the table the refresh wrote it to."""
        assert view.kind in (HUB, LINKS)
        return self.table(view.key, "party" if view.kind == HUB else "entity_links")

    async def exists(self, _table) -> bool:
        return True

    async def read(self, statement) -> list[tuple]:
        return self._con.execute(transpiled([statement], "duckdb")[0]).fetchall()


def _seen(alias: str, canonical: str, *signals: tuple[str, float], **at: Any) -> Evidence:
    kind = at.pop("kind", "fuzzy")
    return Evidence(kind, alias, alias.lower(), canonical, canonical.lower(), tuple(signals), **at)


# -- the suggestions ------------------------------------------------------------------------------


def test_a_suggestion_scores_the_geometric_mean_of_its_signals():
    # The retired unification review's hybrid score: a strong no from any signal pulls it down.
    [s] = alias_review.suggestions(
        PARTY,
        [
            _seen("Acme Wigdets", "Acme Widgets", ("match", 0.9), domain_id="ap"),
            _seen(
                "Acme Wigdets",
                "Acme Widgets",
                ("similarity", 0.8),
                ("confidence", 0.1),
                kind="mention",
            ),
        ],
    )
    assert s["options"][0]["signals"] == {"match": 0.9, "similarity": 0.8, "confidence": 0.1}
    assert s["score"] == pytest.approx((0.9 * 0.8 * 0.1) ** (1 / 3), abs=1e-4)
    assert [e["kind"] for e in s["seen"]] == ["fuzzy", "mention"]


def test_the_review_is_best_first_and_a_name_lists_each_name_it_may_stand_for():
    out = alias_review.suggestions(
        PARTY,
        [
            _seen("Acne", "Acme", ("match", 0.5)),
            _seen("IBM Corp", "IBM Labs", ("match", 0.6)),
            _seen("IBM Corp", "IBM", ("match", 0.9)),
        ],
    )
    assert [(s["alias"], s["score"]) for s in out] == [("IBM Corp", 0.9), ("Acne", 0.5)]
    assert [o["canonical"] for o in out[0]["options"]] == ["IBM", "IBM Labs"]


def test_a_decided_name_is_never_suggested_again():
    decided = Entity(
        name="party", aliases={"big blue": "ibm"}, negative_aliases=frozenset({"acne"})
    )
    assert (
        alias_review.suggestions(
            decided,
            [
                _seen("Big Blue", "Big Blues", ("match", 0.9)),
                _seen("Acne", "Acme", ("match", 0.9)),
                # An alias is no canonical name.
                _seen("Big Blues", "Big Blue", ("match", 0.9)),
                _seen("ACME", "Acme", ("match", 0.9)),
            ],
        )
        == []
    )


def test_a_conflicting_column_alias_offers_each_name_by_how_often_it_is_stated():
    def row(canonical, domain, conflict=True):
        return {
            "domain_id": domain,
            "table_name": "firms",
            "column_name": "aka",
            "raw_value": "Big Blue",
            "alias": "big blue",
            "canonical": canonical,
            "conflict": conflict,
            "stewards": False,
        }

    evidence = alias_review.conflicting(
        [row("ibm", "crm"), row("ibm", "ap"), row("ibm uk", "crm"), row("ford", "crm", False)]
    )
    [s] = alias_review.suggestions(PARTY, evidence)
    assert [(o["canonical"], o["score"]) for o in s["options"]] == [
        ("ibm", pytest.approx(2 / 3, abs=1e-4)),
        ("ibm uk", pytest.approx(1 / 3, abs=1e-4)),
    ]
    assert {e["kind"] for e in s["seen"]} == {"column"}


# -- the reads ------------------------------------------------------------------------------------


async def test_the_builds_fuzzy_candidates_are_suggested(con, blocked):  # noqa: F811
    _refresh(con, blocked, entity=PARTY)
    evidence = await alias_review.scored_links(_DuckStore(con), PARTY, ["ap", "crm"])
    found = {(e.alias, e.canonical) for e in evidence}
    assert ("Acme Widget", "Acme Widgets") in found
    assert not any("Zenith" in alias for alias, _canonical in found)
    [one] = [e for e in evidence if (e.alias, e.canonical) == ("Acme Widget", "Acme Widgets")]
    assert (one.kind, one.domain_id, one.table_name, one.column_name) == (
        "fuzzy",
        "ap",
        "vendors",
        "vname",
    )
    [(_name, score)] = one.signals
    assert 0 < score < 1


async def test_a_closed_entitys_unmatched_name_is_suggested_when_its_best_candidate_is_near(
    con,  # noqa: F811
    blocked,  # noqa: F811
):
    closed = Entity(name="party", closed=True, canonical=("customers.name",), fuzzy_threshold=0.95)
    _refresh(con, blocked, entity=closed)
    evidence = await alias_review.scored_links(_DuckStore(con), closed, ["ap"])
    assert {(e.alias, e.canonical) for e in evidence} == {
        ("Acme Widget", "Acme Widgets"),
        ("Acne Widgets", "Acme Widgets"),
    }


async def test_a_name_found_in_text_near_a_hub_rows_name_is_suggested(con, blocked):  # noqa: F811
    _refresh(con, blocked, entity=PARTY)
    found = [
        {"display_value": "Acme Widgetts", "confidence": 0.7, "resolved_to": []},
        {
            "display_value": "Acme Widgets",
            "confidence": 0.9,
            "resolved_to": [],
        },  # a hub row's own name: it matches
        {"display_value": "Zephyr Holdings", "confidence": 0.9, "resolved_to": []},  # near none
    ]
    evidence = await alias_review.near_mentions(_DuckStore(con), PARTY, found)
    assert {e.alias for e in evidence} == {"Acme Widgetts"}
    [best] = [e for e in evidence if e.canonical == "Acme Widgets"]
    assert best.kind == "mention"
    assert dict(best.signals)["confidence"] == 0.7
    assert dict(best.signals)["similarity"] == pytest.approx(12 / 13, abs=1e-3)


async def test_a_name_added_to_the_entity_is_suggested_for_the_row_it_is_near(con, blocked):  # noqa: F811
    # REQ-2282 (amended 2026-12-26): it is a hub row of its own, and may be another's name still.
    _refresh(con, blocked, entity=PARTY, found=[("acme widgetts", "Acme Widgetts")])
    given = {
        "display_value": "Acme Widgetts",
        "confidence": 0.7,
        "resolved_to": [{"entity": "party"}],
    }
    evidence = await alias_review.near_mentions(_DuckStore(con), PARTY, [given])
    assert "Acme Widgets" in {e.canonical for e in evidence}
    assert "Acme Widgetts" not in {e.canonical for e in evidence}


# -- the review's endpoints -----------------------------------------------------------------------


@pytest.fixture
def evidence(monkeypatch):
    """What the engine's tables would suggest, and the entities each decision refreshed."""
    held: list[Evidence] = [
        _seen("Acme Inc UK", "Acme", ("match", 0.8), domain_id="crm", table_name="customers"),
        _seen("Acmee", "Acme", ("match", 0.7), domain_id="billing", table_name="accounts"),
        _seen("Acm", "Acme", ("similarity", 0.75), ("confidence", 0.9), kind="mention"),
    ]
    refreshed: list[set[str]] = []

    async def alias_evidence(entity, domains, found):
        assert (entity.name, domains, found) == ("party", ["billing", "crm"], [])
        return held

    monkeypatch.setattr(_entity_tables, "alias_evidence", alias_evidence)
    monkeypatch.setattr(_entity_tables, "refresh_in_background", refreshed.append)
    return refreshed


async def _aliases() -> dict[str, tuple[bool, str | None, str | None]]:
    db: Any = appmod.state.model_db
    async with db.acquire() as conn:
        entity = await store.entity_for_build(conn, "party")
    return {
        **{a: (False, canonical, None) for a, canonical in entity.aliases.items()},
        **{a: (True, None, None) for a in entity.negative_aliases},
    }


async def test_a_steward_reads_the_review_of_the_domains_it_reaches(plane, evidence, monkeypatch):  # noqa: F811
    term_id, ids = plane
    await _create(term_id)
    await ground_name(ids["customers"])
    # REQ-2281 (amended 2026-12-01): the party hub is a registered view of the build's tables.
    hub = 9001
    serve_as(monkeypatch, ids, all_columns={hub: []}, visible_columns={hub: None})
    view = hub_table("party")
    appmod.state.tables.append(
        {
            "id": hub,
            "source_id": DERIVED_SOURCE_ID,
            "schema_name": view.schema_name,
            "table_name": view.table_name,
            "alias": view.alias,
            "domain_id": view.domain_id,
            "columns": [],
        }
    )
    # REQ-2281 (amended 2026-12-14): the steward's rule on the hub withholds no row of a source it
    # knows, as it reads every one whole (governance.held_whole).
    monkeypatch.setattr(appmod.state, "entity_held_whole", frozenset({("entity_steward", hub)}))

    async def found_texts(_conn):
        # REQ-2281 (amended 2026-12-14): the text Acm was found in, which the steward reads whole.
        return [(ids["customers"], "name")]

    async def found_values(_conn, _entity=None):
        at = {"entity": "text_organization", "approved": True, "text_recorded": True}
        return [{**at, "display_value": "Acm"}]

    monkeypatch.setattr("provisa.entities.text.found.found_texts", found_texts)
    monkeypatch.setattr("provisa.entities.text.found.found_values", found_values)
    out = await router.review(_request("entity_steward"))  # type: ignore[arg-type]
    assert [s["alias"] for s in out["suggestions"]] == ["Acm", "Acme Inc UK"]
    assert out["hidden_count"] == 1  # Acmee: seen in billing alone, which it does not reach
    assert await _aliases() == {} and evidence == []  # nothing is applied
    assert out["can_decide"] is True
    # The stewards decide them: another reader is named none.
    assert await router.review(_request("entity_reader")) == {  # type: ignore[arg-type]
        "can_decide": False,
        "suggestions": [],
        "hidden_count": 0,
    }
    for call in (router.accept, router.decline):
        with pytest.raises(ApiError) as refused:
            await call(_request("entity_reader"))  # type: ignore[arg-type]
        assert refused.value.status_code == 403


async def test_accepting_makes_a_stewards_alias_and_declining_a_negative_one(plane, evidence):  # noqa: F811
    await _create(plane[0])
    accepted = {"items": [{"entity": "party", "alias": "Acme Inc UK", "canonical": "Acme"}]}
    assert await router.accept(_request("entity_steward", accepted)) == {"accepted": 1}  # type: ignore[arg-type]
    declined = {"items": [{"entity": "party", "alias": "Acm"}], "reason": "another firm"}
    assert await router.decline(_request("entity_steward", declined)) == {"declined": 1}  # type: ignore[arg-type]
    held = await _aliases()
    assert sorted(negative for negative, *_ in held.values()) == [False, True]
    assert held["acm"] == (True, None, None)
    assert evidence == [{"party"}, {"party"}]


@pytest.mark.parametrize(
    ("call", "body", "code"),
    [
        (router.accept, {"items": []}, "entity.bad_alias_decision"),
        (
            router.accept,
            {"items": [{"entity": "party", "alias": "a"}]},
            "entity.bad_alias_decision",
        ),
        (
            router.decline,
            {"items": [{"entity": "party", "alias": "Acm"}]},
            "entity.reason_required",
        ),
        (
            router.accept,
            {
                "items": [
                    {"entity": "party", "alias": "Acme Wigdets", "canonical": "Acme Widgets"},
                    {"entity": "party", "alias": "Acme Widgets", "canonical": "Acme Wigdets"},
                ]
            },
            "entity.canonical_is_alias",
        ),
    ],
)
async def test_a_refused_decision_stores_nothing(plane, evidence, call, body, code):  # noqa: F811
    await _create(plane[0])
    with pytest.raises(ApiError) as refused:
        await call(_request("entity_steward", body))
    assert refused.value.code == code
    assert await _aliases() == {} and evidence == []
