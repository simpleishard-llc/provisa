# Copyright (c) 2026 Kenneth Stott
# Canary: ccbfd7ff-9b64-4eaa-9f79-f6913a79921b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``(a:A)-[*..n]-(b:B)`` between two types is every path of 1 to n hops (REQ-751, undirected as
directed), each taking no relationship twice (REQ-348): not the schema's shortest route alone.
The paths expected are counted from the rows' own edges, with no part of the compiler."""

# Requirements: REQ-348, REQ-576, REQ-603, REQ-751, REQ-2135

import json
from collections import Counter
from dataclasses import replace
from itertools import permutations

import pytest
import sqlglot

from provisa.compiler import join_guard
from provisa.core import engine_memory
from provisa.cypher.parser import parse_cypher
from provisa.gql.assembler import take_overrun
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap, RelationshipMapping
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler.transpile import transpile_to_duckdb
from tests.unit.test_cypher_min_hops import _node

#: Label -> (table, its foreign keys, its rows: id, then each key). An order reaches an employee
#: by its customer in two hops, and by its product and that product's maker in three; an employee
#: may have a mentor, who is one too.
_GRAPH = {
    "Orders": ("orders", ("customer_id", "product_id"), [(1, 1, 1), (2, 1, 2), (3, 2, 1)]),
    "Customers": ("customers", ("rep_id",), [(1, 1), (2, None)]),
    "Products": ("products", ("maker_id",), [(1, 1), (2, 1)]),
    "Makers": ("makers", ("lead_id",), [(1, 2)]),
    "Employees": ("employees", ("mentor_id",), [(1, None), (2, 1), (3, 2)]),
}
#: Type -> (its source, the foreign key, its target).
_LINKS = {
    "PLACED_BY": ("Orders", "customer_id", "Customers"),
    "OF_PRODUCT": ("Orders", "product_id", "Products"),
    "REP": ("Customers", "rep_id", "Employees"),
    "MADE_BY": ("Products", "maker_id", "Makers"),
    "LED_BY": ("Makers", "lead_id", "Employees"),
    "MENTOR": ("Employees", "mentor_id", "Employees"),
}
_IDS = {table: i for i, (table, _, _) in enumerate(_GRAPH.values(), 1)}


def _model() -> CypherLabelMap:
    nodes = {
        label: replace(
            _node(label, table),
            pk_columns=["id"],
            table_id=_IDS[table],
            physical_properties={"name": "name"},
        )
        for label, (table, _, _) in _GRAPH.items()
    }
    rels = {
        name: RelationshipMapping(
            rel_type=name,
            source_label=source,
            target_label=target,
            join_source_column=key,
            join_target_column="id",
            field_name=name.lower(),
        )
        for name, (source, key, target) in _LINKS.items()
    }
    return CypherLabelMap(nodes=nodes, relationships=rels)


def _refused(cypher: str, registered_without: str | None = None) -> list[str]:
    """What the relationship guard (REQ-603) refuses in the statement, every link registered but
    ``registered_without``."""
    lm = _model()
    sql, _, graph_vars = cypher_to_sql(parse_cypher(cypher), lm, {})
    registered = set()
    for name, (source, key, target) in _LINKS.items():
        if name != registered_without:
            a, b = _IDS[_GRAPH[source][0]], _IDS[_GRAPH[target][0]]
            registered |= {(a, b, key, "id"), (b, a, "id", key)}
    columns = {_IDS[table]: {"id", "name", *keys} for table, keys, _ in _GRAPH.values()}
    found = join_guard.unrelated_tables(
        sqlglot.parse_one(
            apply_graph_rewrites(sql, graph_vars, lm).sql(dialect="postgres"), read="postgres"
        ),
        resolve_table_id=lambda t: _IDS.get(t.name),
        columns_of=lambda table_id: columns[table_id],
        registered=registered,
        primary_keys={table_id: frozenset({"id"}) for table_id in columns},
        exempt_table=lambda _table_id: False,
        same_remote_source=lambda a, b: False,
    )
    return [f.reason for f in found]


