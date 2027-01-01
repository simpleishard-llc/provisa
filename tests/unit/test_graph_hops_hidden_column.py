# Copyright (c) 2026 Kenneth Stott
# Canary: b846ac11-26db-471d-8fd7-435dc72b4fca
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A hop between nodes of no label carries every property the role is served, so a statement that
names no type is answered for a role with a hidden column: the column is read nowhere. A hop from
a node an earlier MATCH draws from every type is read type by type, each type joined to its own
relationships (REQ-603), where it was refused as a join of unrelated tables."""

# Requirements: REQ-039, REQ-345, REQ-347, REQ-603

from __future__ import annotations

import pytest

from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_types import SchemaInput
from provisa.compiler.sql_rewrite import make_semantic_sql
from provisa.compiler.sql_validator import validate_sql
from provisa.compiler.stage2 import build_governance_context
from provisa.cypher.parser import parse_cypher
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap, RelationshipMapping
from provisa.gql.translator import cypher_to_sql
from tests.unit.ephemeral_harness import Session
from tests.unit.test_far_end_served import _ROLE, _column, _relationship, _table

pytestmark = pytest.mark.unit

_PEOPLE, _PARCELS = 1, 2


def _judged(statement: str) -> tuple[str, list[str]]:
    """``statement`` as its SQL, and what governance says of it for a role served every column
    but people.ssn."""
    own = (_ROLE,)
    tables = [
        _table(
            _PEOPLE,
            "sales",
            "people",
            [*(_column(c, visible_to=own) for c in ("id", "name", "boss_id")), _column("ssn")],
        ),
        _table(
            _PARCELS,
            "sales",
            "parcels",
            [_column(c, visible_to=own) for c in ("id", "person_id", "email")],
        ),
    ]
    role = {"id": _ROLE, "description": "", "domain_access": ["sales"], "capabilities": ["usage"]}
    ctx = build_context(
        SchemaInput(
            tables=tables,
            relationships=[
                _relationship("people-boss", _PEOPLE, "boss_id", _PEOPLE, "id"),
                _relationship("parcels-owner", _PARCELS, "person_id", _PEOPLE, "id"),
            ],
            column_types={
                t["id"]: [ColumnMetadata(c["column_name"], "integer", True) for c in t["columns"]]
                for t in tables
            },
            naming_rules=[],
            role=role,
            domains=[{"id": "sales"}],
        )
    )
    rls = RLSContext(rules={}, domain_rules={}, action_rules={})
    gov = build_governance_context(_ROLE, rls, {}, ctx, tables, role)
    graph = CypherLabelMap.from_schema(ctx, role["domain_access"], all_tables=tables)
    tree, _, graph_vars = cypher_to_sql(parse_cypher(statement, graph), graph, {})
    tree = make_semantic_sql(apply_graph_rewrites(tree, graph_vars, graph), ctx)
    return tree.sql(dialect="postgres"), [
        f"{v.code} {v.message}" for v in validate_sql(tree, ctx, gov, role, tables)
    ]


@pytest.mark.parametrize(
    "statement",
    [
        "MATCH (n) RETURN n",
        "MATCH (n)-[r]->(m) RETURN r",
        "MATCH (n)-[r]->(m) RETURN n",
        "MATCH (n)-[r]-(m) RETURN n, r, m",
        "MATCH p = (n)-[r]->(m) RETURN p",
        "MATCH (a:Parcels) OPTIONAL MATCH (a)-[r]->(b) RETURN a, r, b",
        "MATCH p = (a:People)-[:IS_PERSON*1..3]->(b:People) RETURN p",
        "MATCH (n) OPTIONAL MATCH (n)-[r]->(m) RETURN n, r, m",
        "MATCH (n) OPTIONAL MATCH (n)-[r]-(m) RETURN n, r, m",
        "MATCH (n) OPTIONAL MATCH p = (n)-[r]->(m) RETURN n, p",
        "MATCH (n) OPTIONAL MATCH (n)-[r]->(m) RETURN n.id AS id, count(m) AS c ORDER BY id LIMIT 2",
        "MATCH (n) OPTIONAL MATCH (n)-[r]->(m) OPTIONAL MATCH (n)<-[s]-(k) RETURN n, m, k",
        "MATCH (n) MATCH (n)<-[r]-(m) RETURN n, r, m",
        "MATCH (n:Sales) OPTIONAL MATCH (n)-[r]->(m) RETURN n, r, m",
    ],
)
def test_a_statement_naming_no_type_reads_no_hidden_column_and_is_not_refused(statement):
    sql, refused = _judged(statement)
    assert refused == []
    assert "ssn" not in sql


_MODEL = {
    "People": (
        {"id": "INTEGER", "name": "TEXT", "boss_id": "INTEGER"},
        "(1, 'ann', NULL), (2, 'bo', 1), (3, 'cy', 2)",
    ),
    "Parcels": ({"id": "INTEGER", "person_id": "INTEGER"}, "(1, 1), (2, NULL)"),
    # A type no relationship reaches.
    "Notes": ({"id": "INTEGER"}, "(1)"),
}


@pytest.fixture
def model(monkeypatch) -> Session:
    return Session(
        monkeypatch,
        _MODEL,
        relationships=[
            RelationshipMapping("IS_BOSS", "People", "People", "boss_id", "id", "boss"),
            RelationshipMapping("IS_OWNER", "Parcels", "People", "person_id", "id", "owner"),
        ],
    )


def _key(node: dict | None) -> str | None:
    return None if node is None else f"{node['label']} {node['properties']['id']}"


_OUT = {
    ("Notes 1", None, None),
    ("Parcels 1", "IS_OWNER", "People 1"),
    ("Parcels 2", None, None),
    ("People 1", None, None),
    ("People 2", "IS_BOSS", "People 1"),
    ("People 3", "IS_BOSS", "People 2"),
}
_IN = {
    ("Notes 1", None, None),
    ("Parcels 1", None, None),
    ("Parcels 2", None, None),
    ("People 1", "IS_BOSS", "People 2"),
    ("People 1", "IS_OWNER", "Parcels 1"),
    ("People 2", "IS_BOSS", "People 3"),
    ("People 3", None, None),
}
#: Read from either end: a node the hop matches in neither direction once, with nulls.
_EITHER = {t for t in _OUT | _IN if t[1]} | {("Notes 1", None, None), ("Parcels 2", None, None)}


@pytest.mark.parametrize(
    ("hop", "want"),
    [("-[r]->", _OUT), ("<-[r]-", _IN), ("-[r]-", _EITHER)],
    ids=["out", "in", "either"],
)
def test_every_node_is_answered_once_per_match_or_once_with_nulls(model, hop, want):
    rows = model.answer(f"MATCH (n) OPTIONAL MATCH (n){hop}(m) RETURN n, r, m")
    found = [(_key(r["n"]), r["r"] and r["r"]["type"], _key(r["m"])) for r in rows]
    assert sorted(found, key=str) == sorted(want, key=str)


def test_a_match_keeps_the_nodes_it_matches_alone(model):
    rows = model.answer("MATCH (n) MATCH (n)-[r]->(m) RETURN n, r, m")
    found = [(_key(r["n"]), r["r"]["type"], _key(r["m"])) for r in rows]
    assert sorted(found) == sorted(t for t in _OUT if t[1])


def test_rows_are_counted_ordered_and_limited_over_every_type(model):
    rows = model.answer(
        "MATCH (n) OPTIONAL MATCH (n)<-[r]-(m) RETURN labels(n)[0] AS l, n.id AS id, count(m) AS c "
        "ORDER BY c DESC, l, id LIMIT 3"
    )
    assert [(r["l"], r["id"], r["c"]) for r in rows] == [
        ("People", 1, 2),
        ("People", 2, 1),
        ("Notes", 1, 0),
    ]


def test_two_hops_from_one_node_read_it_as_one_type(model):
    rows = model.answer(
        "MATCH (n) OPTIONAL MATCH (n)-[r]->(m) OPTIONAL MATCH (n)<-[s]-(k) RETURN n, m, k"
    )
    found = sorted((str(_key(r["n"])), str(_key(r["m"])), str(_key(r["k"]))) for r in rows)
    assert found == [
        ("Notes 1", "None", "None"),
        ("Parcels 1", "People 1", "None"),
        ("Parcels 2", "None", "None"),
        ("People 1", "None", "Parcels 1"),
        ("People 1", "None", "People 2"),
        ("People 2", "People 1", "People 3"),
        ("People 3", "People 2", "None"),
    ]


def test_a_node_a_later_stage_draws_under_the_same_name_is_drawn_anew(model):
    """The type a stage reads a node as is that stage's: after a WITH that does not carry it, the
    name is another node's."""
    rows = model.answer(
        "MATCH (n) OPTIONAL MATCH (n)-[r]->(m) WITH count(m) AS c "
        "MATCH (n) OPTIONAL MATCH (n)-[s]->(k) RETURN c, n, s, k"
    )
    found = [(_key(r["n"]), r["s"] and r["s"]["type"], _key(r["k"])) for r in rows]
    assert sorted(found, key=str) == sorted(_OUT, key=str)
    assert {r["c"] for r in rows} == {3}


