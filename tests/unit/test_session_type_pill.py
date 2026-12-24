# Copyright (c) 2026 Kenneth Stott
# Canary: 072c881b-7a28-4630-af3c-a4e634ad9a53
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Cypher page's session relationship type pill (provisa-ui sidebarQueries.ts
sessionRelTypeQuery) run as written: it returns the type's relationships with both ends, whatever
the ends are and whatever domains are selected, and a type the model holds too returns the model's
and the session's, neither crowding the other out of its rows. The queries are the ones
provisa-ui/src/components/graph/__tests__/sidebarQueries.test.ts asserts the UI writes. A label test
names a model row by its domain and table in a session as it does without one."""

# Requirements: REQ-2176, REQ-2376

import json
from dataclasses import replace

import psycopg
import pytest
import sqlglot

from provisa.gql.label_map import CypherLabelMap, RelationshipMapping
from provisa.security.selected_domains import wildcards_within
from provisa.transpiler.transpile import transpile
from tests.unit.ephemeral_harness import Session

_COLUMNS = {"id": "INTEGER", "name": "TEXT", "pid": "INTEGER"}
_CITIES = ", ".join(f"({i}, 'c{i}', 1)" for i in range(100, 140))
_MODEL = {
    "Person": (_COLUMNS, "(1, 'Ada', 1), (2, 'Bo', 2)"),
    "Pet": (_COLUMNS, "(1, 'Rex', 1), (2, 'Tom', 2)"),
    "City": (_COLUMNS, _CITIES),
}

KNOWS = "MATCH (a)-[r:KNOWS]->(b) RETURN a, r, b LIMIT 25"
_OF_MODEL = "(a:Sales:City AND b:Sales:Person) OR (a:Sales:Pet AND b:Sales:Person)"
LIVES = (
    f"MATCH (a)-[r:LIVES]->(b) WHERE ({_OF_MODEL}) RETURN a, r, b LIMIT 25\n"
    f"UNION ALL\n"
    f"MATCH (a)-[r:LIVES]->(b) WHERE NOT ({_OF_MODEL}) RETURN a, r, b LIMIT 25"
)


def _lives(source: str) -> RelationshipMapping:
    return RelationshipMapping(
        rel_type="LIVES",
        source_label=source,
        target_label="Person",
        join_source_column="pid",
        join_target_column="id",
        field_name=f"lives_{source.lower()}",
    )


@pytest.fixture
def session(monkeypatch) -> Session:
    """A session over a model whose three tables are in the domain Sales."""
    s = Session(monkeypatch, _MODEL, relationships=[_lives("City"), _lives("Pet")])
    nodes = {
        k: replace(n, label=f"Sales:{k}", domain_label="Sales", domain_id="sales")
        for k, n in s.model.nodes.items()
    }
    s.model = CypherLabelMap(
        nodes=nodes,
        relationships=s.model.relationships,
        aliases=s.model.aliases,
        nodes_by_table={k: [k] for k in nodes},
        domains={"Sales": list(nodes)},
    )
    return s


def _drawn(rows) -> list[tuple[str, str, str]]:
    """Each row's nodes and relationship by id, the relationship joining those two nodes."""
    for row in rows:
        assert row["r"]["startNode"]["id"] == row["a"]["id"]
        assert row["r"]["endNode"]["id"] == row["b"]["id"]
    return [(r["a"]["id"], r["r"]["identity"], r["b"]["id"]) for r in rows]


@pytest.mark.parametrize("selected", [None, frozenset({"elsewhere"})], ids=["all", "narrowed"])
@pytest.mark.parametrize(
    ("statement", "ends"),
    [
        ("CREATE (:P {name: 'x'})-[:KNOWS]->(:P {name: 'y'})", ("e:1", "e:2")),
        ("CREATE ({name: 'x'})-[:KNOWS]->({name: 'y'})", ("e:1", "e:2")),
        ("CREATE (a:P {name: 'x'})-[:KNOWS]->(a)", ("e:1", "e:1")),
        (
            "MATCH (m:Sales:Person) WHERE m.id = 1 CREATE (:P {name: 'x'})-[:KNOWS]->(m)",
            ("e:1", "Sales:Person|1"),
        ),
        (
            "MATCH (m:Sales:Person) WHERE m.id = 1 CREATE (m)-[:KNOWS]->(:P {name: 'x'})",
            ("Sales:Person|1", "e:1"),
        ),
        (
            "MATCH (m:Sales:Person), (c:Sales:City) WHERE m.id = 1 AND c.id = 100 "
            "CREATE (m)-[:KNOWS]->(c)",
            ("Sales:Person|1", "Sales:City|100"),
        ),
    ],
    ids=["session nodes", "unlabelled nodes", "itself", "to a row", "from a row", "two rows"],
)
def test_a_session_type_returns_its_relationship_with_both_ends(session, statement, ends, selected):
    session.run(statement)
    with wildcards_within(selected):
        drawn = _drawn(session.answer(KNOWS))
    assert [(a, b) for a, _, b in drawn] == [ends]


