# Copyright (c) 2026 Kenneth Stott
# Canary: 8e1b6c02-4d7f-4a95-b3e8-51f0c9d27a64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A node carried into a CALL { WITH n ... } keeps its properties, labels and id (REQ-573, REQ-2176),
whatever pattern matched it, on a graph session and on model nodes: the body answers of it what the
statement answers of it with no CALL.

The causes of those that did not:

* a node named with no label, read as the end of a relationship, was still held as a row of the
  union of every label's nodes, whose columns the relationship's rows have not;
* what a body reads of a node matched with no label (its properties, its labels, the node whole),
  under its own name or another, was not read where the statement matched it.
"""

# Requirements: REQ-573, REQ-2168, REQ-2176

from __future__ import annotations

import json

import pytest

from provisa.gql.label_map import RelationshipMapping
from tests.unit.ephemeral_harness import Session

pytestmark = pytest.mark.unit


def _session(monkeypatch) -> Session:
    held = Session(monkeypatch, {})
    held.run(
        "CREATE (:Pet:Rescue {name: 'a', age: 3})-[:TREATED_BY]->(v:Vet {name: 'v', city: 'q'}), "
        "(:Pet:Rescue {name: 'b', age: 4})-[:TREATED_BY]->(v)"
    )
    return held


def _model(monkeypatch) -> Session:
    return Session(
        monkeypatch,
        {
            "Pet": (
                {"id": "BIGINT", "name": "TEXT", "vetId": "BIGINT"},
                "(1, 'a', 7), (2, 'b', 7)",
            ),
            "Vet": ({"id": "BIGINT", "name": "TEXT"}, "(7, 'v')"),
        },
        relationships=[RelationshipMapping("TREATED_BY", "Pet", "Vet", "vetId", "id", "vet")],
    )


@pytest.fixture(params=[_session, _model], ids=["session", "model"])
def s(request, monkeypatch) -> Session:
    return request.param(monkeypatch)


#: Each pattern that binds n: by its label or by none, alone or as an end of a relationship.
_PATTERNS = [
    "(n:Pet)",
    "(n)",
    "(n:Pet)-[:TREATED_BY]->(m:Vet)",
    "(n:Pet)-[r]->(m)",
    "(n)-[r]->(m:Vet)",
    "(n)-[r]->(m)",
    "(m)<-[r]-(n)",
    "(n)-->(m)",
    "(n)-[:TREATED_BY]->(m)",
    "(n)-[r]->(m)<-[q]-(o)",
]

_READS = [
    "n.name",
    "id(n)",
    "labels(n)",
    "keys(n)",
    "properties(n)",
    "properties(n).name",
    "n:Pet",
    "n",
]

#: Each way a body goes on from n, returning ``{f}`` of it as v.
_BODIES = [
    "CALL { WITH n RETURN {f} AS v } RETURN v",
    "CALL { WITH n WITH n RETURN {f} AS v } RETURN v",
    "CALL { WITH n RETURN {f} AS v UNION WITH n RETURN {f} AS v } RETURN v",
    "CALL { WITH n CALL { WITH n RETURN {f} AS w } RETURN w AS v } RETURN v",
    "WITH n CALL { WITH n RETURN {f} AS v } RETURN v",
    "WITH n, 1 AS one CALL { WITH n RETURN {f} AS v } RETURN v",
]

#: Each way n goes on under another name, in a body or out of one.
_RENAMED = [
    "CALL { WITH n WITH n AS g RETURN {f} AS v } RETURN v",
    "CALL { WITH n RETURN n AS g } RETURN {f} AS v",
    "CALL { WITH n RETURN n AS g } CALL { WITH g RETURN {f} AS v } RETURN v",
]


def _said(value):
    """``value`` whatever order its labels or keys are in (openCypher gives them none), a map
    given as its JSON text read as the map."""
    if isinstance(value, str) and value.startswith("{"):
        value = json.loads(value)
    if isinstance(value, list):
        return sorted(value)
    if isinstance(value, dict):
        # tableLabel says how the pattern named the node, not which node it is.
        held = {k: _said(v) for k, v in value.items() if k != "tableLabel"}
        return sorted(held.items())
    return value


def _values(s: Session, statement: str) -> list:
    return sorted((_said(row["v"]) for row in s.run(statement)), key=repr)


@pytest.mark.parametrize("read", _READS)
@pytest.mark.parametrize("body", _BODIES)
@pytest.mark.parametrize("pattern", _PATTERNS)
def test_a_body_reads_of_a_node_what_the_statement_does(s, pattern, body, read):
    wanted = _values(s, f"MATCH {pattern} RETURN {read} AS v")
    assert wanted and None not in wanted
    assert _values(s, f"MATCH {pattern} {body.replace('{f}', read)}") == wanted


@pytest.mark.parametrize("read", _READS)
@pytest.mark.parametrize("body", _RENAMED)
@pytest.mark.parametrize("pattern", _PATTERNS)
def test_a_node_under_another_name_is_the_same_node(s, pattern, body, read):
    wanted = _values(s, f"MATCH {pattern} RETURN {read} AS v")
    of_g = read.replace("(n)", "(g)").replace("n.name", "g.name").replace("n:", "g:")
    of_g = "g" if of_g == "n" else of_g
    assert _values(s, f"MATCH {pattern} {body.replace('{f}', of_g)}") == wanted


@pytest.mark.parametrize("pattern", ["(n)-[r]->(m)", "(n)-->(m)", "(n:Pet)-[:TREATED_BY]->(m:Vet)"])
def test_both_ends_go_on_into_a_body_apart(s, pattern):
    rows = s.run(
        f"MATCH {pattern} CALL {{ WITH n, m RETURN n.name AS a, m.name AS b, id(n) = id(m) AS same }} "
        "RETURN a, b, same"
    )
    assert sorted((r["a"], r["b"], r["same"]) for r in rows) == [
        ("a", "v", False),
        ("b", "v", False),
    ]


@pytest.mark.parametrize("pattern", _PATTERNS)
def test_a_body_filters_and_matches_on_from_the_node(s, pattern):
    if pattern != "(n)":
        rows = s.run(
            f"MATCH {pattern} WITH DISTINCT n "
            "CALL { WITH n MATCH (n)-[:TREATED_BY]->(x:Vet) WHERE n.name = 'b' "
            "RETURN n.name + x.name AS v } RETURN v"
        )
        assert rows == [{"v": "bv"}]
    rows = s.run(
        f"MATCH {pattern} WITH DISTINCT n "
        "CALL { WITH n WITH n WHERE n.name = 'a' RETURN n.name AS v } RETURN v"
    )
    assert rows == [{"v": "a"}]


@pytest.mark.parametrize("read", _READS)
@pytest.mark.parametrize(
    "pattern",
    ["(n)-[*1..2]->(m)", "(n:Pet)-[*1..2]->(m)", "(m:Vet)<-[*1..2]-(n)", "(n)-[*0..1]->(m:Vet)"],
)
def test_an_end_of_a_session_walk_goes_on_into_a_body(monkeypatch, pattern, read):
    s = _session(monkeypatch)
    wanted = _values(s, f"MATCH {pattern} RETURN {read} AS v")
    assert wanted
    body = _BODIES[0].replace("{f}", read)
    assert _values(s, f"MATCH {pattern} {body}") == wanted


@pytest.mark.parametrize("read", _READS)
def test_a_node_an_optional_match_found_or_not_goes_on_into_a_body(s, read):
    pattern = "MATCH (o) OPTIONAL MATCH (o)<-[r]-(n)"
    wanted = _values(s, f"{pattern} RETURN {read} AS v")
    assert len(wanted) == 4  # the vet's two pets, and none of each pet
    if read == "labels(n)":
        # labels(null) is null (openCypher); read beside the MATCH it is a list of null.
        wanted = sorted((None if v == [None] else v for v in wanted), key=repr)
    assert _values(s, f"{pattern} {_BODIES[0].replace('{f}', read)}") == wanted


#: Each way n, held already, goes on from a second pattern into a body, or out of one.
_HELD_THEN_MATCHED = [
    "MATCH (n) WITH n MATCH (n)-[r]->(m) RETURN {f} AS v",
    "MATCH (n) WITH n MATCH (n)-[r]->(m) WITH n, m RETURN {f} AS v",
    "MATCH (n) WITH n MATCH (n)-[r]->(m) CALL { WITH n RETURN {f} AS v } RETURN v",
    "MATCH (n) CALL { WITH n MATCH (n)-[r]->(m) RETURN {f} AS v } RETURN v",
    "MATCH (n) CALL { WITH n MATCH (n)-[r]->(m) WITH n, m RETURN {f} AS v } RETURN v",
    "MATCH (n) CALL { WITH n MATCH (n)-[r]->(m) RETURN m } RETURN {f} AS v",
]


@pytest.mark.parametrize("read", _READS)
@pytest.mark.parametrize("statement", _HELD_THEN_MATCHED)
def test_a_node_held_already_and_matched_on_from_goes_on(s, statement, read):
    wanted = _values(s, f"MATCH (n)-[r]->(m) RETURN {read} AS v")
    assert _values(s, statement.replace("{f}", read)) == wanted


@pytest.mark.parametrize(
    "body",
    [
        "UNWIND [n.name] AS x RETURN x AS v",
        "UNWIND [1] AS one RETURN n.name AS v",
        "MATCH (x {name: n.name}) RETURN x.name AS v",
        "MATCH (x) WHERE x.name = n.name RETURN x.name AS v",
        "RETURN n.name AS v ORDER BY n.name LIMIT 1",
        "WITH collect(n) AS ns UNWIND ns AS x RETURN x.name AS v",
    ],
)
def test_a_body_reads_a_property_of_a_node_wherever_it_is_written(s, body):
    assert _values(s, f"MATCH (n) CALL {{ WITH n {body} }} RETURN v") == ["a", "b", "v"]


def test_a_body_projects_a_map_of_a_node(s):
    projected = _values(s, "MATCH (n) CALL { WITH n RETURN n {.name} AS v } RETURN v")
    assert projected == [_said({"name": name}) for name in ("a", "b", "v")]