def test_a_path_s_nodes_take_the_name_of_a_node_of_its_pattern(model):
    rows = model.answer("MATCH p = (n)-->(m) RETURN nodes(p) AS n, relationships(p) AS r")
    found = sorted([_key(x) for x in r["n"]] for r in rows)
    assert found == [["Parcels 1", "People 1"], ["People 2", "People 1"], ["People 3", "People 2"]]


#: A node of no label a WITH carries goes on as the node the hop with no WITH reads: each
#: statement of the hops above, the node carried through a WITH first.
_CARRIED = [
    "MATCH (n) WITH n OPTIONAL MATCH (n)-[r]->(m) RETURN n, r, m",
    "MATCH (n) WITH n OPTIONAL MATCH (n)<-[r]-(m) RETURN n, r, m",
    "MATCH (n) WITH n OPTIONAL MATCH (n)-[r]-(m) RETURN n, r, m",
    "MATCH (n) WITH n OPTIONAL MATCH p = (n)-[r]->(m) RETURN n, p",
    "MATCH (n) WITH n OPTIONAL MATCH (n)-[r]->(m) RETURN n.id AS id, count(m) AS c "
    "ORDER BY id LIMIT 2",
    "MATCH (n) WITH n OPTIONAL MATCH (n)-[r]->(m) OPTIONAL MATCH (n)<-[s]-(k) RETURN n, m, k",
    "MATCH (n) WITH n MATCH (n)<-[r]-(m) RETURN n, r, m",
    "MATCH (n) WITH n MATCH (n)-[r]->(m) RETURN n, r, m",
    "MATCH (n) WITH n MATCH (m)-[r]->(n) RETURN n, r, m",
    "MATCH (n:Sales) WITH n OPTIONAL MATCH (n)-[r]->(m) RETURN n, r, m",
    "MATCH (n) WITH n AS x OPTIONAL MATCH (x)-[r]->(m) RETURN x, r, m",
    "MATCH (n) WITH n WITH n OPTIONAL MATCH (n)-[r]->(m) RETURN n, r, m",
    "MATCH (n) WITH DISTINCT n MATCH (n)-[r]->(m) RETURN n, r, m",
    "MATCH (n) WITH n, n.id AS k WHERE k > 0 MATCH (n)-[r]->(m) RETURN n, r, m",
    "MATCH (n) WITH n, count(*) AS c OPTIONAL MATCH (n)-[r]->(m) RETURN n, c, r, m",
    "MATCH (n) WITH n MATCH (n)-[r]->(m) WITH n, m OPTIONAL MATCH (n)<-[s]-(k) RETURN n, m, k",
    "MATCH (n) OPTIONAL MATCH (n)-[r]->(m) WITH n, m OPTIONAL MATCH (n)<-[s]-(k) RETURN n, m, k",
]


