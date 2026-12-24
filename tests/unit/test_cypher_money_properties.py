# Copyright (c) 2026 Kenneth Stott
# Canary: 69108668-e35c-43fe-8fbc-1859a91155dd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A returned node or relationship holding a PostgreSQL money property is answered (REQ-778).

PostgreSQL writes money inside the JSON it builds as its text, in its own currency's format
(``$1,234.50``, ``1.234,50 €``). Money is a number type, and only the three texts JSON has no
number for are refused; no other text is read as a number."""

# Requirements: REQ-778, REQ-2171

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from provisa.executor.result import QueryResult
from provisa.gql.label_map import (
    CypherLabelMap,
    JunctionMapping,
    NodeMapping,
    RelationshipMapping,
)
from tests.unit.test_cypher_kept_plan import _Pipeline, _state
from tests.unit.test_http_cache_opt_in import _CYPHER_SURFACES

pytestmark = pytest.mark.asyncio

_MONEY = ["$1,234.50", "-$1,234.50", "($1.00)", "1.234,50 €", "£1,234.50", "￥1,235", "1 234,50 kr"]


def _label_map() -> CypherLabelMap:
    """``Order`` with a money ``price`` and a text ``name``, related to itself through a table
    whose ``paid`` is money."""
    columns = {c: c for c in ("id", "price", "name")}
    order = NodeMapping(
        label="Order",
        type_name="Order",
        domain_label=None,
        table_label="Order",
        table_id=1,
        source_id="pg",
        id_column="id",
        pk_columns=[],
        catalog_name="postgresql",
        schema_name="public",
        table_name="orders",
        properties=columns,
        physical_properties=columns,
    )
    via = JunctionMapping(
        catalog_name="postgresql",
        schema_name="public",
        table_name="refunds",
        type_name="Refunds",
        source_columns=("order_id",),
        target_columns=("refunded_id",),
        source_types=(("integer", "integer"),),
        target_types=(("integer", "integer"),),
        attributes={"paid": "paid", "note": "note"},
        attribute_types=(("paid", "money"), ("note", "text")),
        label_source="table",
    )
    refunds = RelationshipMapping(
        rel_type="REFUNDS",
        source_label="Order",
        target_label="Order",
        join_source_column="id",
        join_target_column="id",
        field_name="refunds",
        via=via,
    )
    return CypherLabelMap(
        nodes={"Order": order},
        relationships={"REFUNDS": refunds},
        aliases={"REFUNDS": [refunds]},
    )


def _node(ident: int, **properties: object) -> dict:
    return {
        "id": f"Order|{ident}",
        "label": "Order",
        "tableLabel": "Order",
        "properties": properties,
    }


def _relationship(**properties: object) -> dict:
    return {
        "identity": "r1",
        "type": "REFUNDS",
        "junctionTable": "refunds",
        "properties": properties,
        "startNode": _node(1),
        "endNode": _node(2),
    }


async def _answered(monkeypatch, surface: str, query: str, column: str, held: dict):
    """The answer of ``surface`` to ``query``, whose source gave ``held`` as its JSON text."""
    from tests.unit.graph_session_double import empty_graph_sessions

    empty_graph_sessions(monkeypatch)
    state = _state()
    state.contexts["analyst"].column_types.update({(1, "price"): "money", (1, "name"): "text"})
    pipe = _Pipeline(monkeypatch, state)
    monkeypatch.setattr("provisa.pgwire.governed_plan.role_governance", MagicMock())
    monkeypatch.setattr("provisa.compiler.sql_validator.validate_sql", MagicMock(return_value=[]))
    monkeypatch.setattr(CypherLabelMap, "from_schema", lambda *_a, **_k: _label_map())
    pipe.terminal.return_value = QueryResult(
        rows=[(json.dumps(held, ensure_ascii=False),)], column_names=[column]
    )
    answer = await _CYPHER_SURFACES[surface](query, {})
    return answer.status_code, json.loads(bytes(answer.body))


def _properties(surface: str, body: dict, column: str) -> dict:
    value = body["rows"][0][column] if surface == "data_cypher" else body["data"]["values"][0][0]
    return value["properties"]


@pytest.mark.parametrize("surface", list(_CYPHER_SURFACES))
@pytest.mark.parametrize("money", _MONEY)
async def test_a_node_with_a_money_property_is_answered(monkeypatch, surface, money):
    status, body = await _answered(
        monkeypatch, surface, "MATCH (o:Order) RETURN o", "o", _node(1, price=money, name="NaN")
    )
    assert status == 200, body
    assert _properties(surface, body, "o") == {"price": money, "name": "NaN"}


@pytest.mark.parametrize("surface", list(_CYPHER_SURFACES))
@pytest.mark.parametrize("money", _MONEY)
async def test_a_relationship_with_a_money_property_is_answered(monkeypatch, surface, money):
    status, body = await _answered(
        monkeypatch,
        surface,
        "MATCH (:Order)-[r:REFUNDS]->(:Order) RETURN r",
        "r",
        _relationship(paid=money, note="Infinity"),
    )
    assert status == 200, body
    assert _properties(surface, body, "r") == {"paid": money, "note": "Infinity"}


@pytest.mark.parametrize("surface", list(_CYPHER_SURFACES))
@pytest.mark.parametrize("said", ["NaN", "Infinity", "-Infinity"])
async def test_a_number_property_json_cannot_carry_is_still_refused(monkeypatch, surface, said):
    status, body = await _answered(
        monkeypatch, surface, "MATCH (o:Order) RETURN o", "o", _node(1, price=said)
    )
    assert status == 400, body
    assert f"o is {said}" in json.dumps(body)


async def test_the_neo4j_query_api_answers_a_failure_of_its_number_check(monkeypatch):
    """In its own error format, as any other failure to assemble the answer."""

    def broken(*_args: object) -> None:
        raise RuntimeError("no such column")

    monkeypatch.setattr("provisa.gql.assembler.non_finite", broken)
    status, body = await _answered(
        monkeypatch, "neo4j", "MATCH (o:Order) RETURN o", "o", _node(1, price="$1.00")
    )
    assert status == 400
    assert body["errors"][0] == {
        "message": "Assembly failed: no such column",
        "code": "Neo.ClientError.Statement.DatabaseError",
    }
