# Copyright (c) 2026 Kenneth Stott
# Canary: 0f3d0c0e-6b0b-4b7e-9a63-5f1c2f7b8a41
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A relationship variable an earlier MATCH bound, named again in a later one, is that same
relationship: the hop answers its two ends, never another relationship of its type. Run on DuckDB
over the tables of test_cypher_hops_of_one_type, for a foreign key and for a junction."""

# Requirements: REQ-345, REQ-348, REQ-1586

from __future__ import annotations

from collections import Counter

import pytest

from provisa.gql.translator_types import CypherTranslateError
from tests.unit.test_cypher_hops_of_one_type import (  # noqa: F401 -- con is a fixture
    PAPER_IDS,
    _answer,
    _edges,
    con,
)

#: A foreign key's relationship, a junction's, and both under one type.
SHAPES = [("a",), ("f",), ("a", "f")]


def _pairs(columns):
    return [(paper, venue) for paper, venue, _ in _edges(columns)]


@pytest.mark.parametrize("columns", SHAPES)
@pytest.mark.parametrize("again", ["[r:MOVES]", "[r]"])
@pytest.mark.parametrize("far", ["w:Venues", "w"])
def test_the_hop_is_the_relationship_already_bound(con, columns, again, far):  # noqa: F811
    query = (
        f"MATCH (p:Papers)-[r:MOVES]->(v:Venues) MATCH (p)-{again}->({far}) RETURN p.id, v.id, w.id"
    )
    assert Counter(_answer(con, columns, query)) == Counter((p, v, v) for p, v in _pairs(columns))


@pytest.mark.parametrize("columns", [("a",), ("f",)])
def test_two_optional_matches_share_the_relationship(con, columns):  # noqa: F811
    query = (
        "MATCH (p:Papers) OPTIONAL MATCH (p)-[r:MOVES]-(v:Venues) "
        "OPTIONAL MATCH (p)-[r:MOVES]-(w:Venues) RETURN p.id, v.id, w.id"
    )
    held = _pairs(columns)
    none = [(p, None, None) for p in PAPER_IDS if p not in {q for q, _ in held}]
    assert Counter(_answer(con, columns, query)) == Counter([(p, v, v) for p, v in held] + none)


@pytest.mark.parametrize("columns", [("a",), ("f",)])
def test_a_hop_goes_on_from_the_node_the_relationship_reaches(con, columns):  # noqa: F811
    query = (
        "MATCH (p:Papers) OPTIONAL MATCH (p)-[r:MOVES]-(v:Venues)-[s:MOVES]-(q:Papers) "
        "OPTIONAL MATCH (p)-[r:MOVES]-(w:Venues)-[t:MOVES]-(o:Papers) RETURN p.id, v.id, w.id, o.id"
    )
    for _paper, venue, again, other in _answer(con, columns, query):
        assert again in (venue, None)
        assert other is None or (other, again) in _pairs(columns)


@pytest.mark.parametrize("columns", SHAPES)
def test_between_two_nodes_held_it_keeps_the_rows_it_joins(con, columns):  # noqa: F811
    query = (
        "MATCH (p:Papers)-[r:MOVES]->(v:Venues) MATCH (w:Venues) "
        "MATCH (p)-[r:MOVES]->(w) RETURN p.id, v.id, w.id"
    )
    assert Counter(_answer(con, columns, query)) == Counter((p, v, v) for p, v in _pairs(columns))


@pytest.mark.parametrize("columns", SHAPES)
def test_from_nodes_not_held_it_binds_both_ends(con, columns):  # noqa: F811
    query = (
        "MATCH (p:Papers)-[r:MOVES]->(v:Venues) "
        "MATCH (q:Papers)-[r:MOVES]->(w:Venues) RETURN p.id, v.id, q.id, w.id"
    )
    assert Counter(_answer(con, columns, query)) == Counter(
        (p, v, p, v) for p, v in _pairs(columns)
    )


@pytest.mark.parametrize("columns", [("a",), ("f",)])
def test_read_against_its_direction_it_matches_nothing(con, columns):  # noqa: F811
    query = "MATCH (p:Papers)-[r:MOVES]->(v:Venues) MATCH (p)<-[r:MOVES]-(w:Venues) RETURN w.id"
    assert _answer(con, columns, query) == []


@pytest.mark.parametrize("columns", [("a",), ("f",)])
@pytest.mark.parametrize(
    "pattern",
    [
        "(p:Papers)-[r:MOVES]->(v:Venues)<-[r:MOVES]-(q:Papers)",
        "(p:Papers)-[r:MOVES]->(v:Venues), (q:Papers)-[r:MOVES]->(w:Venues)",
    ],
)
def test_one_match_names_a_relationship_once(con, columns, pattern):  # noqa: F811
    query = f"MATCH {pattern} RETURN q.id"
    with pytest.raises(CypherTranslateError, match="'r' names two relationships of one MATCH"):
        _answer(con, columns, query)
