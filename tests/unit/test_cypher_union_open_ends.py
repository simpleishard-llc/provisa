# Copyright (c) 2026 Kenneth Stott
# Canary: 302651f3-d48a-407f-9740-f6970cffda15
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Each node, relationship or path a branch of a Cypher UNION returns is one column of it, whatever
labels the branch names and whatever the same column is in another branch (REQ-2168). A branch
whose ends are labelled reads each end's table, one with an open end a union of every label's rows,
and each was built as the last branch's was: "Set operations can only apply to expressions with the
same number of result columns". UNION keeps each of them once, however the branches read it."""

# Requirements: REQ-2168, REQ-345, REQ-349, REQ-350

from __future__ import annotations

from collections import Counter
from typing import Any

import psycopg
import pytest
import sqlglot
from psycopg.rows import dict_row
from sqlglot import exp

from provisa.api.rest.cypher_drawing import graph_columns
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput
from provisa.core import engine_memory
from provisa.cypher.parser import parse_cypher
from provisa.gql.assembler import Edge, Node, Path, assemble_rows, take_overrun
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.gql.translator_types import PathDepthExceeded
from provisa.transpiler.transpile import transpile
from tests.unit import test_cypher_untyped_distinct_pg as shapes
from tests.unit.ephemeral_harness import Session

pytestmark = pytest.mark.unit

_HOP = "(a:Terms)-[r:IN_DOMAIN]->(b:Domains)"
_FAR_OPEN = "(a:Terms)-[r]->(b)"
_OPEN = "(a)-[r]->(b)"

NODES = {f"Terms|{i}" for i in (1, 2, 3)}
DOMAINS = {"Domains|sales", "Domains|hr"}
COLUMNS = {"TableColumns|orders.id", "TableColumns|staff.id"}
IN_DOMAIN = {
    ("IN_DOMAIN", "Terms|1", "Domains|sales"),
    ("IN_DOMAIN", "Terms|2", "Domains|sales"),
    ("IN_DOMAIN", "Terms|3", "Domains|hr"),
}
LINKS = {("KIND_OF", "Terms|2", "Terms|1"), ("PART_OF", "Terms|3", "Terms|2")}
HAS_COLUMN = {
    ("HAS_COLUMN", "Domains|sales", "TableColumns|orders.id"),
    ("HAS_COLUMN", "Domains|hr", "TableColumns|staff.id"),
}


def _rels(rels: set[tuple]) -> Counter:
    return Counter((r,) for r in rels)


def _ends(rels: set[tuple]) -> Counter:
    return Counter((r[1], r, r[2]) for r in rels)


def _paths(rels: set[tuple]) -> Counter:
    return Counter((((r[1], r[2]), (r,)),) for r in rels)


def _nodes(ids: set[str]) -> Counter:
    return Counter((i,) for i in ids)


#: Two branches, and the rows each answers.
BRANCHES = {
    "nodes": (
        ("MATCH (n:Terms) RETURN n", _nodes(NODES)),
        ("MATCH (n) RETURN n", _nodes(NODES | DOMAINS | COLUMNS)),
    ),
    "a hop's end": (
        ("MATCH (b:Domains) RETURN b", _nodes(DOMAINS)),
        ("MATCH (t:Terms {id: 3})-[]->(b) RETURN b", _nodes({"Terms|2", "Domains|hr"})),
    ),
    "relationships": (
        (f"MATCH {_HOP} RETURN r", _rels(IN_DOMAIN)),
        (f"MATCH {_FAR_OPEN} RETURN r", _rels(IN_DOMAIN | LINKS)),
    ),
    "ends and relationship, one end open": (
        (f"MATCH {_HOP} RETURN a, r, b", _ends(IN_DOMAIN)),
        (f"MATCH {_FAR_OPEN} RETURN a, r, b", _ends(IN_DOMAIN | LINKS)),
    ),
    "ends and relationship, both open": (
        (f"MATCH {_HOP} RETURN a, r, b", _ends(IN_DOMAIN)),
        (f"MATCH {_OPEN} RETURN a, r, b", _ends(IN_DOMAIN | LINKS | HAS_COLUMN)),
    ),
    "paths": (
        (f"MATCH p = {_HOP} RETURN p", _paths(IN_DOMAIN)),
        (f"MATCH p = {_OPEN} RETURN p", _paths(IN_DOMAIN | LINKS | HAS_COLUMN)),
    ),
    "a path and a walk": (
        (f"MATCH p = {_HOP} RETURN p", _paths(IN_DOMAIN)),
        ("MATCH p = (a:Terms)-[*1..1]->(b:Domains) RETURN p", _paths(IN_DOMAIN)),
    ),
    "a node and a relationship": (
        ("MATCH (n:Terms) RETURN n", _nodes(NODES)),
        ("MATCH (:Terms)-[n:IN_DOMAIN]->(:Domains) RETURN n", _rels(IN_DOMAIN)),
    ),
    "a node and an open relationship": (
        ("MATCH (n:Terms) RETURN n", _nodes(NODES)),
        ("MATCH ()-[n]->() RETURN n", _rels(IN_DOMAIN | LINKS | HAS_COLUMN)),
    ),
    "a node and a path": (
        ("MATCH (n:Terms) RETURN n", _nodes(NODES)),
        (f"MATCH n = {_HOP} RETURN n", _paths(IN_DOMAIN)),
    ),
    "a relationship and a list of them": (
        ("MATCH (:Terms)-[n:IN_DOMAIN]->(:Domains) RETURN n", _rels(IN_DOMAIN)),
        (
            "MATCH (:Terms)-[n:IN_DOMAIN*1..1]->(:Domains) RETURN n",
            Counter(((r,),) for r in IN_DOMAIN),
        ),
    ),
    "null and nodes": (
        ("RETURN null AS n", Counter([(None,)])),
        ("MATCH (n:Domains) RETURN n", _nodes(DOMAINS)),
    ),
}


