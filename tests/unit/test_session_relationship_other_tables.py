# Copyright (c) 2026 Kenneth Stott
# Canary: 5e0c7b1a-93d4-4b7e-8a26-c1f7d90b36e2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a relationship between two model nodes is, is decided by its type and the two tables it
joins (REQ-665, amended 2026-12-29; REQ-2176). The model has HAS from A to B, and SITS from A to B
and from B to C: HAS from A to C is the session's, kept beside the model's and read with it, each
end the one model node it is."""

# Requirements: REQ-665, REQ-2176

from __future__ import annotations

import asyncio
import copy

import pytest

from provisa.cypher.parser import CypherParseError
from provisa.cypher.write_translator import CypherWriteParseError
from provisa.ephemeral import seam, store
from provisa.gql.label_map import JunctionMapping, RelationshipMapping
from tests.unit.ephemeral_harness import Session

pytestmark = pytest.mark.unit

_COLUMNS = {"id": "integer", "name": "text"}
_MODEL = {
    "A": ({**_COLUMNS, "b_id": "integer"}, "(1, 'a1', 1), (2, 'a2', NULL)"),
    "B": (_COLUMNS, "(1, 'b1'), (2, 'b2')"),
    "C": (_COLUMNS, "(1, 'c1'), (2, 'c2')"),
}


def _junction(rel_type: str, source: str, target: str) -> RelationshipMapping:
    table = f"{rel_type}_{source}_{target}".lower()
    return RelationshipMapping(
        rel_type=rel_type,
        source_label=source,
        target_label=target,
        join_source_column="id",
        join_target_column="id",
        field_name=table,
        via=JunctionMapping(
            catalog_name="memory",
            schema_name="s",
            table_name=table,
            type_name=table,
            source_columns=("from_id",),
            target_columns=("to_id",),
            source_types=(("integer", "integer"),),
            target_types=(("integer", "integer"),),
            attributes={"since": "since"},
            attribute_types=(("since", "integer"),),
        ),
    )


def _session(monkeypatch, *, foreign_key: bool = False) -> Session:
    has = _junction("HAS", "A", "B")
    if foreign_key:
        has = RelationshipMapping("HAS", "A", "B", "b_id", "id", "has", registered=True)
    rels = [has, _junction("SITS", "A", "B"), _junction("SITS", "B", "C")]
    s = Session(monkeypatch, _MODEL, relationships=rels)
    for r in rels:
        if r.via is not None:
            s.duck.execute(
                f"CREATE TABLE s.{r.via.table_name} (from_id integer, to_id integer, since integer)"
            )
    if not foreign_key:
        s.duck.execute("INSERT INTO s.has_a_b VALUES (1, 1, 2020)")
    return s


@pytest.fixture(params=[False, True], ids=["junction", "foreign key"])
def s(request, monkeypatch) -> Session:
    """The model's HAS relates a1 to b1, as a junction's row or by a1's key column."""
    return _session(monkeypatch, foreign_key=request.param)


def _pairs(s: Session, query: str) -> list[tuple]:
    return sorted(tuple(r.values()) for r in s.run(query))


def _held(s: Session, table: str) -> list[tuple]:
    return s.duck.execute(f"SELECT * FROM s.{table} ORDER BY ALL").fetchall()


_A1_C1 = "MATCH (a:A {id: 1}), (c:C {id: 1}) "
_HOPS = "MATCH (a:A)-[:HAS]->(x) RETURN a.name AS a, x.name AS x"


# --- what a CREATE and a MERGE between other tables is, and what reads it ------------------------


