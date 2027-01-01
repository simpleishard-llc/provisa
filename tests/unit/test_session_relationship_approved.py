# Copyright (c) 2026 Kenneth Stott
# Canary: 5f0c6c1e-3a0b-4d52-9d0e-6a1f5a3b7c24
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A relationship a person added in their own graph session is approved for that session, for a
role held to the model's approved relationships (REQ-665, amended 2026-12-31; REQ-603): the rows
it relates are matched along it, and nothing else of the two tables is."""

# Requirements: REQ-603, REQ-665

from __future__ import annotations

import pytest
import sqlglot

from provisa.compiler import temp_tables
from provisa.compiler.join_guard import as_node_identity, as_session_rows, unrelated_tables
from provisa.compiler.sql_gen import CompilationContext
from provisa.compiler.sql_validator import built_as_read, validate_sql
from provisa.compiler.stage2 import GovernanceContext
from provisa.compiler.temp_tables import TempSession
from provisa.cypher.parser import parse_cypher
from provisa.ephemeral import seam
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.translator import cypher_to_sql
from provisa.gql.translator_types import UnregisteredRelationshipType
from tests.unit import table_ids
from tests.unit.ephemeral_harness import Session

pytestmark = [pytest.mark.asyncio(loop_scope="session")]

_COLUMNS = {"id": "integer", "name": "text"}
_ROWS = {
    "Person": "(1, 'ann'), (2, 'bo'), (3, 'cy')",
    "Pet": "(1, 'rex'), (2, 'tom'), (3, 'kit')",
    "Town": "(1, 'york')",
}
_ROLE = {"id": "analyst", "capabilities": [], "domain_access": ["*"]}
_REFUSED = "Invalid JOIN: person and (person|pet)"


@pytest.fixture
async def held(monkeypatch):
    """ann LIKES rex; bo LIKES tom; cy LIKES an ephemeral node, which LIKES kit; ann KNOWS bo."""
    h = Session(monkeypatch, {n: (_COLUMNS, rows) for n, rows in _ROWS.items()})
    for statement in (
        "MATCH (p:Person), (q:Pet) WHERE p.id = 1 AND q.id = 1 CREATE (p)-[:LIKES {n: 7}]->(q)",
        "MATCH (p:Person), (q:Pet) WHERE p.id = 2 AND q.id = 2 CREATE (p)-[:LIKES {n: 8}]->(q)",
        "MATCH (p:Person), (q:Person) WHERE p.id = 1 AND q.id = 2 CREATE (p)-[:KNOWS]->(q)",
        "CREATE (:Via {name: 'via'})",
        "MATCH (p:Person), (v:Via) WHERE p.id = 3 CREATE (p)-[:LIKES]->(v)",
        "MATCH (v:Via), (q:Pet) WHERE q.id = 3 CREATE (v)-[:LIKES]->(q)",
    ):
        await _made(h, statement)
    h.guarded = True
    return h


async def _made(h: Session, statement: str) -> None:
    made = await seam.write(statement, {}, h.model, h.session, h.state, h.read, h.write)
    assert made is not None, statement


async def _read(h: Session, statement: str) -> list[tuple]:
    return sorted((tuple(r.values()) for r in await h.read(statement, {})), key=repr)


_BOTH = [("ann", "rex"), ("bo", "tom")]


@pytest.mark.parametrize(
    "statement, rows",
    [
        ("MATCH (p:Person)-[:LIKES]->(q:Pet) RETURN p.name, q.name", _BOTH),
        ("MATCH (q:Pet)<-[:LIKES]-(p:Person) RETURN p.name, q.name", _BOTH),
        ("MATCH (p:Person)-[:LIKES]-(q:Pet) RETURN p.name, q.name", _BOTH),
        ("MATCH (p:Person)-[r:LIKES]->(q:Pet) WHERE p.id = 1 RETURN q.name, r.n", [("rex", 7)]),
        ("MATCH (p:Person) WHERE (p)-[:LIKES]->(:Pet) RETURN p.name", [("ann",), ("bo",)]),
        (
            "MATCH (p:Person) OPTIONAL MATCH (p)-[:LIKES]->(q:Pet) RETURN p.name, q.name",
            [*_BOTH, ("cy", None)],
        ),
        (
            "MATCH (p:Person) RETURN p.name, [(p)-[:LIKES]->(q:Pet) | q.name]",
            [("ann", ["rex"]), ("bo", ["tom"]), ("cy", [])],
        ),
        # Each step is a relationship of the session's: from cy to kit by its own node.
        (
            "MATCH (p:Person)-[:LIKES]->(:Via)-[:LIKES]->(q:Pet) RETURN p.name, q.name",
            [("cy", "kit")],
        ),
        (
            "MATCH (p:Person)-[:KNOWS]->(:Person)-[:LIKES]->(q:Pet) RETURN p.name, q.name",
            [("ann", "tom")],
        ),
        (
            "MATCH (p:Person)-[:LIKES]->(q:Pet) WITH p, q MATCH (p)-[:KNOWS]->(:Person)"
            "-[:LIKES]->(z:Pet) RETURN q.name, z.name",
            [("rex", "tom")],
        ),
        ("MATCH (p:Person)-[:LIKES]->(q) WHERE q:Pet RETURN p.name, q.name", _BOTH),
        (
            "MATCH (p:Person)-[:LIKES*1..2]->(q:Pet) RETURN p.name, q.name",
            [*_BOTH, ("cy", "kit")],
        ),
        # In a subquery of the row around it: the rows it relates to that row, and no others.
        (
            "MATCH (q:Pet) CALL { WITH q OPTIONAL MATCH (p:Person)-[:LIKES]->(q) "
            "RETURN p.name AS n } RETURN n, q.name",
            [*_BOTH, (None, "kit")],
        ),
        (
            "MATCH (q:Pet) CALL { WITH q MATCH (p:Person)-[:LIKES]->(q) "
            "OPTIONAL MATCH (p)-[:KNOWS]->(o:Person) RETURN p.name AS n, o.name AS k } "
            "RETURN n, q.name, k",
            [("ann", "rex", "bo"), ("bo", "tom", None)],
        ),
        (
            "MATCH (q:Pet) CALL { WITH q MATCH (p:Person) OPTIONAL MATCH (p)-[:KNOWS]->(:Person) "
            "MATCH (p)-[:LIKES]->(q) RETURN p.name AS n } RETURN n, q.name",
            _BOTH,
        ),
        (
            "MATCH (q:Pet) CALL { WITH q MATCH (p:Person)-[:LIKES]->(q) OPTIONAL MATCH "
            "(p)-[:KNOWS]->(x:Person) MATCH (x)-[:LIKES]->(z:Pet) RETURN z.name AS n } "
            "RETURN q.name, n",
            [("rex", "tom")],
        ),
    ],
)
async def test_the_rows_it_relates_are_matched_along_it(held, statement, rows):
    assert await _read(held, statement) == rows


@pytest.mark.parametrize(
    "statement",
    [
        "MATCH (p:Person), (q:Pet) RETURN p.name, q.name",
        "MATCH (p:Person), (q:Pet) WHERE p.id = q.id RETURN p.name, q.name",
        # The approved pairing is of its rows, never of the two tables.
        "MATCH (:Person)-[:LIKES]->(:Pet), (p:Person), (q:Pet) RETURN p.name, q.name",
        "MATCH (p:Person)-[:LIKES]->(:Pet), (:Person)-[:LIKES]->(q:Pet) RETURN p.name, q.name",
        "MATCH (p:Person), (q:Pet) WHERE NOT (p)-[:LIKES]->(q) RETURN p.name, q.name",
        "MATCH (v:Via)-[:LIKES]->(:Pet), (p:Person), (q:Pet) WHERE NOT EXISTS { MATCH (w:Via) "
        "WHERE elementId(p) = elementId(v) AND elementId(q) = elementId(v) } "
        "RETURN p.name, q.name",
        "MATCH (:Via)-[:LIKES*1..2]->(:Pet), (p:Person), (q:Pet) "
        "WHERE NOT (p)-[:LIKES*1..2]->(q) RETURN p.name, q.name",
        # An optional match drops none of the rows it is matched from.
        "MATCH (p:Person), (q:Pet) OPTIONAL MATCH (p)-[r:LIKES]->(q) RETURN p.name, q.name, r.n",
        "MATCH (p:Person), (q:Pet) OPTIONAL MATCH (a:Person)-[:LIKES]->(b:Pet) "
        "WHERE elementId(p) = elementId(q) RETURN p.name, q.name",
        "MATCH (p:Person), (q:Pet) OPTIONAL MATCH (p)-[r:KNOWS]->(:Person)-[:LIKES]->(q) "
        "RETURN p.name, q.name",
        "MATCH (p:Person), (q:Pet) RETURN p.name, q.name, [(p)-[r:LIKES]->(q) | r.n]",
        "MATCH (p:Person)-[:LIKES]->(q:Pet) WHERE p.id = q.id RETURN p.name, q.name",
        "MATCH (p:Person)-[:LIKES]->(q:Pet) WHERE p.name < q.name RETURN p.name, q.name",
    ],
)
async def test_it_relates_no_other_rows_of_the_two_tables(held, statement):
    with pytest.raises(PermissionError, match=_REFUSED):
        await held.read(statement, {})


async def test_a_refusal_names_its_tables_the_same_whatever_test_ran_before(monkeypatch):
    """Another test of the process may have named the tables first, and taken their ids."""
    monkeypatch.setattr(table_ids, "_IDS", {"Town": 1, "Pet": 2, "Person": 3})
    h = Session(monkeypatch, {n: (_COLUMNS, rows) for n, rows in _ROWS.items()})
    h.guarded = True
    for other, table in (("Pet", "pet"), ("Town", "town")):
        with pytest.raises(PermissionError, match=f"Invalid JOIN: person and {table}"):
            await h.read(f"MATCH (p:Person), (o:{other}) RETURN p.name, o.name", {})


_OPTIONAL = "MATCH (p:Person) OPTIONAL MATCH (p)-[:LIKES]->(q)"


@pytest.mark.parametrize(
    "statement",
    [
        f"MATCH (q:Pet) CALL {{ WITH q {_OPTIONAL} RETURN p.name AS n }} RETURN n, q.name",
        "MATCH (q:Pet) CALL { WITH q MATCH (p:Person) OPTIONAL MATCH (p)-[r:LIKES]->(q) "
        "RETURN p AS p, r AS r } RETURN p.name, q.name, r.n",
        "MATCH (p:Person) CALL { WITH p MATCH (q:Pet) OPTIONAL MATCH (p)-[:LIKES]->(q) "
        "RETURN q.name AS n } RETURN p.name, n",
        f"MATCH (q:Pet) RETURN q.name, COLLECT {{ {_OPTIONAL} RETURN p.name }} AS n",
        f"MATCH (q:Pet) RETURN q.name, COUNT {{ {_OPTIONAL} RETURN p.name }} AS n",
        f"MATCH (q:Pet) WHERE EXISTS {{ {_OPTIONAL} RETURN p }} RETURN q.name",
        "MATCH (q:Pet) CALL { WITH q OPTIONAL MATCH (p:Person) OPTIONAL MATCH (p)-[:LIKES]->(q) "
        "RETURN p.name AS n } RETURN n, q.name",
        "MATCH (q:Pet) CALL { WITH q MATCH (p:Person) OPTIONAL MATCH (p)-[:LIKES]->(x:Pet) "
        "WHERE x = q RETURN p.name AS n } RETURN n, q.name",
        "MATCH (q:Pet) CALL { WITH q MATCH (p:Person) OPTIONAL MATCH (p)-[:LIKES]->(q) "
        "OPTIONAL MATCH (q)<-[:LIKES]-(p) RETURN p.name AS n } RETURN n, q.name",
        # In a count, and the row around it read by no condition.
        "MATCH (q:Pet) RETURN q.name, COLLECT { MATCH (p:Person) WHERE COUNT { MATCH (p) "
        "OPTIONAL MATCH (p)-[:LIKES]->(q) RETURN 1 } >= 0 RETURN p.name } AS n",
        "MATCH (q:Pet) CALL { WITH q MATCH (p:Person) OPTIONAL MATCH (p)-[:KNOWS]->(o:Person) "
        "RETURN p.name AS n } RETURN n, q.name",
        # Related in the optional match's own filter alone, and a table between the two.
        "MATCH (q:Pet) CALL { WITH q MATCH (p:Person) OPTIONAL MATCH (p)-[:KNOWS]->(o:Person) "
        "WHERE (p)-[:LIKES]->(q) RETURN p.name AS n } RETURN n, q.name",
        "MATCH (q:Pet) CALL { WITH q MATCH (p:Person) CALL { WITH p, q MATCH (x:Town) "
        "OPTIONAL MATCH (p)-[:LIKES]->(q) RETURN 1 AS k } RETURN p.name AS n } RETURN n, q.name",
    ],
)
async def test_an_optional_match_in_a_subquery_relates_no_row_around_it(held, statement):
    with pytest.raises(PermissionError, match="Invalid JOIN: "):
        await held.read(statement, {})


_VIA = "MATCH (p:Person)-[:LIKES]->(v:Via)-[:LIKES]->(q:Pet)"


@pytest.mark.parametrize("read, by", [("elementId", "elementId(v) = '{}'"), ("id", "id(v) = {}")])
async def test_a_session_node_is_held_to_its_own_id(held, read, by):
    [(at,)] = await _read(held, f"MATCH (v:Via) RETURN {read}(v) AS i")
    where = by.format(at)
    assert await _read(held, f"{_VIA} WHERE {where} RETURN p.name, q.name") == [("cy", "kit")]
    other = by.format(f"{at}0")
    assert await _read(held, f"{_VIA} WHERE {other} RETURN p.name, q.name") == []
    with pytest.raises(PermissionError, match=_REFUSED):
        await held.read(
            f"MATCH (v:Via)-[:LIKES]->(q:Pet), (p:Person) WHERE {where} RETURN p.name, q.name", {}
        )


_TABLES = {"person": 1, "pet": 2, "town": 3}


def _pairs(sql: str) -> set[tuple[int, int]]:
    """The tables the guard refuses together in ``sql``, its reads of the session's relationships
    and each node's identity marked as the graph compiler marks them."""
    tree = sqlglot.parse_one(sql, read="postgres")
    for table in tree.find_all(sqlglot.exp.Table):
        if table.name == "cypher__rels":
            as_session_rows(table, "from_id", "to_id")
    for identity in tree.find_all(sqlglot.exp.DPipe):
        as_node_identity(identity)
    found = unrelated_tables(
        tree,
        resolve_table_id=lambda t: _TABLES[t.name] if t.db == "s" else None,
        columns_of=lambda _: {"id", "name"},
        registered=set(),
        exempt_table=lambda _: False,
        same_remote_source=lambda _a, _b: False,
        primary_keys={i: frozenset({"id"}) for i in _TABLES.values()},
    )
    return {(f.left_table, f.right_table) for f in found}