@pytest.mark.parametrize("statement", _CARRIED)
def test_a_hop_from_a_node_of_no_label_a_with_carries_is_not_refused(statement):
    sql, refused = _judged(statement)
    assert refused == []
    assert "ssn" not in sql


@pytest.mark.parametrize(
    ("hop", "want"),
    [("-[r]->", _OUT), ("<-[r]-", _IN), ("-[r]-", _EITHER)],
    ids=["out", "in", "either"],
)
def test_a_node_a_with_carries_is_answered_once_per_match_or_once_with_nulls(model, hop, want):
    rows = model.answer(f"MATCH (n) WITH n OPTIONAL MATCH (n){hop}(m) RETURN n, r, m")
    found = [(_key(r["n"]), r["r"] and r["r"]["type"], _key(r["m"])) for r in rows]
    assert sorted(found, key=str) == sorted(want, key=str)


@pytest.mark.parametrize(
    "statement",
    [
        "MATCH (n) WITH n MATCH (n)-[r]->(m) RETURN n, r, m",
        "MATCH (n) WITH n AS x MATCH (x)-[r]->(m) RETURN x AS n, r, m",
        "MATCH (n) WITH n WITH n MATCH (n)-[r]->(m) RETURN n, r, m",
        "MATCH (n) WITH DISTINCT n MATCH (n)-[r]->(m) RETURN n, r, m",
        "MATCH (n) WITH n, n.id AS k WHERE k > 0 MATCH (n)-[r]->(m) RETURN n, r, m",
        "MATCH (n) WITH n MATCH (m)<-[r]-(n) RETURN n, r, m",
    ],
)
def test_a_match_after_a_with_keeps_the_carried_nodes_it_matches_alone(model, statement):
    assert _judged(statement)[1] == []
    rows = model.answer(statement)
    found = [(_key(r["n"]), r["r"]["type"], _key(r["m"])) for r in rows]
    assert sorted(found) == sorted(t for t in _OUT if t[1])


