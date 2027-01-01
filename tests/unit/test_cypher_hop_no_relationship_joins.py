# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0e8c1d-7a34-4c69-9f52-3d1e6ab7f408
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A hop between two nodes the statement holds, of a type that joins other tables than theirs
(REQ-345): there is no such relationship, so an OPTIONAL MATCH binds null and keeps the row, and a
MATCH matches nothing. The type's keys are never compared on tables that have none of them: the
engine refused `(b)-[:MENTIONS]-(i)`, a pet and an inquiry, for a column the pets do not have."""

# Requirements: REQ-345

from __future__ import annotations

import pytest

from provisa.cypher.parser import parse_cypher
from provisa.gql.label_map import JunctionMapping, RelationshipMapping
from provisa.gql.translator import cypher_to_sql
from tests.unit.ephemeral_harness import Session

pytestmark = pytest.mark.unit

_MODEL = {
    "Golden": (
        {"id": "integer", "hub_key": "text", "name": "text"},
        "(1, 'k1', 'g1'), (2, 'k2', 'g2')",
    ),
    "Pets": (
        {"id": "integer", "golden_id": "integer", "name": "text"},
        "(1, 1, 'p1'), (2, 2, 'p2')",
    ),
    "Inq": (
        {"id": "integer", "pet_id": "integer", "names_key": "text", "name": "text"},
        "(1, 1, 'k2', 'i1'), (2, 1, 'k1', 'i2')",
    ),
    "Links": (
        {"id": "integer", "inq_id": "integer", "hub_key": "text"},
        "(1, 1, 'k2'), (2, 2, 'k1')",
    ),
}
_JUNCTION = JunctionMapping(
    catalog_name="memory",
    schema_name="s",
    table_name="links",
    type_name="Links",
    source_columns=("inq_id",),
    target_columns=("hub_key",),
    source_types=(("integer", "integer"),),
    target_types=(("text", "text"),),
)
_OWN = [
    RelationshipMapping("HAS_PET", "Golden", "Pets", "id", "golden_id", "pets"),
    RelationshipMapping("HAS_INQUIRY", "Pets", "Inq", "id", "pet_id", "inquiries"),
]
_KEYED = [
    RelationshipMapping("MENTIONS", "Inq", "Golden", "names_key", "hub_key", "mentions"),
    RelationshipMapping("MENTIONED_IN", "Golden", "Inq", "hub_key", "names_key", "mentioned"),
]
_LINKED = [RelationshipMapping("MENTIONS", "Inq", "Golden", "id", "hub_key", "m", via=_JUNCTION)]


@pytest.fixture(params=[_KEYED, _LINKED], ids=["keyed", "junction"])
def graph(request, monkeypatch) -> Session:
    return Session(monkeypatch, _MODEL, relationships=[*_OWN, *request.param])


def _rows(graph: Session, query: str) -> list[tuple]:
    return sorted((tuple(r.values()) for r in graph.run(query)), key=repr)


_PETS = "MATCH (a:Golden)-[:HAS_PET]->(b:Pets) "
_ALL = _PETS + "OPTIONAL MATCH (b)-[:HAS_INQUIRY]-(i:Inq) "
_KEPT = [("p1", "i1", None), ("p1", "i2", None), ("p2", None, None)]


@pytest.mark.parametrize("hop", ["-[r:MENTIONS]-", "-[r:MENTIONS]->", "<-[r:MENTIONS]-"])
def test_an_optional_match_binds_null_and_keeps_the_row(graph, hop):
    query = f"{_ALL} OPTIONAL MATCH (b){hop}(i) RETURN b.name, i.name, r"
    assert _rows(graph, query) == _KEPT


def test_its_where_keeps_the_row(graph):
    query = (
        f"{_ALL} OPTIONAL MATCH (b)-[r:MENTIONS]-(i) WHERE i.name = 'i1' RETURN b.name, i.name, r"
    )
    assert _rows(graph, query) == _KEPT


def test_no_sql_is_written_for_it(graph):
    # 2026-12-26: "if its impossible I would think you would not emit the sql for that fragment"
    def sql(query: str) -> str:
        return cypher_to_sql(parse_cypher(query), graph.model, {})[0].sql()

    without = sql(f"{_ALL} RETURN b.name AS b, i.name AS i")
    held = sql(f"{_ALL} OPTIONAL MATCH (b)-[r:MENTIONS]-(i) RETURN b.name AS b, i.name AS i")
    assert held == without


def test_the_maintainers_query(graph):
    # 2026-12-26: "shouldn't the optional match have just not matched - why an error?"
    query = (
        f"{_ALL} OPTIONAL MATCH (a)-[r1:MENTIONS]-(m) OPTIONAL MATCH (m)-[r2:MENTIONS]-(b) "
        "OPTIONAL MATCH (b)-[r3:MENTIONS]-(i) RETURN b.name, i.name, m.name, r2, r3"
    )
    assert _rows(graph, query) == [
        ("p1", "i1", "i2", None, None),
        ("p1", "i2", "i2", None, None),
        ("p2", None, "i1", None, None),
    ]


def test_its_type_and_absence_read_as_null(graph):
    query = f"{_ALL} OPTIONAL MATCH (b)-[r:MENTIONS]-(i) RETURN i.name, type(r), r IS NULL"
    assert _rows(graph, query) == [("i1", None, True), ("i2", None, True), (None, None, True)]


def test_a_path_through_it_is_null(graph):
    query = f"{_PETS} OPTIONAL MATCH p = (a)-[:MENTIONS]-(b) RETURN b.name, p IS NULL, length(p), p"
    assert _rows(graph, query) == [("p1", True, None, None), ("p2", True, None, None)]
    query = f"{_PETS} OPTIONAL MATCH p = (a)-[:MENTIONS]-(b) RETURN nodes(p), relationships(p)"
    assert _rows(graph, query) == [(None, None), (None, None)]


def test_a_type_that_joins_them_reads_as_null_where_it_matched_none(graph):
    query = (
        f"{_ALL} OPTIONAL MATCH p = (a)-[r:MENTIONS]-(i) "
        "RETURN i.name, type(r), p IS NULL, length(p), p"
    )
    rows = {name: rest for name, *rest in _rows(graph, query)}
    assert rows["i1"] == [None, True, None, None]
    assert rows[None] == [None, True, None, None]
    assert rows["i2"][:3] == ["MENTIONS", False, 1]
    assert [n["properties"]["name"] for n in rows["i2"][3]["nodes"]] == ["g1", "i2"]


def test_a_path_that_matched_reads_as_itself(graph):
    query = (
        "MATCH p = (a:Golden)-[:HAS_PET]->(b:Pets)-[:HAS_INQUIRY]->(i:Inq) "
        "RETURN i.name, length(p), p IS NULL"
    )
    assert _rows(graph, query) == [("i1", 2, False), ("i2", 2, False)]


def test_the_two_parts_the_ui_writes_for_a_drop_of_inquiries(graph):
    pattern = "MATCH (a:Golden)-[r:HAS_PET]->(b:Pets) "
    end = " RETURN a.name, b.name, type(rInq) AS t, mInq.name AS i LIMIT 25"
    query = (
        f"{pattern} OPTIONAL MATCH (b)-[rInq:HAS_INQUIRY]-(mInq:Inq) {end} UNION ALL "
        f"{pattern} OPTIONAL MATCH (a)-[rInq:MENTIONS]-(mInq:Inq) {end}"
    )
    assert _rows(graph, query) == [
        ("g1", "p1", "HAS_INQUIRY", "i1"),
        ("g1", "p1", "HAS_INQUIRY", "i2"),
        ("g1", "p1", "MENTIONS", "i2"),
        ("g2", "p2", "MENTIONS", "i1"),
        ("g2", "p2", None, None),
    ]


def test_an_optional_pattern_it_ends_matches_whole_or_not_at_all(graph):
    query = (
        f"{_PETS} OPTIONAL MATCH (b)-[:HAS_INQUIRY]-(i:Inq)-[:HAS_PET]-(a) RETURN b.name, i.name"
    )
    assert _rows(graph, query) == [("p1", None), ("p2", None)]


def test_a_match_finds_nothing(graph):
    assert _rows(graph, f"{_PETS} MATCH (b)-[r:MENTIONS]-(a) RETURN b.name, r") == []
    assert _rows(graph, "MATCH (b:Pets)-[:MENTIONS]-(i:Inq) RETURN b.name, i.name") == []
    assert _rows(graph, "MATCH (b:Pets)-[:MENTIONS]-(:Inq) RETURN b.name") == []
    assert _rows(graph, f"{_PETS} MATCH (i:Inq)-[:MENTIONS]-(b) RETURN i.name") == []


def test_a_new_start_binds_nothing(graph):
    query = f"{_PETS} OPTIONAL MATCH (i:Inq)-[r:MENTIONS]-(b) RETURN b.name, i.name, r"
    assert _rows(graph, query) == [("p1", None, None), ("p2", None, None)]


def test_a_pattern_predicate_is_false(graph):
    assert _rows(graph, f"{_PETS} WHERE (a)-[:MENTIONS]-(b) RETURN b.name") == []
    kept = _rows(graph, f"{_PETS} WHERE NOT EXISTS {{ (a)-[:MENTIONS]-(b) }} RETURN b.name")
    assert kept == [("p1",), ("p2",)]


def test_types_none_of_which_joins_them_match_nothing(monkeypatch):
    graph = Session(monkeypatch, _MODEL, relationships=[*_OWN, *_KEYED])
    query = f"{_ALL} OPTIONAL MATCH (b)-[r:MENTIONS|MENTIONED_IN]-(i) RETURN b.name, i.name, r"
    assert _rows(graph, query) == _KEPT


def test_a_type_that_does_join_them_still_does(graph):
    query = f"{_ALL} OPTIONAL MATCH (a)-[r:MENTIONS]-(i) RETURN b.name, i.name, r IS NOT NULL"
    assert _rows(graph, query) == [("p1", "i1", False), ("p1", "i2", True), ("p2", None, False)]