_CTES = (
    "WITH r AS (SELECT from_id, to_id FROM cypher__rels), "
    "c AS (SELECT id, name FROM s.person), d AS (SELECT id, name FROM s.pet) "
)


@pytest.mark.parametrize(
    "read, refused",
    [
        ("(c JOIN s.town AS t ON c.id = t.id)", {(1, 3)}),
        ("(c CROSS JOIN s.town AS t)", {(1, 3)}),
        ("(c CROSS JOIN d)", {(1, 2)}),
        ("((c CROSS JOIN d) CROSS JOIN s.town AS t)", {(1, 2)}),
        ("((c CROSS JOIN c AS e) CROSS JOIN s.town AS t)", {(1, 1)}),
    ],
)
async def test_a_join_in_brackets_is_judged_beside_it(read, refused):
    assert _pairs(f"{_CTES}SELECT 1 FROM (SELECT c.name FROM {read}) AS v, r") >= refused
    assert _pairs(f"{_CTES}SELECT 1 FROM {read}, r") >= refused


async def test_a_join_in_brackets_is_read_before_an_outer_join():
    """Every row of it comes out, whatever the outer join of the session's relationships holds."""
    on = "x.from_id = c.i AND x.to_id = d.i"
    ctes = (
        "WITH c AS (SELECT 'Person|' || id AS i FROM s.person), "
        "d AS (SELECT 'Pet|' || id AS i FROM s.pet) "
    )
    for read in ("c CROSS JOIN d", "(c CROSS JOIN d)", "(s.person AS a CROSS JOIN d) CROSS JOIN c"):
        assert _pairs(f"{ctes}SELECT 1 FROM {read} LEFT JOIN cypher__rels AS x ON {on}")