def said(value: Any) -> Any:
    """What a returned value is: a node by its id, a relationship by its type and ends, a path by
    its nodes and relationships, a list by its items, any other as it is."""
    if isinstance(value, Node):
        assert value.label and value.properties, value
        return value.id
    if isinstance(value, Edge):
        return (value.type, value.start_node.id, value.end_node.id)
    if isinstance(value, Path):
        return (tuple(map(said, value.nodes)), tuple(map(said, value.edges)))
    return tuple(map(said, value)) if isinstance(value, list) else value


def _compiled(query: str, label_map: CypherLabelMap) -> tuple[str, dict]:
    tree, _, kinds = cypher_to_sql(parse_cypher(query), label_map, {})
    return apply_graph_rewrites(tree, kinds, label_map).sql(dialect="postgres"), kinds


def _run(con: Any, query: str, label_map: CypherLabelMap) -> list[dict]:
    semantic, kinds = _compiled(query, label_map)
    cur = con.execute(transpile(semantic, "duckdb", generated=True))
    names = [d[0] for d in cur.description]
    return assemble_rows(take_overrun([dict(zip(names, r)) for r in cur.fetchall()]), kinds)


def _answer(query: str) -> Counter:
    rows = _run(shapes._world(), query, shapes._label_map())
    return Counter(tuple(said(v) for v in row.values()) for row in rows)


@pytest.mark.parametrize("order", [1, -1], ids=["as listed", "reversed"])
@pytest.mark.parametrize("name", BRANCHES)
def test_union_all_answers_every_row_of_each_branch(name, order):
    branches = BRANCHES[name][::order]
    got = _answer(" UNION ALL ".join(query for query, _ in branches))
    assert got == branches[0][1] + branches[1][1]


@pytest.mark.parametrize("order", [1, -1], ids=["as listed", "reversed"])
@pytest.mark.parametrize("name", BRANCHES)
def test_union_keeps_each_row_once_however_its_branch_reads_it(name, order):
    branches = BRANCHES[name][::order]
    got = _answer(" UNION ".join(query for query, _ in branches))
    assert got == branches[0][1] | branches[1][1]


@pytest.mark.parametrize("union", ["UNION ALL", "UNION"])
def test_three_branches_each_of_its_own_kind(union):
    parts = [
        "MATCH (n:Terms) RETURN n ORDER BY n.id DESC LIMIT 1",
        "MATCH ()-[n:HAS_COLUMN]->() RETURN n",
        f"MATCH n = {_HOP} RETURN n",
    ]
    wanted = _nodes({"Terms|3"}) + _rels(HAS_COLUMN) + _paths(IN_DOMAIN)
    assert _answer(f" {union} ".join(parts)) == wanted
    assert _answer(f" {union} ".join(parts[::-1])) == wanted


def test_each_branch_with_modifiers_of_its_own_is_kept_once():
    part = "MATCH (n:Terms) RETURN n AS Held ORDER BY n.id LIMIT 2"
    assert _answer(f"{part} UNION {part}") == _nodes({"Terms|1", "Terms|2"})


