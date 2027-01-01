# Copyright (c) 2026 Kenneth Stott
# Canary: 2d7e4b91-8a35-4c06-b1f2-6e9c0a3d7f58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
# ruff: noqa: F811 -- a fixture imported here is redefined by each test that takes it

"""What a drop onto a Cypher result with unlabelled nodes writes, and what Show children asks
(REQ-2135, provisa-ui's graph-drop.ts and cypherEndpoints.ts), runs: the endpoints labelled from the
schema, one MATCH per label pair, UNION ALL, the dropped label joined with OPTIONAL MATCH. Each query
is the one provisa-ui/src/__tests__/GraphDropUnlabelled.test.ts asserts the UI writes."""

# Requirements: REQ-2135

from provisa.cypher.parser import parse_cypher
from provisa.gql.assembler import Node, assemble_rows, take_cut
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler.transpile import transpile_to_duckdb
from tests.unit import node_numbers_in_duckdb
from tests.unit.test_sparql_compiler import (  # noqa: F401 -- the fixtures
    _model,
    con,
    public_url,
)

#: A drop of Company onto MATCH ()-[r]->() RETURN r LIMIT 25.
LABELLED_DROP = "\n".join(
    [
        "MATCH (n1:Person)-[r:KNOWS]->(n2:Person)",
        "OPTIONAL MATCH (n1)-[rCompany:WORKS_AT]-(mCompany:Company)",
        "RETURN r, n1, n2, rCompany, mCompany",
        "LIMIT 25",
        "UNION ALL",
        "MATCH (n1:Person)-[r:WORKS_AT]->(n2:Company)",
        "OPTIONAL MATCH (n1)-[rCompany:WORKS_AT]-(mCompany:Company)",
        "RETURN r, n1, n2, rCompany, mCompany",
        "LIMIT 25",
        "UNION ALL",
        "MATCH (n1:Person)-[r:WORKS_AT]->(n2:Company)",
        "OPTIONAL MATCH (n2)-[rCompany:PARENT]->(mCompany:Company)",
        "RETURN r, n1, n2, rCompany, mCompany",
        "LIMIT 25",
        "UNION ALL",
        "MATCH (n1:Company)-[r:PARENT]->(n2:Company)",
        "OPTIONAL MATCH (n1)-[rCompany:PARENT]->(mCompany:Company)",
        "RETURN r, n1, n2, rCompany, mCompany",
        "LIMIT 25",
    ]
)

#: The shape of a branch no path within the selected domains joins: its columns are nulls.
PADDED_DROP = "\n".join(
    [
        "MATCH (n1:Person)-[r:KNOWS]->(n2:Person)",
        "OPTIONAL MATCH (n1)-[rCompany:WORKS_AT]-(mCompany:Company)",
        "RETURN r, n1, n2, rCompany, mCompany",
        "LIMIT 25",
        "UNION ALL",
        "MATCH (n1:Company)-[r:PARENT]->(n2:Company)",
        "RETURN r, n1, n2, null AS rCompany, null AS mCompany",
        "LIMIT 25",
    ]
)

#: A drop of the relationship WORKS_AT onto a person and their employer: the query as it was, then
#: each end's in a part of its own, the one column of far ends a company in the first and a person
#: in the second.
RELATIONSHIP_DROP = "\n".join(
    [
        "MATCH (p:Person)-[r:WORKS_AT]->(c:Company)",
        "RETURN p, r, c, null AS rWORKSAT, null AS mWORKSAT",
        "LIMIT 25",
        "UNION ALL",
        "MATCH (p:Person)-[r:WORKS_AT]->(c:Company)",
        "WITH *",
        "LIMIT 25",
        "MATCH (p)-[rWORKSAT:WORKS_AT]-(mWORKSAT:Company)",
        "RETURN p, r, c, rWORKSAT, mWORKSAT",
        "LIMIT 25",
        "UNION ALL",
        "MATCH (p:Person)-[r:WORKS_AT]->(c:Company)",
        "WITH *",
        "LIMIT 25",
        "MATCH (c)-[rWORKSAT:WORKS_AT]-(mWORKSAT:Person)",
        "RETURN p, r, c, rWORKSAT, mWORKSAT",
        "LIMIT 25",
    ]
)