def test_a_with_s_where_keeps_the_rows_it_holds_for_the_hop_after_it(model):
    statement = (
        "MATCH (n) WITH n, n.id AS k WHERE k > 1 OPTIONAL MATCH (n)-[r]->(m) RETURN n, k, r, m"
    )
    assert _judged(statement)[1] == []
    rows = model.answer(statement)
    found = [(_key(r["n"]), r["r"] and r["r"]["type"], _key(r["m"])) for r in rows]
    assert sorted(found, key=str) == sorted(
        [
            ("Parcels 2", None, None),
            ("People 2", "IS_BOSS", "People 1"),
            ("People 3", "IS_BOSS", "People 2"),
        ],
        key=str,
    )


def test_a_hop_then_a_with_then_a_hop_from_the_same_node_reads_it_as_one_type(model):
    statement = (
        "MATCH (n) WITH n MATCH (n)-[r]->(m) WITH n, m OPTIONAL MATCH (n)<-[s]-(k) RETURN n, m, k"
    )
    assert _judged(statement)[1] == []
    rows = model.answer(statement)
    found = sorted((str(_key(r["n"])), str(_key(r["m"])), str(_key(r["k"]))) for r in rows)
    assert found == [
        ("Parcels 1", "People 1", "None"),
        ("People 2", "People 1", "People 3"),
        ("People 3", "People 2", "None"),
    ]


@pytest.mark.parametrize(
    "statement",
    [
        # Its rows of one type are not its rows: a limit would be taken once per type.
        "MATCH (n) WITH n ORDER BY n.id LIMIT 2 OPTIONAL MATCH (n)-[r]->(m) RETURN n, m",
        "MATCH (n) WITH n SKIP 1 MATCH (n)-[r]->(m) RETURN n, m",
    ],
)
def test_a_hop_after_a_with_that_limits_its_rows_is_never_read_once_per_type(statement):
    """A WITH that skips or limits its rows is not read as its rows of one type: the hop after
    it is refused, never answered over a limit taken once per type."""
    sql, refused = _judged(statement)
    assert refused and all(r.startswith("V002") for r in refused), refused
    assert "__key0" not in sql


