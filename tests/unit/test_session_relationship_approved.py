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
from provisa.compiler.sql_gen import CompilationContext
from provisa.compiler.sql_validator import built_as_read, validate_sql
from provisa.compiler.stage2 import GovernanceContext
from provisa.compiler.temp_tables import TempSession
from provisa.cypher.parser import parse_cypher
from provisa.ephemeral import seam
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.translator import cypher_to_sql
from provisa.gql.translator_types import UnregisteredRelationshipType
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
