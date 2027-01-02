# Copyright (c) 2027 Kenneth Stott
# Canary: 8a5f3b17-6d2e-4c90-a7b4-1e9c0f58d362
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A JSON:API read of a plain view computed from a key masked as NULL: the view has no mask of its
own, and a role that reads the key as NULL reads the view's ``id`` as NULL too, so each row has its
position (REQ-742, REQ-1929). Real governance and encoding; the rows are DuckDB's."""

# Requirements: REQ-742, REQ-1929, REQ-2131

from __future__ import annotations

import httpx
import pytest

from provisa.security.masking import MaskingRule, MaskType
from tests.unit.test_stored_view_readers import PEOPLE, VIEW, model  # noqa: F401

pytestmark = pytest.mark.unit

_NULL = (MaskingRule(mask_type=MaskType.constant, value=None), "integer")
_STARS = (MaskingRule(mask_type=MaskType.constant, value="***"), "varchar")


@pytest.fixture
def get(model, monkeypatch):  # noqa: F811
    """A GET of the JSON:API router as a role; ``analyst`` reads the key ``people.id`` as NULL."""
    from fastapi import FastAPI

    from provisa.api.jsonapi.generator import create_jsonapi_router
    from provisa.auth.middleware import AuthMiddleware

    monkeypatch.setattr(
        model.state,
        "masking_rules",
        {(PEOPLE, "analyst"): {"id": _NULL}, (PEOPLE, "masked"): {"name": _STARS}},
    )
    monkeypatch.setattr("provisa.auth.middleware._loaded_derived_roles", lambda: [])

    async def execute(plan, _state):
        from provisa.executor.result import QueryResult

        cur = model.engine.con.execute(plan.physical_sql, plan.exec_params)
        names = [d[0] for d in cur.description]
        return QueryResult(rows=[tuple(r) for r in cur.fetchall()], column_names=names)

    monkeypatch.setattr("provisa.pgwire._pipeline._execute_plan", execute)
    app = FastAPI()
    app.add_middleware(AuthMiddleware)
    app.include_router(create_jsonapi_router(model.state))

    async def read(role: str, path: str) -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get(f"/data/jsonapi/{path}", headers={"X-Provisa-Role": role})

    return read


def _rows(answer: httpx.Response) -> list[tuple]:
    assert answer.status_code == 200, answer.text
    return [(d["id"], d["attributes"]) for d in answer.json()["data"]]


over_the_key = pytest.mark.parametrize(
    "view", ["customer", "top"], ids=["a view of the table", "a view of that view"]
)


@over_the_key
async def test_the_masked_role_gets_one_id_for_each_row(get, view):
    rows = _rows(await get("analyst", f"sales/{view}"))
    assert [i for i, _ in rows] == ["0", "1"]
    assert sorted(a["customer_name"] for _, a in rows) == ["Ada", "Bo"]
    assert [a["id"] for _, a in rows] == [None, None]


@over_the_key
async def test_the_masked_role_is_offered_no_lookup(get, view):
    answer = await get("analyst", f"sales/{view}/0")
    assert answer.status_code == 404, answer.text
    assert "offers no single-resource lookup" in answer.json()["errors"][0]["detail"]
    paths = (await get("analyst", "openapi.json")).json()["paths"]
    assert f"/sales/{view}" in paths
    assert f"/sales/{view}/{{id}}" not in paths


@over_the_key
async def test_a_role_that_reads_the_key_is_answered_by_it(get, view):
    """``masked`` reads another column masked, as text: its ids are the key, as ever."""
    rows = _rows(await get("masked", f"sales/{view}"))
    assert sorted(rows, key=lambda r: r[0]) == [
        ("7", {"customer_name": "***"}),
        ("8", {"customer_name": "***"}),
    ]
    one = await get("masked", f"sales/{view}/8")
    assert one.status_code == 200, one.text
    assert one.json()["data"]["id"] == "8"
    assert f"/sales/{view}/{{id}}" in (await get("masked", "openapi.json")).json()["paths"]


async def test_a_view_read_under_its_own_rules_keeps_its_ids(get, model, monkeypatch):  # noqa: F811
    """A view declared materialized with rules of its own gives the key its rows hold."""
    model.store("sales.customer")
    stored = model.state.mv_registry.get("view-sales.customer").stored_table().sql("postgres")
    bodies = {**model.state.view_sql_map, "sales.customer": f"SELECT * FROM {stored}"}
    monkeypatch.setattr(model.state, "view_sql_map", bodies)
    for name in ("stored_view_reads", "own_rules_views"):
        monkeypatch.setattr(model.state, name, {*getattr(model.state, name), "sales.customer"})
    for view in ("customer", "top"):  # and a plain view over it reads what it gives
        assert sorted(i for i, _ in _rows(await get("analyst", f"sales/{view}"))) == ["7", "8"]


async def test_a_mask_set_on_the_view_below_reaches_the_view_over_it(get, model, monkeypatch):  # noqa: F811
    monkeypatch.setattr(model.state, "masking_rules", {(VIEW, "analyst"): {"id": _NULL}})
    for view in ("customer", "top"):
        assert [i for i, _ in _rows(await get("analyst", f"sales/{view}"))] == ["0", "1"]
        assert (await get("analyst", f"sales/{view}/0")).status_code == 404


async def test_a_view_that_cannot_be_read_leaves_the_others_described(get, model, monkeypatch):  # noqa: F811
    from provisa.compiler.view_expand import NameNotBound, RefusedView

    sql = "SELECT id, gone AS customer_name FROM sales.nowhere"
    refused = RefusedView.of("sales.customer", sql, NameNotBound("no such table"))
    bodies = {**model.state.view_sql_map, "sales.customer": refused}
    monkeypatch.setattr(model.state, "view_sql_map", bodies)
    described = await get("analyst", "openapi.json")
    assert described.status_code == 200, described.text
    assert {"/sales/customer", "/sales/top", "/sales/people"} <= set(described.json()["paths"])
    answer = await get("analyst", "sales/customer")
    assert "cannot be read as it is defined" in answer.json()["errors"][0]["detail"], answer.text


def test_a_surface_is_judged_by_the_masks_of_the_model_it_was_built_for(model):  # noqa: F811
    """A request a rebuild overtakes: the model now in force masks no key, its surface's does."""
    from dataclasses import replace

    from provisa.api.governed_model import GovernedModel
    from provisa.api.jsonapi.resource_id import NullReads
    from provisa.api.role_surface import role_surface

    served = role_surface(model.state, "analyst")
    assert served is not None
    people = next(t for t in served.context.tables.values() if t.table_id == PEOPLE)
    built_for = GovernedModel(masking_rules={(PEOPLE, "analyst"): {"id": _NULL}})
    for governing, nulled in ((built_for, True), (None, False)):
        nulls = NullReads(model.state, replace(served, model=governing), "analyst")
        assert nulls.any_of(people, ["id"]) is nulled
