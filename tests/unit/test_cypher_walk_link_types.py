# Copyright (c) 2026 Kenneth Stott
# Canary: 3f0c5d0e-7b1a-4c52-9a0e-6a8f3d1b92c7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-603, REQ-348: a variable-length walk over types that are rows of one junction reads the
junction once each way round, not once per type.

Regression (2026-12-28, the ontology graph's All hops opened as Cypher): its three walks over the
ten term-link types read the term edges 61 times and the terms 131 times, and PostgreSQL took over
1 GB to plan the statement, which the backend's process kept.
"""

# Requirements: REQ-603, REQ-348

import dataclasses
import json

import duckdb
import pytest

from provisa.compiler import join_guard
from provisa.cypher.parser import parse_cypher
from provisa.gql import path_functions
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap, JunctionMapping, NodeMapping, RelationshipMapping
from provisa.gql.translator import cypher_to_sql

pytestmark = pytest.mark.unit

_TEN = tuple(f"LINK_{i}" for i in range(10))


def _terms() -> NodeMapping:
    return NodeMapping(
        label="Terms",
        type_name="Terms",
        domain_label=None,
        table_label="Terms",
        table_id=1,
        source_id="provisa-admin",
        id_column="id",
        pk_columns=[],
        catalog_name="provisa_admin",
        schema_name="ontology",
        table_name="_terms",
        properties={"id": "id", "name": "name"},
    )


def _link(rel_type: str, stored: str, attributes: dict[str, str]) -> RelationshipMapping:
    return RelationshipMapping(
        rel_type=rel_type,
        source_label="Terms",
        target_label="Terms",
        join_source_column="id",
        join_target_column="id",
        field_name="edges",
        via=JunctionMapping(
            catalog_name="provisa_admin",
            schema_name="ontology",
            table_name="_term_edges",
            type_name="TermEdges",
            source_columns=("from_term_id",),
            target_columns=("to_term_id",),
            source_types=(("integer", "integer"),),
            target_types=(("integer", "integer"),),
            type_column="rel_type",
            type_value=stored,
            attributes=attributes,
            label_source="column",
        ),
    )


def _label_map(links: list[RelationshipMapping]) -> CypherLabelMap:
    rels = {r.rel_type: r for r in links}
    return CypherLabelMap(
        nodes={"Terms": _terms()},
        relationships=rels,
        aliases={k: [v] for k, v in rels.items()},
    )


#: KIND_OF is stored as ``kind``: a type's name is not always its row's value.
_THREE = [
    _link("KIND_OF", "kind", {"note": "note"}),
    _link("PART_OF", "PART_OF", {"note": "note"}),
    _link("RELATED_TO", "RELATED_TO", {"note": "note"}),
]
#: PART_OF's rows carry a property the others' do not.
_UNEVEN = [_link("KIND_OF", "kind", {}), _link("PART_OF", "PART_OF", {"note": "note"}), _THREE[2]]


def _sql(query: str, label_map: CypherLabelMap, dialect: str = "duckdb") -> str:
    ast, _, graph_vars = cypher_to_sql(parse_cypher(query), label_map, {})
    return apply_graph_rewrites(ast, graph_vars, label_map).sql(dialect=dialect)


def _all_hops(types: tuple[str, ...]) -> str:
    """The All hops view's statement (provisa-ui ontologyCypher.allHopsCypher)."""
    typed = "|".join(types)
    return (
        f"MATCH (t:Terms {{id: 1}})-[:{typed}*0..4]-(a:Terms) "
        f"OPTIONAL MATCH (a)-[r:{typed}]->(b:Terms) "
        f"WHERE EXISTS {{ MATCH (u:Terms {{id: 1}})-[:{typed}*0..4]-(b) }} "
        "RETURN DISTINCT a, r, b"
    )


def test_the_statement_does_not_grow_with_the_number_of_link_types() -> None:
    reads = {}
    for types in (_TEN[:2], _TEN):
        sql = _sql(_all_hops(types), _label_map([_link(t, t, {}) for t in types]))
        reads[len(types)] = (sql.count('"_term_edges"'), sql.count('"_terms"'))
    assert reads[2] == reads[10], reads
    # Each walk reads the links once each way round, and the optional link once.
    walks = sql.count("_hop ON")
    assert reads[10][0] == 2 * walks + 1, (walks, reads)


def _world() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS provisa_admin")
    con.execute("CREATE SCHEMA provisa_admin.ontology")
    con.execute("CREATE TABLE provisa_admin.ontology._terms(id INT, name TEXT)")
    con.execute(
        "CREATE TABLE provisa_admin.ontology._term_edges"
        "(from_term_id INT, to_term_id INT, rel_type TEXT, note TEXT)"
    )
    con.executemany(
        "INSERT INTO provisa_admin.ontology._terms VALUES (?, ?)",
        [(i, f"t{i}") for i in range(1, 7)],
    )
    con.executemany(
        "INSERT INTO provisa_admin.ontology._term_edges VALUES (?, ?, ?, ?)",
        [
            # A cycle 1-2-3, two links of two types between the same terms, a link of a term to
            # itself, and one of a type no walk names.
            (1, 2, "kind", "a"),
            (2, 3, "PART_OF", "b"),
            (3, 1, "RELATED_TO", "c"),
            (1, 2, "PART_OF", "d"),
            (3, 4, "kind", "e"),
            (4, 4, "RELATED_TO", None),
            (4, 5, "OTHER", "f"),
            (6, 4, "PART_OF", "g"),
        ],
    )
    return con


_TYPED = "KIND_OF|PART_OF|RELATED_TO"


@pytest.mark.parametrize("links", [_THREE, _UNEVEN], ids=["even", "uneven"])
@pytest.mark.parametrize(
    "query",
    [
        f"MATCH (t:Terms {{id: 1}})-[:{_TYPED}*0..3]-(a:Terms) RETURN a.id AS a",
        f"MATCH (t:Terms)-[:{_TYPED}*1..4]->(a:Terms) RETURN t.id AS t, a.id AS a",
        f"MATCH (t:Terms)<-[:{_TYPED}*2..3]-(a:Terms) RETURN t.id AS t, a.id AS a",
        f"MATCH p = (t:Terms {{id: 1}})-[:{_TYPED}*1..3]->(a:Terms) RETURN p",
        f"MATCH p = (t:Terms {{id: 4}})<-[:{_TYPED}*1..3]-(a:Terms) RETURN p",
        f"MATCH p = (t:Terms {{id: 1}})-[:{_TYPED}*0..2]-(a:Terms) RETURN p",
        f"MATCH p = shortestPath((t:Terms {{id: 6}})-[:{_TYPED}*..4]-(a:Terms {{id: 2}})) RETURN p",
        f"MATCH p = allShortestPaths((t:Terms {{id: 1}})-[:{_TYPED}*..4]->(a:Terms {{id: 4}})) "
        "RETURN p",
    ],
)
def test_a_walk_of_several_types_answers_what_one_read_per_type_does(
    query: str, links: list[RelationshipMapping], monkeypatch: pytest.MonkeyPatch
) -> None:
    con, label_map = _world(), _label_map(links)

    def answer() -> tuple[str, list[str]]:
        sql = _sql(query, label_map)
        return sql, sorted(map(repr, con.execute(sql).fetchall()))

    one_read, rows = answer()
    monkeypatch.setattr(
        path_functions,
        "_one_hop_per_junction",
        lambda rels, backward, against: path_functions._WalkHops(rels, backward, against, {}),
    )
    per_type, expected = answer()
    assert one_read.count('"_term_edges"') < per_type.count('"_term_edges"')
    assert expected
    assert rows == expected


def test_a_paths_relationships_are_named_by_their_own_rows() -> None:
    sql = _sql(
        f"MATCH p = (t:Terms {{id: 1}})-[:{_TYPED}*3..3]->(a:Terms {{id: 4}}) RETURN p",
        _label_map(_THREE),
    )
    found = set()
    for (path,) in _world().execute(sql).fetchall():
        read = json.loads(path) if isinstance(path, str) else path
        edges = [json.loads(e) if isinstance(e, str) else e for e in read["edges"]]
        found.add(tuple((e["type"], e["properties"]["note"]) for e in edges))
    assert found == {
        (("KIND_OF", "a"), ("PART_OF", "b"), ("KIND_OF", "e")),
        (("PART_OF", "d"), ("PART_OF", "b"), ("KIND_OF", "e")),
    }


def test_a_type_stored_under_two_names_keeps_both_hops() -> None:
    twice = [*_THREE[:2], dataclasses.replace(_THREE[1], rel_type="WITHIN")]
    held = path_functions._one_hop_per_junction(twice, frozenset({id(twice[2])}), frozenset())
    # The backward one is another way round, so it is another hop, and still backward.
    assert [held.types.get(id(r)) for r in held.rels] == [
        {"kind": "KIND_OF", "PART_OF": "PART_OF"},
        None,
    ]
    assert held.backward == {id(twice[2])}
    forward = path_functions._one_hop_per_junction(twice, frozenset(), frozenset())
    assert len(forward.rels) == 2


@pytest.mark.parametrize("arrow", ["->", "-"], ids=["directed", "undirected"])
@pytest.mark.parametrize("named", ["", "p = "], ids=["", "path"])
def test_the_relationship_guard_passes_the_walk(arrow: str, named: str) -> None:
    label_map = _label_map(_THREE)
    ast, _, graph_vars = cypher_to_sql(
        parse_cypher(f"MATCH {named}(t:Terms {{id: 1}})-[:{_TYPED}*1..3]{arrow}(a:Terms) RETURN t"),
        label_map,
        {},
    )
    terms, edges = 1, 2
    one_way = {(terms, edges, "id", "from_term_id"), (terms, edges, "id", "to_term_id")}
    assert (
        join_guard.unrelated_tables(
            apply_graph_rewrites(ast, graph_vars, label_map),
            resolve_table_id=lambda table: {"_terms": terms, "_term_edges": edges}[table.name],
            columns_of={
                terms: ["id", "name"],
                edges: ["from_term_id", "to_term_id", "rel_type", "note"],
            }.get,
            registered=one_way | {(b, a, y, x) for a, b, x, y in one_way},
            exempt_table=lambda _table_id: False,
            same_remote_source=lambda _a, _b: False,
            primary_keys={terms: frozenset({"id"})},
        )
        == []
    )