def test_a_node_a_with_groups_by_goes_on_from_each_of_its_rows(model):
    rows = model.answer(
        "MATCH (n) WITH n, count(*) AS c OPTIONAL MATCH (n)-[r]->(m) RETURN n, c, r, m"
    )
    found = [(_key(r["n"]), r["r"] and r["r"]["type"], _key(r["m"])) for r in rows]
    assert sorted(found, key=str) == sorted(_OUT, key=str)
    assert {r["c"] for r in rows} == {1}


@pytest.mark.parametrize(
    "carried",
    [
        "WITH n AS x, count(*) AS c",
        "WITH n, count(*) AS c WHERE c > 0",
        "WITH n WITH n, count(*) AS c",
        "WITH n, count(*) AS k WITH n, sum(k) AS c",
        "WITH n, count(*) AS c WITH n, c",
    ],
)
def test_a_node_grouped_by_in_any_with_goes_on_from_each_of_its_rows(model, carried):
    node = "x" if " AS x" in carried else "n"
    statement = f"MATCH (n) {carried} OPTIONAL MATCH ({node})-[r]->(m) RETURN {node} AS n, c, r, m"
    assert _judged(statement)[1] == []
    rows = model.answer(statement)
    found = [(_key(r["n"]), r["r"] and r["r"]["type"], _key(r["m"])) for r in rows]
    assert sorted(found, key=str) == sorted(_OUT, key=str)
    assert {r["c"] for r in rows} == {1}


def test_a_hop_from_a_carried_node_is_counted_ordered_and_limited_over_every_type(model):
    rows = model.answer(
        "MATCH (n) WITH n OPTIONAL MATCH (n)<-[r]-(m) RETURN labels(n)[0] AS l, n.id AS id, "
        "count(m) AS c ORDER BY c DESC, l, id LIMIT 3"
    )
    assert [(r["l"], r["id"], r["c"]) for r in rows] == [
        ("People", 1, 2),
        ("People", 2, 1),
        ("Notes", 1, 0),
    ]


def _shown(row: dict) -> str:
    def one(v):
        if isinstance(v, dict) and "startNode" in v:
            return v["type"]
        if isinstance(v, dict) and "properties" in v:
            return (v.get("labels") or v.get("label"), v["properties"].get("name"))
        return v

    return repr({k: one(v) for k, v in row.items()})


@pytest.mark.parametrize("hop", ["-[r]->", "<-[r]-", "-[r]-"], ids=["out", "in", "either"])
def test_a_node_of_several_labels_a_with_carries_is_read_once(monkeypatch, hop):
    """A graph session's node of several labels is read as the first of them alone after a WITH,
    as the hop with no WITH reads it (label_map.apart_from)."""
    from tests.unit.test_session_label_hops import _MODEL as _SESSION, _OWNS, _REPORTS_TO

    s = Session(monkeypatch, _SESSION, relationships=[_OWNS, _REPORTS_TO])
    s.run("MATCH (p:Person {id: 1}) SET p:Star")
    s.run("MATCH (p:Pet {id: 1}) SET p:Star")
    direct = s.answer(f"MATCH (n) OPTIONAL MATCH (n){hop}(m) RETURN n, r, m")
    carried = s.answer(f"MATCH (n) WITH n OPTIONAL MATCH (n){hop}(m) RETURN n, r, m")
    assert sorted(map(_shown, carried)) == sorted(map(_shown, direct))


def test_the_rows_of_one_type_are_named_by_its_place_never_by_its_name():
    """Two types whose names are one identifier once made one are read as two."""
    from types import SimpleNamespace

    from provisa.gql.translator_union import CarriedUnion, typed_stage_name

    a, b = SimpleNamespace(label="A_b:C"), SimpleNamespace(label="A:B_c")
    held = CarriedUnion("_w0", 0, (a, b), "n", None)  # pyright: ignore[reportArgumentType]
    assert typed_stage_name("_w0", {"n": (held, a)}) != typed_stage_name("_w0", {"n": (held, b)})
