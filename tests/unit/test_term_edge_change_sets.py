# Copyright (c) 2026 Kenneth Stott
# Canary: 94c7e1b8-0d3a-4f62-8b57-e2a61f9d30c4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-03, BULK ACCEPT and BULK ACCEPT UNDOES AS ONE): the suggested term
edges of many uncovered table relationships are previewed, accepted as one change set and undone
in one action, every mapping restored to what it was."""

# Requirements: REQ-2281

from __future__ import annotations

import types
from typing import Any, cast

import pytest
from sqlalchemy import insert, select, update

from provisa.api.admin import glossary_router, term_edge_sets_router as router
from provisa.api.errors import ApiError
from provisa.core.repositories import glossary
from provisa.core.schema_org import glossary_term_edges, term_edge_change_sets
from tests.unit.test_relationship_consistency_router import model  # noqa: F401

pytestmark = pytest.mark.asyncio

BOTH = ["order-customer", "payee-customer"]


def _request(body: dict | None = None) -> Any:
    async def read() -> dict:
        assert body is not None
        return body

    return cast(
        Any,
        types.SimpleNamespace(
            state=types.SimpleNamespace(
                role="admin", identity=types.SimpleNamespace(user_id="ann")
            ),
            json=read,
        ),
    )


@pytest.fixture
async def edges(model, monkeypatch):  # noqa: F811
    """The consistency model with both relationships read by the caller, a proposal standing for
    Order alone, and every term curatable."""
    from provisa.api.admin.read_rights import DependentsReader

    db, ids = model
    reader = DependentsReader(
        column=lambda table_id, column: True,
        metric=lambda row: True,
        term=lambda term_domains: True,
        command=lambda name: True,
        agent=lambda row: True,
    )
    monkeypatch.setattr("provisa.api.admin.read_rights.reader_for_request", lambda r: reader)

    async def allowed(conn, term_id, request):
        return None

    async def quiet(org_id, reason):
        return None

    monkeypatch.setattr(glossary_router, "_curation_refusal", allowed)
    monkeypatch.setattr(glossary_router, "_notify", quiet)
    async with db.acquire() as conn:
        await conn.execute_core(glossary_term_edges.delete())
        await conn.execute_core(
            insert(glossary_term_edges).values(
                from_term_id=ids["Order"],
                to_term_id=ids["Customer"],
                rel_type="RELATED_TO",
                status="proposed",
            )
        )
    return db, ids


async def _standing(db) -> dict[tuple[int, int], str]:
    async with db.acquire() as conn:
        rows = (
            await conn.execute_core(
                select(
                    glossary_term_edges.c.from_term_id,
                    glossary_term_edges.c.to_term_id,
                    glossary_term_edges.c.status,
                )
            )
        ).fetchall()
    return {(r[0], r[1]): r[2] for r in rows}


async def _accept(previewed: dict, relationships: list[str]) -> dict:
    return await router.accept(
        _request({"relationships": relationships, "edges": previewed["mappings"]})
    )


async def test_the_preview_lists_every_mapping_and_makes_none(edges):
    db, ids = edges
    before = await _standing(db)
    found = await router.preview(_request({"relationships": [*BOTH, "gone"]}))
    assert [
        (m["from_name"], m["rel_type"], m["to_name"], m["relationships"], m["refused"])
        for m in found["mappings"]
    ] == [
        ("Order", "RELATED_TO", "Customer", ["order-customer"], None),
        ("Payee", "RELATED_TO", "Customer", ["payee-customer"], None),
    ]
    assert found["without_suggestion"] == ["gone"]
    assert await _standing(db) == before == {(ids["Order"], ids["Customer"]): "proposed"}


async def test_a_bulk_accept_is_one_change_set_undone_in_one_action(edges):
    db, ids = edges
    made = await _accept(await router.preview(_request({"relationships": BOTH})), BOTH)
    assert made["accepted"] == 2
    order, payee, customer = ids["Order"], ids["Payee"], ids["Customer"]
    assert await _standing(db) == {
        (order, customer): "confirmed",
        (payee, customer): "confirmed",
    }
    last = (await router.latest(_request()))["change_set"]
    assert last["id"] == made["id"] and last["made_by"] == "ann" and last["made_at"]
    assert [(m["was"], m["relationships"]) for m in last["mappings"]] == [
        ("proposed", ["order-customer"]),
        (None, ["payee-customer"]),
    ]
    assert (await router.undo(_request(), made["id"]))["restored"] == 2
    # The one that was proposed is a proposal again; the one that did not stand is gone.
    assert await _standing(db) == {(order, customer): "proposed"}
    assert (await router.latest(_request()))["change_set"] is None
    async with db.acquire() as conn:
        row = (await conn.execute_core(select(term_edge_change_sets))).fetchone()
    assert row.undone_by == "ann" and row.undone_at is not None
    with pytest.raises(ApiError) as again:
        await router.undo(_request(), made["id"])
    assert (again.value.status_code, again.value.code) == (409, "glossary.edge_set_undone")
    with pytest.raises(ApiError) as unknown:
        await router.undo(_request(), 999)
    assert unknown.value.status_code == 404


async def test_an_undo_leaves_what_a_steward_decided_since(edges):
    db, ids = edges
    made = await _accept(await router.preview(_request({"relationships": BOTH})), BOTH)
    async with db.acquire() as conn:
        await conn.execute_core(
            update(glossary_term_edges)
            .where(glossary_term_edges.c.from_term_id == ids["Payee"])
            .values(status="rejected")
        )
    assert (await router.undo(_request(), made["id"]))["restored"] == 1
    assert (await _standing(db))[(ids["Payee"], ids["Customer"])] == "rejected"


async def test_an_accept_of_what_was_not_previewed_is_refused_whole(edges):
    db, ids = edges
    before = await _standing(db)
    previewed = await router.preview(_request({"relationships": BOTH}))
    async with db.acquire() as conn:
        await glossary.add_edge(conn, ids["Payee"], ids["Customer"], "RELATED_TO")
    with pytest.raises(ApiError) as changed:
        await _accept(previewed, BOTH)
    assert (changed.value.status_code, changed.value.code) == (409, "glossary.edge_set_changed")
    assert (await _standing(db))[(ids["Order"], ids["Customer"])] == before[
        (ids["Order"], ids["Customer"])
    ]


async def test_a_rejected_pair_has_no_suggestion(edges):
    db, _ids = edges
    async with db.acquire() as conn:
        await conn.execute_core(update(glossary_term_edges).values(status="rejected"))
    found = await router.preview(_request({"relationships": BOTH}))
    assert [m["from_name"] for m in found["mappings"]] == ["Payee"]
    assert found["without_suggestion"] == ["order-customer"]


async def test_one_term_the_caller_may_not_curate_refuses_the_whole_accept(edges, monkeypatch):
    db, ids = edges
    refusal = ApiError(403, "glossary.not_yours", "not yours")

    async def refuse_payee(conn, term_id, request):
        return refusal if term_id == ids["Payee"] else None

    monkeypatch.setattr(glossary_router, "_curation_refusal", refuse_payee)
    previewed = await router.preview(_request({"relationships": BOTH}))
    assert [m["refused"] for m in previewed["mappings"]] == [None, "not yours"]
    with pytest.raises(ApiError) as refused:
        await _accept(previewed, BOTH)
    assert refused.value.status_code == 403
    assert await _standing(db) == {(ids["Order"], ids["Customer"]): "proposed"}