@pytest.mark.parametrize(
    "write",
    [
        _A1_C1 + "CREATE (a)-[:HAS]->(c)",
        _A1_C1 + "CREATE (c)<-[:HAS]-(a)",
        _A1_C1 + "MERGE (a)-[:HAS]->(c)",
        _A1_C1 + "MERGE (c)<-[:HAS]-(a)",
        "MATCH (a), (c) WHERE a.name = 'a1' AND c.name = 'c1' CREATE (a)-[:HAS]->(c)",
        "MATCH (a), (c) WHERE a.name = 'a1' AND c.name = 'c1' MERGE (a)-[:HAS]->(c)",
        "MATCH (a:A|B), (c:C) WHERE a.name = 'a1' AND c.id = 1 CREATE (a)-[:HAS]->(c)",
        _A1_C1 + "WITH a, c CREATE (a)-[:HAS]->(c)",
    ],
)
def test_it_is_the_sessions_and_is_read_beside_the_models(s, write):
    s.run(write)
    assert s.sent == []
    assert _pairs(s, _HOPS) == [("a1", "b1"), ("a1", "c1")]
    # With no labels, each once.
    assert _pairs(s, "MATCH (n)-[:HAS]->(x) RETURN n.name AS n, x.name AS x") == [
        ("a1", "b1"),
        ("a1", "c1"),
    ]
    assert s.run("MATCH ()-[r:HAS]->() RETURN count(r) AS n") == [{"n": 2}]
    assert _pairs(s, "MATCH (:A)-[:HAS]->(c:C) RETURN c.name AS c") == [("c1",)]
    assert _pairs(s, "MATCH (:A)-[:HAS]->(b:B) RETURN b.name AS b") == [("b1",)]


def test_each_end_stays_the_one_model_node_it_is(s):
    s.run(_A1_C1 + "CREATE (a)-[:HAS]->(c)")
    assert s.run("MATCH (a:A) RETURN count(a) AS n") == [{"n": 2}]
    assert s.run("MATCH (c:C) RETURN count(c) AS n") == [{"n": 2}]
    assert s.run("MATCH (n) RETURN count(n) AS n") == [{"n": 6}]
    assert store.graph(s.session).node_keys == {}


def test_a_merge_of_it_makes_it_once(s):
    for _ in range(2):
        s.run(_A1_C1 + "MERGE (a)-[:HAS]->(c)")
    s.run("MATCH (a:A {id: 2}), (c:C {id: 2}) MERGE (a)-[:HAS]->(c)")
    assert _pairs(s, "MATCH (a:A)-[:HAS]->(c:C) RETURN a.name AS a, c.name AS c") == [
        ("a1", "c1"),
        ("a2", "c2"),
    ]
    assert s.sent == []


def test_merges_of_its_ends_and_it_make_it_once(s):
    # Each later MERGE finds the ends an earlier one matched by their identity, with no label.
    for _ in range(2):
        s.run(
            "MERGE (a:A {id: 2}) MERGE (c:C {id: 2}) MERGE (a)-[r:HAS {since: 3}]->(c) "
            "ON CREATE SET r.times = 1 ON MATCH SET r.times = 2"
        )
    assert s.sent == []
    assert s.run("MATCH (:A)-[r:HAS]->(c:C) RETURN c.name AS c, r.since AS s, r.times AS t") == [
        {"c": "c2", "s": 3, "t": 2}
    ]


def test_the_models_type_the_other_way_round_is_the_sessions(s):
    s.run("MATCH (a:A {id: 1}), (b:B {id: 2}) CREATE (b)-[:HAS]->(a)")
    assert s.sent == []
    assert _pairs(s, "MATCH (n:B)-[:HAS]->(x:A) RETURN n.name AS n, x.name AS x") == [("b2", "a1")]


def test_it_carries_properties_and_is_returned_by_its_own_statement(s):
    [made] = s.run(
        _A1_C1 + "CREATE (a)-[r:HAS {since: 7}]->(c) RETURN a.name AS a, r.since AS n"
    ).rows
    assert made == {"a": "a1", "n": 7}
    assert _pairs(s, "MATCH (:A)-[r:HAS]->(c:C) RETURN r.since AS n") == [(7,)]


def test_a_walk_goes_through_it(s):
    s.run(_A1_C1 + "CREATE (a)-[:HAS]->(c)")
    s.run("MATCH (c:C {id: 1}), (a:A {id: 2}) CREATE (c)-[:HAS]->(a)")
    walked = "MATCH (a:A {id: 1})-[:HAS*1..3]->(x) RETURN x.name AS x"
    assert _pairs(s, walked) == [("a2",), ("b1",), ("c1",)]


