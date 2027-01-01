# Copyright (c) 2026 Kenneth Stott
# Canary: 055cdb25-be8f-4b5f-89b8-2dbf5cfe9eb5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A node has the relationships it has whichever of its labels names it (REQ-2176): one a graph
session's ``SET p:Star`` gave a label is hopped from, and to, by that label as by its own."""

# Requirements: REQ-2176, REQ-345

from __future__ import annotations

from dataclasses import replace

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler import temp_tables
from provisa.compiler.cte_utils import unregistered
from provisa.compiler.name_binding import bind_written_columns
from provisa.compiler.sql_gen import CompilationContext, JoinMeta, TableMeta
from provisa.compiler.stage2 import GovernanceContext
from provisa.gql.label_map import SESSION_LABELS_RELATION, RelationshipMapping
from tests.sql_text import validate_sql
from tests.unit.ephemeral_harness import Session

pytestmark = pytest.mark.unit

# A person and a pet hold one key (1), so a label on both is told apart by its type alone.
_PERSON = {"id": "integer", "name": "text", "petId": "integer", "bossId": "integer"}
_PET = {"id": "integer", "name": "text"}
_MODEL = {
    "Person": (_PERSON, "(1, 'Ann', 1, 2), (2, 'Bo', 2, NULL), (3, 'Cy', 1, 1)"),
    "Pet": (_PET, "(1, 'Rex'), (2, 'Mia')"),
}
_OWNS = RelationshipMapping("OWNS", "Person", "Pet", "petId", "id", "pet")
_REPORTS_TO = RelationshipMapping("REPORTS_TO", "Person", "Person", "bossId", "id", "boss")


@pytest.fixture
def s(monkeypatch) -> Session:
    return Session(monkeypatch, _MODEL, relationships=[_OWNS, _REPORTS_TO])


def _meta(table_id: int, name: str) -> TableMeta:
    return TableMeta(
        table_id=table_id,
        field_name=name,
        type_name=name.capitalize(),
        source_id="s",
        catalog_name="memory",
        schema_name="s",
        table_name=name,
        domain_id="d",
        source_type="duckdb",
    )


def _join(column: str, target: TableMeta) -> JoinMeta:
    return JoinMeta(
        source_column=column,
        target_column="id",
        source_column_type="integer",
        target_column_type="integer",
        target=target,
        cardinality="many-to-one",
    )


def node_of(s: Session, label: str):
    """The model's node of the label ``label``, whatever its type is named."""
    (type_name,) = s.model.nodes_by_table[label]
    return s.model.nodes[type_name]


def violations(s: Session, walk: str) -> list:
    """What governance refuses of ``walk`` for a role bound to the approved relationships."""
    person, pet = list(_PERSON.items()), list(_PET.items())
    gov = GovernanceContext(
        rls_rules={},
        masking_rules={},
        visible_columns={1: frozenset(_PERSON), 2: frozenset(_PET)},
        table_map={"s.person": 1, "memory.s.person": 1, "s.pet": 2, "memory.s.pet": 2},
        all_columns={1: person, 2: pet},
        limit_ceiling=None,
        sample_size=None,
    )
    role = {"id": "analyst", "capabilities": [], "domain_access": ["*"]}
    ctx = CompilationContext()
    ctx.tables = {name: _meta(i, name) for i, name in ((1, "person"), (2, "pet"))}
    ctx.joins = {
        ("Person", "pet"): _join("petId", ctx.tables["pet"]),
        ("Person", "boss"): _join("bossId", ctx.tables["person"]),
    }
    keyed = [
        {
            "id": i,
            "columns": [
                {"column_name": "id", "is_primary_key": bool(node_of(s, label).pk_columns)}
            ],
        }
        for i, label in ((1, "Person"), (2, "Pet"))
    ]
    token = temp_tables.bind(s.session)
    try:
        return validate_sql(s.sql(walk), ctx, gov, role, keyed)
    finally:
        temp_tables.unbind(token)


def _bag(rows: list[dict]) -> list[str]:
    return sorted(map(repr, rows))