async def test_a_table_it_does_not_reach_is_refused_beside_it(held):
    with pytest.raises(PermissionError, match="Invalid JOIN: person and town"):
        await held.read("MATCH (p:Person)-[:LIKES]->(:Pet), (t:Town) RETURN p.name, t.name", {})


_LIKED = "MATCH (p:Person)-[:LIKES]->(q:Pet) RETURN p.name, q.name"


async def test_deleted_it_is_matched_no_longer(held):
    await _made(held, "MATCH (:Person)-[r:LIKES]->(:Pet) DELETE r")
    assert await _read(held, _LIKED) == []


async def test_a_cleared_session_has_none_of_it(held):
    held.session = TempSession()
    with pytest.raises(UnregisteredRelationshipType, match="LIKES"):
        await held.read(_LIKED, {})


async def test_another_persons_session_has_none_of_it(held, monkeypatch):
    other = Session(monkeypatch, {n: (_COLUMNS, rows) for n, rows in _ROWS.items()})
    # A type of the same name, between other nodes.
    await _made(other, "CREATE (:Via {name: 'x'})-[:LIKES]->(:Via {name: 'y'})")
    other.guarded = True
    assert await _read(other, _LIKED) == []


def _tree(h: Session, statement: str):
    over = seam.label_map(h.model, h.session)
    tree, _, graph_vars = cypher_to_sql(parse_cypher(statement, over), over, {})
    tree = apply_graph_rewrites(tree, graph_vars, over)
    return seam.expand(tree, over, h.model, h.session)