def test_a_delete_removes_only_the_sessions(s):
    s.run(_A1_C1 + "CREATE (a)-[:HAS]->(c)")
    s.run("MATCH (:A)-[r:HAS]->(:C) DELETE r")
    assert s.sent == []
    assert _pairs(s, _HOPS) == [("a1", "b1")]


def test_a_role_that_may_not_read_an_end_reads_nothing_of_it(s):
    s.run(_A1_C1 + "CREATE (a)-[:HAS]->(c)")
    s.run("MATCH (c:C {id: 1}), (a:A {id: 2}) CREATE (c)-[:HAS]->(a)")
    # The principal acts as a role whose model has no C.
    model = copy.copy(s.model)
    model.nodes = {k: v for k, v in model.nodes.items() if k != "C"}
    model.nodes_by_table = {k: v for k, v in model.nodes_by_table.items() if k != "C"}
    model.relationships = {
        k: r for k, r in model.relationships.items() if "C" not in (r.source_label, r.target_label)
    }
    model.aliases = {
        k: [r for r in v if "C" not in (r.source_label, r.target_label)]
        for k, v in model.aliases.items()
    }
    s.model = model
    assert _pairs(s, _HOPS) == [("a1", "b1")]
    assert _pairs(s, "MATCH (n)-[:HAS]->(x) RETURN n.name AS n, x.name AS x") == [("a1", "b1")]
    assert s.run("MATCH ()-[r:HAS]->() RETURN count(r) AS n") == [{"n": 1}]
    assert s.run("MATCH (c:C) RETURN count(c) AS n") == [{"n": 0}]
    assert _pairs(s, "MATCH (a:A {id: 1})-[:HAS*1..3]->(x) RETURN x.name AS x") == [("b1",)]


# --- what is still the model's -------------------------------------------------------------------


def _do(s: Session, statement: str) -> bool:
    """``statement`` as a surface runs it: the seam, then the governed write path. Whether the
    governed path took it whole."""
    made = asyncio.run(seam.write(statement, {}, s.model, s.session, s.state, s.read, s.write))
    if made is None:
        asyncio.run(s.write(statement, {}))
    return made is None


@pytest.mark.parametrize("verb", ["CREATE", "MERGE"])
@pytest.mark.parametrize("made", ["(a)-[:HAS]->(b)", "(b)<-[:HAS]-(a)"])
def test_between_its_own_tables_it_is_the_junctions_row(monkeypatch, verb, made):
    s = _session(monkeypatch)
    s.run(_A1_C1 + "CREATE (a)-[:HAS]->(c)")
    assert _do(s, f"MATCH (a:A {{id: 2}}), (b:B {{id: 2}}) {verb} {made}")
    assert _held(s, "has_a_b") == [(1, 1, 2020), (2, 2, None)]


@pytest.mark.parametrize(
    "statement",
    [
        "MATCH (a:A {id: 2}), (b:B {id: 2}) MERGE (a)-[r:HAS]->(b) RETURN type(r) AS t",
        "MERGE (a:A {id: 2}) ON MATCH SET a.name = 'z' RETURN a.name AS n",
    ],
)
def test_a_merge_the_governed_path_takes_whole_is_left_to_it_with_its_return(
    monkeypatch, statement
):
    s = _session(monkeypatch)
    made = asyncio.run(seam.write(statement, {}, s.model, s.session, s.state, s.read, s.write))
    assert made is None
    assert s.sent == []


@pytest.mark.parametrize("verb", ["CREATE", "MERGE"])
def test_a_foreign_keys_is_its_rows_key_column(monkeypatch, verb):
    s = _session(monkeypatch, foreign_key=True)
    assert not _do(s, f"MATCH (a:A {{id: 2}}), (b:B {{id: 2}}) {verb} (a)-[:HAS]->(b)")
    assert _held(s, "a") == [(1, "a1", 1), (2, "a2", 2)]
    assert store.graph(s.session).empty


