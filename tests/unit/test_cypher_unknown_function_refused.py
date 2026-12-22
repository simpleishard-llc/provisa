# Copyright (c) 2026 Kenneth Stott
# Canary: 3c7e1a94-5b2d-4f60-9e8a-7d1f0b6c2e45
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A call to a function Cypher does not have is refused by name, as Neo4j refuses it
(Neo.ClientError.Statement.SyntaxError, "Unknown function 'stats'"), never handed to the engine.
The maintainer's statement (2026-12-22) called stats(n): the name reached DuckDB, whose own
stats() answered it with the expression's statistics (null on the maintainer's source)."""

from __future__ import annotations

import pytest

from provisa.bolt.run_failure import STATEMENT_REFUSED, client_failure
from provisa.cypher.parser import parse_cypher, parse_cypher_statement
from provisa.gql.translator_types import CypherMistake
from tests.unit.ephemeral_harness import Session

pytestmark = pytest.mark.unit

_GRAPH = "CREATE (:Shelter {avgLifespanYears: 12, name: 'a'})-[:HOUSES]->(:Breed {name: 'b'})"

_UNKNOWN = [
    (
        "MATCH (n:Shelter) WHERE n.avgLifespanYears IS NOT NULL RETURN DISTINCT 'node' AS "
        "entity, n.avgLifespanYears AS avgLifespanYears, stats(n)",
        "stats",
    ),
    ("MATCH (n:Shelter) RETURN stats(n.avgLifespanYears) AS s", "stats"),
    ("RETURN noSuchFunction(1) AS v", "noSuchFunction"),
    ("MATCH (n:Shelter) WHERE frobnicate(n.name) = 'a' RETURN n.name AS v", "frobnicate"),
    ("MATCH (n:Shelter) WITH n, stats(n) AS s RETURN n.name AS v", "stats"),
    ("MATCH (n:Shelter) RETURN n.name AS v ORDER BY stats(n)", "stats"),
    ("MATCH (n:Shelter) RETURN [x IN [1, 2] | nope(x)] AS v", "nope"),
    ("UNWIND [1, 2] AS x RETURN sum(stats(x)) AS v", "stats"),
    ("RETURN datetime.bogus() AS v", "datetime.bogus"),
    (
        "MATCH (n:Shelter) WHERE EXISTS { MATCH (n)-->(m) WHERE stats(m) = 1 } RETURN n.name",
        "stats",
    ),
]


def _session(monkeypatch) -> Session:
    s = Session(monkeypatch, {})
    s.run(_GRAPH)
    return s


@pytest.mark.parametrize(("statement", "name"), _UNKNOWN)
def test_an_unknown_function_is_refused_by_name(monkeypatch, statement, name):
    s = _session(monkeypatch)
    with pytest.raises(CypherMistake) as refused:
        s.run(statement)
    assert str(refused.value) == f"Unknown function '{name}'"
    assert refused.value.code == "cypher.unknown_function"
    assert refused.value.params == {"name": name}


@pytest.mark.parametrize(("statement", "name"), _UNKNOWN)
def test_the_refusal_is_said_at_parse_on_every_surface(statement, name):
    # HTTP Cypher and Bolt both parse here; Bolt answers it as Neo4j's SyntaxError.
    with pytest.raises(CypherMistake) as refused:
        parse_cypher(statement)
    assert client_failure(refused.value, engine=None) == (
        STATEMENT_REFUSED,
        f"Unknown function '{name}'",
    )
    assert STATEMENT_REFUSED == "Neo.ClientError.Statement.SyntaxError"


def test_a_write_calling_an_unknown_function_is_refused():
    with pytest.raises(CypherMistake, match=r"^Unknown function 'stats'$"):
        parse_cypher_statement("MATCH (n:Shelter) SET n.s = stats(n)")


def test_a_namespaced_name_is_left_to_the_command_bindings():
    parse_cypher("RETURN apoc.text.join(['a', 'b'], ',') AS v")
    parse_cypher("RETURN date.truncate('month', date('2020-05-17')) AS v")
    parse_cypher("RETURN duration.between(date('2020-05-17'), date.statement()) AS v")
    parse_cypher("RETURN datetime.fromepochmillis(0) AS v")


def test_the_known_graph_functions_still_answer(monkeypatch):
    s = _session(monkeypatch)
    (row,) = s.run("MATCH (n:Shelter) RETURN labels(n) AS l, keys(n) AS k, id(n) IS NOT NULL AS i")
    assert row["l"] == ["Shelter"]
    assert sorted(row["k"]) == ["avgLifespanYears", "name"]
    assert row["i"] is True
    assert s.run("MATCH (:Shelter)-[r]->() RETURN type(r) AS t") == [{"t": "HOUSES"}]
    assert s.run("MATCH (n:Shelter) RETURN properties(n) AS p") == [
        {"p": {"avgLifespanYears": 12, "name": "a"}}
    ]


def test_the_known_aggregates_still_answer(monkeypatch):
    s = _session(monkeypatch)
    assert s.run("MATCH (n:Shelter)-[]->(m) RETURN count(m) AS c, collect(m.name) AS names") == [
        {"c": 1, "names": ["b"]}
    ]


def test_the_path_functions_still_parse():
    parse_cypher("MATCH p = shortestPath((a:Shelter)-[*..3]-(b:Breed)) RETURN relationship(p) AS r")
    parse_cypher("MATCH p = allShortestPaths((a:Shelter)-[*..3]-(b:Breed)) RETURN nodes(p) AS n")