def _governed(h: Session, *, hidden: str | None = None) -> GovernanceContext:
    """The model as governance reads it, ``hidden`` a column of Pet the role is not served."""
    ids = {n: nm.table_id for n, nm in h.model.nodes.items()}
    served = {i: frozenset(_COLUMNS) for i in ids.values()}
    served[ids["Pet"]] -= {hidden}
    return GovernanceContext(
        rls_rules={},
        masking_rules={},
        visible_columns=served,
        table_map={f"{at}s.{n.lower()}": i for n, i in ids.items() for at in ("", "memory.")},
        all_columns={i: list(_COLUMNS.items()) for i in ids.values()},
        limit_ceiling=None,
        sample_size=None,
    )


def _codes(h: Session, tree, **served) -> list[str]:
    context = _governed(h, **served)
    key = [{"column_name": "id", "is_primary_key": True}]
    tables = [{"id": nm.table_id, "columns": key} for nm in h.model.nodes.values()]
    token = temp_tables.bind(h.session)
    try:
        found = validate_sql(tree, CompilationContext(), context, _ROLE, tables)
    finally:
        temp_tables.unbind(token)
    return [v.code for v in found]


@pytest.mark.parametrize(
    "statement",
    [_LIKED, "MATCH (p:Person) OPTIONAL MATCH (p)-[:LIKES]->(q:Pet) RETURN p.name, q.name"],
)
async def test_the_same_words_as_plain_sql_are_refused(held, statement):
    """What approves it is the graph compiler's mark, which the pipeline keeps and no text has."""
    tree = _tree(held, statement)
    assert _codes(held, built_as_read(tree.copy())) == []
    plain = sqlglot.parse_one(tree.sql("postgres"), read="postgres")
    assert set(_codes(held, plain)) == {"V002"}


async def test_a_column_the_role_is_not_served_stays_refused(held):
    assert "V003" in _codes(held, built_as_read(_tree(held, _LIKED)), hidden="name")
