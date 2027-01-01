# Copyright (c) 2026 Kenneth Stott
# Canary: cd07c7eb-cdbc-4733-9d50-6dd6f1d0aa10
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""id(n), labels(n), keys(n) and properties(n) of a graph session's node of a matched hop, in every
position a statement returns them from (REQ-2176, REQ-394): each answers what it answers alone.

The causes of those that did not:

* a node a WITH carries beside an aggregate is lowered to its rows' name (``_w0``), and the function
  looked that name up, a variable the statement has not;
* an item of a list of nodes ([x IN collect(n) | labels(x)]) was looked up as a variable of the
  statement, not as the item the list binds;
* a DISTINCT over keys(n) took the parameter of its lambda for a column of the rows, and compared
  the node's columns, not its keys;
* a node of one label held as a value named that label alone, not its every label;
* properties(n).name was read as a column of no table, which any node of the hop may have.
"""

# Requirements: REQ-2176, REQ-394

from __future__ import annotations

import pytest

from provisa.gql.label_map import RelationshipMapping
from tests.unit.ephemeral_harness import Session

pytestmark = pytest.mark.unit

_GRAPH = (
    "CREATE (:Pet:Rescue {name: 'a', age: 3})-[:TREATED_BY]->(v:Vet {name: 'v', city: 'q'}), "
    "(:Pet:Rescue {name: 'b', age: 4})-[:TREATED_BY]->(v)"
)

#: Each hop that binds n to a Pet and m to its Vet: by its labels, by one end's, by none.
_HOPS = [
    "(n:Pet)-[:TREATED_BY]->(m:Vet)",
    "(m:Vet)<-[:TREATED_BY]-(n:Pet)",
    "(n:Pet)-[r]->(m)",
    "(n)-[r]->(m:Vet)",
    "(n)-->(m)",
]

_FUNCTIONS = {
    "id({n}) = id({n})": True,
    "labels({n})": ["Pet", "Rescue"],
    "keys({n})": ["age", "name"],
    "properties({n})": {"age": 3, "name": "a"},
}

#: Where a statement returns the function of n, or of the name it goes on under.
_POSITIONS = [
    ("RETURN {f} AS v, m.name AS o", "n"),
    ("RETURN m.name AS o, n.age AS age, {f} AS v", "n"),
    ("RETURN DISTINCT {f} AS v, m.name AS o", "n"),
    ("RETURN {f} AS v, count(*) AS c", "n"),
    ("WITH n, m RETURN {f} AS v, m.name AS o", "n"),
    ("WITH n, count(*) AS c RETURN {f} AS v, c", "n"),
    ("WITH n AS g, count(*) AS c RETURN {f} AS v, c", "g"),
]


@pytest.fixture
def s(monkeypatch) -> Session:
    held = Session(monkeypatch, {})
    held.run(_GRAPH)
    return held


def _same(answered, expected) -> bool:
    # Neither labels() nor keys() has an order (openCypher).
    return (sorted(answered) if isinstance(answered, list) else answered) == expected


@pytest.mark.parametrize("function", _FUNCTIONS)
@pytest.mark.parametrize(("position", "name"), _POSITIONS)
@pytest.mark.parametrize("hop", _HOPS)
def test_a_function_of_a_hops_node_answers_beside_other_columns(s, hop, position, name, function):
    returned = position.replace("{f}", function.replace("{n}", name))
    (row,) = s.run(f"MATCH {hop} WHERE n.name = 'a' {returned}")
    assert _same(row["v"], _FUNCTIONS[function]), row


def test_the_reported_statement_answers(s):
    (row,) = s.run(
        "MATCH (n:Pet)-[r]->(m) WHERE n.name = 'a' RETURN labels(n) AS l, type(r) AS t, "
        "keys(n) AS k, properties(n) AS p, id(n) IS NOT NULL AS i"
    )
    assert (sorted(row["l"]), sorted(row["k"])) == (["Pet", "Rescue"], ["age", "name"])
    assert (row["t"], row["p"], row["i"]) == ("TREATED_BY", {"age": 3, "name": "a"}, True)


@pytest.mark.parametrize("hop", _HOPS)
def test_the_id_is_the_nodes_own_wherever_it_is_returned(s, hop):
    ids = {r["o"]: r["i"] for r in s.run("MATCH (n:Pet) RETURN n.name AS o, id(n) AS i")}
    assert len(set(ids.values())) == 2
    for returned in (
        "RETURN n.name AS o, id(n) AS i",
        "RETURN DISTINCT n.name AS o, id(n) AS i",
        "WITH n, count(*) AS c RETURN n.name AS o, id(n) AS i",
        "WITH collect(n) AS ns UNWIND ns AS x RETURN x.name AS o, id(x) AS i",
    ):
        assert {r["o"]: r["i"] for r in s.run(f"MATCH {hop} {returned}")} == ids, returned


@pytest.mark.parametrize("hop", _HOPS)
@pytest.mark.parametrize(
    "listed",
    [
        "RETURN [x IN collect(n) | {f}] AS v",
        "WITH collect(n) AS ns RETURN [x IN ns | {f}] AS v",
        "RETURN [x IN [n] | {f}] AS v",
        "WITH collect(n) AS ns UNWIND ns AS x RETURN [{f}] AS v",
    ],
)
def test_the_labels_of_an_item_of_a_list_of_nodes_are_its_every_label(s, hop, listed):
    rows = s.run(f"MATCH {hop} WHERE n.name = 'a' " + listed.replace("{f}", "labels(x)"))
    assert [[sorted(item) for item in r["v"]] for r in rows] == [[["Pet", "Rescue"]]]


@pytest.mark.parametrize("hop", _HOPS)
def test_the_keys_and_properties_of_an_item_of_a_list_of_nodes_are_its_own(s, hop):
    rows = s.run(
        f"MATCH {hop} WITH collect(n) AS ns "
        "RETURN [x IN ns | keys(x)] AS k, [x IN ns | properties(x).name] AS p, "
        "size([x IN ns | properties(x)]) AS c"
    )
    assert [(sorted(r["p"]), r["c"]) for r in rows] == [(["a", "b"], 2)]
    for keys in rows[0]["k"]:
        assert {"age", "name"} <= set(keys) and "city" not in keys


def test_an_item_named_as_a_node_of_the_statement_is_the_item(s):
    rows = s.run(
        "MATCH (n:Pet)-[:TREATED_BY]->(m:Vet) WHERE n.name = 'a' "
        "RETURN [n IN collect(m) | labels(n)] AS v"
    )
    assert rows == [{"v": [["Vet"]]}]


@pytest.mark.parametrize("hop", _HOPS)
def test_a_distinct_of_keys_compares_the_keys(s, hop):
    # Two pets of the same keys, whose names and ages differ.
    for keys in ("keys(n)", "size(keys(n))"):
        assert len(s.run(f"MATCH {hop} RETURN DISTINCT {keys} AS k")) == 1, keys
    rows = s.run(f"MATCH {hop} RETURN DISTINCT keys(n) AS k, properties(n) AS p")
    assert sorted(r["p"]["name"] for r in rows) == ["a", "b"]
    assert all(sorted(r["k"]) == ["age", "name"] for r in rows)


@pytest.mark.parametrize("hop", _HOPS)
def test_a_property_of_a_nodes_properties_is_the_nodes(s, hop):
    rows = s.run(
        f"MATCH {hop} WHERE properties(n).name = 'a' "
        "RETURN properties(n).name AS v, properties(n).city AS none, properties(m).name AS o"
    )
    # city is the vet's alone.
    assert rows == [{"v": "a", "none": None, "o": "v"}]


def test_a_model_node_a_with_carries_answers_as_a_session_node_does(monkeypatch):
    held = Session(
        monkeypatch,
        {
            "Pet": ({"id": "BIGINT", "name": "TEXT", "vetId": "BIGINT"}, "(1, 'a', 7)"),
            "Vet": ({"id": "BIGINT", "name": "TEXT"}, "(7, 'v')"),
        },
        relationships=[RelationshipMapping("TREATED_BY", "Pet", "Vet", "vetId", "id", "vet")],
    )
    hop = "MATCH (n:Pet)-[:TREATED_BY]->(m:Vet)"
    assert held.run(
        f"{hop} WITH n, count(*) AS c RETURN labels(n) AS l, keys(n) AS k, properties(n) AS p, c"
    ) == [
        {
            "l": ["Pet"],
            "k": ["id", "name", "vetId"],
            "p": {"id": 1, "name": "a", "vetId": 7},
            "c": 1,
        }
    ]
    assert held.run(f"{hop} RETURN [x IN collect(n) | labels(x)] AS v") == [{"v": [["Pet"]]}]
    assert held.run(f"{hop} RETURN properties(n).name AS v, m.name AS o") == [{"v": "a", "o": "v"}]