@pytest.mark.parametrize("verb", ["CREATE", "MERGE"])
def test_a_type_of_several_mappings_is_the_models_between_each_ones_tables(monkeypatch, verb):
    s = _session(monkeypatch)
    assert _do(s, f"MATCH (a:A {{id: 1}}), (b:B {{id: 1}}) {verb} (a)-[:SITS]->(b)")
    assert _do(s, f"MATCH (b:B {{id: 1}}), (c:C {{id: 1}}) {verb} (b)-[:SITS]->(c)")
    assert not _do(s, f"{_A1_C1}{verb} (a)-[:SITS]->(c)")
    assert (_held(s, "sits_a_b"), _held(s, "sits_b_c")) == ([(1, 1, None)], [(1, 1, None)])
    assert _pairs(s, "MATCH (n)-[:SITS]->(x) RETURN n.name AS n, x.name AS x") == [
        ("a1", "b1"),
        ("a1", "c1"),
        ("b1", "c1"),
    ]


@pytest.mark.parametrize("made", ["(a)-[:HAS]-(b)", "(b)-[:HAS]-(a)"])
@pytest.mark.parametrize(
    "ends",
    [
        "(a:A {id: 1}), (b:B {id: 1})",
        "(a:A {id: 2}), (b:B {id: 2})",
        "(a:A {id: 2}), (b) WHERE b.name = 'b2'",
    ],
)
def test_a_models_with_no_direction_is_refused_whichever_end_is_first(monkeypatch, made, ends):
    s = _session(monkeypatch)
    with pytest.raises((CypherWriteParseError, CypherParseError), match="names its direction"):
        _do(s, f"MATCH {ends} MERGE {made}")
    assert s.sent == []
    assert store.graph(s.session).empty


def test_the_sessions_with_no_direction_is_made_from_its_first_end(monkeypatch):
    s = _session(monkeypatch)
    for made in ("(a)-[:HAS]-(c)", "(c)-[:HAS]-(a)"):
        s.run(f"{_A1_C1}MERGE {made}")
    assert s.sent == []
    assert _pairs(s, "MATCH (x)-[:HAS]->(y) RETURN x.name AS x, y.name AS y") == [
        ("a1", "b1"),
        ("a1", "c1"),
    ]


# --- an end whose table the row decides ----------------------------------------------------------


@pytest.mark.parametrize("verb", ["CREATE", "MERGE"])
def test_the_row_matched_decides_an_end_of_no_one_label(monkeypatch, verb):
    # x is b2 in one row and c1 in the other: the model's HAS for one, the session's for the other.
    s = _session(monkeypatch)
    assert not _do(
        s,
        f"MATCH (a:A {{id: 2}}), (x) WHERE x.name IN ['b2', 'c1'] {verb} (a)-[:HAS]->(x)",
    )
    assert _held(s, "has_a_b") == [(1, 1, 2020), (2, 2, None)]
    assert _pairs(s, "MATCH (a:A {id: 2})-[:HAS]->(x) RETURN x.name AS x") == [("b2",), ("c1",)]
    assert store.graph(s.session).type_counts == {"HAS": 1}


def test_a_row_that_is_a_foreign_keys_is_its_key_column_and_the_other_the_sessions(monkeypatch):
    s = _session(monkeypatch, foreign_key=True)
    _do(
        s,
        "MATCH (a:A {id: 2}), (x) WHERE x.name IN ['b2', 'c1'] CREATE (a)-[:HAS]->(x)",
    )
    assert _held(s, "a") == [(1, "a1", 1), (2, "a2", 2)]
    assert store.graph(s.session).type_counts == {"HAS": 1}
    assert _pairs(s, "MATCH (:A {id: 2})-[:HAS]->(x) RETURN x.name AS x") == [("b2",), ("c1",)]