@pytest.mark.parametrize("order", [1, -1], ids=["as listed", "reversed"])
@pytest.mark.parametrize("modifiers", ["", " ORDER BY n.id LIMIT 3"])
@pytest.mark.parametrize("union", ["UNION ALL", "UNION"])
def test_a_walk_cut_at_the_maximum_depth_fails_the_union_by_name(
    monkeypatch, union, modifiers, order
):
    parts = [
        f"MATCH (n:Terms) RETURN n{modifiers}",
        "MATCH (:Terms {id: 3})-[:KIND_OF|PART_OF*]->(n:Terms) RETURN n",
    ][::order]
    query = f" {union} ".join(parts)
    reached = _nodes({"Terms|1", "Terms|2"})
    assert _answer(query) == (_nodes(NODES) if union == "UNION" else _nodes(NODES) + reached)
    monkeypatch.setenv("PROVISA_GRAPH_DEPTH_LIMIT", "1")
    with pytest.raises(PathDepthExceeded):
        _answer(query)


def test_two_relationships_between_one_pair_are_two_rows():
    """A relationship is told apart by its properties, not by its ends alone."""
    con = _pets()
    query = (
        "MATCH (:PetStore:Pets)-[r:TREATED_BY]->(:PetStore:Vets) RETURN r "
        "UNION MATCH (:PetStore:Pets)-[r]->() RETURN r"
    )
    rows = _run(con, query, _pet_map())
    assert Counter(r["r"].properties["id"] for r in rows) == Counter([1, 2, 3])


@pytest.mark.parametrize("name", BRANCHES)
def test_postgresql_compares_no_json(name):
    """PostgreSQL has no equality for json: the rows UNION keeps once are compared as jsonb."""
    query = " UNION ".join(q for q, _ in BRANCHES[name])
    semantic, _ = _compiled(query, shapes._label_map())
    tree = sqlglot.parse_one(
        transpile(semantic, "postgres", generated=True, json_build_object=True), read="postgres"
    )
    assert not [u for u in tree.find_all(exp.Union) if u.args.get("distinct")], tree.sql("postgres")
    distinct = [s for s in tree.find_all(exp.Select) if s.args.get("distinct")]
    assert len(distinct) == 1, tree.sql("postgres")
    for value in (e.unalias() for e in distinct[0].expressions):
        assert isinstance(value, exp.Cast) and value.to.this == exp.DataType.Type.JSONB, value.sql()


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    """The graph's tables on a real PostgreSQL, in schemas of this module's own names."""
    schemas = ("ontology", "meta")
    held = shapes._world()
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True, row_factory=dict_row) as conn:
        for schema in schemas:
            conn.execute(f"CREATE SCHEMA union_{schema}".encode())
        for schema, table in held.execute(
            "SELECT schema_name, table_name FROM duckdb_tables() WHERE database_name = 'provisa_admin'"
        ).fetchall():
            cur = held.execute(f"SELECT * FROM provisa_admin.{schema}.{table}")
            columns = ", ".join(
                f"{d[0]} {'text' if str(d[1]) == 'VARCHAR' else 'int'}" for d in cur.description
            )
            conn.execute(f"CREATE TABLE union_{schema}.{table} ({columns})".encode())
            marks = ", ".join("%s" for _ in cur.description)
            for row in cur.fetchall():
                conn.execute(f"INSERT INTO union_{schema}.{table} VALUES ({marks})".encode(), row)
        yield conn
        for schema in schemas:
            conn.execute(f"DROP SCHEMA union_{schema} CASCADE".encode())


@pytest.mark.parametrize("union", ["UNION ALL", "UNION"])
@pytest.mark.parametrize("order", [1, -1], ids=["as listed", "reversed"])
@pytest.mark.parametrize("name", BRANCHES)
def test_postgresql_answers_the_same_rows(pg, name, order, union):
    branches = BRANCHES[name][::order]
    semantic, kinds = _compiled(f" {union} ".join(q for q, _ in branches), shapes._label_map())
    tree = sqlglot.parse_one(
        transpile(semantic, "postgres", generated=True, json_build_object=True), read="postgres"
    )
    for table in tree.find_all(exp.Table):
        if table.db:
            table.set("catalog", None)
            table.set("db", exp.to_identifier(f"union_{table.db}", quoted=True))
    rows = pg.execute(tree.sql(dialect="postgres").encode()).fetchall()
    got = Counter(tuple(said(v) for v in row.values()) for row in assemble_rows(rows, kinds))
    first, second = branches[0][1], branches[1][1]
    assert got == (first | second if union == "UNION" else first + second)


