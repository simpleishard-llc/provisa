# Copyright (c) 2026 Kenneth Stott
# Canary: 5e0b7a36-2c9d-4f18-a6e4-91d3c8f7b052
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A relationship a person declares on a column not registered on its table is refused by name when
saved, and stores nothing (REQ-2400, amended 2026-12-11): a read of a table serves its registered
columns alone, so every query that followed it would fail. ``save_relationship`` is the one save
behind the Relationships page, the admin GraphQL mutations, a carried-out request, and the system
command SQL, Cypher and MCP call; an accepted discovery proposal is the REST save beside it."""

# Requirements: REQ-2400

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import delete, insert, select

from provisa.api.admin import discovery as discovery_api
from provisa.api.admin import schema_mutation
from provisa.api.admin.types import RelationshipInput, RelationshipParameterInput
from provisa.api.errors import ApiError
from provisa.core.database import Database
from provisa.core.schema_org import (
    domains,
    registered_tables,
    relationship_candidates,
    relationships,
    sources,
    table_columns,
)
from provisa.discovery import candidates
from provisa.discovery.analyzer import RelationshipCandidate
from provisa.entitlements.owners import Changer

_CODE = "schema.relationship_column_not_registered"
#: orders has a product_id at its source that its registration leaves out.
_REGISTERED = {
    "orders": ("id", "customer_id"),
    "customers": ("id", "region"),
    "order_tags": ("order_id", "tag_id"),
}


@pytest.fixture
async def plane(control_plane, monkeypatch: pytest.MonkeyPatch) -> Database:
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="shop-db", type="postgresql"))
        await conn.execute_core(insert(domains).values(id="shop"))
        for table_id, (table, columns) in enumerate(_REGISTERED.items(), 1):
            await conn.execute_core(
                insert(registered_tables).values(
                    id=table_id,
                    source_id="shop-db",
                    domain_id="shop",
                    schema_name="public",
                    table_name=table,
                )
            )
            for column in columns:
                await conn.execute_core(
                    insert(table_columns).values(
                        table_id=table_id,
                        domain_id="shop",
                        column_name=column,
                        data_type="integer",
                    )
                )

    async def _pool() -> Database:
        return db

    async def _no_rebuild() -> None:
        return None

    monkeypatch.setattr(schema_mutation, "_get_pool", _pool)
    monkeypatch.setattr(schema_mutation, "_rebuild_schemas", _no_rebuild)
    return db


async def _save(*, creating: bool = True, **fields: Any) -> Any:
    base: dict[str, Any] = {
        "id": "orders-customer",
        "source_table_id": "orders",
        "target_table_id": "customers",
        "source_column": "customer_id",
        "target_column": "id",
        "cardinality": "many-to-one",
    }
    return await schema_mutation.save_relationship(
        RelationshipInput(**{**base, **fields}),
        set_by=None,
        changer=Changer(None, org_admin=True),
        needs_review=False,
        creating=creating,
    )


async def _stored(db: Database) -> list[tuple]:
    async with db.acquire() as conn:
        rows = await conn.execute_core(
            select(relationships.c.id, relationships.c.source_column, relationships.c.target_column)
        )
        return [tuple(r) for r in rows.fetchall()]


_JUNCTION = {
    "cardinality": "one-to-many",
    "source_column": "id",
    "via_table": "order_tags",
    "via_source_column": "order_id",
    "via_target_column": "tag_id",
    "via_label_source": "table",
}


@pytest.mark.parametrize(
    ("fields", "table", "columns"),
    [
        ({"source_column": "product_id"}, "orders", "product_id"),
        ({"target_column": "code"}, "customers", "code"),
        (
            {"source_column": "customer_id, branch, store", "target_column": "id, region, id"},
            "orders",
            "branch, store",
        ),
        (
            {"parameters": [RelationshipParameterInput(parameter="q", source_column="note")]},
            "orders",
            "note",
        ),
        ({**_JUNCTION, "via_target_column": "label_id"}, "order_tags", "label_id"),
        (
            {**_JUNCTION, "via_type_column": "kind", "via_type_value": "gift"},
            "order_tags",
            "kind",
        ),
    ],
    ids=["source", "target", "composite", "parameter", "junction-key", "junction-type"],
)
async def test_a_column_not_registered_is_refused_by_name_and_nothing_is_stored(
    plane: Database, fields: dict[str, Any], table: str, columns: str
) -> None:
    result = await _save(**fields)
    assert (result.success, result.code, result.params) == (
        False,
        _CODE,
        {"relationship": "orders-customer", "table": table, "columns": columns},
    )
    for named in ("orders-customer", table, *columns.split(", ")):
        assert repr(named) in result.message
    assert await _stored(plane) == []


@pytest.mark.parametrize("fields", [{}, _JUNCTION], ids=["key", "junction"])
async def test_a_relationship_on_registered_columns_is_saved(
    plane: Database, fields: dict[str, Any]
) -> None:
    result = await _save(**fields)
    assert result.success, result.message
    assert [r[0] for r in await _stored(plane)] == ["orders-customer"]


async def test_an_update_onto_a_column_not_registered_leaves_the_relationship_as_it_was(
    plane: Database,
) -> None:
    assert (await _save()).success
    result = await _save(creating=False, source_column="product_id")
    assert (result.success, result.code) == (False, _CODE)
    assert await _stored(plane) == [("orders-customer", "customer_id", "id")]


async def test_accepting_a_suggestion_on_a_column_not_registered_is_refused_and_left_undecided(
    plane: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The suggestion was made while the column was registered; its table has since dropped it."""
    monkeypatch.setattr(discovery_api, "state", SimpleNamespace(model_db=plane))
    request = cast(Any, SimpleNamespace(headers={}, state=SimpleNamespace(identity=None)))
    async with plane.acquire() as conn:
        (candidate_id,) = await candidates.store_candidates(
            conn,
            [
                RelationshipCandidate(
                    source_table_id=1,
                    source_column="customer_id",
                    target_table_id=2,
                    target_column="id",
                    cardinality="many-to-one",
                    confidence=0.9,
                    reasoning="same customers",
                )
            ],
            "run:1",
        )
        await conn.execute_core(
            delete(table_columns).where(table_columns.c.column_name == "customer_id")
        )

    with pytest.raises(ApiError) as refused:
        await discovery_api.accept_candidate(
            request, candidate_id, discovery_api.AcceptRequest(name="orders-customer")
        )

    assert (refused.value.status_code, refused.value.code, refused.value.params) == (
        409,
        _CODE,
        {"relationship": "orders-customer", "table": "orders", "columns": "customer_id"},
    )
    assert await _stored(plane) == []
    async with plane.acquire() as conn:
        status = (await conn.execute_core(select(relationship_candidates.c.status))).scalar_one()
    assert status == "suggested"