_WALKS = [
    "MATCH (Z)-[x]-(g) RETURN z.name AS z, g.name AS g",
    "MATCH (Z)-[x]->(g) RETURN z.name AS z, type(x) AS t, g.name AS g",
    "MATCH (Z)<-[x]-(g) RETURN z.name AS z, type(x) AS t, g.name AS g",
    "MATCH (g)-[x]->(Z) RETURN z.name AS z, type(x) AS t, g.name AS g",
    "MATCH (g)<-[x]-(Z) RETURN z.name AS z, type(x) AS t, g.name AS g",
    "MATCH (Z)-[x:OWNS]->(g) RETURN z.name AS z, g.name AS g",
    "MATCH (Z)-[x:OWNS]-(g) RETURN z.name AS z, g.name AS g",
    "MATCH (g)<-[x:OWNS]-(Z) RETURN z.name AS z, g.name AS g",
    "MATCH (Z)-[x:OWNS]->(g:Pet) RETURN z.name AS z, g.name AS g",
    "MATCH (g:Pet)<-[x:OWNS]-(Z) RETURN z.name AS z, g.name AS g",
    "MATCH (Z)-[x:OWNS]->(g:Pet {name: 'Rex'}) RETURN z.name AS z, g.name AS g",
    "MATCH (Z)-[x:OWNS]->(g) RETURN g._id AS g",
    "MATCH (Z)-[x:OWNS]->(g:Pet) RETURN g",
    "MATCH (Z)-[x:REPORTS_TO]->(g) RETURN z.name AS z, g.name AS g",
    "MATCH (Z)<-[x:REPORTS_TO]-(g) RETURN z.name AS z, g.name AS g",
    "MATCH (Z)-[x:REPORTS_TO]-(g:Person) RETURN z.name AS z, g.name AS g",
    "MATCH (Z)-[x]->(g:Pet) RETURN z.name AS z, g.name AS g",
    "MATCH (Z)-[x]->(g) RETURN x",
    "MATCH (Z)-[x]->(g) RETURN g",
    "MATCH (Z)-[x]->(g) RETURN id(g) AS g, labels(g) AS l",
    "MATCH (Z)-[x]->(g)<-[y]-(w) RETURN z.name AS z, g.name AS g, w.name AS w",
    "MATCH (Z) OPTIONAL MATCH (z)-[x]->(g) RETURN z.name AS z, g.name AS g",
    "MATCH (Z) OPTIONAL MATCH (z)-[x:OWNS]->(g) RETURN z.name AS z, g.name AS g",
    "MATCH (Z) OPTIONAL MATCH (z)<-[x]-(g) RETURN z.name AS z, g.name AS g",
    "MATCH (Z) OPTIONAL MATCH (z)-[x]->(g:Pet {name: 'None'}) RETURN z.name AS z, g.name AS g",
    "OPTIONAL MATCH (Z)-[x]-(g) RETURN z.name AS z, g.name AS g",
    "MATCH (Z) WITH z MATCH (z)-[x]->(g) RETURN z.name AS z, g.name AS g",
    "MATCH (Z), (g:Pet) MATCH (z)-[x]->(g) RETURN z.name AS z, g.name AS g",
    "MATCH (Z) MATCH (z)-[*1..2]->(g) RETURN z.name AS z, g.name AS g",
    "MATCH (Z) MATCH (z)-[x]->(g) MATCH (z)-[*1..2]->(h) RETURN z.name AS z, g.name AS g, h.name AS h",
    "MATCH (Z) WHERE EXISTS { (z)-[*1..2]->(:Pet {name: 'Rex'}) } RETURN z.name AS z",
    "MATCH p = shortestPath((Z)-[*..3]->(g:Pet)) RETURN g.name AS g, length(p) AS n",
    "MATCH (Z) WHERE EXISTS { (z)-[:OWNS]->(:Pet {name: 'Rex'}) } RETURN z.name AS z",
    "MATCH (Z) RETURN z.name AS z, [(z)-[:OWNS]->(g) | g.name] AS g",
    "MATCH (Z)-[*1..2]->(g) RETURN z.name AS z, g.name AS g",
    "MATCH (Z)-[*1..2]-(g) RETURN z.name AS z, g.name AS g",
    "MATCH (Z)<-[*1..2]-(g) RETURN z.name AS z, g.name AS g",
    "MATCH (g)-[*1..2]->(Z) RETURN z.name AS z, g.name AS g",
    "MATCH (Z)-[*0..1]->(g) RETURN z.name AS z, g.name AS g",
    "MATCH (Z)-[:OWNS*1..2]->(g) RETURN z.name AS z, g.name AS g",
    "MATCH (Z)-[:REPORTS_TO*1..3]->(g:Person) RETURN z.name AS z, g.name AS g",
    "MATCH (Z)-[*1..2]->(g:Pet) RETURN z.name AS z, g.name AS g",
    "MATCH (Z)-[*1..2]-(g:Pet) RETURN z.name AS z, g.name AS g",
    "MATCH (g:Person)-[*1..2]->(Z) RETURN z.name AS z, g.name AS g",
    "MATCH (Z) OPTIONAL MATCH (z)-[*1..2]->(g) RETURN z.name AS z, g.name AS g",
    "MATCH p = (Z)-[*1..2]->(g) RETURN g.name AS g, length(p) AS n",
]


