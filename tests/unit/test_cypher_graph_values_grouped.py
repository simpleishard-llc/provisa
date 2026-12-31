# Copyright (c) 2026 Kenneth Stott
# Canary: 81ddf99a-6816-456e-927e-5482f097ae4d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A RETURN of graph values beside an aggregate groups by them on every engine (REQ-347, REQ-349).

``RETURN r AS rel, collect(p.id)`` was the smallest statement refused: a relationship or a path is
no column of the rows, and the implicit GROUP BY named it as one ("Referenced column "r" not
found"). Unrenamed, DuckDB and ClickHouse read that name as the select list's own, and PostgreSQL
refused it as json, which it has no equality of.
Each kind of value a RETURN answers is returned beside an aggregate alone and beside each other
kind, on DuckDB, PostgreSQL and ClickHouse; the groups expected are worked out from the edges the
tables hold."""

# Requirements: REQ-345, REQ-347, REQ-349, REQ-350

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterator
from itertools import combinations
from typing import Any

import psycopg
import pytest
import sqlglot.expressions as exp

from provisa.compiler.row_pairs import compared_directly
from provisa.core import engine_memory
from provisa.cypher.parser import parse_cypher
from provisa.gql.assembler import Edge, Node, Path, assemble_rows
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler.transpile import transpile
from tests.embedded_pg import own_database
from tests.unit.test_cypher_aggregates_over_hops import KNOWN, PEOPLE, _around, _people_map
from tests.unit.test_cypher_hops_of_one_type import COLUMNS, PAPER_IDS, ROWS, _edges, _label_map

pytestmark = pytest.mark.unit

ENGINES = ["duckdb", "postgres", "clickhouse"]

Ask = Callable[[CypherLabelMap, str], list[tuple]]

_TABLES = [(name, cols, ROWS[table_id]) for table_id, (name, cols) in COLUMNS.items()] + [
    ("people", ["id", "boss", "mentor"], [(p, *at) for p, at in PEOPLE.items()]),
    ("known", ["id", "x", "y"], KNOWN),
]


def _load(run: Callable[[str], Any], number: str, text: str, storage: str = "") -> None:
    for name, cols, rows in _TABLES:
        held = ", ".join(f"{c} {text if c == 'name' else number}" for c in cols)
        run(f"CREATE TABLE public.{name} ({held}){storage}")
        values = ", ".join(
            "(" + ", ".join("NULL" if v is None else repr(v) for v in row) + ")" for row in rows
        )
        run(f"INSERT INTO public.{name} VALUES {values}")


def _asked(dialect: str, run: Callable[[str], tuple[list[str], list]]) -> Ask:
    """Compiles a Cypher read as its endpoint does, runs it with ``run`` and assembles its rows."""

    def ask(label_map: CypherLabelMap, query: str) -> list[tuple]:
        sql, _, graph_vars = cypher_to_sql(parse_cypher(query), label_map, {})
        tree = compared_directly(apply_graph_rewrites(sql, graph_vars, label_map))
        for table in tree.find_all(exp.Table):
            table.set("catalog", None)
        names, rows = run(
            transpile(
                tree.sql(dialect="postgres"),
                dialect,
                generated=True,
                json_build_object=dialect == "postgres",
            )
        )
        answered = assemble_rows([dict(zip(names, r, strict=True)) for r in rows], graph_vars)
        return [tuple(r.values()) for r in answered]

    return ask


@pytest.fixture(scope="module")
def duckdb_ask() -> Ask:
    con = engine_memory.connect()
    con.execute("CREATE SCHEMA IF NOT EXISTS public")
    _load(con.execute, "INTEGER", "VARCHAR")

    def run(sql: str) -> tuple[list[str], list]:
        cur = con.execute(sql)
        return [d[0] for d in cur.description], cur.fetchall()

    return _asked("duckdb", run)


@pytest.fixture(scope="module")
def postgres_ask(embedded_postgres) -> Iterator[Ask]:
    with own_database(embedded_postgres, "cypher_graph_values_grouped") as name:
        with psycopg.connect(embedded_postgres.dsn(), dbname=name, autocommit=True) as con:
            _load(con.execute, "INTEGER", "TEXT")

            def run(sql: str) -> tuple[list[str], list]:
                cur = con.execute(sql)  # pyright: ignore[reportArgumentType]  # the transpiler's text
                assert cur.description is not None
                return [d.name for d in cur.description], cur.fetchall()

            yield _asked("postgres", run)


@pytest.fixture(scope="module")
def clickhouse_ask() -> Iterator[Ask]:
    from chdb import session

    server = session.Session()
    server.query("CREATE DATABASE public")
    try:
        _load(server.query, "Nullable(Int32)", "Nullable(String)", " ENGINE = Memory")

        def run(sql: str) -> tuple[list[str], list]:
            lines = server.query(sql, "JSONCompactEachRowWithNames").data().splitlines()
            names, *rows = [json.loads(line) for line in lines if line]
            return names, rows

        yield _asked("clickhouse", run)
    finally:
        # chdb's engine is one per process and outlives this session.
        server.query("DROP DATABASE public")
        server.close()


@pytest.fixture(params=ENGINES)
def ask(request) -> Ask:
    return request.getfixturevalue(f"{request.param}_ask")


def _plain(value: Any) -> Any:
    """An answered value as one that compares: a node by its key, a relationship by its ends and
    its junction row's g, a path by its nodes and relationships."""
    if isinstance(value, Node):
        return ("node", value.properties["id"])
    if isinstance(value, Edge):
        ends = (value.start_node.properties["id"], value.end_node.properties["id"])
        return ("rel", *ends, value.properties.get("g"))
    if isinstance(value, Path):
        return ("path", *map(_plain, value.nodes), *map(_plain, value.edges))
    if isinstance(value, str) and value[:1] in ("[", "{"):
        value = json.loads(value)
    if isinstance(value, dict):
        return tuple(sorted((k, _plain(v)) for k, v in value.items()))
    if isinstance(value, (list, tuple)):
        return tuple(_plain(v) for v in value)
    return str(value) if hasattr(value, "isoformat") else value


NAMES = dict(ROWS[2])
Row = tuple[int, int | None, int | None]


def _rel(row: Row) -> Any:
    return None if row[1] is None else ("rel", *row)


def _path(row: Row) -> Any:
    return None if row[1] is None else ("path", ("node", row[0]), ("node", row[1]), _rel(row))


#: Each kind of value the docs' table of Arrow types names, as a RETURN writes it, and its value
#: for an edge (paper, venue, g).
KINDS: dict[str, tuple[str, Callable[[Row], Any]]] = {
    "int": ("p.id AS int", lambda e: e[0]),
    "float": ("p.id * 1.5 AS float", lambda e: e[0] * 1.5),
    "bool": ("true AS bool", lambda _e: True),
    "string": ("v.name AS string", lambda e: NAMES.get(e[1])),
    "date": ("date('2026-01-02') AS date", lambda _e: "2026-01-02"),
    "node": ("p AS node", lambda e: ("node", e[0])),
    "rel": ("r AS rel", _rel),
    "path": ("path AS walk", _path),
    "list": ("[p.id, v.id] AS list", lambda e: (e[0], e[1])),
    "map": ("{of: p.id} AS map", lambda e: (("of", e[0]),)),
}
TYPED = "MATCH path = (p:Papers)-[r:MOVES]->(v:Venues)"
#: Each pattern the kinds are read of: a type's own join (of a foreign key, of a junction), several
#: relationships put together, a hop of no type, and an OPTIONAL MATCH.
PATTERNS = {
    "foreign key": (("a",), TYPED),
    "junction": (("f",), TYPED),
    "several relationships": (("a", "f"), TYPED),
    "no type": (("f",), "MATCH path = (p:Papers)-[r]->(v:Venues)"),
    "optional": (
        ("f",),
        "MATCH (p:Papers) OPTIONAL MATCH path = (p)-[r:MOVES]->(v:Venues)",
    ),
}


#: What ClickHouse answers of these. With no aggregate either it has no form of a path's JSON_ARRAY
#: or a map's to_json, nor a correlated join (an OPTIONAL MATCH); and an aggregate over several
#: relationships, of a plain column too, is written with LATERAL, which it does not take.
CLICKHOUSE_KINDS = [k for k in KINDS if k not in ("path", "map")]
CLICKHOUSE_PATTERNS = ["foreign key", "junction", "no type"]


def _cases(kinds_returned: list[tuple[str, ...]]) -> list:
    """Each engine, pattern and kinds returned together, as one test."""
    return [
        pytest.param(engine, pattern, kinds, id="-".join((engine, pattern, *kinds)))
        for engine in ENGINES
        for pattern in PATTERNS
        for kinds in kinds_returned
        if engine != "clickhouse"
        or (pattern in CLICKHOUSE_PATTERNS and set(kinds) <= set(CLICKHOUSE_KINDS))
    ]


def _rows(pattern: str) -> list[Row]:
    columns, _ = PATTERNS[pattern]
    # A relationship holds its junction's other columns as its properties, a foreign key's none.
    rows: list[Row] = list(_edges(columns))
    if pattern == "optional":
        met = {p for p, _, _ in rows}
        rows += [(p, None, None) for p in PAPER_IDS if p not in met]
    return rows


def _expected(pattern: str, kinds: tuple[str, ...]) -> Counter:
    """Each group of the values of ``kinds`` and its collect(v.id), which leaves out a null."""
    met: dict[tuple, list[int]] = {}
    for row in _rows(pattern):
        met.setdefault(tuple(KINDS[k][1](row) for k in kinds), []).append(row[1])
    return Counter((*key, tuple(sorted(v for v in vs if v))) for key, vs in met.items())


def _groups(ask: Ask, pattern: str, kinds: tuple[str, ...]) -> Counter:
    columns, match = PATTERNS[pattern]
    returned = ", ".join(KINDS[k][0] for k in kinds)
    got = ask(_label_map(columns), f"{match} RETURN {returned}, collect(v.id) AS xs")
    return Counter((*map(_plain, values), tuple(sorted(_plain(xs)))) for *values, xs in got)


@pytest.mark.parametrize("returned", ["r", "r AS rel"])
def test_a_relationship_beside_an_aggregate(ask, returned):
    """The smallest statement refused."""
    got = ask(_label_map(("a",)), f"{TYPED} RETURN {returned}, collect(p.id) AS ids")
    assert Counter((_plain(r), _plain(ids)) for r, ids in got) == Counter(
        (_rel(e), (e[0],)) for e in _edges(("a",))
    )


_KINDS_ALONE = _cases([(kind,) for kind in KINDS])


@pytest.mark.parametrize(("ask", "pattern", "kinds"), _KINDS_ALONE, indirect=["ask"])
def test_each_kind_is_grouped_by(ask, pattern, kinds):
    assert _groups(ask, pattern, kinds) == _expected(pattern, kinds)


_KIND_PAIRS = _cases(list(combinations(KINDS, 2)))


@pytest.mark.parametrize(("ask", "pattern", "kinds"), _KIND_PAIRS, indirect=["ask"])
def test_each_pair_of_kinds_is_grouped_by(ask, pattern, kinds):
    assert _groups(ask, pattern, kinds) == _expected(pattern, kinds)


_KINDS_AT_ONCE = _cases([tuple(KINDS), tuple(CLICKHOUSE_KINDS)])


@pytest.mark.parametrize(("ask", "pattern", "kinds"), _KINDS_AT_ONCE, indirect=["ask"])
def test_every_kind_at_once_is_grouped_by(ask, pattern, kinds):
    """The statement of the docs' Arrow table as it was first written."""
    assert _groups(ask, pattern, kinds) == _expected(pattern, kinds)


FUNCTIONS: dict[str, Callable[[Row], Any]] = {
    "startNode(r)": lambda e: ("node", e[0]),
    "endNode(r)": lambda e: ("node", e[1]),
    "nodes(path)": lambda e: (("node", e[0]), ("node", e[1])),
    "relationships(path)": lambda e: (_rel(e),),
    "length(path)": lambda _e: 1,
    "type(r)": lambda _e: "MOVES",
}
_FUNCTIONS_READ = [
    (engine, pattern, returned)
    for engine in ENGINES
    for pattern in ("junction", "several relationships", "no type")
    for returned in FUNCTIONS
    if engine != "clickhouse" or "path" not in returned
]


@pytest.mark.parametrize(("ask", "pattern", "returned"), _FUNCTIONS_READ, indirect=["ask"])
def test_a_function_of_a_graph_value_is_grouped_by(ask, pattern, returned):
    """startNode(r), nodes(path) and the like are keys of their own."""
    value = FUNCTIONS[returned]
    columns, match = PATTERNS[pattern]
    got = ask(_label_map(columns), f"{match} RETURN {returned} AS of, count(*) AS n")
    assert Counter({_plain(of): n for of, n in got}) == Counter(map(value, _rows(pattern)))
    assert len(got) == len({value(e) for e in _rows(pattern)})


@pytest.mark.parametrize("pattern", ["junction", "several relationships", "no type"])
def test_a_grouped_relationship_is_ordered_by_its_property(ask, pattern):
    columns, match = PATTERNS[pattern]
    got = ask(
        _label_map(columns), f"{match} WHERE r.g > 0 RETURN r, count(*) AS n ORDER BY r.g DESC"
    )
    held = sorted((e for e in _rows(pattern) if e[2] is not None), key=lambda e: -(e[2] or 0))
    assert [(_plain(r), n) for r, n in got] == [(_rel(e), 1) for e in held]


#: ClickHouse names a CTE's column of a joined table ``p.id``, which a node a WITH carries from a
#: junction is not read by, with no aggregate either: its case of one is the foreign key's.
_CARRIED = [
    case
    for case in _cases([("rel",), ("path",), ("node", "rel"), ("rel", "path")])
    if case.id not in ("clickhouse-junction-node-rel", "clickhouse-no type-node-rel")
]


@pytest.mark.parametrize(("ask", "pattern", "kinds"), _CARRIED, indirect=["ask"])
@pytest.mark.parametrize("renamed", [False, True], ids=["as named", "renamed"])
def test_a_with_groups_by_a_graph_value(ask, pattern, kinds, renamed):
    names = {"rel": "r", "path": "path", "node": "p"}
    columns, match = PATTERNS[pattern]
    keys = [f"{names[k]}_2" if renamed else names[k] for k in kinds]
    carried = ", ".join(f"{names[k]} AS {names[k]}_2" if renamed else names[k] for k in kinds)
    got = ask(
        _label_map(columns),
        f"{match} WITH {carried}, collect(v.id) AS xs RETURN {', '.join(keys)}, xs",
    )
    assert Counter(
        (*map(_plain, values), tuple(sorted(_plain(xs)))) for *values, xs in got
    ) == _expected(pattern, kinds)


_EACH_WAY = [
    (engine, start)
    for engine in ENGINES
    for start in ("MATCH (a:People)", "MATCH (a:People) OPTIONAL MATCH (a)")
    if engine != "clickhouse" or "OPTIONAL" not in start
]


@pytest.mark.parametrize(("ask", "start"), _EACH_WAY, indirect=["ask"])
@pytest.mark.parametrize("kinds", [("boss",), ("pair",)])
def test_a_relationship_met_from_both_ends_is_one_group(ask, start, kinds):
    """An undirected hop meets a relationship once from each end: one relationship, two rows."""
    met = Counter(
        (min(a, b), max(a, b)) if b else None
        for a, bs in _around(kinds).items()
        for b in bs or ([None] if "OPTIONAL" in start else [])
    )
    got = ask(_people_map(kinds), f"{start}-[r:KNOWS]-(b:People) RETURN r, count(*) AS n")
    carried = ask(
        _people_map(kinds),
        f"{start}-[r:KNOWS]-(b:People) WITH r, count(*) AS n RETURN r, type(r), n",
    )
    assert Counter((_plain(r), n) for r, _, n in carried) == Counter((_plain(r), n) for r, n in got)
    assert {(r is None, kind) for r, kind, _ in carried} == {
        (k is None, k and "KNOWS") for k in met
    }
    assert len(got) == len(met)
    assert {None if r is None else tuple(sorted(_plain(r)[1:3])): n for r, n in got} == met


@pytest.mark.parametrize("rest", ["RETURN n, count(*) AS c", "WITH n, count(*) AS c RETURN n, c"])
@pytest.mark.parametrize("match", ["MATCH (n)", "MATCH (n:Papers|Venues)"])
def test_a_node_of_several_labels_is_grouped_by(ask, match, rest):
    nodes = [("Shop:Papers", p) for p in PAPER_IDS] + [("Shop:Venues", v) for v in NAMES]
    if match == "MATCH (n)":
        nodes += [("Shop:Mv", row[0]) for row in ROWS[3]]
    got = ask(_label_map(("a",)), f"{match} {rest}")
    assert Counter((n.label, n.properties["id"], c) for n, c in got) == (
        Counter((*node, 1) for node in nodes)
    )


def test_a_constant_beside_an_aggregate_of_no_rows_answers_no_group(ask):
    """A constant is a grouping key: no rows are no groups, where an aggregate alone answers one."""
    empty = f"{TYPED} WHERE p.id > 99"
    assert ask(_label_map(("f",)), f"{empty} RETURN count(*) AS n, 1 AS one") == []
    assert ask(_label_map(("f",)), f"{empty} RETURN count(*) AS n, -1 AS neg") == []
    assert ask(_label_map(("f",)), f"{empty} RETURN true AS bool, count(*) AS n") == []
    assert ask(_label_map(("f",)), f"{empty} RETURN count(*) AS n") == [(0,)]
