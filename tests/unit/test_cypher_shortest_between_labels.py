# Copyright (c) 2026 Kenneth Stott
# Canary: 6b0f1d52-93c7-4e1a-8d36-2f7a5c90be14
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-603, REQ-348, REQ-576: shortestPath and allShortestPaths between two labels answer the
shortest paths of the data for each pair of ends, whatever the shortest route of the model.

The model joins four labels by several routes: a junction whose rows repeat, foreign keys, two
relationships of the same two labels, a longer way round, and a way that passes through the end's
label. Every answer is held to a search of the graph itself, over generated graphs."""

# Requirements: REQ-576, REQ-577, REQ-603, REQ-348

import dataclasses
import functools
import itertools
import random
from collections import Counter, defaultdict
from collections.abc import Callable

import duckdb
import pytest

from provisa.compiler.sql_validator import _check_masked_in_predicate
from provisa.cypher.parser import parse_cypher
from provisa.gql import shortest_by_length
from provisa.gql.assembler import take_overrun
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap, JunctionMapping, NodeMapping, RelationshipMapping
from provisa.gql.translator import cypher_to_sql
from provisa.gql.translator_types import CypherTranslateError, PathDepthExceeded
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler.transpile import transpile
from tests.unit.shortest_path_graphs import Path, answered
from tests.unit.test_cypher_shortest_path_guard import _guard, _model

pytestmark = pytest.mark.unit

_FUNCTIONS = ("shortestPath", "allShortestPaths")
_ARROWS = {"right": ("-", "->"), "left": ("<-", "-"), "none": ("-", "-")}
_IDS = range(1, 5)
#: Each foreign key: its type, the label that holds it, the label it names, its column.
_KEYS = (
    ("AT", "B", "D", "d_id"),
    ("NEAR", "A", "C", "c_id"),
    ("WITHIN", "C", "D", "d_id"),
    ("DIRECT", "A", "D", "d_id"),
    ("ALSO", "A", "D", "d2_id"),
    ("HAS", "D", "B", "b_id"),
)
_COLUMNS = {
    label: [column for _, holder, _, column in _KEYS if holder == label] for label in "ABCD"
}

Node = tuple[str, int]


def _label_map() -> CypherLabelMap:
    nodes = {
        label: NodeMapping(
            label=label,
            type_name=label,
            domain_label=None,
            table_label=label,
            table_id=n,
            source_id="src",
            id_column="id",
            pk_columns=["id"],
            catalog_name="cat",
            schema_name="public",
            table_name=f"t_{label.lower()}",
            properties={c: c for c in ("id", *_COLUMNS[label])},
            property_types=tuple((c, "integer") for c in ("id", *_COLUMNS[label])),
        )
        for n, label in enumerate("ABCD", 1)
    }
    rels = {
        kind: RelationshipMapping(
            rel_type=kind,
            source_label=source,
            target_label=target,
            join_source_column=column,
            join_target_column="id",
            field_name=kind.lower(),
        )
        for kind, source, target, column in _KEYS
    }
    rels["OWNS"] = RelationshipMapping(
        rel_type="OWNS",
        source_label="A",
        target_label="B",
        join_source_column="id",
        join_target_column="id",
        field_name="owns",
        via=JunctionMapping(
            catalog_name="cat",
            schema_name="public",
            table_name="owns",
            type_name="Owns",
            source_columns=("a_id",),
            target_columns=("b_id",),
            source_types=(("integer", "integer"),),
            target_types=(("integer", "integer"),),
        ),
    )
    return CypherLabelMap(
        nodes=nodes, relationships=rels, aliases={k: [r] for k, r in rels.items()}
    )


@dataclasses.dataclass(frozen=True)
class _Graph:
    seed: int
    #: Each relationship: its type and its two ends. The same one twice is two of them.
    edges: tuple[tuple[str, Node, Node], ...]

    def tables(self) -> duckdb.DuckDBPyConnection:
        con = duckdb.connect()
        con.execute("ATTACH ':memory:' AS cat")
        con.execute("CREATE SCHEMA cat.public")
        held = {(kind, a): b[1] for kind, a, b in self.edges if kind != "OWNS"}
        for label in "ABCD":
            columns = "".join(f", {c} INT" for c in _COLUMNS[label])
            table = f"cat.public.t_{label.lower()}"
            con.execute(f"CREATE TABLE {table} (id INT PRIMARY KEY{columns})")
            for i in _IDS:
                keys = [
                    held.get((kind, (label, i))) for kind, holder, *_ in _KEYS if holder == label
                ]
                con.execute(
                    f"INSERT INTO {table} VALUES ({', '.join('?' * (len(keys) + 1))})", [i, *keys]
                )
        con.execute("CREATE TABLE cat.public.owns (a_id INT, b_id INT)")
        for kind, (_, a), (_, b) in self.edges:
            if kind == "OWNS":
                con.execute("INSERT INTO cat.public.owns VALUES (?, ?)", [a, b])
        return con

    def shortest(
        self,
        start: Node,
        end: Node,
        types: tuple[str, ...],
        direction: str,
        least: int,
        most: int,
        keeps: Callable[[Path], bool] = lambda _: True,
    ) -> Counter[Path]:
        """The shortest of the paths from ``start`` to ``end`` that ``keeps`` holds of, no
        relationship taken twice: every one of that length."""
        steps: dict[Node, list[tuple[tuple, Node]]] = defaultdict(list)
        for edge in self.edges:
            kind, a, b = edge
            if types and kind not in types:
                continue
            if direction in ("right", "none"):
                steps[a].append((edge, b))
            if direction in ("left", "none"):
                steps[b].append((edge, a))
        reached, frontier = {start}, [start]
        while frontier:
            frontier = [to for at in frontier for _, to in steps[at] if to not in reached]
            reached |= set(frontier)
        if end not in reached:
            return Counter()
        walks: list[tuple[Path, frozenset]] = [(((start,), ()), frozenset())]
        for length in range(1, most + 1):
            walks = [
                (((*nodes, to), (*kinds, edge[0])), taken | {edge})
                for (nodes, kinds), taken in walks
                for edge, to in steps[nodes[-1]]
                if edge not in taken
            ]
            found = Counter(p for p, _ in walks if p[0][-1] == end and keeps(p))
            if found and length >= least:
                return found
        return Counter()


def _generated(seed: int) -> _Graph:
    r = random.Random(seed)
    edges = [
        (kind, (holder, i), (named, r.choice(_IDS)))
        for kind, holder, named, _ in _KEYS
        for i in _IDS
        if r.random() < 0.45
    ]
    owns = [("OWNS", ("A", r.choice(_IDS)), ("B", r.choice(_IDS))) for _ in range(4)]
    return _Graph(seed, (*edges, *owns, *r.sample(owns, 2)))


@functools.cache
def _worlds() -> list[tuple[_Graph, duckdb.DuckDBPyConnection]]:
    return [(graph, graph.tables()) for graph in map(_generated, range(6))]


def _sql_of(query: str, target: str = "duckdb") -> str:
    lm = _label_map()
    ast, _, graph_vars = cypher_to_sql(parse_cypher(query), lm, {})
    sql = apply_graph_rewrites(ast, graph_vars, lm).sql(dialect="postgres")
    return transpile(sql, target, generated=True)


def _query(
    function: str, ends: str, rel: str, direction: str, where: str = "", more: str = ""
) -> str:
    left, right = _ARROWS[direction]
    return (
        f"MATCH p = {function}((a:{ends[0]}){left}[{rel}]{right}(b:{ends[1]})) {where} "
        f"RETURN a.id, b.id, length(p), p {more}"
    )


def _hold(function: str, query: str, pairs: list, right_of: Callable) -> None:
    sql = _sql_of(query)
    for graph, con in _worlds():
        got = answered(con, query, sql=sql)
        for pair in pairs:
            right, mine = right_of(graph, *pair), got.pop(pair, Counter())
            if function == "allShortestPaths":
                assert mine == right, (graph, pair, query)
            else:
                assert sum(mine.values()) == min(1, len(right)), (graph, pair, query)
                assert set(mine) <= set(right), (graph, pair, query)
        assert not got, (graph, query)


_EVERY_PAIR = list(itertools.product(_IDS, _IDS))


@pytest.mark.parametrize("function", _FUNCTIONS)
@pytest.mark.parametrize(
    "where", ["", "WHERE a.id = 1", "WHERE b.id = 2", "WHERE a.id = 1 AND b.id IN [2, 3]"]
)
@pytest.mark.parametrize(
    ("ends", "types", "hops", "direction"),
    [
        ("AD", (), 4, "right"),  # two foreign keys, a junction then one, and a longer way
        ("AD", ("OWNS", "AT"), 3, "right"),  # through a junction whose rows repeat
        ("AD", ("NEAR", "WITHIN", "DIRECT"), 3, "right"),  # a pair joined only the longer way
        ("AD", ("DIRECT", "ALSO"), 1, "right"),  # two relationships of the same two labels
        ("AB", (), 5, "right"),  # on through the end's label and back to it
        ("AB", ("OWNS",), 1, "right"),  # the junction's rows alone
        ("DA", (), 4, "left"),
        ("AD", (), 4, "none"),
        ("CB", (), 4, "none"),
        ("AD", ("DIRECT",), 3, "none"),  # back along the one relationship and on
        ("AB", ("OWNS",), 3, "none"),
    ],
    ids=str,
)
def test_each_pair_has_the_shortest_paths_of_the_data(
    function: str, where: str, ends: str, types: tuple[str, ...], hops: int, direction: str
) -> None:
    named = ":" + "|".join(types) if types else ""
    starts = (1,) if "a.id = 1" in where else _IDS
    targets = (2,) if "b.id = 2" in where else (2, 3) if "b.id IN" in where else _IDS
    _hold(
        function,
        _query(function, ends, f"{named}*..{hops}", direction, where),
        list(itertools.product(starts, targets)),
        lambda graph, a, b: graph.shortest((ends[0], a), (ends[1], b), types, direction, 1, hops),
    )


@pytest.mark.parametrize("function", _FUNCTIONS)
@pytest.mark.parametrize("direction", ["right", "left", "none"])
@pytest.mark.parametrize("hops", [(2, 4), (3, 3), (0, 3)], ids=str)
def test_a_least_number_of_hops_is_met_by_a_longer_path(
    function: str, direction: str, hops: tuple[int, int]
) -> None:
    ends = "BA" if direction == "left" else "AB"
    least, most = hops
    _hold(
        function,
        _query(function, ends, f"*{least}..{most}", direction),
        _EVERY_PAIR,
        lambda graph, a, b: graph.shortest((ends[0], a), (ends[1], b), (), direction, least, most),
    )


_CONDITIONS: dict[str, Callable[[Path], bool]] = {
    "length(p) >= 2": lambda p: len(p[1]) >= 2,
    "size(relationships(p)) = 3": lambda p: len(p[1]) == 3,
    "size([n IN nodes(p) WHERE n.id = 2]) = 0": lambda p: all(i != 2 for _, i in p[0]),
    "length(p) > a.id": lambda p: len(p[1]) > p[0][0][1],
    "length(p) < b.id AND length(p) > 1": lambda p: 1 < len(p[1]) < p[0][-1][1],
}


@pytest.mark.parametrize("function", _FUNCTIONS)
@pytest.mark.parametrize("condition", _CONDITIONS)
@pytest.mark.parametrize(
    "ends", ["", "a.id IN [1, 2] AND ", "a.id IN [1, 2] AND b.id IN [3, 4] AND "]
)
@pytest.mark.parametrize("direction", ["right", "none"])
def test_a_condition_on_the_path_is_met_before_the_shortest_is_chosen(
    function: str, condition: str, ends: str, direction: str
) -> None:
    starts = (1, 2) if "a.id IN" in ends else _IDS
    targets = (3, 4) if "b.id IN" in ends else _IDS
    _hold(
        function,
        _query(function, "AB", "*..4", direction, f"WHERE {ends}{condition}"),
        list(itertools.product(starts, targets)),
        lambda graph, a, b: graph.shortest(
            ("A", a), ("B", b), (), direction, 1, 4, _CONDITIONS[condition]
        ),
    )


@pytest.mark.parametrize("function", _FUNCTIONS)
@pytest.mark.parametrize(
    ("rel", "direction", "where"),
    [
        ("*", "right", ""),
        ("*", "right", "WHERE a.id = 1 AND b.id = 2"),
        (":NEAR|WITHIN|DIRECT|ALSO*", "right", ""),
        (":OWNS|AT*", "none", ""),
        ("*", "none", "WHERE a.id = 1 AND b.id = 2"),
    ],
)
def test_a_search_with_no_hop_limit_has_them_too(
    function: str, rel: str, direction: str, where: str
) -> None:
    types = tuple(t for t in rel.strip(":*").split("|") if t)
    _hold(
        function,
        _query(function, "AD", rel, direction, where),
        [(1, 2)] if where else _EVERY_PAIR,
        lambda graph, a, b: graph.shortest(("A", a), ("D", b), types, direction, 1, 16),
    )


@pytest.mark.parametrize("function", _FUNCTIONS)
@pytest.mark.parametrize("rel", ["*..3", ":OWNS|AT*..2", ":NEAR|WITHIN*..2"])
@pytest.mark.parametrize("held", ["(a:A)", "(a:A), (b:D)"])
def test_an_optional_search_keeps_the_nodes_it_finds_nothing_for(
    function: str, rel: str, held: str
) -> None:
    end = "(b)" if "b:D" in held else "(b:D)"
    query = (
        f"MATCH {held} OPTIONAL MATCH p = {function}((a)-[{rel}]->{end}) "
        "RETURN a.id, b.id, length(p)"
    )
    types = tuple(t for t in rel.split("*")[0].strip(":").split("|") if t)
    sql = _sql_of(query)
    for graph, con in _worlds():
        right: Counter = Counter()
        for a in _IDS:
            found: Counter = Counter()
            for b in _IDS:
                paths = graph.shortest(("A", a), ("D", b), types, "right", 1, int(rel[-1]))
                lengths = [len(kinds) for _, kinds in paths.elements()]
                found.update((a, b, n) for n in lengths[: None if function[0] == "a" else 1])
                if not lengths and "b:D" in held:
                    found[(a, b, None)] += 1
            right += found or Counter({(a, None, None): 1})
        assert Counter(con.execute(sql).fetchall()) == right, (graph, query)


@pytest.mark.parametrize("function", _FUNCTIONS)
@pytest.mark.parametrize("rel", ["*..4", ":DIRECT*..2"])
def test_two_ends_held_already_are_searched_between(function: str, rel: str) -> None:
    types = ("DIRECT",) if "DIRECT" in rel else ()
    _hold(
        function,
        f"MATCH (a:A), (b:D) WHERE a.id < 3 MATCH p = {function}((a)-[{rel}]->(b)) "
        "RETURN a.id, b.id, length(p), p",
        list(itertools.product((1, 2), _IDS)),
        lambda graph, a, b: graph.shortest(("A", a), ("D", b), types, "right", 1, int(rel[-1])),
    )


def test_an_order_and_a_limit_apply_after_the_choice() -> None:
    query = _query("shortestPath", "AD", "*..3", "right")
    for graph, con in _worlds():
        every = answered(con, query, sql=_sql_of(query))
        rows = con.execute(_sql_of(f"{query} ORDER BY a.id DESC, b.id DESC LIMIT 5")).fetchall()
        chosen = [(a, b, len(kinds)) for (a, b), paths in every.items() for _, kinds in paths]
        assert [row[:3] for row in rows] == sorted(chosen, reverse=True)[:5], graph


def test_one_count_of_the_pairs() -> None:
    query = "MATCH p = shortestPath((a:A)-[*..4]-(b:D)) RETURN count(p) AS n"
    sql = _sql_of(query)
    for graph, con in _worlds():
        pairs = [
            pair
            for pair in _EVERY_PAIR
            if graph.shortest(("A", pair[0]), ("D", pair[1]), (), "none", 1, 4)
        ]
        assert con.execute(sql).fetchall() == [(len(pairs),)], graph


@pytest.mark.parametrize("function", _FUNCTIONS)
@pytest.mark.parametrize("rel", [":DIRECT*..3", ":NEAR|WITHIN*..5", ":NEAR|WITHIN*"])
def test_the_one_route_there_is_stays_a_join(function: str, rel: str) -> None:
    sql = _sql_of(_query(function, "AD", rel, "right"))
    assert "_traverse" not in sql and "ROW_NUMBER" not in sql, sql


def _chain(length: int) -> tuple[_Graph, duckdb.DuckDBPyConnection]:
    """One way through a junction's rows, A1-B1-A2-B2-..., ``length`` relationships long."""
    names = [("AB"[n % 2], n // 2 + 1) for n in range(length + 1)]
    edges = tuple(("OWNS", *sorted((names[n], names[n + 1]))) for n in range(length))
    graph = _Graph(0, edges)
    return graph, graph.tables()


def _rows(con: duckdb.DuckDBPyConnection, query: str) -> list[dict]:
    done = con.execute(_sql_of(query))
    names = [c[0] for c in done.description]
    return take_overrun([dict(zip(names, row, strict=True)) for row in done.fetchall()])


_ZIGZAG = "MATCH p = shortestPath((a:A)-[:OWNS*]-(b:B)) WHERE a.id = 1 {} RETURN b.id AS b"


@pytest.mark.parametrize("where", ["AND b.id = 4", ""])
def test_a_search_that_stops_short_of_the_data_fails_by_name(monkeypatch, where: str) -> None:
    _, con = _chain(7)
    query = _ZIGZAG.format(where)
    monkeypatch.setattr(shortest_by_length, "_MOST_READS", 9)
    with pytest.raises(PathDepthExceeded, match=r"exceeded the maximum depth \d$"):
        _rows(con, query)
    monkeypatch.setattr(shortest_by_length, "_MOST_READS", 180)
    assert sorted(r["b"] for r in _rows(con, query)) == ([4] if where else [1, 2, 3, 4])


@pytest.mark.parametrize("where", ["AND b.id = 4", ""])
def test_a_search_cut_by_the_depth_limit_fails_by_name(monkeypatch, where: str) -> None:
    monkeypatch.setenv("PROVISA_GRAPH_DEPTH_LIMIT", "3")
    _, long = _chain(7)
    with pytest.raises(PathDepthExceeded, match=r"exceeded the maximum depth 3$"):
        _rows(long, _ZIGZAG.format(where))
    _, short = _chain(2)
    assert [r["b"] for r in _rows(short, _ZIGZAG.format(where))] == ([] if where else [1])


def test_a_search_that_found_the_pair_or_every_node_is_whole(monkeypatch) -> None:
    monkeypatch.setattr(shortest_by_length, "_MOST_READS", 9)
    _, long = _chain(7)
    assert _rows(long, _ZIGZAG.format("AND b.id = 1")) == [{"b": 1}]
    _, short = _chain(2)
    assert _rows(short, _ZIGZAG.format("")) == [{"b": 1}]
    assert _rows(short, _ZIGZAG.format("AND b.id = 4")) == []


def test_a_search_that_could_not_say_it_stopped_short_is_refused_by_name() -> None:
    query = "MATCH p = shortestPath((a:A)-[*]-(b:D)) RETURN a.id AS a ORDER BY a"
    with pytest.raises(
        CypherTranslateError,
        match=r"shortestPath from A to D has more ways .* an upper limit of \d+ hops or fewer",
    ):
        _sql_of(query)


@pytest.mark.parametrize("function", _FUNCTIONS)
@pytest.mark.parametrize("returned", ["length(p) AS hops", "p"])
@pytest.mark.parametrize("rel", ["*..3", "*2..3", "*"])
@pytest.mark.parametrize("arrow", ["->", "-"])
@pytest.mark.parametrize(
    "where",
    ["", "WHERE a.id = 3", "WHERE a.id = 3 AND b.id = 1", "WHERE length(p) >= 2"],
)
def test_a_search_between_labels_passes_the_relationship_guard(
    function: str, returned: str, rel: str, arrow: str, where: str
) -> None:
    ctx, gov, lm = _model()
    query = (
        f"MATCH p = {function}((a:Staff)-[:WORKS_IN|HEADED_BY{rel}]{arrow}(b:Depts)) "
        f"{where} RETURN {returned}"
    )
    tree, _, _ = cypher_to_sql(parse_cypher(query), lm, {})
    assert _guard(tree, ctx, gov) == [], tree.sql(dialect="postgres")


def test_a_search_that_stops_short_in_any_part_of_a_union_fails_by_name(monkeypatch) -> None:
    monkeypatch.setattr(shortest_by_length, "_MOST_READS", 9)
    _, con = _chain(7)
    found = _ZIGZAG.format("AND b.id = 1")
    short = _ZIGZAG.format("AND b.id = 4")
    for between in ("UNION", "UNION ALL"):
        for query in (f"{short} {between} {found}", f"{found} {between} {short}"):
            with pytest.raises(PathDepthExceeded):
                _rows(con, query)
        assert {r["b"] for r in _rows(con, f"{found} {between} {found}")} == {1}
    # One that returns the path, as a drop on the graph does.
    path = "MATCH p = allShortestPaths((a:A)-[:OWNS*]-(b:B)) WHERE a.id = 1 AND b.id = {} RETURN p"
    with pytest.raises(PathDepthExceeded):
        _rows(con, f"{path.format(1)} LIMIT 5 UNION ALL {path.format(4)} LIMIT 5")
    assert len(_rows(con, f"{path.format(1)} LIMIT 5 UNION ALL {path.format(1)} LIMIT 5")) == 2


@pytest.mark.parametrize(("masked", "table_id"), [("Staff", 1), ("Depts", 2)])
@pytest.mark.parametrize("where", ["", "WHERE length(p) >= 2"])
@pytest.mark.parametrize("arrow", ["->", "-"])
def test_a_role_that_reads_a_key_masked_is_refused_by_name(
    masked: str, table_id: int, where: str, arrow: str
) -> None:
    """A step joins the last by the node's key: masked, every row would be one node, or none."""
    ctx, gov, lm = _model()
    query = f"MATCH p = allShortestPaths((a:Staff)-[:WORKS_IN|HEADED_BY*..3]{arrow}(b:Depts)) {where} RETURN length(p)"
    tree, _, _ = cypher_to_sql(parse_cypher(query), lm, {})
    assert _check_masked_in_predicate(tree, gov) == []
    rule = MaskingRule(mask_type=MaskType.constant, value=0)
    gov.masking_rules = {(table_id, "id"): (rule, "integer")}
    said = _check_masked_in_predicate(tree, gov)
    assert {v.code for v in said} == {"V005"}, masked
    assert any(".id is masked" in v.message for v in said)
    # A masked foreign key is joined on as its relationship joins it, by its real value (REQ-603).
    gov.masking_rules = {(1, "dept_id"): (rule, "integer")}
    gov.join_keys = {(1, 2, "dept_id", "id"), (2, 1, "id", "dept_id")}
    assert _check_masked_in_predicate(tree, gov) == []


def test_the_one_route_there_is_answers_a_role_that_reads_a_key_masked() -> None:
    _, gov, lm = _model()
    query = "MATCH p = shortestPath((a:Staff)-[:WORKS_IN*..3]->(b:Depts)) RETURN length(p)"
    tree, _, _ = cypher_to_sql(parse_cypher(query), lm, {})
    rule = MaskingRule(mask_type=MaskType.constant, value=0)
    gov.masking_rules = {(2, "id"): (rule, "integer")}
    assert _check_masked_in_predicate(tree, gov) == []