@pytest.mark.parametrize("walk", _WALKS)
def test_a_label_a_session_adds_hops_as_the_nodes_own(s, walk):
    # Both read in the one session, so each value is as the session answers it.
    s.run("MATCH (p:Person {id: 1}) SET p:Star")
    own = s.run(walk.replace("(Z)", "(z:Person {id: 1})"))
    assert own
    assert _bag(s.run(walk.replace("(Z)", "(z:Star)"))) == _bag(own)


def test_a_relationship_keyed_on_a_column_published_by_another_name(s):
    s.model.nodes["Person"] = replace(
        s.model.nodes["Person"],
        properties={"id": "id", "name": "name", "petId": "pet_id", "bossId": "boss_id"},
        physical_properties={c: c for c in _PERSON},
    )
    s.run("MATCH (p:Person {id: 1}) SET p:Star")
    read = "RETURN z.name AS z, g.name AS g"
    for hop in ("-[x:OWNS]->(g)", "-[x]->(g:Pet)", "-[*1..1]->(g:Pet)"):
        assert s.run(f"MATCH (z:Star){hop} {read}") == [{"z": "Ann", "g": "Rex"}]


@pytest.mark.parametrize(
    ("walk", "expected"),
    [
        ("(z:Star)-[x]->(g)", ["Ann-Bo", "Ann-Rex"]),
        ("(z:Star)<-[x]-(g)", ["Ann-Cy", "Rex-Ann", "Rex-Cy"]),
        ("(z:Star)-[x]-(g)", ["Ann-Bo", "Ann-Cy", "Ann-Rex", "Rex-Ann", "Rex-Cy"]),
        ("(z:Star)-[x:OWNS]->(g)", ["Ann-Rex"]),
        ("(z:Star)<-[x:OWNS]-(g)", ["Rex-Ann", "Rex-Cy"]),
        ("(z:Star)-[x:REPORTS_TO]->(g)", ["Ann-Bo"]),
        ("(z:Star)-[*1..2]->(g)", ["Ann-Bo", "Ann-Mia", "Ann-Rex"]),
        ("(z:Star)<-[*1..2]-(g)", ["Ann-Cy", "Rex-Ann", "Rex-Cy", "Rex-Cy"]),
        ("(z:Star) OPTIONAL MATCH (z)-[x]->(g)", ["Ann-Bo", "Ann-Rex", "Rex-None"]),
        ("(z:Star) OPTIONAL MATCH (z)-[x:OWNS]->(g)", ["Ann-Rex", "Rex-None"]),
        ("(z:Star) OPTIONAL MATCH (z)-[*1..2]->(g:Pet)", ["Ann-Mia", "Ann-Rex", "Rex-None"]),
        ("(z:Star) OPTIONAL MATCH (z)-[*1..2]->(g)", ["Ann-Bo", "Ann-Mia", "Ann-Rex", "Rex-None"]),
        ("(z:Star) WITH z MATCH (z)-[x]->(g)", ["Ann-Bo", "Ann-Rex"]),
        ("(z:Star), (g:Pet) MATCH (z)-[x]->(g)", ["Ann-Rex"]),
        ("(g:Star), (z:Person) MATCH (z)-[x]->(g)", ["Ann-Rex", "Cy-Ann", "Cy-Rex"]),
    ],
)
def test_a_label_on_two_types_hops_as_each(s, walk, expected):
    s.run("MATCH (p:Person {id: 1}) SET p:Star")
    s.run("MATCH (p:Pet {id: 1}) SET p:Star")
    rows = s.run(f"MATCH {walk} RETURN z.name AS z, g.name AS g")
    assert sorted(f"{r['z']}-{r['g']}" for r in rows) == expected


