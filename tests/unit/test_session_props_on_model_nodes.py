# Copyright (c) 2026 Kenneth Stott
# Canary: 212a330c-c327-4dc3-b943-e49a90fdcae2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A property a model node's table does not declare is the graph session's (REQ-2448, REQ-2176):
SET holds it in the session, every statement of the session reads it back beside the governed
row, nothing is sent to the source, and it is gone once the session ends. A SET of a governed
column is the governed path's, unchanged. ``CALL gds.<algorithm>.write`` is a write, so its
session is bound for it alone."""

# Requirements: REQ-2448, REQ-2176

from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import pytest

from provisa.compiler import temp_tables
from provisa.compiler.sql_gen import CompilationContext
from provisa.compiler.sql_types import hole_column
from provisa.compiler.stage2 import GovernanceContext
from provisa.cypher.parser import CypherParseError, has_write_clause, writes_in
from provisa.ephemeral import seam, store
from provisa.ephemeral.props import Propertied
from provisa.gql.label_map import RelationshipMapping
from provisa.pgwire import temp_exec
from tests.sql_text import validate_sql
from tests.unit.ephemeral_harness import Session

pytestmark = pytest.mark.unit

_MODEL = {
    "Pet": (
        {"id": "integer", "name": "text", "vetId": "integer"},
        "(1, 'Rex', 10), (2, 'Mia', 10), (3, 'Bo', 11)",
    ),
    "Vet": ({"id": "integer", "name": "text"}, "(10, 'Ann'), (11, 'Cy')"),
}
_TREATED_BY = RelationshipMapping("TREATED_BY", "Pet", "Vet", "vetId", "id", "vet")
#: The same join written as a computed side of each table, as the model writes some.
_SEEN_BY = RelationshipMapping(
    "SEEN_BY",
    "Pet",
    "Vet",
    "",
    "",
    "seen",
    source_expr=hole_column("vetId"),
    target_expr=hole_column("id"),
)
_SCORES = "MATCH (p:Pet) RETURN p.name AS name, p.score AS score ORDER BY name"


@pytest.fixture(params=[True, False], ids=["in_place", "landed_whole"])
def s(request, monkeypatch) -> Session:
    held = Session(
        monkeypatch, _MODEL, in_place=request.param, relationships=[_TREATED_BY, _SEEN_BY]
    )
    # The key a relationship joins on is published under another name than the table's.
    pet = held.model.nodes["Pet"]
    held.model.nodes["Pet"] = replace(
        pet,
        properties={"id": "id", "name": "name", "vetId": "vet_id"},
        physical_properties={"id": "id", "name": "name", "vetId": "vetId"},
    )
    return held


def _source(s: Session) -> list[tuple]:
    return s.duck.execute("SELECT * FROM s.pet ORDER BY id").fetchall()


def test_a_property_the_model_does_not_declare_is_held_and_read_back(s):
    before = _source(s)
    assert s.run("MATCH (p:Pet) WHERE p.id < 3 SET p.score = p.id * 0.5") == Propertied(2)
    assert s.run(_SCORES) == [
        {"name": "Bo", "score": None},
        {"name": "Mia", "score": 1.0},
        {"name": "Rex", "score": 0.5},
    ]
    assert s.sent == []
    assert _source(s) == before


def test_it_is_written_again_over_the_value_held(s):
    s.run("MATCH (p:Pet) SET p.score = 1")
    s.run("MATCH (p:Pet) WHERE p.score = 1 AND p.id = 1 SET p.score = 2.5, p.tier = 'gold'")
    rows = s.run("MATCH (p:Pet) RETURN p.score AS score, p.tier AS tier ORDER BY p.id")
    assert rows == [
        {"score": 2.5, "tier": "gold"},
        {"score": 1.0, "tier": None},
        {"score": 1.0, "tier": None},
    ]


def test_a_read_in_the_same_statement_sees_it(s):
    made = s.run(
        "MATCH (p:Pet) WHERE p.id = 1 SET p.score = 7 RETURN p.name AS name, p.score AS sc"
    )
    assert made.rows == [{"name": "Rex", "sc": 7}]
    assert made.counters == {"properties_set": 1}


def test_nodes_matched_by_no_label_take_it(s):
    # As a graph algorithm writes its result: nodes found by their identity alone.
    ids = [r["i"] for r in s.run("MATCH (n) RETURN id(n) AS i ORDER BY i")]
    assert len(ids) == 5
    rows = [{"id": i, "score": n} for n, i in enumerate(ids)]
    made = s.run(
        "UNWIND $rows AS row MATCH (n) WHERE id(n) = row.id SET n.score = row.score", rows=rows
    )
    assert made == Propertied(5)
    read = s.run("MATCH (n) RETURN id(n) AS i, n.score AS score ORDER BY i")
    assert read == [{"i": i, "score": n} for n, i in enumerate(ids)]


def test_the_node_is_the_node_it_was(s):
    read = "MATCH (p:Pet) WHERE p.id = 1 RETURN p"
    [before] = s.answer(read)
    s.run("MATCH (p:Pet) SET p.score = 3")
    [after] = s.answer(read)
    assert after["p"]["properties"].pop("score") == 3
    # A label the session holds matches of reads its built-in key as text, as every one does.
    before["p"]["properties"]["_id"] = str(before["p"]["properties"]["_id"])
    assert after == before


def test_a_tag_reads_it(s):
    s.run("MATCH (p:Pet) WHERE p.id = 1 SET p.score = 3")
    s.run("MATCH (p:Pet) WHERE p.id < 3 SET p:Vip")
    rows = s.run("MATCH (v:Vip) RETURN v.name AS name, v.score AS score ORDER BY name")
    assert rows == [{"name": "Mia", "score": None}, {"name": "Rex", "score": 3}]


@pytest.mark.parametrize(
    "walk",
    [
        "MATCH (p:Pet)-[:TREATED_BY]->(v:Vet) RETURN p.name AS a, v.name AS b ORDER BY a",
        "MATCH (v:Vet)<-[:TREATED_BY]-(p:Pet) RETURN p.name AS a, v.name AS b ORDER BY a",
        "MATCH (p:Pet)-[:SEEN_BY]->(v:Vet) RETURN p.name AS a, v.name AS b ORDER BY a",
        "MATCH (p:Pet)-[:TREATED_BY]->(v) RETURN p.name AS a, v.name AS b ORDER BY a",
        "MATCH (p)-[:TREATED_BY]->(v:Vet) RETURN p.name AS a, v.name AS b ORDER BY a",
        "MATCH (p:Pet)-[:TREATED_BY*1..2]->(v:Vet) RETURN p.name AS a, v.name AS b ORDER BY a",
        "MATCH (p:Pet) WHERE EXISTS { (p)-[:TREATED_BY]->(:Vet {name: 'Ann'}) } "
        "RETURN p.name AS a ORDER BY a",
        "MATCH (p:Pet) RETURN p.name AS a, [(p)-[:TREATED_BY]->(v:Vet) | v.name] AS b ORDER BY a",
        "MATCH (p:Pet) OPTIONAL MATCH (p)-[:TREATED_BY]->(v:Vet {name: 'Ann'}) "
        "RETURN p.name AS a, v.name AS b ORDER BY a",
    ],
)
def test_the_models_relationships_are_walked_as_before(s, walk):
    before = s.run(walk)
    assert before
    s.run("MATCH (p:Pet) SET p.score = p.id")
    assert s.run(walk) == before
    s.run("MATCH (v:Vet) SET v.score = v.id")
    assert s.run(walk) == before


def test_a_walk_reads_the_scores_of_both_ends(s):
    s.run("MATCH (p:Pet) SET p.score = p.id")
    s.run("MATCH (v:Vet) SET v.score = v.id")
    rows = s.run(
        "MATCH (p:Pet)-[:TREATED_BY]->(v:Vet) WHERE p.score > 1 "
        "RETURN p.score AS p, v.score AS v ORDER BY p"
    )
    assert rows == [{"p": 2, "v": 10}, {"p": 3, "v": 11}]


def test_the_key_is_compared_as_before(s):
    s.run("MATCH (p:Pet) SET p.score = p.id")
    assert s.run("MATCH (p:Pet) WHERE p._id = 1 RETURN p.name AS n") == [{"n": "Rex"}]


def test_a_role_without_the_type_reads_the_rest_of_the_session(s):
    s.run("MATCH (p:Pet) WHERE p.id = 1 SET p.score = 1")
    del s.model.nodes["Pet"], s.model.nodes_by_table["Pet"]
    s.model.relationships.clear()
    s.model.aliases.clear()
    assert s.run("MATCH (v:Vet) RETURN count(v) AS c") == [{"c": 2}]


def test_a_role_without_the_type_reads_a_note_about_one_of_its_nodes(s):
    s.run("MATCH (p:Pet) WHERE p.id = 1 SET p.score = 1")
    s.run("MATCH (p:Pet) WHERE p.id = 1 CREATE (:Note {k: 1})-[:ABOUT]->(p)")
    del s.model.nodes["Pet"], s.model.nodes_by_table["Pet"]
    s.model.relationships.clear()
    s.model.aliases.clear()
    assert s.run("MATCH (n:Note) RETURN n.k AS k") == [{"k": 1}]


@pytest.mark.parametrize("clearing", ["SET p.score = null", "REMOVE p.score"])
def test_it_is_cleared(s, clearing):
    s.run("MATCH (p:Pet) SET p.score = 1")
    assert s.run(f"MATCH (p:Pet) WHERE p.id = 1 {clearing}") == Propertied(1)
    assert [r["score"] for r in s.run(_SCORES)] == [1, 1, None]


def test_a_map_added_holds_its_properties(s):
    s.run("MATCH (p:Pet) WHERE p.id = 1 SET p += {score: 4, tier: 'a'}")
    rows = s.run("MATCH (p:Pet) WHERE p.id = 1 RETURN p.score AS score, p.tier AS tier")
    assert rows == [{"score": 4, "tier": "a"}]


def test_a_set_that_matches_no_node_writes_nothing(s):
    assert s.run("MATCH (p:Pet) WHERE p.id = 99 SET p.score = 1") == Propertied(0)
    assert store.graph(s.session).empty


def test_the_sessions_nodes_and_the_models_take_one_property_together(s):
    s.run("CREATE (:Note {k: 1})")
    s.run("MATCH (n:Note), (p:Pet {id: 1}) SET n.score = 5, p.score = 6")
    assert s.run("MATCH (n:Note) RETURN n.score AS s") == [{"s": 5}]
    assert s.run("MATCH (p:Pet {id: 1}) RETURN p.score AS s") == [{"s": 6}]


def test_it_is_gone_once_the_session_is_cleared(s):
    s.run("MATCH (p:Pet) SET p.score = 1")
    s.session.stored = False  # the harness's tables stand in its DuckDB, in no temporary schema
    asyncio.run(temp_exec.end(s.session, s.state))
    assert store.graph(s.session).empty
    assert [r["score"] for r in s.run(_SCORES)] == [None, None, None]


def test_a_deleted_nodes_properties_go_with_it(s):
    s.run("MATCH (p:Pet) SET p.score = 1")
    s.run("MATCH (p:Pet) WHERE p.id = 1 DELETE p")
    s.duck.execute("INSERT INTO s.pet VALUES (1, 'New', 10)")
    assert s.run("MATCH (p:Pet) WHERE p.id = 1 RETURN p.name AS n, p.score AS s") == [
        {"n": "New", "s": None}
    ]


# -- a governed column ------------------------------------------------------------------------------


@pytest.mark.parametrize("held", [False, True], ids=["empty_session", "holding"])
def test_a_set_of_a_governed_column_is_the_governed_paths(s, held):
    if held:
        s.run("MATCH (p:Pet) SET p.score = 1")
    reads: list[str] = []

    async def read(query, params):
        reads.append(query)
        return await s.read(query, params)

    made = asyncio.run(
        seam.write(
            "MATCH (p:Pet) WHERE p.id = 1 SET p.name = 'Al'",
            {},
            s.model,
            s.session,
            s.state,
            read,
            s.write,
        )
    )
    assert made is None
    assert held or reads == []  # a session holding nothing reads nothing for it


@pytest.mark.parametrize("name", ["vet_id", "Name", "_id"])
def test_another_name_of_a_governed_column_is_never_held(s, name):
    made = asyncio.run(
        seam.write(
            f"MATCH (p:Pet) SET p.{name} = 1", {}, s.model, s.session, s.state, s.read, s.write
        )
    )
    assert made is None


def test_a_set_of_both_writes_each_on_its_own_path(s):
    s.run("MATCH (p:Pet) WHERE p.id = 1 SET p.name = 'Al', p.score = 9")
    assert len(s.sent) == 1 and "score" not in s.sent[0]
    assert _source(s)[0] == (1, "Al", 10)
    assert s.run("MATCH (p:Pet) WHERE p.id = 1 RETURN p.name AS n, p.score AS s") == [
        {"n": "Al", "s": 9}
    ]


@pytest.mark.parametrize(
    ("matched", "names"),
    [
        ("(p:Pet) WHERE p.score IS NULL", ["Rex", "Mia", "Al"]),
        ("(p:Pet) WHERE p.score > 1", ["Rex", "Al", "Bo"]),
        ("(p:Pet {score: 1})", ["Al", "Mia", "Bo"]),
    ],
)
@pytest.mark.parametrize("beside", ["", ", p.tier = 'gold'"])
def test_a_governed_set_of_the_rows_a_held_property_matches(s, matched, names, beside):
    # The source has no such column: written there as matched, it would take every row, or none.
    s.run("MATCH (p:Pet) WHERE p.id < 3 SET p.score = p.id")
    s.run(f"MATCH {matched} SET p.name = 'Al'{beside}")
    assert [row[1] for row in _source(s)] == names


def test_a_governed_column_takes_an_expressions_value_beside_a_held_one(s):
    s.run("MATCH (p:Pet) WHERE p.id = 1 SET p.name = toUpper(p.name), p.score = 1")
    assert _source(s)[0] == (1, "REX", 10)


def test_a_refused_governed_part_leaves_the_session_as_it_was(s):
    async def refused(statement, params):
        raise CypherParseError("no write grant")

    with pytest.raises(CypherParseError, match="no write grant"):
        asyncio.run(
            seam.write(
                "MATCH (p:Pet) SET p.name = 'Al', p.score = 9",
                {},
                s.model,
                s.session,
                s.state,
                s.read,
                refused,
            )
        )
    assert store.graph(s.session).empty


def test_a_remove_of_a_governed_column_stays_refused(s):
    s.run("MATCH (p:Pet) SET p.score = 1")
    with pytest.raises(CypherParseError, match="A REMOVE of a property is not written"):
        s.run("MATCH (p:Pet) REMOVE p.name")


def test_its_read_passes_governance_as_the_sessions(s):
    s.run("MATCH (p:Pet) SET p.score = 1")
    columns = [("id", "integer"), ("name", "text"), ("vetId", "integer")]
    gov = GovernanceContext(
        rls_rules={},
        masking_rules={},
        visible_columns={1: frozenset(c for c, _ in columns)},
        table_map={"s.pet": 1, "memory.s.pet": 1},
        all_columns={1: columns},
        limit_ceiling=None,
        sample_size=None,
    )
    role = {"id": "analyst", "capabilities": [], "domain_access": ["*"]}
    token = temp_tables.bind(s.session)
    try:
        assert validate_sql(s.sql(_SCORES), CompilationContext(), gov, role, []) == []
    finally:
        temp_tables.unbind(token)


def test_the_graph_is_kept_between_statements(s):
    s.run("MATCH (p:Pet) SET p.score = 1")
    graph = store.graph(s.session)
    held = json.loads(json.dumps(store.graph_to_json(graph)))
    assert store.graph_from_json(held) == graph
    # A graph kept before model nodes took properties is read as holding none.
    del held["model_props"]
    assert store.graph_from_json(held).model_props == set()


# -- the write classification -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "statement",
    [
        "CALL gds.pageRank.write('g', {writeProperty: 'score'})",
        "call gds.wcc.write('g', {writeProperty: 'c'}) YIELD nodePropertiesWritten",
        "CALL gds.shortestPath.dijkstra.write('g', {})",
        "CALL `gds`.`pageRank`.`write`('g', {})",
        "MATCH (n) WITH count(n) AS c CALL gds.pageRank.write('g', {}) YIELD ranIterations RETURN c",
    ],
)
def test_a_graph_algorithms_write_mode_is_a_write(statement):
    assert writes_in(statement)
    assert not has_write_clause(statement)


@pytest.mark.parametrize(
    "statement",
    [
        "CALL gds.pageRank.stream('g')",
        "CALL gds.pageRank.mutate('g', {mutateProperty: 'write'})",
        "CALL gds.pageRank.write.estimate('g', {})",
        "CALL gds.graph.list()",
        "RETURN 'CALL gds.pageRank.write' AS s",
        "MATCH (gds) RETURN gds.write",
        "CALL db.labels() YIELD label RETURN label",
    ],
)
def test_any_other_call_is_a_read(statement):
    assert not writes_in(statement)


def test_a_write_clause_is_a_write_as_before():
    assert writes_in("MATCH (n) SET n.x = 1") and has_write_clause("MATCH (n) SET n.x = 1")
    assert not writes_in("MATCH (n) RETURN n")


def test_the_seam_leaves_a_write_mode_call_to_its_procedure(s):
    made = asyncio.run(
        seam.write(
            "CALL gds.pageRank.write('g', {writeProperty: 'score'})",
            {},
            s.model,
            s.session,
            s.state,
            s.read,
            s.write,
        )
    )
    assert made is None
