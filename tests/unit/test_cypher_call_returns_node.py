# Copyright (c) 2026 Kenneth Stott
# Canary: 4eb96c01-5ae2-4012-85ba-a0a8ff20d9b4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a CALL { } body returns is the statement's own variable after it (REQ-2168): a node,
relationship or path is returned, read, compared and matched on as one a MATCH binds, whatever
labels it has, whether the body imports variables or not, and a UNION in the body keeps each once.
A labelled node failed with "Referenced table not found", an open one, a relationship and a path
were answered as JSON text, and an open hop in a correlated body was not tied to its row."""

# Requirements: REQ-2168, REQ-573, REQ-348

from __future__ import annotations

from collections import Counter

import pytest
import sqlglot
from psycopg.types.string import TextLoader
from sqlglot import exp

from provisa.cypher.parser import parse_cypher
from provisa.ephemeral.read import walkable
from provisa.gql.assembler import assemble_rows, take_overrun
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.translator import cypher_to_sql
from provisa.gql.translator_types import CypherTranslateError, PathDepthExceeded
from provisa.transpiler.transpile import transpile
from tests.unit import test_cypher_untyped_distinct_pg as shapes
from tests.unit.ephemeral_harness import Session
from tests.unit import test_far_end_served as served
from tests.unit.test_cypher_union_open_ends import (
    COLUMNS,
    DOMAINS,
    HAS_COLUMN,
    IN_DOMAIN,
    LINKS,
    NODES,
    _compiled,
    _nodes,
    _paths,
    _rels,
    pg,  # noqa: F401  # the graph's tables on a real PostgreSQL
    said,
)

pytestmark = pytest.mark.unit

ALL = IN_DOMAIN | LINKS | HAS_COLUMN
TERM_RELS = IN_DOMAIN | LINKS
TITLES = {"Domains|sales": "Sales", "Domains|hr": "HR"}
NAMES = {f"Terms|{i}": f"t{i}" for i in (1, 2, 3)}


def _hops(rels, *at) -> Counter:
    return Counter(tuple(r[i] for i in at) for r in rels)


def _whole(rels) -> Counter:
    return Counter((r[1], r, r[2]) for r in rels)


_LABELLED = "CALL { MATCH (n:Terms) RETURN n }"
_OPEN = "CALL { MATCH (n) RETURN n }"
_UNION = "CALL { MATCH (n:Domains) RETURN n UNION MATCH (:Terms)-[]->(n:Domains) RETURN n }"
_MIXED = "CALL { MATCH (n:Terms) RETURN n UNION MATCH (n) RETURN n }"
_REL = "CALL { MATCH (:Terms)-[r:IN_DOMAIN]->(:Domains) RETURN r }"
_OPEN_REL = "CALL { MATCH (:Terms)-[r]->() RETURN r }"
_REL_UNION = "CALL { MATCH (:Terms)-[r:IN_DOMAIN]->(:Domains) RETURN r UNION MATCH (:Terms)-[r]->() RETURN r }"
_PATH_UNION = (
    "CALL { MATCH p = (:Terms)-[:IN_DOMAIN]->(:Domains) RETURN p "
    "UNION MATCH p = (:Terms)-[]->() RETURN p }"
)
_EACH = "MATCH (a:Terms) CALL { WITH a MATCH (a)-[r:IN_DOMAIN]->(b:Domains) RETURN r, b }"
_EACH_OPEN = "MATCH (a:Terms) CALL { WITH a MATCH (a)-[r]->(b) RETURN r, b }"
_EACH_UNION = (
    "MATCH (a:Terms) CALL { WITH a MATCH (a)-[:KIND_OF|PART_OF]->(b:Terms) RETURN b "
    "UNION WITH a MATCH (a)-[]->(b) RETURN b }"
)

#: Each statement, and the rows it answers.
STATEMENTS = {
    # The body stands alone.
    "labelled node": (f"{_LABELLED} RETURN n", _nodes(NODES)),
    "labelled node read": (
        f"{_LABELLED} RETURN n.name, labels(n)",
        Counter((f"t{i}", ("Terms",)) for i in (1, 2, 3)),
    ),
    "labelled node filtered": (
        f"{_LABELLED} WITH n WHERE n.id > 1 RETURN n.id",
        Counter([(2,), (3,)]),
    ),
    "labelled node matched on": (
        f"{_LABELLED} MATCH (n)-[:IN_DOMAIN]->(d:Domains) RETURN n, d",
        _hops(IN_DOMAIN, 1, 2),
    ),
    "labelled node matched on, open": (
        f"{_LABELLED} MATCH (n)-[r]->(c) RETURN n, r, c",
        _whole(TERM_RELS),
    ),
    "labelled node of a walk": (
        f"{_LABELLED} MATCH (n)-[:KIND_OF|PART_OF*1..3]->(c:Terms) RETURN n, c",
        Counter([("Terms|2", "Terms|1"), ("Terms|3", "Terms|2"), ("Terms|3", "Terms|1")]),
    ),
    "labelled node compared": (f"{_LABELLED} MATCH (m:Terms) WHERE m = n RETURN m", _nodes(NODES)),
    "labelled node counted": (f"{_LABELLED} RETURN count(n)", Counter([(3,)])),
    "ordered and limited in the body": (
        "CALL { MATCH (n:Terms) RETURN n ORDER BY n.id DESC LIMIT 2 } RETURN n",
        _nodes({"Terms|2", "Terms|3"}),
    ),
    "ordered and limited outside": (
        f"{_LABELLED} RETURN n ORDER BY n.id DESC SKIP 1 LIMIT 1",
        _nodes({"Terms|2"}),
    ),
    "open node": (f"{_OPEN} RETURN n", _nodes(NODES | DOMAINS | COLUMNS)),
    "open node read": (
        f"{_OPEN} RETURN n.title, labels(n)",
        Counter({(None, ("Terms",)): 3, (None, ("TableColumns",)): 2})
        + Counter((t, ("Domains",)) for t in TITLES.values()),
    ),
    "open node matched on": (f"{_OPEN} MATCH (n)-[r]->(c) RETURN n, r, c", _whole(ALL)),
    "open node matched on by type": (
        f"{_OPEN} MATCH (n)-[:IN_DOMAIN]->(d:Domains) RETURN n, d",
        _hops(IN_DOMAIN, 1, 2),
    ),
    "open node given a label": (f"{_OPEN} MATCH (n:Domains) RETURN n", _nodes(DOMAINS)),
    "open node compared": (
        f"{_OPEN} MATCH (m:Domains) WHERE m = n RETURN m, n",
        Counter((d, d) for d in DOMAINS),
    ),
    "typed relationship": (
        f"{_REL} RETURN type(r), r, startNode(r), endNode(r).title",
        Counter(("IN_DOMAIN", r, r[1], TITLES[r[2]]) for r in IN_DOMAIN),
    ),
    "typed relationship matched on": (
        f"{_REL} MATCH (x)-[r]->(y) RETURN x, r, y",
        _whole(IN_DOMAIN),
    ),
    "open relationship": (
        f"{_OPEN_REL} RETURN r, type(r)",
        _hops([(r, r[0]) for r in TERM_RELS], 0, 1),
    ),
    "open relationship matched on": (
        f"{_OPEN_REL} MATCH (x)-[r]->(y) RETURN x, r, y",
        _whole(TERM_RELS),
    ),
    "path": (
        "CALL { MATCH p = (:Terms)-[:IN_DOMAIN]->(:Domains) RETURN p } RETURN p",
        _paths(IN_DOMAIN),
    ),
    "path read": (
        "CALL { MATCH p = (:Terms)-[]->() RETURN p } RETURN length(p), size(nodes(p))",
        Counter({(1, 2): 5}),
    ),
    "shortest path": (
        "CALL { MATCH p = shortestPath((:Terms {id: 3})-[:KIND_OF|PART_OF*1..4]->(:Terms {id: 1})) "
        "RETURN p } RETURN length(p)",
        Counter([(2,)]),
    ),
    "everything": (f"{_LABELLED} RETURN *", _nodes(NODES)),
    "two bodies": (
        f"{_LABELLED} CALL {{ MATCH (d:Domains) RETURN d }} RETURN n, d",
        Counter((n, d) for n in NODES for d in DOMAINS),
    ),
    "a body on what the one before it returned": (
        f"{_LABELLED} CALL {{ WITH n MATCH (n)-[:IN_DOMAIN]->(d) RETURN d }} RETURN n, d",
        _hops(IN_DOMAIN, 1, 2),
    ),
    "open node of a walk": (
        f"{_OPEN} MATCH (n)-[:KIND_OF|PART_OF*1..3]->(c) RETURN n, c",
        Counter([("Terms|2", "Terms|1"), ("Terms|3", "Terms|2"), ("Terms|3", "Terms|1")]),
    ),
    "matched on from its far end": (
        "CALL { MATCH (d:Domains) RETURN d } MATCH (n)-[r]->(d) RETURN n, r, d",
        _whole(IN_DOMAIN),
    ),
    "matched on by two hops": (
        f"{_LABELLED} MATCH (n)-[]->(d)-[:HAS_COLUMN]->(c) RETURN n, c",
        Counter((r[1], h[2]) for r in IN_DOMAIN for h in HAS_COLUMN if h[1] == r[2]),
    ),
    # A UNION in it.
    "union": (f"{_UNION} RETURN n, n.title", Counter(TITLES.items())),
    "union, however each part reads it": (f"{_MIXED} RETURN n", _nodes(NODES | DOMAINS | COLUMNS)),
    "union all": (
        f"{_MIXED.replace('UNION', 'UNION ALL')} RETURN n",
        _nodes(NODES) + _nodes(NODES | DOMAINS | COLUMNS),
    ),
    "union matched on": (f"{_UNION} MATCH (n)-[r]->(c) RETURN n, r, c", _whole(HAS_COLUMN)),
    "union matched on by type": (
        f"{_MIXED} MATCH (n)-[:IN_DOMAIN]->(d:Domains) RETURN n, d",
        _hops(IN_DOMAIN, 1, 2),
    ),
    "union compared": (f"{_UNION} MATCH (m:Domains) WHERE m = n RETURN m", _nodes(DOMAINS)),
    "union filtered by number": (
        "CALL { MATCH (n:Terms) RETURN n UNION MATCH (n:Terms) RETURN n } "
        "WITH n WHERE n.id > 1 RETURN n",
        _nodes({"Terms|2", "Terms|3"}),
    ),
    "union filtered by label": (f"{_MIXED} WITH n WHERE n:Domains RETURN n", _nodes(DOMAINS)),
    "union of relationships": (f"{_REL_UNION} RETURN r", _rels(TERM_RELS)),
    "union of relationships matched on": (
        f"{_REL_UNION} MATCH (x)-[r]->(y) RETURN x, r, y",
        _whole(TERM_RELS),
    ),
    "union's labels": (f"{_UNION} RETURN labels(n)", Counter({(("Domains",),): 2})),
    "union of paths": (f"{_PATH_UNION} RETURN p", _paths(TERM_RELS)),
    "union of a node and a relationship": (
        "CALL { MATCH (n:Domains) RETURN n UNION MATCH ()-[n:IN_DOMAIN]->() RETURN n } RETURN n",
        _nodes(DOMAINS) + _rels(IN_DOMAIN),
    ),
    # It goes on from each row.
    "each row's node": (f"{_EACH} RETURN a, r, b", _whole(IN_DOMAIN)),
    "each row's node read": (
        f"{_EACH} RETURN a.name, b.title, type(r)",
        Counter((NAMES[r[1]], TITLES[r[2]], r[0]) for r in IN_DOMAIN),
    ),
    "each row's node matched on": (
        f"{_EACH} MATCH (b)-[:HAS_COLUMN]->(c:TableColumns) RETURN a, c",
        Counter((r[1], h[2]) for r in IN_DOMAIN for h in HAS_COLUMN if h[1] == r[2]),
    ),
    "each row's open end": (f"{_EACH_OPEN} RETURN a, r, b", _whole(TERM_RELS)),
    "each row's open end's labels": (
        f"{_EACH_OPEN} RETURN a, labels(b)",
        Counter((r[1], (r[2].split("|")[0],)) for r in TERM_RELS),
    ),
    "each open row's open end": (
        "MATCH (a) CALL { WITH a MATCH (a)-[r]->(b) RETURN r, b } RETURN a, r, b",
        _whole(ALL),
    ),
    "each open row's node of a type": (
        "MATCH (a) CALL { WITH a MATCH (a)-[:IN_DOMAIN]->(b:Domains) RETURN b } RETURN a, b",
        _hops(IN_DOMAIN, 1, 2),
    ),
    "each row's path": (
        "MATCH (a:Terms) CALL { WITH a MATCH p = (a)-[]->() RETURN p } RETURN p",
        _paths(TERM_RELS),
    ),
    "each row's walk": (
        "MATCH (a:Terms) CALL { WITH a MATCH (a)-[:KIND_OF|PART_OF*]->(b:Terms) RETURN b } "
        "RETURN a, b",
        Counter([("Terms|2", "Terms|1"), ("Terms|3", "Terms|2"), ("Terms|3", "Terms|1")]),
    ),
    "each row's union": (f"{_EACH_UNION} RETURN a, b", _hops(TERM_RELS, 1, 2)),
    "each row's union all": (
        f"{_EACH_UNION.replace('UNION', 'UNION ALL')} RETURN a, b",
        _hops(TERM_RELS, 1, 2) + _hops(LINKS, 1, 2),
    ),
    "each row's count": (
        "MATCH (a:Terms) CALL { WITH a MATCH (a)-[]->(b) RETURN count(b) AS k } RETURN a, k",
        Counter([("Terms|1", 1), ("Terms|2", 2), ("Terms|3", 2)]),
    ),
    "each row's first": (
        "MATCH (a:Terms) CALL { WITH a MATCH (a)-[]->(b) RETURN b ORDER BY b.id LIMIT 1 } "
        "RETURN a, b",
        Counter([("Terms|1", "Domains|sales"), ("Terms|2", "Terms|1"), ("Terms|3", "Terms|2")]),
    ),
    "none for a row": (
        "MATCH (a:Terms) CALL { WITH a OPTIONAL MATCH (a)-[:KIND_OF]->(b:Terms) RETURN b } "
        "RETURN a, b, b.name",
        Counter([("Terms|1", None, None), ("Terms|2", "Terms|1", "t1"), ("Terms|3", None, None)]),
    ),
    "the row's own node": (
        "MATCH (a:Terms) CALL { WITH a RETURN a AS b } RETURN a, b",
        Counter((n, n) for n in NODES),
    ),
    "a body in a body": (
        "MATCH (a:Terms) CALL { WITH a MATCH (a)-[:IN_DOMAIN]->(d:Domains) "
        "CALL { WITH d MATCH (d)-[:HAS_COLUMN]->(t:TableColumns) RETURN t } RETURN t } RETURN a, t",
        Counter((r[1], h[2]) for r in IN_DOMAIN for h in HAS_COLUMN if h[1] == r[2]),
    ),
    "grouped by what it returned": (
        f"{_EACH} WITH b, count(*) AS k RETURN b, k",
        Counter([("Domains|sales", 2), ("Domains|hr", 1)]),
    ),
}


def _counted(rows: list[dict], kinds: dict) -> Counter:
    held = assemble_rows(take_overrun(rows), kinds)
    return Counter(tuple(said(v) for v in row.values()) for row in held)


def _answer(query: str, params: dict | None = None, label_map=None) -> Counter:
    label_map = label_map or shapes._label_map()
    tree, ordered, kinds = cypher_to_sql(parse_cypher(query), label_map, params or {})
    semantic = apply_graph_rewrites(tree, kinds, label_map).sql(dialect="postgres")
    values = [(params or {})[name] for name in ordered]
    cur = shapes._world().execute(transpile(semantic, "duckdb", generated=True), values)
    names = [d[0] for d in cur.description]
    return _counted([dict(zip(names, r)) for r in cur.fetchall()], kinds)


@pytest.mark.parametrize("name", STATEMENTS)
def test_duckdb_answers_what_the_body_returns(name):
    query, wanted = STATEMENTS[name]
    assert _answer(query) == wanted


#: Read where no graph session is alone: over HTTP and Bolt a walk between two open ends is refused,
#: with a CALL or without one (test_a_served_walk_between_open_ends_is_refused).
_UNSERVED = "open node of a walk"


@pytest.mark.parametrize("name", [n for n in STATEMENTS if n != _UNSERVED])
def test_the_map_http_and_bolt_serve_answers_the_same_rows(name):
    query, wanted = STATEMENTS[name]
    assert _answer(query, label_map=walkable(shapes._label_map())) == wanted


def test_a_served_walk_between_open_ends_is_refused():
    with pytest.raises(CypherTranslateError, match="require labeled source and target nodes"):
        _answer(STATEMENTS[_UNSERVED][0], label_map=walkable(shapes._label_map()))


@pytest.mark.parametrize(
    "statement",
    [
        "CALL { MATCH (o:Orders) RETURN o } MATCH (o)-[r]-(l) RETURN o, r, l",
        "MATCH (o:Orders) WITH o MATCH (o)<-[r]-(l) RETURN r",
        "MATCH (o:Orders) CALL { WITH o MATCH (o)<-[r]-(l) RETURN r } RETURN r",
        "MATCH (o:Orders) CALL { WITH o MATCH (o)<-[:IS_ORDER]-(l:OrderLines) RETURN l "
        "UNION WITH o MATCH (o)<-[]-(l) RETURN l } RETURN l",
    ],
)
def test_a_carried_nodes_hop_to_any_node_is_along_its_relationship(statement):
    """REQ-603: joined on the table's key, which the relationship guard reads, for a role held to
    the registered relationships, over the map HTTP and Bolt serve."""
    line_of = served._relationship(
        "line-of", served._LINES, "order_id", served._ORDERS, "id", computed_cypher_alias="IS_ORDER"
    )
    role = served._surfaces(relationships=(line_of,))
    role.graph = walkable(role.graph)
    assert role.cypher(statement) == []


@pytest.mark.parametrize("name", STATEMENTS)
def test_postgresql_answers_the_same_rows(pg, name):  # noqa: F811
    query, wanted = STATEMENTS[name]
    semantic, kinds = _compiled(query, shapes._label_map())
    tree = sqlglot.parse_one(
        transpile(semantic, "postgres", generated=True, json_build_object=True), read="postgres"
    )
    for table in tree.find_all(exp.Table):
        if table.db:
            table.set("catalog", None)
            table.set("db", exp.to_identifier(f"union_{table.db}", quoted=True))
    # JSON as the server's own reads hand it on: its text.
    with pg.cursor() as cur:
        for held in ("json", "jsonb"):
            cur.adapters.register_loader(held, TextLoader)
        rows = cur.execute(tree.sql(dialect="postgres").encode()).fetchall()
    assert _counted(rows, kinds) == wanted


@pytest.mark.parametrize(
    "query, wanted",
    [
        (
            "MATCH (a:Terms) WHERE a.id > $low CALL { WITH a MATCH (a)-[:IN_DOMAIN]->(b:Domains) "
            "WHERE b.title = $title RETURN b } RETURN a, b LIMIT $most",
            Counter([("Terms|2", "Domains|sales")]),
        ),
        (
            "MATCH (a:Terms) WHERE a.id > $low CALL { WITH a MATCH (a)-[:IN_DOMAIN]->(b:Domains) "
            "WHERE b.title = $title RETURN b.title AS t } RETURN a, t LIMIT $most",
            Counter([("Terms|2", "Sales")]),
        ),
        (
            "CALL { MATCH (n:Domains) WHERE n.title = $title RETURN n UNION "
            "MATCH (n:Terms) WHERE n.id > $low RETURN n } RETURN n LIMIT $most",
            _nodes({"Domains|sales", "Terms|2", "Terms|3"}),
        ),
    ],
    ids=["a node", "a value", "a union"],
)
def test_one_statement_numbers_its_parameters_once(query, wanted):
    assert _answer(query, {"title": "Sales", "low": 1, "most": 9}) == wanted


@pytest.mark.parametrize(
    "query",
    [
        "CALL { MATCH (:Terms {id: 3})-[:KIND_OF|PART_OF*]->(n:Terms) RETURN n } RETURN n",
        "MATCH (a:Terms) CALL { WITH a MATCH (a)-[:KIND_OF|PART_OF*]->(n:Terms) RETURN n } RETURN n",
        "CALL { MATCH (n:Domains) RETURN n "
        "UNION MATCH (:Terms {id: 3})-[:KIND_OF|PART_OF*]->(n:Terms) RETURN n } RETURN n",
        "MATCH (a:Domains) CALL { MATCH (:Terms {id: 3})-[:KIND_OF|PART_OF*]->(n:Terms) RETURN n } "
        "RETURN n",
    ],
    ids=["alone", "each row's", "in a union", "beside rows"],
)
def test_a_bodys_walk_cut_at_the_maximum_depth_fails_the_statement(monkeypatch, query):
    assert _answer(query)
    monkeypatch.setenv("PROVISA_GRAPH_DEPTH_LIMIT", "1")
    with pytest.raises(PathDepthExceeded):
        _answer(query)


@pytest.mark.parametrize(
    "query, why",
    [
        ("MATCH (a:Terms) CALL { MATCH (a:Domains) RETURN a } RETURN a", "already binds"),
        ("MATCH (a:Terms) CALL { WITH q MATCH (q)-[]->(b) RETURN b } RETURN b", "binds no q"),
    ],
    ids=["a name the statement binds", "a name it does not"],
)
def test_a_body_the_statement_cannot_hold_is_refused_by_name(query, why):
    with pytest.raises(CypherTranslateError, match=why):
        _answer(query)


@pytest.mark.parametrize(
    "query, wanted",
    [
        ("CALL { MATCH (n) RETURN n } RETURN n.x", [(1,), (2,)]),
        ("CALL { MATCH (n:A) RETURN n UNION MATCH (n) RETURN n } RETURN n.x", [(1,), (2,)]),
        ("CALL { MATCH (n) RETURN n } MATCH (n)-[r]->(c) RETURN n.x, r.w, c.x", [(1, 3, 2)]),
        ("CALL { MATCH (n) RETURN n } MATCH (n)-[*1..2]->(c) RETURN n.x, c.x", [(1, 2)]),
        (
            "MATCH (a:A) CALL { WITH a MATCH (a)-[:R]->(b) RETURN b "
            "UNION WITH a MATCH (a)-[]->(b) RETURN b } RETURN a.x, b.x",
            [(1, 2)],
        ),
        ("MATCH (a:A) CALL { WITH a MATCH (a)-[*1..2]->(b) RETURN b } RETURN a.x, b.x", [(1, 2)]),
    ],
)
def test_a_sessions_nodes_go_on_from_a_body(monkeypatch, query, wanted):
    s = Session(monkeypatch, {})
    s.run("CREATE (:A {x: 1})-[:R {w: 3}]->(:C {x: 2})")
    assert Counter(tuple(r.values()) for r in s.run(query)) == Counter(wanted)