def test_both_ends_named_by_the_added_label(s):
    s.run("MATCH (p:Person) WHERE p.id < 3 SET p:Star")
    read = "RETURN a.name AS a, b.name AS b"
    assert s.run(f"MATCH (a:Star)-[x]->(b:Star) {read}") == [{"a": "Ann", "b": "Bo"}]
    assert s.run(f"MATCH (a:Star)-[:REPORTS_TO]->(b:Star) {read}") == [{"a": "Ann", "b": "Bo"}]
    assert s.run(f"MATCH (a:Star)-[*1..2]->(b:Star) {read}") == [{"a": "Ann", "b": "Bo"}]


@pytest.mark.parametrize(
    "walk",
    [
        "(a:Star)-[x]->(b)",
        "(a:Person {id: 1})-[x]->(b)",
        "(a)-[x]->(b)",
        "(b)<-[x]-(a)",
        "(a)-[x]-(b)",
        "(a:Person)-[x:OWNS]->(b)",
        "(a:Person)-[x:REPORTS_TO]->(b:Person)",
        "(a:Person)-[x]->(b) WITH a, b",
        "(a:Person)-[x]->(c) WITH a, c AS b",
        "(a:Person), (b:Pet)",
        "(a), (b) WHERE a.name IN ['Ann', 'Bo', 'Cy'] AND b.name IN ['Rex', 'Ann']",
    ],
)
def test_labels_are_every_label_the_node_has_however_it_is_read(s, walk):
    """REQ-2176: labels() of a model node is its type's and every tag the session gives it,
    however the node is read: by its own label or a tag, by none, at either end of a hop of a
    type or of none (held there as its JSON value), or carried by a WITH."""
    s.run("MATCH (p:Person {id: 1}) SET p:Star")
    rows = s.run(f"MATCH {walk} RETURN a.name AS a, labels(a) AS l, b.name AS b, labels(b) AS m")
    every = {
        "Ann": ["Person", "Star"],
        "Bo": ["Person"],
        "Cy": ["Person"],
        "Rex": ["Pet"],
        "Mia": ["Pet"],
    }
    assert rows
    for r in rows:
        assert sorted(r["l"]) == every[r["a"]], (walk, rows)
        assert sorted(r["m"]) == every[r["b"]], (walk, rows)


@pytest.mark.parametrize("hop", ["-[x]->", "-[x]-", "-[x:HAS]->", "-[x:HAS]-"])
@pytest.mark.parametrize("far", ["(g)", "(g:Hat)", "(g:Cap)"])
@pytest.mark.parametrize("near", ["(z)", "(z:Man)", "(z:Star)"])
def test_a_created_node_hops_by_a_label_it_was_given_later(s, near, far, hop):
    s.run("CREATE (:Man {name: 'Di'})-[:HAS]->(:Hat:Cap {name: 'fedora'})")
    s.run("MATCH (m:Man) SET m:Star")
    s.run("MATCH (p:Person {id: 1}) SET p:Star")
    rows = s.run(
        f"MATCH {near}{hop}{far} WHERE z.name = 'Di' RETURN z.name AS z, type(x) AS t, g.name AS g"
    )
    assert rows == [{"z": "Di", "t": "HAS", "g": "fedora"}]


@pytest.mark.parametrize("near", ["(z:Person {id: 1})", "(z:Star)"])
@pytest.mark.parametrize("hop", ["-[x:LIKES]->", "-[x:LIKES]-"])
@pytest.mark.parametrize("far", ["(g)", "(g:Note)"])
def test_a_session_relationship_of_a_model_node(s, near, hop, far):
    s.run("MATCH (p:Person {id: 1}) CREATE (p)-[:LIKES]->(:Note {name: 'n'})")
    s.run("MATCH (p:Person {id: 1}) SET p:Star")
    rows = s.run(f"MATCH {near}{hop}{far} RETURN z.name AS z, g.name AS g")
    assert rows == [{"z": "Ann", "g": "n"}]