def _run(cypher: str, lm: CypherLabelMap | None = None) -> list[dict]:
    con = engine_memory.connect()  # planned as every database Provisa opens is (#418)
    con.execute("ATTACH ':memory:' AS pg")
    con.execute("CREATE SCHEMA pg.public")
    for table, keys, rows in _GRAPH.values():
        columns = ", ".join(f"{c} INTEGER" for c in ("id", *keys))
        con.execute(f"CREATE TABLE pg.public.{table} ({columns}, name VARCHAR)")
        marks = ", ".join("?" * (len(keys) + 2))
        con.executemany(
            f"INSERT INTO pg.public.{table} VALUES ({marks})",
            [(*r, f"{table}{r[0]}") for r in rows],
        )
    lm = lm or _model()
    sql, _, graph_vars = cypher_to_sql(parse_cypher(cypher), lm, {})
    cur = con.execute(
        transpile_to_duckdb(
            apply_graph_rewrites(sql, graph_vars, lm).sql(dialect="postgres"), generated=True
        )
    )
    names = [d[0] for d in cur.description]
    return take_overrun([dict(zip(names, r)) for r in cur.fetchall()])


def _node_of(identity: str) -> tuple[str, int]:
    label, key = identity.split("|")
    return label, int(key)


#: Every edge of the rows: its type, its source and its target.
_EDGES = {
    (name, (source, row[0]), (target, row[1 + _GRAPH[source][1].index(key)]))
    for name, (source, key, target) in _LINKS.items()
    for row in _GRAPH[source][2]
    if row[1 + _GRAPH[source][1].index(key)] is not None
}


def _trails(low: int, high: int, types: set[str]) -> Counter:
    """Every path from an order to an employee of ``low`` to ``high`` hops, by its nodes."""
    edges = [(a, b) for name, a, b in _EDGES if name in types]
    found: Counter = Counter()

    def go(nodes: tuple, taken: frozenset[int]) -> None:
        if nodes[-1][0] == "Employees" and low <= len(taken) <= high:
            found[nodes] += 1
        if len(taken) == high:
            return
        for i, (a, b) in enumerate(edges):
            if i not in taken and nodes[-1] in (a, b):
                go((*nodes, b if nodes[-1] == a else a), taken | {i})

    for row in _GRAPH["Orders"][2]:
        go((("Orders", row[0]),), frozenset())
    return found


def _paths(rows: list[dict]) -> Counter:
    out: Counter = Counter()
    for row in rows:
        path = json.loads(row["p"])
        out[tuple((n["label"], int(n["id"].split("|")[-1])) for n in path["nodes"])] += 1
        assert len(path["edges"]) == len(path["nodes"]) - 1
        # Each hop is one of the graph's edges, named from its own source to its own target.
        for edge, *ends in zip(path["edges"], path["nodes"], path["nodes"][1:]):
            start, end = (_node_of(edge[side]["id"]) for side in ("startNode", "endNode"))
            assert (edge["type"], start, end) in _EDGES
            assert {start, end} == {_node_of(n["id"]) for n in ends}
    return out


@pytest.mark.parametrize(
    ("star", "low", "high"),
    [("*..2", 1, 2), ("*..3", 1, 3), ("*3..4", 3, 4), ("*2", 2, 2), ("*..5", 1, 5)],
)
def test_every_path_within_the_bound_is_answered(star, low, high):
    expected = _trails(low, high, set(_LINKS))
    assert expected
    assert _paths(_run(f"MATCH p = (o:Orders)-[{star}]-(e:Employees) RETURN p")) == expected


def test_both_routes_are_walked_though_one_is_shorter():
    routes = {
        tuple(label for label, _ in path)
        for path in _paths(_run("MATCH p = (o:Orders)-[*..3]-(e:Employees) RETURN p"))
    }
    assert routes == {
        ("Orders", "Customers", "Employees"),
        ("Orders", "Customers", "Employees", "Employees"),
        ("Orders", "Products", "Makers", "Employees"),
    }


def test_the_named_types_alone_are_walked():
    types = {"OF_PRODUCT", "MADE_BY", "LED_BY"}
    rows = _run(f"MATCH p = (o:Orders)-[:{'|'.join(sorted(types))}*..5]-(e:Employees) RETURN p")
    assert _paths(rows) == _trails(1, 5, types)


def test_the_pattern_reads_the_same_from_its_other_end():
    there = _paths(_run("MATCH p = (o:Orders)-[*..5]-(e:Employees) RETURN p"))
    back = _paths(_run("MATCH p = (e:Employees)-[*..5]-(o:Orders) RETURN p"))
    assert there == Counter({nodes[::-1]: n for nodes, n in back.items()})


def test_the_ends_of_every_path_are_rows():
    rows = _run("MATCH (o:Orders)-[*..5]-(e:Employees) RETURN o.name AS o, e.name AS e")
    expected: Counter = Counter()
    for nodes, n in _trails(1, 5, set(_LINKS)).items():
        expected[(f"orders{nodes[0][1]}", f"employees{nodes[-1][1]}")] += n
    assert Counter((r["o"], r["e"]) for r in rows) == expected