#: A drop of a relationship onto a query that returns *.
STAR_DROP = "\n".join(
    [
        "MATCH (p:Person)",
        "WITH *, null AS rWORKSAT, null AS mWORKSAT",
        "RETURN *",
        "UNION ALL",
        "MATCH (p:Person)",
        "MATCH (p)-[rWORKSAT:WORKS_AT]-(mWORKSAT:Company)",
        "RETURN *",
    ]
)

#: A drop of WORKS_AT onto a drop of KNOWS onto people, each relationship of a label to itself read
#: both ways; Ann is read once though two parts hold her.
SECOND_DROP = "\n".join(
    [
        "MATCH (p:Person)",
        "RETURN p, null AS rKNOWS, null AS mKNOWS, null AS rWORKSAT, null AS mWORKSAT",
        "LIMIT 25",
        "UNION ALL",
        "MATCH (p:Person)",
        "WITH *",
        "LIMIT 25",
        "MATCH (p)-[rKNOWS:KNOWS]-(mKNOWS:Person)",
        "RETURN p, rKNOWS, mKNOWS, null AS rWORKSAT, null AS mWORKSAT",
        "LIMIT 25",
        "UNION ALL",
        "MATCH (p:Person)",
        "WITH *",
        "LIMIT 25",
        "MATCH (p)-[rWORKSAT:WORKS_AT]-(mWORKSAT:Company)",
        "RETURN p, null AS rKNOWS, null AS mKNOWS, rWORKSAT, mWORKSAT",
        "LIMIT 25",
        "UNION ALL",
        "MATCH (p:Person)",
        "WITH *",
        "LIMIT 25",
        "MATCH (p)-[rKNOWS:KNOWS]-(mKNOWS:Person)",
        "WITH *",
        "LIMIT 25",
        "MATCH (mKNOWS)-[rWORKSAT:WORKS_AT]-(mWORKSAT:Company)",
        "RETURN p, rKNOWS, mKNOWS, rWORKSAT, mWORKSAT",
        "LIMIT 25",
    ]
)

#: Show children of Ann (Person 1).
CHILDREN = "\n".join(
    [
        "MATCH (n:Person)-[r:KNOWS]->(child:Person)",
        "WHERE id(n) IN [1]",
        "RETURN n, r, child",
        "UNION ALL",
        "MATCH (n:Person)-[r:WORKS_AT]->(child:Company)",
        "WHERE id(n) IN [1]",
        "RETURN n, r, child",
    ]
)


def _rows(con, query: str) -> list[dict]:
    lm = _model()
    sql, _, graph_vars = cypher_to_sql(parse_cypher(query), lm, {})
    sql = apply_graph_rewrites(sql, graph_vars, lm)
    cur = con.execute(transpile_to_duckdb(sql.sql(dialect="postgres"), generated=True))
    names = [d[0] for d in cur.description]
    return assemble_rows(take_cut([dict(zip(names, r)) for r in cur.fetchall()], []), graph_vars)


def _name(node: Node | None) -> str | None:
    return None if node is None else node.properties["name"]


def test_a_drop_onto_labelled_endpoints_joins_every_branch(con):
    """Ann knows Bo, Bo knows Cy; Ann and Bo work at Acme, Cy at Beta; Acme's parent is Beta,
    Beta's is Corp. Each branch's endpoints, and the companies it is joined to: a person's
    employer, a company's parent (PARENT is walked along its direction). Where a branch has both, a
    person and their employer, each is a part of its own."""
    rows = _rows(con, LABELLED_DROP)
    assert sorted((_name(r["n1"]), _name(r["n2"]), _name(r["mCompany"]) or "") for r in rows) == [
        ("Acme", "Beta", "Beta"),
        ("Ann", "Acme", "Acme"),
        ("Ann", "Acme", "Beta"),
        ("Ann", "Bo", "Acme"),
        ("Beta", "Corp", "Corp"),
        ("Bo", "Acme", "Acme"),
        ("Bo", "Acme", "Beta"),
        ("Bo", "Cy", "Acme"),
        ("Cy", "Beta", "Beta"),
        ("Cy", "Beta", "Corp"),
    ]