@pytest.mark.parametrize("walk", ["(z:Star)-[*1..2]->(g:Person)", "(g:Person)<-[*1..2]-(z:Star)"])
@pytest.mark.parametrize("held", ["", "MATCH (z:Star) "])
def test_a_walk_of_a_node_the_session_relates_too(s, walk, held):
    s.run("MATCH (p:Person {id: 1}) CREATE (p)-[:LIKES]->(:Note {name: 'n'})")
    s.run("MATCH (p:Person {id: 1}) SET p:Star")
    assert s.run(f"{held}MATCH {walk} RETURN z.name AS z, g.name AS g") == [{"z": "Ann", "g": "Bo"}]


# A read of any relationship holds its ends as values, which name no ``_id``.
_BY_VALUE = "RETURN DISTINCT z.name AS n, id(z) AS i, labels(z) AS l"
_BY_ROW = "RETURN DISTINCT z, id(z) AS i, z._id AS k, labels(z) AS l"


@pytest.mark.parametrize("related", [False, True])
@pytest.mark.parametrize(
    ("walk", "shown"),
    [
        ("(z:Star)-[x]->(g)", _BY_VALUE),
        ("(z:Star)-[x:OWNS]->(g)", _BY_VALUE + ", z._id AS k"),
        ("(z:Star)-[x:OWNS]->(g:Pet)", _BY_VALUE + ", z._id AS k"),
        ("(g)<-[x]-(z:Star)", _BY_VALUE),
        ("(z:Star) MATCH (z)-[x]->(g:Pet)", _BY_ROW),
        ("(z:Star) MATCH (z)-[x:OWNS]->(g)", _BY_ROW),
        ("(z:Star) OPTIONAL MATCH (z)-[x:OWNS]->(g)", _BY_ROW),
        ("(z:Star), (w:Star) MATCH (z)-[x:OWNS]->(g) WHERE z = w", _BY_ROW),
        ("(z:Star)-[:OWNS*1..2]->(g:Pet)", _BY_ROW),
        ("(z:Star) MATCH (z)-[:OWNS*1..2]->(g:Pet)", _BY_ROW),
        ("(g:Person {id: 3})-[:REPORTS_TO*1..2]->(z:Star)", _BY_ROW),
    ],
)
def test_a_node_is_one_node_however_a_hop_reads_it(s, walk, shown, related):
    if related:
        s.run("MATCH (p:Person {id: 1}) CREATE (p)-[:LIKES]->(:Note {name: 'n'})")
    s.run("MATCH (p:Person {id: 1}) SET p:Star")
    (alone,) = s.run(f"MATCH (z:Star) {shown}")
    assert s.run(f"MATCH {walk} {shown}") == [alone]


def test_an_end_a_with_renames_keeps_its_id(s):
    s.run("MATCH (p:Person {id: 1}) SET p:Star")
    read = "MATCH (z:Star)-[x:OWNS]->(g) WITH z AS y, g AS h RETURN y._id AS z, h._id AS g"
    assert s.run(read) == [{"z": "Person|1", "g": 1}]


def test_an_open_hop_answers_what_it_did_before(s):
    s.run("CREATE (:Man {name: 'Di'})-[:HAS]->(:Hat:Cap {name: 'fedora'})")
    walks = [
        "MATCH (z)-[x]->(g) RETURN z.name AS z, type(x) AS t, g.name AS g",
        "MATCH (z) MATCH (z)-[x]->(g) RETURN z.name AS z, type(x) AS t, g.name AS g",
    ]
    before = [_bag(s.run(w)) for w in walks]
    assert [len(b) for b in before] == [6, 6]
    s.run("MATCH (z:Man) SET z:Star")
    s.run("MATCH (z:Person {id: 1}) SET z:Star")
    assert [_bag(s.run(w)) for w in walks] == before


def test_id_of_an_untyped_hops_ends_is_id_of_any_node(s):
    s.run("MATCH (p:Person {id: 1}) SET p:Star")
    ids = {r["n"]: r["i"] for r in s.run("MATCH (n) RETURN n.name AS n, id(n) AS i")}
    rows = s.run("MATCH (a)-[x]->(b) RETURN a.name AS a, id(a) AS i, b.name AS b, id(b) AS j")
    assert len(rows) == 5
    assert all(r["i"] == ids[r["a"]] and r["j"] == ids[r["b"]] for r in rows)
    # The id finds the node again.
    found = s.run("MATCH (n) WHERE id(n) = $i RETURN n.name AS n", i=rows[0]["j"])
    assert found == [{"n": rows[0]["b"]}]


