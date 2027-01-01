# Copyright (c) 2026 Kenneth Stott
# Canary: 55cdda0c-ea9f-43e7-b73a-28d03cb8b9d0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``[r:A|B]`` on a single hop (REQ-1586, REQ-345): types that are rows of one junction, told apart
by its type column, are one join of that junction whose type column holds any of their values;
type(r) is the type its row names. OPTIONAL keeps one row for a node with none of them. Types that
are not one junction's rows are each read as their own relationship, one row for each. A type no
relationship is, is refused by name. Each case runs on DuckDB against the rows it must answer."""

# Requirements: REQ-1586, REQ-345

import json
from collections import Counter

import pytest

from provisa.cypher.parser import parse_cypher
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.gql.translator_types import CypherTranslateError
from tests.unit import test_cypher_hops_of_one_type as hops
from tests.unit.test_cypher_hops_of_one_type import con  # noqa: F401  (fixture)
from tests.unit.test_cypher_junction_relationships import _term_node
from tests.unit.test_cypher_translator_correctness import _rows, terms  # noqa: F401  (fixture)
from tests.unit.test_sql_to_cypher_shapes import _edge


def test_an_alternation_answers_each_of_its_types_rows(terms):  # noqa: F811
    assert _rows(
        terms,
        "MATCH (a:GlossaryTerm)-[r:KIND_OF|PART_OF]->(b:GlossaryTerm) "
        "RETURN a.name, type(r), b.name",
    ) == sorted(
        [
            ("customer", "KIND_OF", "party"),
            ("ledger", "PART_OF", "party"),
            ("ledger", "KIND_OF", "customer"),
            ("ledger", "KIND_OF", "party"),
        ],
        key=repr,
    )


def test_an_optional_alternation_keeps_one_row_for_a_node_with_none(terms):  # noqa: F811
    assert _rows(
        terms,
        "MATCH (a:GlossaryTerm) OPTIONAL MATCH (a)-[r:KIND_OF|PART_OF]->(b:GlossaryTerm) "
        "RETURN a.name, type(r), b.name",
    ) == sorted(
        [
            ("party", None, None),
            ("customer", "KIND_OF", "party"),
            ("ledger", "PART_OF", "party"),
            ("ledger", "KIND_OF", "customer"),
            ("ledger", "KIND_OF", "party"),
        ],
        key=repr,
    )


def test_an_alternation_s_type_is_filterable_and_its_arrow_holds(terms):  # noqa: F811
    assert _rows(
        terms,
        "MATCH (a:GlossaryTerm {name: 'party'})<-[r:KIND_OF|PART_OF]-(b:GlossaryTerm) "
        "WHERE type(r) = 'PART_OF' RETURN b.name",
    ) == [("ledger",)]


def test_an_alternation_s_edge_names_its_own_type(terms):  # noqa: F811
    rows = _rows(terms, "MATCH (a:GlossaryTerm)-[r:KIND_OF|PART_OF]->(b:GlossaryTerm) RETURN r")
    edges = [json.loads(r) for (r,) in rows]
    assert sorted((e["type"], e["identity"]) for e in edges) == [
        ("KIND_OF", "KIND_OF:2-1"),
        ("KIND_OF", "KIND_OF:3-1"),
        ("KIND_OF", "KIND_OF:3-2"),
        ("PART_OF", "PART_OF:3-1"),
    ]


def test_an_alternation_in_a_pattern_predicate(terms):  # noqa: F811
    assert _rows(
        terms,
        "MATCH (a:GlossaryTerm) WHERE NOT EXISTS { MATCH (a)-[:KIND_OF|PART_OF]->(:GlossaryTerm) } "
        "RETURN a.name",
    ) == [("party",)]


def test_an_alternation_both_ways_round_answers_each_relationship_from_either_end(terms):  # noqa: F811
    assert _rows(
        terms,
        "MATCH (a:GlossaryTerm)-[r:KIND_OF|PART_OF]-(b:GlossaryTerm) RETURN a.name, type(r), b.name",
    ) == sorted(
        [
            ("customer", "KIND_OF", "party"),
            ("party", "KIND_OF", "customer"),
            ("ledger", "PART_OF", "party"),
            ("party", "PART_OF", "ledger"),
            ("ledger", "KIND_OF", "customer"),
            ("customer", "KIND_OF", "ledger"),
            ("ledger", "KIND_OF", "party"),
            ("party", "KIND_OF", "ledger"),
        ],
        key=repr,
    )


def test_an_alternation_naming_a_type_no_relationship_is_is_refused():
    kind = _edge("KIND_OF", "kind_of")
    lm = CypherLabelMap(
        nodes={"GlossaryTerm": _term_node()},
        relationships={"KIND_OF": kind},
        aliases={"KIND_OF": [kind]},
    )
    query = "MATCH (a:GlossaryTerm)-[r:KIND_OF|ANTONYM_OF]->(b:GlossaryTerm) RETURN a.name"
    with pytest.raises(CypherTranslateError, match="names ANTONYM_OF, which no relationship"):
        cypher_to_sql(parse_cypher(query), lm, {})


# --- a foreign key's type beside a junction's ------------------------------------------------------


@pytest.fixture
def owns_and_moves(monkeypatch):
    """OWNS, papers' foreign key on a venue, and MOVES, a junction's rows: the edges of both."""
    named = hops._relationship

    def relationship(rel_id: int, column: str) -> dict:
        return {**named(rel_id, column), "alias": "OWNS" if column == "a" else "MOVES"}

    monkeypatch.setattr(hops, "_relationship", relationship)
    return [(p, "OWNS", v) for p, v, _ in hops._edges(("a",))] + [
        (p, "MOVES", v) for p, v, _ in hops._edges(("f",))
    ]


def _both(con, query: str) -> Counter:  # noqa: F811
    return Counter(hops._answer(con, ("a", "f"), query))


@pytest.mark.parametrize("arrow", ["->", "-"])
def test_types_of_different_relationships_answer_a_row_each(con, owns_and_moves, arrow):  # noqa: F811
    query = f"MATCH (p:Papers)-[r:OWNS|MOVES]{arrow}(v:Venues) RETURN p.id, type(r), v.id"
    assert _both(con, query) == Counter(owns_and_moves)


def test_an_optional_one_keeps_one_row_for_a_node_with_none(con, owns_and_moves):  # noqa: F811
    query = (
        "MATCH (p:Papers) OPTIONAL MATCH (p)-[r:OWNS|MOVES]-(v:Venues) RETURN p.id, type(r), v.id"
    )
    held = {p for p, _, _ in owns_and_moves}
    none = [(p, None, None) for p in hops.PAPER_IDS if p not in held]
    assert none and _both(con, query) == Counter(owns_and_moves + none)


def test_one_after_another_hop_of_an_optional_match(con, owns_and_moves):  # noqa: F811
    query = (
        "MATCH (v:Venues) OPTIONAL MATCH (v)-[s:MOVES]-(p:Papers)-[r:OWNS|MOVES]-(w:Venues) "
        "WHERE v.id <> w.id RETURN v.id, p.id, type(r), w.id"
    )
    want = [
        (v, p, kind, w)
        for p, moved, v in owns_and_moves
        if moved == "MOVES"
        for q, kind, w in owns_and_moves
        if q == p and w != v
    ]
    reached = {row[0] for row in want}
    want += [(v, None, None, None) for v in hops.VENUE_IDS if v not in reached]
    assert _both(con, query) == Counter(want)


def test_its_rows_are_counted_filtered_and_paged_together(con, owns_and_moves):  # noqa: F811
    match = "MATCH (p:Papers)-[r:OWNS|MOVES]->(v:Venues)"
    kinds = Counter(kind for _, kind, _ in owns_and_moves)
    assert _both(con, f"{match} RETURN type(r), count(*)") == Counter(list(kinds.items()))
    owned = [(p, v) for p, kind, v in owns_and_moves if kind == "OWNS"]
    assert _both(con, f"{match} WHERE type(r) = 'OWNS' RETURN p.id, v.id") == Counter(owned)
    paged = hops._answer(
        con,
        ("a", "f"),
        f"{match} RETURN v.id, p.id, type(r) ORDER BY v.id DESC, p.id, type(r) LIMIT 3",
    )
    assert (
        paged
        == sorted(
            ((v, p, kind) for p, kind, v in owns_and_moves), key=lambda r: (-r[0], r[1], r[2])
        )[:3]
    )


def test_one_in_a_pattern_predicate(con, owns_and_moves):  # noqa: F811
    query = "MATCH (p:Papers) WHERE NOT EXISTS { MATCH (p)-[:OWNS|MOVES]->(:Venues) } RETURN p.id"
    held = {p for p, _, _ in owns_and_moves}
    assert _both(con, query) == Counter((p,) for p in hops.PAPER_IDS if p not in held)