@pytest.mark.parametrize("union", ["UNION ALL", "UNION"])
def test_a_sessions_nodes_are_told_apart_by_what_they_are(monkeypatch, union):
    s = Session(monkeypatch, {})
    s.run("CREATE (:A {x: 1})-[:R {w: 2}]->(:C {x: 2})")
    rows = s.run(f"MATCH (n:A) RETURN n {union} MATCH (n) RETURN n")
    held = Counter(r["n"]["label"] for r in rows)
    assert held == Counter(["A", "C"] if union == "UNION" else ["A", "A", "C"])
    mixed = s.run(f"MATCH (n:A) RETURN n {union} MATCH ()-[n]->() RETURN n")
    assert Counter(r["n"].get("type", r["n"].get("label")) for r in mixed) == Counter(["A", "R"])


# -- The maintainer's statement (Explore > Cypher, DuckDB, 2026-12-24) ----------------------------

#: One column a node in one branch and a relationship in the other, every end labelled.
STATEMENT = """MATCH (n:Entities:PetValues) WHERE n.reason IS NOT NULL
RETURN DISTINCT "node" AS entity, n, n.reason AS reason
UNION ALL
MATCH (:PetStore:Pets)-[n:TREATED_BY]->(:PetStore:Vets) WHERE n.reason IS NOT NULL
RETURN DISTINCT "relationship" AS entity, n, n.reason AS reason"""

_TABLES = {
    1: ("entities", "pet_values", {"id": "integer", "reason": "varchar"}),
    2: ("pet-store", "pets", {"id": "integer", "name": "varchar"}),
    3: ("pet-store", "vets", {"id": "integer", "name": "varchar"}),
    4: (
        "pet-store",
        "pet_visits",
        {"id": "integer", "pet_id": "integer", "vet_id": "integer", "reason": "varchar"},
    ),
}


def _pet_map() -> CypherLabelMap:
    tables = [
        {
            "id": table_id,
            "source_id": "pg",
            "domain_id": domain,
            "schema_name": "public",
            "table_name": name,
            "columns": [{"column_name": c, "visible_to": ["admin"]} for c in columns],
            "write_ops": [],
            "write_returns_rows": False,
            "write_refused_forms": [],
        }
        for table_id, (domain, name, columns) in _TABLES.items()
    ]
    si = SchemaInput(
        tables=tables,
        relationships=[
            {
                "id": 1,
                "source_table_id": 2,
                "target_table_id": 3,
                "source_column": "id",
                "target_column": "id",
                "cardinality": "one-to-many",
                "alias": "TREATED_BY",
                "graphql_alias": "treatedBy",
                "via_table_id": 4,
                "via_source_column": "pet_id",
                "via_target_column": "vet_id",
                "via_label_source": "fixed",
            }
        ],
        column_types={
            table_id: [
                ColumnMetadata(column_name=c, data_type=t, is_nullable=True)
                for c, t in columns.items()
            ]
            for table_id, (_domain, _name, columns) in _TABLES.items()
        },
        naming_rules=[],
        role={"id": "admin", "capabilities": ["query_development"], "domain_access": ["*"]},
        domains=[
            {"id": "entities", "description": "Entities"},
            {"id": "pet-store", "description": "Pets"},
        ],
    )
    return CypherLabelMap.from_schema(build_context(si), domain_access=["*"], all_tables=tables)


def _pets() -> Any:
    con = engine_memory.connect()
    con.execute("ATTACH ':memory:' AS pg")
    con.execute("CREATE SCHEMA pg.public")
    rows = {
        "pet_values": "(1, 'checkup'), (2, NULL)",
        "pets": "(1, 'Rex'), (2, 'Tom')",
        "vets": "(1, 'Dr A'), (2, 'Dr B')",
        # Rex saw Dr A twice.
        "pet_visits": "(1, 1, 1, 'checkup'), (2, 1, 1, 'limp'), (3, 2, 2, NULL)",
    }
    for _domain, name, columns in _TABLES.values():
        con.execute(
            f"CREATE TABLE pg.public.{name} ({', '.join(f'{c} {t}' for c, t in columns.items())})"
        )
        con.execute(f"INSERT INTO pg.public.{name} VALUES {rows[name]}")
    return con


def test_a_column_holds_a_node_in_one_branch_and_a_relationship_in_another():
    rows = _run(_pets(), STATEMENT, _pet_map())
    got = Counter((r["entity"], type(r["n"]).__name__, r["n"].properties["reason"]) for r in rows)
    assert got == Counter(
        [
            ("node", "Node", "checkup"),
            ("relationship", "Edge", "checkup"),
            ("relationship", "Edge", "limp"),
        ]
    )
    assert all(r["reason"] == r["n"].properties["reason"] for r in rows)


def test_the_explorer_draws_the_column_of_both():
    _, kinds = _compiled(STATEMENT, _pet_map())
    assert set(graph_columns(kinds)) == {"n"}