def test_an_untagged_session_reads_no_labels_relation(s):
    """REQ-2176: a session that tags no model node reads labels() of one as the model does,
    never naming the session's labels relation; nor once its only tag is removed."""
    read = "MATCH (a)-[x]->(b) RETURN labels(a), labels(b)"
    for walk in (read, "MATCH (p:Person) RETURN labels(p)"):
        assert SESSION_LABELS_RELATION not in s.sql(walk), walk
    s.run("MATCH (p:Person {id: 1}) SET p:Star")
    s.run("MATCH (p:Star) REMOVE p:Star")
    assert all(r["l"] == ["Person"] for r in s.run("MATCH (p:Person) RETURN labels(p) AS l"))


@pytest.mark.parametrize(
    "walk",
    [
        "MATCH (a)-[x]->(b) RETURN labels(a), labels(b)",
        "MATCH (a)-[x]-(b) RETURN labels(a), labels(b)",
        "MATCH (n) RETURN labels(n)",
    ],
)
def test_a_type_the_session_tags_none_of_reads_no_labels_relation(s, walk):
    """REQ-2176: the labels of a model node of a type the session gives no tag are its type's
    alone, read without the session's labels relation: with Person tagged, only a Person end looks
    its tags up, so a read over many types (the catalog's) does not look up each of their rows."""
    s.run("MATCH (p:Person {id: 1}) SET p:Star")
    sql = s.sql(walk)
    # A lookup gathers the labels the session gives one node: ARRAY_AGG over its labels relation.
    lookups = [
        q
        for q in sqlglot.parse_one(sql, read="trino").find_all(exp.Select)
        if q.args.get("where") is not None
        and any(isinstance(e, exp.ArrayAgg) for e in q.expressions)
    ]
    # Each lookup matches the node by its graph identity, 'Type|key' (select_builder.node_identity).
    looked_up = {lit.this for q in lookups for lit in q.args["where"].find_all(exp.Literal)}
    assert "Person" in looked_up and "Pet" not in looked_up, (walk, sql)


@pytest.mark.parametrize(
    "walk",
    [
        "MATCH (z:Star)-[x]-(g) RETURN z, g",
        "MATCH (z:Star)-[x:OWNS]->(g) RETURN z, g",
        "MATCH (g)-[x:REPORTS_TO]->(z:Star) RETURN z, g",
        "MATCH (z:Star)-[x:OWNS]->(g:Pet) RETURN z.name, g.name",
        "MATCH (z:Star {name: 'Ann'})-[x:OWNS]->(g:Pet) RETURN z.name, g.name",
        "MATCH (z:Star) OPTIONAL MATCH (z)-[x]->(g) RETURN z, g",
        "MATCH (z:Star) MATCH (z)-[x]->(g) RETURN z, g",
        "MATCH (z:Star), (g:Pet) MATCH (z)-[x]->(g) RETURN z, g",
        "MATCH (z:Star)-[:REPORTS_TO*1..2]->(g:Person) RETURN z, g",
        "MATCH (g:Person)-[:REPORTS_TO*1..2]->(z:Star) RETURN z, g",
        "MATCH (z:Star) MATCH (z)-[:REPORTS_TO*1..2]->(g:Person) RETURN z, g",
        "MATCH (a)-[x]->(b) RETURN id(a), id(b)",
        # REQ-2176: the tags of an untyped hop's ends, read within each end's own arm.
        "MATCH (z:Star)-[x]-(g) RETURN labels(z), labels(g)",
        "MATCH (a:Person {id: 1})-[x]->(b) RETURN labels(a), labels(b)",
        "MATCH (a)-[x]-(b) RETURN labels(a), labels(b)",
        "MATCH (p:Person) RETURN labels(p) AS l, count(*) AS n",
        "MATCH (n) RETURN labels(n)",
        "MATCH (a:Person)-[x:OWNS]->(b) RETURN labels(a), labels(b)",
        "MATCH (a:Person)-[x]->(b) WITH a AS c RETURN labels(c)",
    ],
)
def test_the_reads_pass_governance(s, walk):
    s.run("CREATE (:Man {name: 'Di'})-[:HAS]->(:Hat {name: 'fedora'})")
    s.run("MATCH (p:Person) SET p:Star")
    assert violations(s, walk) == []


