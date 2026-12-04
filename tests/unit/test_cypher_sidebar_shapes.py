# Copyright (c) 2026 Kenneth Stott
# Canary: 9f4c4109-bb51-4750-90e9-bdf482c471ab
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
# ruff: noqa: F811 -- a fixture imported here is redefined by each test that takes it

"""The Graph sidebar's chips (provisa-ui sidebarQueries.ts) run as written, naming every label and
relationship type they reach (REQ-2376, amended 2026-12-03): one MATCH per label or relationship,
UNION ALL. Each query is the one provisa-ui/src/components/graph/__tests__/sidebarQueries.test.ts
asserts the UI writes."""

# Requirements: REQ-2376

from provisa.cypher.named_references import cypher_wildcards
from provisa.cypher.parser import parse_cypher
from provisa.gql.assembler import assemble_rows, take_cut
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler.transpile import transpile_to_duckdb
from tests.unit.test_sparql_compiler import (  # noqa: F401 -- the fixtures
    _model,
    con,
    public_url,
)

UNION = "\nUNION ALL\n"

ALL_NODES = UNION.join(
    ["MATCH (n:Company) RETURN n LIMIT 25", "MATCH (n:Person) RETURN n LIMIT 25"]
)
ALL_RELS = UNION.join(
    [
        "MATCH p=(:Company)-[:PARENT]->(:Company) RETURN p LIMIT 25",
        "MATCH p=(:Person)-[:KNOWS]->(:Person) RETURN p LIMIT 25",
        "MATCH p=(:Person)-[:WORKS_AT]->(:Company) RETURN p LIMIT 25",
    ]
)
KNOWS = "MATCH (:Person)-[r:KNOWS]->(:Person) RETURN r LIMIT 25"
NAME_KEY = UNION.join(
    [
        'MATCH (n:Company)\nWHERE n.name IS NOT NULL\nRETURN DISTINCT "node" AS entity, '
        "n.name AS name\nLIMIT 25",
        'MATCH (n:Person)\nWHERE n.name IS NOT NULL\nRETURN DISTINCT "node" AS entity, '
        "n.name AS name\nLIMIT 25",
    ]
)


def _rows(con, query: str) -> list[dict]:
    ast = parse_cypher(query)
    assert cypher_wildcards(ast) == [], query
    lm = _model()
    sql, _, graph_vars = cypher_to_sql(ast, lm, {})
    sql = apply_graph_rewrites(sql, graph_vars, lm)
    cur = con.execute(transpile_to_duckdb(sql.sql(dialect="postgres"), generated=True))
    names = [d[0] for d in cur.description]
    return assemble_rows(take_cut([dict(zip(names, r)) for r in cur.fetchall()], []), graph_vars)


def test_the_all_labels_chip_reads_every_label_by_name(con):
    rows = _rows(con, ALL_NODES)
    assert sorted(r["n"].properties["name"] for r in rows) == [
        "Acme",
        "Ann",
        "Beta",
        "Bo",
        "Corp",
        "Cy",
        "Di",
    ]


def test_the_all_relationships_chip_reads_every_relationship_by_type(con):
    rows = _rows(con, ALL_RELS)
    # Acme->Beta, Beta->Corp; Ann->Bo, Bo->Cy; Ann, Bo -> Acme and Cy -> Beta.
    assert len(rows) == 7
    assert all(r["p"] is not None for r in rows)


def test_a_type_chip_reads_its_relationships_between_named_ends(con):
    rows = _rows(con, KNOWS)
    assert len(rows) == 2


def test_a_property_key_chip_reads_it_on_each_label_holding_it(con):
    rows = _rows(con, NAME_KEY)
    assert sorted(r["name"] for r in rows) == ["Acme", "Ann", "Beta", "Bo", "Corp", "Cy", "Di"]
    assert {r["entity"] for r in rows} == {"node"}