@pytest.mark.parametrize("verb", ["CREATE", "MERGE"])
def test_a_session_node_of_a_model_label_is_no_row_of_its_table(monkeypatch, verb):
    # A node carrying B and a label of the session's is read by B beside the model's rows.
    s = _session(monkeypatch)
    s.run("CREATE (:B:Odd {name: 'odd'})")
    # A row of B's own table is still the governed path's whole.
    assert _do(s, f"MATCH (a:A {{id: 2}}), (b:B {{id: 2}}) {verb} (a)-[:HAS]->(b)")
    assert not _do(s, f"MATCH (a:A {{id: 2}}), (b:B {{name: 'odd'}}) {verb} (a)-[:HAS]->(b)")
    assert _held(s, "has_a_b") == [(1, 1, 2020), (2, 2, None)]
    assert _pairs(s, "MATCH (a:A {id: 2})-[:HAS]->(b:B) RETURN b.name AS b") == [("b2",), ("odd",)]


def test_a_merge_from_a_session_node_and_a_row_matched_without_a_label(monkeypatch):
    s = _session(monkeypatch)
    s.run("CREATE (:Odd {name: 'odd'})")
    for _ in range(2):
        _do(
            s,
            "MATCH (x), (b:B {id: 2}) WHERE x.name IN ['odd', 'a2'] MERGE (x)-[:HAS]->(b)",
        )
    assert _held(s, "has_a_b") == [(1, 1, 2020), (2, 2, None)]
    assert _pairs(s, "MATCH (x)-[:HAS]->(b:B {id: 2}) RETURN x.name AS x") == [("a2",), ("odd",)]


# --- a statement of both kinds -------------------------------------------------------------------


def test_a_create_of_both_kinds_writes_each_where_it_belongs(monkeypatch):
    s = _session(monkeypatch)
    _do(
        s,
        "MATCH (a:A {id: 2}), (b:B {id: 2}), (c:C {id: 2}) "
        "CREATE (a)-[:HAS {since: 5}]->(b), (a)-[:HAS {since: 6}]->(c), (a)-[:SITS]->(b)",
    )
    assert _held(s, "has_a_b") == [(1, 1, 2020), (2, 2, 5)]
    assert _held(s, "sits_a_b") == [(2, 2, None)]
    assert _pairs(s, "MATCH (:A {id: 2})-[r:HAS]->(x) RETURN x.name AS x, r.since AS n") == [
        ("b2", 5),
        ("c2", 6),
    ]


def test_a_create_of_both_kinds_joins_the_rows_it_makes(monkeypatch):
    s = _session(monkeypatch)
    _do(
        s,
        "CREATE (a:A {id: 7, name: 'a7'}), (b:B {id: 7, name: 'b7'}), (c:C {id: 7, name: 'c7'}), "
        "(a)-[:HAS]->(b), (a)-[:HAS]->(c)",
    )
    assert _held(s, "has_a_b") == [(1, 1, 2020), (7, 7, None)]
    assert _pairs(s, "MATCH (:A {id: 7})-[:HAS]->(x) RETURN x.name AS x") == [("b7",), ("c7",)]


def test_merges_of_both_kinds_are_done_one_at_a_time(monkeypatch):
    s = _session(monkeypatch)
    for _ in range(2):
        _do(
            s,
            "MERGE (a:A {id: 2}) MERGE (b:B {id: 2}) MERGE (c:C {id: 2}) "
            "MERGE (a)-[:HAS]->(b) MERGE (a)-[:HAS]->(c)",
        )
    assert _held(s, "has_a_b") == [(1, 1, 2020), (2, 2, None)]
    assert _pairs(s, "MATCH (:A {id: 2})-[:HAS]->(x) RETURN x.name AS x") == [("b2",), ("c2",)]
    assert store.graph(s.session).type_counts == {"HAS": 1}


def test_merges_of_both_kinds_with_a_foreign_keys_are_done_one_at_a_time(monkeypatch):
    s = _session(monkeypatch, foreign_key=True)
    for _ in range(2):
        _do(
            s,
            "MERGE (a:A {id: 8, name: 'a8'}) MERGE (b:B {id: 2}) MERGE (c:C {id: 2}) "
            "MERGE (a)-[:HAS]->(c) MERGE (a)-[:HAS]->(b)",
        )
    assert _held(s, "a") == [(1, "a1", 1), (2, "a2", None), (8, "a8", 2)]
    assert store.graph(s.session).type_counts == {"HAS": 1}