def test_a_dropped_relationship_is_read_from_each_end(con):
    rows = _rows(con, RELATIONSHIP_DROP)
    kept = [r for r in rows if r["rWORKSAT"] is None]
    assert sorted((_name(r["p"]), _name(r["c"])) for r in kept) == [
        ("Ann", "Acme"),
        ("Bo", "Acme"),
        ("Cy", "Beta"),
    ]
    assert all(r["mWORKSAT"] is None for r in kept)
    far = sorted(
        (_name(r["p"]) or "", r["mWORKSAT"].label, _name(r["mWORKSAT"]))
        for r in rows
        if r["rWORKSAT"] is not None
    )
    assert far == [
        ("Ann", "Company", "Acme"),
        ("Ann", "Person", "Ann"),
        ("Ann", "Person", "Bo"),
        ("Bo", "Company", "Acme"),
        ("Bo", "Person", "Ann"),
        ("Bo", "Person", "Bo"),
        ("Cy", "Company", "Beta"),
        ("Cy", "Person", "Cy"),
    ]


def test_a_dropped_relationship_cuts_no_row_of_the_query(con):
    """Two companies, and three people working at them: under one LIMIT 2 over both, a row for each
    link would leave a company out."""
    dropped = "\n".join(
        [
            "MATCH (c:Company)",
            "RETURN c, null AS rWORKSAT, null AS mWORKSAT",
            "ORDER BY c.name LIMIT 2",
            "UNION ALL",
            "MATCH (c:Company)",
            "WITH *",
            "ORDER BY c.name LIMIT 2",
            "MATCH (c)-[rWORKSAT:WORKS_AT]-(mWORKSAT:Person)",
            "RETURN c, rWORKSAT, mWORKSAT",
            "LIMIT 2",
        ]
    )
    rows = _rows(con, dropped)
    kept = [r for r in rows if r["rWORKSAT"] is None]
    assert sorted(_name(r["c"]) or "" for r in kept) == ["Acme", "Beta"]
    links = [r for r in rows if r["rWORKSAT"] is not None]
    assert len(links) == 2
    assert {_name(r["c"]) for r in links} <= {"Acme", "Beta"}


def test_a_relationship_dropped_on_a_query_that_returns_everything(con):
    rows = _rows(con, STAR_DROP)
    got = sorted((_name(r["p"]) or "", _name(r["mWORKSAT"]) or "") for r in rows)
    assert got == [
        ("Ann", ""),
        ("Ann", "Acme"),
        ("Bo", ""),
        ("Bo", "Acme"),
        ("Cy", ""),
        ("Cy", "Beta"),
        ("Di", ""),  # she works nowhere, and stays
    ]


def test_a_second_drop_reads_from_the_nodes_the_first_added(con):
    rows = _rows(con, SECOND_DROP)
    assert sum(r["rKNOWS"] is None and r["rWORKSAT"] is None for r in rows) == 4
    knows = sorted(
        (_name(r["p"]) or "", _name(r["mKNOWS"]) or "")
        for r in rows
        if r["rKNOWS"] is not None and r["rWORKSAT"] is None
    )
    assert knows == [("Ann", "Bo"), ("Bo", "Ann"), ("Bo", "Cy"), ("Cy", "Bo")]
    onward = sorted(
        (_name(r["mKNOWS"]) or "", _name(r["mWORKSAT"]) or "")
        for r in rows
        if r["rKNOWS"] is not None and r["rWORKSAT"] is not None
    )
    assert onward == [("Ann", "Acme"), ("Bo", "Acme"), ("Bo", "Acme"), ("Cy", "Beta")]


def test_a_branch_no_path_joins_returns_nulls(con):
    rows = _rows(con, PADDED_DROP)
    parents = [r for r in rows if r["rCompany"] is None and r["mCompany"] is None]
    assert {(_name(r["n1"]), _name(r["n2"])) for r in parents} >= {
        ("Acme", "Beta"),
        ("Beta", "Corp"),
    }


def test_show_children_reads_every_label_pair(con):
    numbers = node_numbers_in_duckdb.register(con)
    numbers["Person|1"] = 1
    rows = _rows(con, CHILDREN)
    assert sorted(_name(r["child"]) or "" for r in rows) == ["Acme", "Bo"]
