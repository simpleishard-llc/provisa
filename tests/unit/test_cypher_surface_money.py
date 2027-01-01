# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 222b9fef-39f0-4b8b-ba0e-ce1a649de4df
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2171: money in a Cypher answer, per client surface.

Cypher over HTTP is a JSON surface: a money RETURN column and a money property of a returned node
are JSON numbers, typed by registered column metadata (the statement's result shape, the label's
registered columns), never by the value. Bolt and Flight are not JSON surfaces; REQ-2171 states
no money encoding for them, so their tests record what they answer: REQ-1961's sized-numeric
string of exact digits for a Decimal money value.
"""

from __future__ import annotations

import json
from decimal import Decimal
from types import SimpleNamespace

import pytest


from provisa.executor.result import QueryResult
from provisa.gql.translator_types import GraphVarKind
from provisa.pgwire._pipeline import _Plan
from tests.helpers import stand_in_plan

# A node as an engine hands it back decoded (a map, not JSON text): its money a Decimal.
_NODE = {
    "id": "1",
    "label": "Order",
    "tableLabel": "Order",
    "properties": {"price": Decimal("12.34"), "total": 5.6, "name": "a"},
}
# The same node as JSON text (JSON_OBJECT), the form the engines hand back: money a JSON number.
_NODE_TEXT = '{"id": "1", "label": "Order", "tableLabel": "Order", "properties": {"price": 12.34}}'


def _label_map() -> SimpleNamespace:
    nm = SimpleNamespace(
        label="Order",
        table_id=7,
        physical_properties={"price": "price", "total": "total", "name": "name"},
    )
    via = SimpleNamespace(
        table_name="order_items", number_attributes=frozenset({"amount"}), attribute_types=()
    )
    return SimpleNamespace(
        nodes={"Order": nm}, relationships={"PLACED": SimpleNamespace(via=via)}, aliases={}
    )


def _plan(shape: list[tuple[str, str]] | None) -> _Plan:
    async def _shape() -> list[tuple[str, str]] | None:
        return shape

    return stand_in_plan(result_shape=None if shape is None else _shape)


async def _http_rows(result: QueryResult, plan: _Plan, graph_vars: dict) -> list:
    """The rows Cypher over HTTP writes for ``result``, as the client parses them."""
    from provisa.api.json_response import dumps
    from provisa.api.rest.cypher_router import PlannedRead, _answered_rows

    planned = PlannedRead(
        plan, graph_vars, [], False, _label_map(), None, frozenset({(7, "price")}), column_types={}
    )
    answered = await _answered_rows(result, planned, True, SimpleNamespace())
    assert isinstance(answered, tuple), answered
    return json.loads(dumps(answered[1]))


@pytest.mark.usefixtures("exact_decimals")
async def test_a_money_return_column_is_a_number_in_cypher_http():
    # REQ-2171: typed by the governed statement's result shape.
    result = QueryResult(
        rows=[(Decimal("12.34"), Decimal("5.60"))], column_names=["price", "amount"]
    )
    rows = await _http_rows(result, _plan([("price", "money"), ("amount", "numeric")]), {})
    assert rows == [{"price": 12.34, "amount": "5.60"}]


async def test_a_money_column_the_engine_types_money_is_a_number_in_cypher_http():
    # REQ-2171: no result shape; the engine's own column type names money.
    result = QueryResult(rows=[(Decimal("12.34"),)], column_names=["price"], column_types=["money"])
    rows = await _http_rows(result, _plan(None), {})
    assert rows == [{"price": 12.34}]


async def test_a_money_property_of_a_returned_node_is_a_number_in_cypher_http():
    # REQ-2171: typed by the label's registered column, not the value (total is not money).
    node = dict(_NODE, properties=dict(_NODE["properties"]))
    result = QueryResult(rows=[(node,)], column_names=["o"])
    rows = await _http_rows(result, _plan(None), {"o": GraphVarKind.NODE})
    assert rows[0]["o"]["properties"] == {"price": 12.34, "total": 5.6, "name": "a"}


async def test_a_money_property_of_a_node_as_json_text_is_a_number_in_cypher_http():
    # REQ-2171: a node the engine writes as JSON text carries money as a JSON number already.
    result = QueryResult(rows=[(_NODE_TEXT,)], column_names=["o"])
    rows = await _http_rows(result, _plan(None), {"o": GraphVarKind.NODE})
    assert rows[0]["o"]["properties"] == {"price": 12.34}


async def test_a_money_property_of_a_relationship_end_is_a_number_in_cypher_http():
    # REQ-2171: an edge's end nodes carry their properties; each is typed by its label.
    edge = {
        "identity": "r1",
        "type": "PLACED",
        "properties": {},
        "startNode": {"id": "c1", "label": "Customer", "tableLabel": "Customer", "properties": {}},
        "endNode": dict(_NODE, properties=dict(_NODE["properties"])),
    }
    result = QueryResult(rows=[(edge,)], column_names=["r"])
    rows = await _http_rows(result, _plan(None), {"r": GraphVarKind.EDGE})
    assert rows[0]["r"]["endNode"]["properties"]["price"] == 12.34


def test_bolt_sends_a_money_value_as_the_string_of_its_digits():
    # REQ-2171 states no Bolt encoding for money; REQ-1961 sends a Decimal as its exact digits.
    from provisa.bolt.packstream import pack, unpack
    from provisa.gql.assembler import assemble_rows, to_serializable

    raw = [{"price": Decimal("12.34"), "o": dict(_NODE, properties=dict(_NODE["properties"]))}]
    row = to_serializable(assemble_rows(raw, {"o": GraphVarKind.NODE})[0], keep_values=True)
    assert unpack(pack(row["price"])) == "12.34"
    assert unpack(pack(row["o"]["properties"]["price"])) == "12.34"


async def test_bolt_sends_the_same_money_digits_whichever_reads_it():
    """REQ-2320: the engine holds money as numeric(21,4) and its source's numeric has two decimals;
    a column that is no money keeps its own digits."""
    from provisa.executor.money_typing import money_digit_rows

    shape = _plan([("price", "money"), ("amount", "numeric(21,4)")]).result_shape
    held, read, finer = "-1234.5000", "-1234.50", "0.1250"
    result = QueryResult(
        rows=[(Decimal(d), Decimal(d)) for d in (held, read, finer)] + [(None, None)],
        column_names=["price", "amount"],
    )
    rows = await money_digit_rows(result, shape)
    assert [str(r["price"]) for r in rows] == ["-1234.50", "-1234.50", "0.125", "None"]
    assert [str(r["amount"]) for r in rows] == [held, read, finer, "None"]


def _flight_table(raw: list[dict], kinds: dict):
    """What Flight answers a Cypher read of ``raw`` with."""
    import pyarrow as pa

    from provisa.api.flight.cypher_stream import CypherStream

    names = list(raw[0])
    stream = CypherStream(
        QueryResult(rows=[tuple(r[n] for n in names) for r in raw], column_names=names),
        kinds,
        number=lambda rows: rows,
        whole_numbers=frozenset(),
        at_end=lambda _read: None,
    )
    return pa.Table.from_batches(list(stream), stream.schema)


def test_flight_answers_a_money_value_as_the_string_of_its_digits():
    # REQ-2171 states no Flight encoding for money; the Cypher stream writes a Decimal as its
    # exact digits (a utf8 column), and a node as its JSON text, its money the number the
    # engine's JSON held.
    raw = [{"price": Decimal("12.34"), "o": _NODE_TEXT}]
    table = _flight_table(raw, {"o": GraphVarKind.NODE})
    assert str(table.schema.field("price").type) == "string"
    assert table.column("price").to_pylist() == ["12.34"]
    node = json.loads(table.column("o").to_pylist()[0])
    assert node["properties"]["price"] == 12.34


def test_flight_serializes_a_decoded_map_node_holding_a_decimal():
    # REQ-1961: a node's sized-numeric property is the string of its exact digits, as at top level.
    node = {
        "id": "1",
        "label": "Order",
        "tableLabel": "Order",
        "properties": {"qty": Decimal("3.50")},
    }
    table = _flight_table([{"o": node}], {"o": GraphVarKind.NODE})
    value = json.loads(table.column("o").to_pylist()[0])
    assert value["properties"]["qty"] == "3.50"


def test_to_serializable_writes_a_graph_element_decimal_as_its_digits():
    from provisa.gql.assembler import Edge, Node, Path, to_serializable

    a = Node(id="1", label="A", table_label="A", properties={"qty": Decimal("3.50")})
    b = Node(id="2", label="B", table_label="B", properties={})
    e = Edge(id="e", type="T", start_node=a, end_node=b, properties={"w": Decimal("0.10")})
    s = to_serializable(e)
    assert s["properties"] == {"w": "0.10"}
    assert s["startNode"]["properties"] == {"qty": "3.50"}
    assert to_serializable(Path(nodes=[a], edges=[e]))["nodes"][0]["properties"] == {"qty": "3.50"}
    assert json.dumps(to_serializable(a))
    assert to_serializable(a, keep_values=True)["properties"]["qty"] == Decimal("3.50")


@pytest.mark.usefixtures("exact_decimals")
async def test_a_sized_numeric_property_of_a_decoded_map_node_is_its_digits_in_cypher_http():
    # REQ-1961: not money (not a registered money column), so the string of its exact digits.
    node = dict(_NODE, properties={"qty": Decimal("3.50")})
    result = QueryResult(rows=[(node,)], column_names=["o"])
    rows = await _http_rows(result, _plan(None), {"o": GraphVarKind.NODE})
    assert rows[0]["o"]["properties"] == {"qty": "3.50"}


async def test_a_money_attribute_of_a_relationship_is_a_number_in_cypher_http():
    # REQ-2171: a junction attribute declared a number is typed by its junction table, not the
    # value (qty is not).
    edge = {
        "identity": "r1",
        "type": "PLACED",
        "junctionTable": "order_items",
        "properties": {"amount": Decimal("9.99"), "qty": 3},
        "startNode": {"id": "c1", "label": "Customer", "tableLabel": "Customer", "properties": {}},
        "endNode": {"id": "1", "label": "Order", "tableLabel": "Order", "properties": {}},
    }
    result = QueryResult(rows=[(edge,)], column_names=["r"])
    rows = await _http_rows(result, _plan(None), {"r": GraphVarKind.EDGE})
    assert rows[0]["r"]["properties"] == {"amount": 9.99, "qty": 3}
