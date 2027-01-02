# Copyright (c) 2026 Kenneth Stott
# Canary: 5c1e8a37-9d42-4f6b-8e05-b73a2d9c6f14
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2180 (amended 2026-11-14, THE ASK ROW IS THE OWNER'S LIST): a product's questions are written
by its owner on the product, each with an optional saved query, and read by whoever reads the
product. A save of the product's other fields keeps them, and a configuration carries them."""

# Requirements: REQ-2180

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import insert

from provisa.api.admin import data_product_offers_router as router
from provisa.api.errors import ApiError
from provisa.core import config_stamp
from provisa.core.config_loader import apply_config, parse_config_dict
from provisa.core.database import Database
from provisa.core.models import DataProduct, ProductQuestion
from provisa.core.repositories import data_product as products
from provisa.core.schema_org import domains, metadata
from provisa.core.store_config import store_model

pytestmark = pytest.mark.asyncio

_REVENUE = {"question": "What is revenue by region?", "query": "SELECT region FROM sales.orders"}
_CHURN = {"question": "Who is about to leave?", "query": None}


@pytest.fixture
async def db(control_plane) -> Database:
    plane = control_plane.org()
    async with plane.acquire() as conn:
        await conn.execute_core(
            insert(metadata.tables["sources"]).values(id="__derived__", type="postgresql")
        )
        await conn.execute_core(insert(domains).values(id="sales"))
        await products.upsert(conn, DataProduct(id="core", domain_id="sales", name="Core"))
    return plane


@pytest.fixture
async def client(db, monkeypatch):
    """The router over the store; ``granted`` holds the rights the caller has."""
    granted = {"data_product_read", "data_product_rw"}

    def require(_request: Any, right: str, *_domains: Any) -> None:
        if right not in granted:
            raise ApiError(403, "auth.capability_required", f"{right} is required")

    monkeypatch.setattr(router, "_state", lambda: SimpleNamespace(model_db=db))
    monkeypatch.setattr(router, "require_capability_request", require)
    monkeypatch.setattr(router, "require_right_in_domains_request", require)
    monkeypatch.setattr(router, "require_active_org_id", lambda *_a: None)
    app = FastAPI()
    app.include_router(router.router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield SimpleNamespace(http=c, granted=granted)


_PATH = "/admin/data-products/core/questions"


async def _held(db: Database) -> list[dict]:
    async with db.acquire() as conn:
        product = await products.get(conn, "core")
    assert product is not None
    return product["questions"]


# -- the owner writes the list, a reader reads it --------------------------------------------------


async def test_a_product_starts_with_no_question(client):
    resp = await client.http.get(_PATH)
    assert (resp.status_code, resp.json()) == (200, {"questions": []})


async def test_the_owners_questions_are_read_in_the_order_written(client):
    saved = await client.http.put(_PATH, json={"questions": [_REVENUE, _CHURN]})
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"questions": [_REVENUE, _CHURN]}
    client.granted.discard("data_product_rw")
    assert (await client.http.get(_PATH)).json() == {"questions": [_REVENUE, _CHURN]}


async def test_a_save_replaces_the_list(client):
    await client.http.put(_PATH, json={"questions": [_REVENUE, _CHURN]})
    await client.http.put(_PATH, json={"questions": [_CHURN]})
    assert (await client.http.get(_PATH)).json() == {"questions": [_CHURN]}


async def test_who_may_not_edit_the_product_writes_no_question(client, db):
    client.granted.discard("data_product_rw")
    resp = await client.http.put(_PATH, json={"questions": [_REVENUE]})
    assert resp.status_code == 403
    assert await _held(db) == []


async def test_who_may_not_read_products_reads_no_question(client):
    client.granted.clear()
    assert (await client.http.get(_PATH)).status_code == 403


async def test_a_product_that_is_not_there_is_named(client):
    for resp in (
        await client.http.get("/admin/data-products/ghost/questions"),
        await client.http.put("/admin/data-products/ghost/questions", json={"questions": []}),
    ):
        assert resp.status_code == 404
        assert "'ghost'" in resp.json()["detail"]


async def test_a_question_has_words_and_an_empty_query_is_none():
    assert ProductQuestion(question=" Why? ", query="  ").model_dump() == {
        "question": "Why?",
        "query": None,
    }
    with pytest.raises(ValidationError):
        ProductQuestion(question="   ")


async def test_a_row_rule_on_products_holds_the_write(db, monkeypatch):  # REQ-2188
    from provisa.core import model_row_rules
    from provisa.core.request_context import current_acting_role

    monkeypatch.setattr(
        model_row_rules,
        "_provider",
        lambda role, table, right: (
            model_row_rules.ModelRule(predicate="id = 'someone_elses'")
            if (table, right) == ("data_products", "U")
            else None
        ),
    )
    token = current_acting_role.set("sales_team")
    try:
        async with db.acquire() as conn:
            with pytest.raises(model_row_rules.ModelRowRefused, match="data_products"):
                await products.set_questions(conn, "core", [ProductQuestion(**_REVENUE)])
    finally:
        current_acting_role.reset(token)
    assert await _held(db) == []


# -- everything else that writes a product keeps them ----------------------------------------------


async def test_a_save_of_the_products_fields_keeps_its_questions(client, db):
    await client.http.put(_PATH, json={"questions": [_REVENUE]})
    async with db.acquire() as conn:
        # As the product form, the MCP tool and the dbt registration save: no questions given.
        await products.upsert(conn, DataProduct(id="core", domain_id="sales", name="Renamed"))
        stored = await products.get(conn, "core")
    assert stored is not None
    assert (stored["name"], stored["questions"]) == ("Renamed", [_REVENUE])


async def test_a_question_saved_rebuilds_no_model():
    assert "questions" in config_stamp.NOT_READ_BY_THE_BUILD["data_products"]


# -- a configuration carries them ------------------------------------------------------------------


def _config(**product: Any) -> Any:
    return parse_config_dict(
        {
            "sources": [],
            "domains": [{"id": "sales"}],
            "roles": [],
            "tables": [],
            "relationships": [],
            "data_products": [{"id": "core", "domain_id": "sales", "name": "Core", **product}],
        }
    )


async def _written_out(db: Database) -> dict:
    async with db.acquire() as conn:
        (product,) = (await store_model(conn))["data_products"]
    return product


async def test_a_configuration_round_trips_the_questions(db):
    declared = [_REVENUE, {"question": _CHURN["question"]}]
    async with db.acquire() as conn:
        await apply_config(_config(questions=declared), conn)
    assert await _held(db) == [_REVENUE, _CHURN]
    assert (await _written_out(db))["questions"] == declared


async def test_a_configuration_naming_none_keeps_those_held_and_an_empty_list_clears_them(db):
    async with db.acquire() as conn:
        await apply_config(_config(questions=[_REVENUE]), conn)
        await apply_config(_config(), conn)
    assert await _held(db) == [_REVENUE]
    async with db.acquire() as conn:
        await apply_config(_config(questions=[]), conn)
    assert await _held(db) == []
    assert "questions" not in await _written_out(db)