_READ_INSIDE = [
    "MATCH (Z)-->(b) WITH [p = (z)-->() | p] AS ps, count(b) AS c RETURN ps, c",
    "MATCH (Z)-->(b) RETURN [p = (z)-->() | p] AS ps, count(b) AS c",
    "MATCH (Z)-->(b) RETURN [(z)-->(x) | x.name] AS ps",
    "MATCH (Z)-[:OWNS]->(b) RETURN [(z)-[:OWNS]->(x) | x.name] AS ps",
    "MATCH (Z)-->(b) RETURN [(z)-->(x) | [(x)-->() | 1]] AS ps",
    "MATCH (Z)-->(b) WHERE EXISTS { MATCH (z)-->(x) } RETURN count(b) AS c",
    "MATCH (Z)-->(b) WHERE EXISTS { MATCH (z)-[:OWNS]->(x) } RETURN count(b) AS c",
    "MATCH (Z) MATCH (z)-->(b) RETURN [(b)<--(x) | x.name] AS xs",
    "MATCH (Z) MATCH (z)-[:OWNS]->(b) RETURN [(b)<-[:OWNS]-(x) | x.name] AS xs",
    "MATCH (Z)-[:REPORTS_TO]->(b) RETURN [(b)-->(x) | x.name] AS xs",
    "MATCH (Z) MATCH (z)-->(b) WHERE EXISTS { MATCH (b)<--(x) } RETURN count(b) AS c",
]


@pytest.mark.parametrize("query", _READ_INSIDE)
def test_a_statement_read_inside_names_its_own_union_of_an_added_label(s, query):
    """REQ-347: the outer node is read of the outer statement's union, by a name the inner
    statement's union does not take. Bound as PostgreSQL binds, since DuckDB looks further out."""
    s.run("MATCH (p:Person {id: 1}) SET p:Star")
    read = query.replace("(Z)", "(z:Star)")
    bind_written_columns(sqlglot.parse_one(s.sql(read), read="postgres"), unregistered)
    own = s.run(query.replace("(Z)", "(z:Person {id: 1})"))
    assert own
    # A comprehension's list is in no order.
    found, expected = (
        [{k: _bag(v) if isinstance(v, list) else v for k, v in r.items()} for r in rows]
        for rows in (s.run(read), own)
    )
    assert _bag(found) == _bag(expected)


def test_a_statement_read_inside_reaches_a_node_by_an_added_label(s):
    s.run("MATCH (p:Person {id: 2}) SET p:Star")
    read = "MATCH (n:Person {id: 1})-->(b) RETURN [(n)-->(x:Star) | x.name] AS xs"
    bind_written_columns(sqlglot.parse_one(s.sql(read), read="postgres"), unregistered)
    assert s.run(read) == [{"xs": ["Bo"]}, {"xs": ["Bo"]}]


@pytest.mark.parametrize(
    ("made", "label"), [("Vip", "Vip"), ("Person:Vip", "Vip"), ("Person:Vip", "Person")]
)
@pytest.mark.parametrize("where", ["WHERE v.name = 'Own'", ""])
def test_a_node_written_is_the_one_a_hop_after_the_write_starts_from(s, made, label, where):
    """REQ-2176: what follows a write reads the nodes it wrote, a model's node under a session
    label and one the session made."""
    s.run("MATCH (p:Person) WHERE p.name <> 'Cy' SET p:Vip")
    s.run(f"CREATE (:{made} {{id: 9, name: 'Own'}})-[:OWNS]->(:Pet {{id: 8, name: 'New'}})")
    answered = s.run(
        f"MATCH (v:{label}) {where} SET v.seen = 1 WITH v MATCH (v)-[:OWNS]->(m) "
        "RETURN v.name AS v, m.name AS m"
    )
    held = {"Vip": ["Ann Rex", "Bo Mia"], "Person": ["Ann Rex", "Bo Mia", "Cy Rex"]}[label]
    found = sorted(f"{r['v']} {r['m']}" for r in answered.rows)
    assert found == ([] if where else held) + ["Own New"]
