# Copyright (c) 2026 Kenneth Stott
# Canary: 3e8b1d47-9c2a-4f6e-b5d0-7a1c4e9f2b63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Hiding nodes in the graph explorer hides them (REQ-410): the query the explorer writes when
nodes are hidden (provisa-ui graph-model.ts injectExclusion; the fixture's ``excluded`` is its
output, which the explorer's vitest asserts) returns none of them. A node the first MATCH binds is
gone with its rows; a node an OPTIONAL MATCH binds is unbound, its row kept."""

# Requirements: REQ-410

import json
from pathlib import Path

import duckdb
import pytest

from provisa.cypher.parser import parse_cypher
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap, NodeMapping, RelationshipMapping
from provisa.gql.translator import cypher_to_sql

FIXTURE = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "graph_exclusion" / "hidden_nodes.json").read_text()
)

#: label -> (table, columns)
TABLES = {
    "Complaints": ("complaints", ["id", "complaint_id", "neighborhood"]),
    "Budget": ("budget", ["id", "neighborhood"]),
    "BuildingPerm": ("permits", ["id", "address", "neighborhood"]),
    "Inspections": ("inspections", ["id", "address"]),
}


def _node(label: str, table_id: int) -> NodeMapping:
    table, cols = TABLES[label]
    return NodeMapping(
        label=f"PetStore:{label}",
        type_name=f"PetStore__{label}",
        domain_label="PetStore",
        table_label=label,
        table_id=table_id,
        source_id="pg-main",
        id_column="id",
        pk_columns=[],
        catalog_name="pg",
        schema_name="public",
        table_name=table,
        properties={c: c for c in cols},
    )


def _rel(rel_type: str, src: str, tgt: str, col: str) -> RelationshipMapping:
    return RelationshipMapping(
        rel_type=rel_type,
        source_label=f"PetStore__{src}",
        target_label=f"PetStore__{tgt}",
        join_source_column=col,
        join_target_column=col,
        field_name=rel_type.lower(),
    )


def _model() -> CypherLabelMap:
    nodes = {f"PetStore__{label}": _node(label, i + 1) for i, label in enumerate(TABLES)}
    rels = {
        "NEIGHBORHOOD": _rel("NEIGHBORHOOD", "Complaints", "Budget", "neighborhood"),
        "HAS_PERMIT": _rel("HAS_PERMIT", "Budget", "BuildingPerm", "neighborhood"),
        "IS_INSPECTION": _rel("IS_INSPECTION", "BuildingPerm", "Inspections", "address"),
    }
    return CypherLabelMap(
        nodes=nodes,
        relationships=rels,
        aliases={k: [v] for k, v in rels.items()},
        domains={"PetStore": list(nodes)},
        nodes_by_table={nm.table_label: [k] for k, nm in nodes.items()},
    )


@pytest.fixture
def con() -> duckdb.DuckDBPyConnection:
    """Complaints in Riverside (two) and Harbor Point; a budget line for each; Riverside has one
    permit, Harbor Point two, each Harbor Point permit an inspection."""
    c = duckdb.connect()
    c.execute("ATTACH ':memory:' AS pg")
    c.execute("CREATE SCHEMA pg.public")
    for label, rows in {
        "Complaints": "(1, 'C1', 'Riverside'), (2, 'C2', 'Harbor Point'), (3, 'C3', 'Riverside')",
        "Budget": "(1, 'Riverside'), (2, 'Harbor Point')",
        "BuildingPerm": "(1, '1 Main St', 'Riverside'), (2, '2 Oak Ave', 'Harbor Point'), "
        "(3, '3 Elm St', 'Harbor Point')",
        "Inspections": "(1, '2 Oak Ave'), (2, '3 Elm St')",
    }.items():
        table, cols = TABLES[label]
        typed = ", ".join(f"{c} {'INTEGER' if c == 'id' else 'VARCHAR'}" for c in cols)
        c.execute(f"CREATE TABLE pg.public.{table} ({typed})")
        c.execute(f"INSERT INTO pg.public.{table} VALUES {rows}")
    return c


def _rows(con, query: str) -> list[tuple]:
    lm = _model()
    sql, _, graph_vars = cypher_to_sql(parse_cypher(query), lm, {})
    cur = con.execute(apply_graph_rewrites(sql, graph_vars, lm).sql(dialect="duckdb"))
    names = [d[0] for d in cur.description]

    def prop(v, key):
        return None if v is None else json.loads(v)["properties"][key]

    return sorted(
        (
            (
                prop(r["a"], "complaint_id"),
                prop(r["b"], "neighborhood"),
                prop(r["mBuildingPerm"], "address"),
                prop(r["mInspections"], "address"),
            )
            for r in (dict(zip(names, row)) for row in cur.fetchall())
        ),
        key=repr,
    )


def test_the_unfiltered_query_reaches_the_nodes_it_hides(con):
    rows = _rows(con, FIXTURE["query"])
    assert {r[1] for r in rows} == {"Riverside", "Harbor Point"}
    assert "2 Oak Ave" in {r[2] for r in rows}


def test_a_hidden_node_is_not_returned(con):
    """Budget Riverside is gone with its complaints; permit 2 Oak Ave is unbound, so Harbor Point
    keeps its row through 3 Elm St only."""
    assert _rows(con, FIXTURE["excluded"]) == [("C2", "Harbor Point", "3 Elm St", "3 Elm St")]