def test_an_order_with_no_employee_in_reach_is_kept_by_an_optional_match():
    """Order 3 reaches one by its product alone, in three hops: within two it reaches none."""
    rows = _run("MATCH (o:Orders) OPTIONAL MATCH (o)-[*..2]-(e:Employees) RETURN o.name, e.name")
    assert sorted((tuple(r.values()) for r in rows), key=str) == [
        ("orders1", "employees1"),
        ("orders2", "employees1"),
        ("orders3", None),
    ]


def test_paths_of_every_length_are_counted_and_measured():
    lengths = Counter(len(nodes) - 1 for nodes in _trails(1, 4, set(_LINKS)).elements())
    assert len(lengths) > 1
    rows = _run("MATCH p = (o:Orders)-[*..4]-(e:Employees) RETURN length(p) AS n ORDER BY n")
    assert [r["n"] for r in rows] == sorted(lengths.elements())
    (counted,) = _run("MATCH (o:Orders)-[*..4]-(e:Employees) RETURN count(*) AS n")
    assert counted["n"] == sum(lengths.values())


@pytest.mark.parametrize("star", ["*..3", "*..5"])
def test_the_relationship_guard_admits_the_walk(star):
    """Each hop is joined on its own relationship; a walk that takes one twice (a mentor's mentor)
    carries the compiler's own trail check, which the guard knows."""
    assert _refused(f"MATCH p = (o:Orders)-[{star}]-(e:Employees) RETURN p") == []


def test_the_guard_refuses_a_walk_over_a_link_not_registered():
    assert _refused("MATCH p = (o:Orders)-[*..3]-(e:Employees) RETURN p", "MADE_BY")


def test_a_shortest_path_between_two_types_is_the_shortest_of_each_pair():
    """Searched for in the data (REQ-348): one path a pair of ends, as short as any it has, though
    that is by the model's longer route, or by no route of the model at all."""
    shortest: dict[tuple, int] = {}
    for nodes in _trails(1, 5, set(_LINKS)):
        ends = nodes[0], nodes[-1]
        shortest[ends] = min(len(nodes), shortest.get(ends, len(nodes)))
    assert set(shortest.values()) == {3, 4, 5}
    rows = _run("MATCH p = shortestPath((o:Orders)-[*..5]-(e:Employees)) RETURN p")
    found = _paths(rows)
    assert found <= _trails(1, 5, set(_LINKS))
    assert sorted(((n[0], n[-1]), len(n)) for n in found.elements()) == sorted(shortest.items())


def _with_constant_link() -> CypherLabelMap:
    lm = _model()
    lm.relationships["OF_MAKER"] = RelationshipMapping(
        rel_type="OF_MAKER",
        source_label="Orders",
        target_label="Makers",
        join_source_column="_",
        join_target_column="id",
        field_name="of_maker",
        source_constant="1",
    )
    return lm


@pytest.mark.parametrize(
    "pattern",
    [
        "(o:Orders)-[:OF_MAKER|LED_BY*..2]-(e:Employees)",
        "(e:Employees)-[:OF_MAKER|LED_BY*..2]-(o:Orders)",
        "(e:Employees)<-[:OF_MAKER|LED_BY*..2]-(o:Orders)",
    ],
)
def test_a_link_from_a_constant_is_walked_from_either_end(pattern):
    """A link whose source side is a constant (HAS_TABLE's) joins every row of its source to the
    one row the constant names: each order to maker 1, whom employee 2 leads."""
    lm = _with_constant_link()
    rows = _run(f"MATCH {pattern} RETURN o.name AS o, e.name AS e", lm)
    assert sorted((r["o"], r["e"]) for r in rows) == [
        ("orders1", "employees2"),
        ("orders2", "employees2"),
        ("orders3", "employees2"),
    ]


def test_a_link_from_a_constant_is_taken_back_to_every_row_it_joins():
    """From an order to the maker all are joined to, and back to each of the others."""
    lm = _with_constant_link()
    orders = [f"orders{row[0]}" for row in _GRAPH["Orders"][2]]
    rows = _run("MATCH (a:Orders)-[:OF_MAKER*2]-(b:Orders) RETURN a.name AS a, b.name AS b", lm)
    assert sorted((r["a"], r["b"]) for r in rows) == list(permutations(orders, 2))
    for arrow in ("-", "<-"):
        rows = _run(f"MATCH (m:Makers){arrow}[:OF_MAKER*1..1]-(o) RETURN o.name AS o", lm)
        assert sorted(r["o"] for r in rows) == orders