@pytest.mark.parametrize(
    ("selected", "of_model"),
    [(None, 25), (frozenset({"sales"}), 25), (frozenset({"elsewhere"}), 0)],
    ids=["all", "selected", "elsewhere"],
)
def test_a_type_the_model_holds_too_returns_both(session, selected, of_model):
    """The model's relationships of the selected domains, more of them than their branch reads,
    and the session's, whatever is selected."""
    session.run("CREATE (:P {name: 'x'})-[:LIVES]->(:P {name: 'y'})")
    session.run("CREATE ({name: 'x'})-[:LIVES]->({name: 'y'})")
    with wildcards_within(selected):
        drawn = _drawn(session.answer(LIVES))
    of_session = [(a, b) for a, r, b in drawn if r.startswith("r:")]
    assert sorted(of_session) == [("e:1", "e:2"), ("e:4", "e:5")]
    assert len(drawn) - len(of_session) == of_model


@pytest.mark.parametrize(
    ("start", "test", "found"),
    [
        ("n", "n:Sales:Person", ["Sales:Person|1", "Sales:Person|2"]),
        ("n", "n:Person", ["Sales:Person|1", "Sales:Person|2"]),
        ("n:Starred", "n:Sales:Person:Starred", ["Sales:Person|1"]),
        ("n:Starred", "n:Starred", ["Sales:Person|1"]),
        ("n", "n:P", ["e:1"]),
        (
            "n",
            "n:Sales AND NOT n:City",
            [f"Sales:{t}|{i}" for t in ("Person", "Pet") for i in (1, 2)],
        ),
        ("n", "n:Sales:P", []),
    ],
)
def test_a_label_test_names_a_model_row_in_a_session(session, start, test, found):
    session.run("CREATE (:P {name: 'x'})")
    session.run("MATCH (m:Sales:Person) WHERE m.id = 1 SET m:Starred")
    rows = session.answer(f"MATCH ({start}) WHERE {test} RETURN n")
    assert sorted(r["n"]["id"] for r in rows) == found


@pytest.mark.parametrize(
    ("node", "labels"),
    [
        ({"label": "P", "labels": ["P", 'a, "Q"']}, ["P", 'a, "Q"']),
        ({"label": "", "labels": []}, []),
        ({"label": "Sales:City"}, None),
    ],
    ids=["session node", "unlabelled", "model row"],
)
@pytest.mark.parametrize("rewritten", [False, True], ids=["as compiled", "as governed"])
def test_postgresql_reads_an_open_ends_labels_from_its_json(
    embedded_postgres, node, labels, rewritten
):
    """PostgreSQL casts no json to an array, so the labels are its elements' texts, also where the
    governed pipeline has written the statement as PostgreSQL's text already."""
    semantic = (
        "SELECT CAST(JSON_EXTRACT(n, '$.labels') AS VARCHAR[]) AS l, "
        "COALESCE(CAST(JSON_EXTRACT(n, '$.labels') AS VARCHAR[]), "
        "ARRAY[JSON_EXTRACT_SCALAR(n, '$.label')]) @> ARRAY['Sales:City'] AS city "
        f"FROM (SELECT CAST('{json.dumps(node)}' AS JSON) AS n) AS t"
    )
    if rewritten:
        semantic = sqlglot.parse_one(semantic, read="postgres").sql(dialect="postgres")
        assert "JSON_EXTRACT_PATH(" in semantic
    sql = transpile(semantic, "postgres", generated=True)
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as conn:
        assert conn.execute(sql).fetchone() == (labels, labels is None)
