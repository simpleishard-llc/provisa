# Copyright (c) 2026 Kenneth Stott
# Canary: c1f84d20-96b3-4e57-8d1a-0b7e3f529a6c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Cypher a graph is exported to Neo4j with (REQ-713 to REQ-716): each relationship by its own
identity and with its properties, each value as the Neo4j type it is, what Neo4j has no type for
named, and one builder for the script and the direct export."""

# Requirements: REQ-713, REQ-714, REQ-715, REQ-716

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from provisa.api.rest import graph_tools_router
from provisa.api.rest.neo4j_statements import (
    ExportedEdge,
    ExportedNode,
    KeptAsText,
    ModelTypes,
    Statements,
    literal,
    statements,
)

_SHOP = ExportedNode(id=1, label="Trade:Shops", tableLabel="Shops", properties={"name": "Ann"})
_GOOD = ExportedNode(id=2, label="Trade:Goods", tableLabel="Goods")
_TYPES = ModelTypes(
    nodes={"Trade:Shops": {"opened": "date", "days": "date[]"}},
    edges={("SOLD", "Trade:Shops", "Trade:Goods"): {"on": "date"}},
)


def _sold(ident: int | str, **properties) -> ExportedEdge:
    return ExportedEdge(
        id=ident,
        start=1,
        end=2,
        type="SOLD",
        startNodeLabel="Shops",
        endNodeLabel="Goods",
        startLabel="Trade:Shops",
        endLabel="Trade:Goods",
        properties=properties,
    )


def _of(*nodes: ExportedNode, edges: tuple[ExportedEdge, ...] = ()) -> Statements:
    return statements(nodes, edges, _TYPES)


def test_a_relationship_is_written_by_its_own_identity_with_its_properties():
    ends = "MATCH (a:`Shops` {_provisa_id: 1}), (b:`Goods` {_provisa_id: 2})"
    assert _of(edges=(_sold(7, qty=3, on="2024-02-01"), _sold(8, qty=5))).edges == [
        f"{ends} MERGE (a)-[r:`SOLD` {{_provisa_id: 7}}]->(b) "
        'SET r += {qty: 3, on: date("2024-02-01")}',
        f"{ends} MERGE (a)-[r:`SOLD` {{_provisa_id: 8}}]->(b) SET r += {{qty: 5}}",
    ]


def test_a_relationship_with_no_property_sets_none():
    assert _of(edges=(_sold(-7),)).edges[0].endswith("[r:`SOLD` {_provisa_id: -7}]->(b)")


def test_a_relationship_with_no_identity_is_refused():
    with pytest.raises(ValidationError, match="id"):
        ExportedEdge.model_validate({"start": 1, "end": 2, "type": "SOLD"})


def test_a_node_is_written_by_its_identity_under_its_table_and_domain():
    assert _of(_SHOP).nodes == ['MERGE (n:`Shops`:`Trade` {_provisa_id: 1}) SET n += {name: "Ann"}']


def test_an_end_with_no_table_label_is_matched_by_its_labels_table():
    edge = _sold(7).model_copy(update={"startNodeLabel": "", "endNodeLabel": ""})
    assert _of(edges=(edge,)) == _of(edges=(_sold(7),))


def test_a_node_with_no_label_is_written_and_matched_with_none():
    """A graph session may hold one (CREATE ())."""
    edge = ExportedEdge(id=9, start=-1, end=-2, type="T")
    written = statements([ExportedNode(id=-1)], [edge], ModelTypes())
    assert written.data == [
        "MERGE (n {_provisa_id: -1})",
        "MATCH (a {_provisa_id: -1}), (b {_provisa_id: -2}) "
        "MERGE (a)-[r:`T` {_provisa_id: 9}]->(b)",
    ]
    assert written.indexes == []


def test_names_are_quoted_as_cypher_quotes_them():
    node = ExportedNode(id=1, label="a`b", properties={"plain": 1, "two words": 2, "c`d": 3})
    assert _of(node).nodes == [
        "MERGE (n:`a``b` {_provisa_id: 1}) SET n += {plain: 1, `two words`: 2, `c``d`: 3}"
    ]


@pytest.mark.parametrize(
    ("value", "data_type", "text"),
    [
        (None, None, "null"),
        (True, None, "true"),
        (42, None, "42"),
        (3.14, None, "3.14"),
        # Cypher's exponent has no plus sign.
        (1e300, None, "1e300"),
        ('say "hi"\n', None, r'"say \"hi\"\n"'),
        ("C:\\users", None, r'("C:\\" + "users")'),
        # A browser writes a float with no fraction as a whole number.
        (4, "double precision", "4.0"),
        (10**20, "double", "1e20"),
        ("NaN", "float8", 'toFloat("NaN")'),
        ("2024-01-15", "date", 'date("2024-01-15")'),
        ("2024-01-15", "varchar", '"2024-01-15"'),
        ("2024-01-15", None, '"2024-01-15"'),
        ("0044-03-15 BC", "date", 'date("-0043-03-15")'),
        ("10000-01-01", "date", 'date("+10000-01-01")'),
        ("08:30", "time", 'localtime("08:30")'),
        ("08:30:01.5+02:00", "time with time zone", 'time("08:30:01.5+02:00")'),
        ("2024-01-15T08:30", "timestamp(3)", 'localdatetime("2024-01-15T08:30")'),
        ("2024-01-15 08:30:00", "timestamp", 'localdatetime("2024-01-15T08:30:00")'),
        ("2024-01-15T08:30Z", "timestamptz", 'datetime("2024-01-15T08:30Z")'),
        ("P1Y2M", "interval", 'duration("P1Y2M")'),
        # As the engine spells one within a node's properties.
        ("01:30:00", "interval", 'duration("PT1H30M")'),
        ("1 year 2 mons -3 days 00:00:01.5", "interval", 'duration("P1Y2M-3DT1.5S")'),
        ({"srid": 7203, "x": 1, "y": 2.5}, None, "point({srid: 7203, x: 1.0, y: 2.5})"),
        (["a", "b"], None, '["a", "b"]'),
        ([], None, "[]"),
        ([1, 2.5], None, "[1.0, 2.5]"),
        ([1, 2], "double[]", "[1.0, 2.0]"),
        (["2024-01-15"], "date[]", '[date("2024-01-15")]'),
        (["2024-01-15"], "list<date>", '[date("2024-01-15")]'),
    ],
)
def test_a_value_is_written_as_the_type_neo4j_has_for_it(value, data_type, text):
    held = literal(value, data_type)
    assert (held.text, held.kept) == (text, None)


@pytest.mark.parametrize(
    ("value", "data_type", "text", "reason"),
    [
        ({"a": 1}, "jsonb", r'"{\"a\": 1}"', "a map"),
        ({"srid": 7203, "x": 1}, None, r'"{\"srid\": 7203, \"x\": 1}"', "a map"),
        ([[1]], None, '"[[1]]"', "a list of lists"),
        ([{}], None, '"[{}]"', "a list of maps"),
        ([1, None], None, '"[1, null]"', "a list with a null in it"),
        ([1, "a"], None, r'"[1, \"a\"]"', "a list of more than one type"),
        ([2**60, 0.5], None, f'"[{2**60}, 0.5]"', "a list of more than one type"),
        (2**63, None, f'"{2**63}"', "a whole number past 64 bits"),
        ("12.50", "numeric(10,2)", '"12.50"', "a decimal's exact digits"),
        ("infinity", "timestamptz", '"infinity"', "no datetime Neo4j can hold"),
        ("2024-02-30", "date", '"2024-02-30"', "no date Neo4j can hold"),
        ("a while", "interval", '"a while"', "no duration Neo4j can hold"),
    ],
)
def test_a_value_neo4j_has_no_type_for_is_its_text_and_says_why(value, data_type, text, reason):
    held = literal(value, data_type)
    assert (held.text, held.kept) == (text, reason)


def test_what_is_kept_as_text_is_named_once_for_each_property():
    nodes = [ExportedNode(id=i, label="Trade:Shops", properties={"d": {"a": i}}) for i in (1, 2)]
    written = _of(*nodes, edges=(_sold(7, m=[[1]]),))
    assert written.kept == [
        KeptAsText("Trade:Shops", "d", "a map"),
        KeptAsText("SOLD", "m", "a list of lists"),
    ]


def test_the_script_is_the_statements_in_order_and_says_what_it_keeps_as_text():
    shop = _SHOP.model_copy(update={"properties": {"a\nb": {"k": 1}}})
    written = _of(shop, _GOOD, edges=(_sold(7, qty=3),))
    script = written.script()
    # Without its comments and blank lines, the statements and nothing else.
    run = "\n".join(x for x in script.split("\n") if x and not x.startswith("//"))
    assert run == "\n".join(f"{s};" for s in [*written.indexes, *written.data])
    # A name's line end is escaped, so it stays in its comment.
    assert '//   "Trade:Shops.a\\nb": a map' in script.splitlines()


def test_a_script_that_keeps_nothing_as_text_says_nothing_of_it():
    assert _of(_SHOP).script().splitlines()[2:] == ["// Nodes", f"{_of(_SHOP).nodes[0]};"]


def _node(label: str, table: str, **types: str) -> SimpleNamespace:
    return SimpleNamespace(label=label, table_label=table, property_types=tuple(types.items()))


def test_the_types_are_the_models_by_label_and_by_a_table_label_one_node_has():
    via = SimpleNamespace(attribute_types=(("on", "date"),))
    label_map = SimpleNamespace(
        nodes={
            "s": _node("Trade:Shops", "Shops", opened="date"),
            "g": _node("Trade:Goods", "Goods", made="date"),
            "h": _node("Home:Goods", "Goods", made="varchar"),
        },
        nodes_by_table={"Shops": ["s"], "Goods": ["g", "h"]},
        relationships={
            "r": SimpleNamespace(rel_type="SOLD", source_label="s", target_label="g", via=via),
            "f": SimpleNamespace(rel_type="MADE", source_label="g", target_label="s", via=None),
        },
    )
    types = ModelTypes.of(label_map)
    assert types.of_node(ExportedNode(id=1, tableLabel="Shops")) == {"opened": "date"}
    assert types.of_node(ExportedNode(id=1, label="Home:Goods")) == {"made": "varchar"}
    assert types.of_node(ExportedNode(id=1, tableLabel="Goods")) == {}
    assert types.of_edge(_sold(7)) == {"on": "date"}
    assert types.of_edge(_sold(7).model_copy(update={"type": "MADE"})) == {}


async def test_the_script_and_the_export_are_one_builders_statements(monkeypatch):
    """Both routes, given one graph: what the script holds is what the server is sent."""
    sent: list[str] = []

    class _Client:
        def __init__(self, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def post(self, _url, *, json, headers, timeout):
            sent.extend(s["statement"] for s in json["statements"])
            return SimpleNamespace(status_code=200, json=lambda: {"errors": [], "results": []})

    async def types(_request):
        return _TYPES

    monkeypatch.setattr("httpx.AsyncClient", _Client)
    monkeypatch.setattr(graph_tools_router, "_model_types", types)
    shop = _SHOP.model_copy(update={"properties": {"opened": "2020-01-01", "d": {"a": 1}}})
    graph = {"nodes": [shop, _GOOD], "edges": [_sold(7, qty=3)]}
    request = SimpleNamespace(state=SimpleNamespace())
    exported = await graph_tools_router.neo4j_export(
        request,  # pyright: ignore[reportArgumentType]
        graph_tools_router.Neo4jExportRequest(url="http://n", username="u", password="p", **graph),
    )
    scripted = await graph_tools_router.neo4j_export_script(
        request,  # pyright: ignore[reportArgumentType]
        graph_tools_router.Neo4jGraph(**graph),
    )
    kept = [{"on": "Trade:Shops", "property": "d", "reason": "a map"}]
    assert json.loads(bytes(exported.body)) == {"imported": 3, "errors": [], "kept_as_text": kept}
    answer = json.loads(bytes(scripted.body))
    assert answer["kept_as_text"] == kept
    assert [line for line in answer["script"].splitlines() if line and line[:2] != "//"] == [
        f"{s};" for s in sent
    ]
    assert 'opened: date("2020-01-01")' in answer["script"]


async def test_a_role_with_no_model_is_refused(monkeypatch):
    monkeypatch.setattr("provisa.api.app.state.contexts", {})
    request = SimpleNamespace(state=SimpleNamespace(role="nobody"))
    answer = await graph_tools_router.neo4j_export_script(
        request,  # pyright: ignore[reportArgumentType]
        graph_tools_router.Neo4jGraph(nodes=[], edges=[]),
    )
    assert answer.status_code == 503
