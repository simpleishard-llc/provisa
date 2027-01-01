# Copyright (c) 2026 Kenneth Stott
# Canary: 7f0c2a94-3b1e-4d58-9c67-a2e85d10b6f3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Auto-impute draws the session's relationships among the nodes shown, on the Cypher page
(/data/impute-relationships) and over Bolt (Neo4j Browser's probe), from the caller's own graph
session alone. The three kinds of ends are read on a served deployment by
tests/integration/test_graph_session_shared.py."""

# Requirements: REQ-345, REQ-351, REQ-2176

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi.responses import JSONResponse

from provisa.api import graph_session
from provisa.api.rest import cypher_router, graph_tools_router
from provisa.bolt import session as bolt
from provisa.compiler import temp_tables
from provisa.compiler.sql_gen import CompilationContext
from provisa.compiler.sql_validator import built_as_read
from provisa.compiler.stage2 import GovernanceContext
from provisa.core.statement_warnings import collecting
from provisa.ephemeral import seam
from provisa.graph_analytics import node_numbers, nodes
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.translator import cypher_to_sql
from provisa.cypher.parser import parse_cypher
from tests.unit import test_bolt_graph_session, test_cypher_page_session as page
from tests.sql_text import validate_sql
from tests.unit.ephemeral_harness import Session
from tests.unit.test_cypher_page_session import _request, _run

pytestmark = [pytest.mark.asyncio(loop_scope="session")]

dbs = page.dbs
served = test_bolt_graph_session.served

_REFUSED = "the engine is away"


@pytest.fixture
def surfaces(served, monkeypatch):
    """Both surfaces over the harness's store, each statement read in the graph session bound."""
    state, h = served
    state.contexts = {"analyst": object()}
    refused: list[str] = []

    async def read(statement: str) -> list[dict]:
        if any(f"[r:{t}]" in statement for t in refused):
            raise RuntimeError(_REFUSED)
        h.session = temp_tables.current()
        over = seam.label_map(h.model, h.session)
        return await seam.identified(await h.read(statement, {}), h.state, h.session, over)

    async def answer(body, _request, _stats):
        try:
            rows = await read(body.query)
        except RuntimeError as exc:
            return cypher_router.cypher_error(500, "cypher.execution_failed", str(exc))
        return JSONResponse(content={"columns": ["a", "r", "b"], "rows": rows})

    async def execute(statement, _params, _role_id, include_ops):
        rows = await read(statement)
        return ["r"], [list(r.values()) for r in rows], None

    monkeypatch.setattr(cypher_router, "_answer", answer)
    # How a refusal's text is told to a client is no part of this.
    monkeypatch.setattr(graph_tools_router, "client_text", lambda text: text)
    monkeypatch.setattr(graph_tools_router, "_resolve_role_id", lambda *_: "analyst")
    monkeypatch.setattr(graph_tools_router, "_build_label_map", lambda *_: h.model)
    monkeypatch.setattr(bolt, "_execute_cypher", execute)
    monkeypatch.setattr(bolt, "_bolt_label_map", lambda *_: h.model)
    return SimpleNamespace(state=state, h=h, refused=refused)


async def _http(on, shown, user="ada"):
    body = graph_tools_router.ImputeRequest(nodes=[{"label": n, "id": i} for n, i in shown])
    response = await graph_tools_router.impute_relationships(_request(user), body)
    content = json.loads(bytes(response.body))
    edges = [r["node"] for r in content["rows"] if "startNode" in r["node"]]
    return edges, [(u["type"], u["error"]) for u in content["unread"]]


async def _bolt(on, shown, user="ada"):
    params = {"existingNodeIds": [], "newNodeIds": [i for _, i in shown]}
    with collecting() as said:
        async with graph_session.session_for(on.state, user, ["analyst"], writes=False):
            _, rows = await bolt._impute_relationships(params, None, "analyst", False, on.state)
    return [r for (r,) in rows], [
        (t, w.params["reason"]) for w in said for t in on.refused if t in w.params["statement"]
    ]


both = pytest.mark.parametrize("impute", [_http, _bolt], ids=["http", "bolt"])
PEOPLE = [("P", -1), ("P", -2)]


def _drawn(edges) -> list[tuple]:
    return sorted((e["type"], e["start"], e["end"], e["properties"].get("since")) for e in edges)


@both
async def test_the_sessions_relationship_between_two_nodes_shown_is_drawn_once(surfaces, impute):
    await _run(
        surfaces.state,
        surfaces.h,
        "CREATE (:P {name: 'x'})-[:KNOWS {since: 3}]->(:P {name: 'y'})",
    )
    edges, unread = await impute(surfaces, PEOPLE)
    assert (_drawn(edges), unread) == ([("KNOWS", -1, -2, 3)], [])
    assert await impute(surfaces, PEOPLE[:1]) == ([], [])


@both
async def test_another_principals_relationships_are_never_drawn(surfaces, impute):
    made = "CREATE (:P {name: 'x'})-[:%s]->(:P {name: 'y'})"
    await _run(surfaces.state, surfaces.h, made % "KNOWS")
    edges, _ = await impute(surfaces, PEOPLE)
    assert [e["type"] for e in edges] == ["KNOWS"]
    # The same numbers name the other principal's own nodes, or none.
    assert await impute(surfaces, PEOPLE, user="bo") == ([], [])
    await _run(surfaces.state, surfaces.h, made % "LIKES", user="bo")
    edges, _ = await impute(surfaces, PEOPLE, user="bo")
    assert [e["type"] for e in edges] == ["LIKES"]


@both
async def test_a_type_that_cannot_be_read_is_said_and_the_others_drawn(surfaces, impute):
    await _run(
        surfaces.state,
        surfaces.h,
        "CREATE (a:P {name: 'x'})-[:KNOWS]->(b:P {name: 'y'}), (a)-[:`WORKS WITH`]->(b)",
    )
    surfaces.refused.append("KNOWS")
    edges, unread = await impute(surfaces, PEOPLE)
    assert [e["type"] for e in edges] == ["WORKS WITH"]
    assert unread == [("KNOWS", _REFUSED)]


@both
@pytest.mark.parametrize("given", [["SET n:N"], ["SET n:N", "REMOVE n:P"], ["REMOVE n:P"]])
async def test_a_node_given_or_left_another_label_since_keeps_its_relationships(
    surfaces, impute, given
):
    await _run(surfaces.state, surfaces.h, "CREATE (:P {name: 'x'})-[:KNOWS]->(:Q {name: 'y'})")
    for change in given:
        await _run(surfaces.state, surfaces.h, f"MATCH (n:P) {change}")
    edges, unread = await impute(surfaces, [("N", -1), ("Q", -2)])
    assert (_drawn(edges), unread) == ([("KNOWS", -1, -2, None)], [])


@pytest.mark.parametrize("label", ["A", "B"])
async def test_a_relationship_ends_at_the_node_as_the_page_shows_it(surfaces, label):
    """The page holds a node by its label and id, whichever of its labels read it."""
    await _run(surfaces.state, surfaces.h, "CREATE (:B:A {name: 'x'})-[:KNOWS]->({name: 'y'})")
    (edge,), _ = await _http(surfaces, [(label, -1), ("", -2)])
    assert (edge["startNode"]["label"], edge["endNode"]["label"]) == (label, "")


_COLUMNS = {"id": "integer", "name": "text"}
_TABLES = {"Person": 1, "Pet": 2}
_GOVERNED = GovernanceContext(
    rls_rules={},
    masking_rules={},
    visible_columns={i: frozenset(_COLUMNS) for i in _TABLES.values()},
    table_map={f"{at}s.{name.lower()}": i for name, i in _TABLES.items() for at in ("", "memory.")},
    all_columns={i: list(_COLUMNS.items()) for i in _TABLES.values()},
    limit_ceiling=None,
    sample_size=None,
)
#: The registered numbers of the model rows below.
_ROWS = {5: "Person|1", 6: "Person|2", 7: "Pet|1"}


async def test_the_relationship_guard_judges_each_two_kinds_of_node_apart(
    monkeypatch,
):
    """Two tables no relationship of the model joins are related by the session's own, which is
    approved for the session (REQ-665), for a role held to the model's (REQ-603). Each two kinds
    of node are read apart, and the same words as plain SQL are refused."""
    h = Session(monkeypatch, {n: (_COLUMNS, "(1, 'a'), (2, 'b')") for n in _TABLES})
    for statement in (
        "CREATE (:Starred:A {name: 'x'})-[:KNOWS]->(:C {name: 'y'})",
        "MATCH (p:Person) WHERE p.id = 1 SET p:Starred",
        "MATCH (a:A), (p:Person) WHERE p.id = 1 CREATE (a)-[:KNOWS]->(p)",
        "MATCH (p:Person), (q:Person) WHERE p.id = 1 AND q.id = 2 CREATE (p)-[:KNOWS]->(q)",
        "MATCH (p:Person), (q:Pet) WHERE p.id = 1 AND q.id = 1 CREATE (p)-[:KNOWS]->(q)",
    ):
        await _made(h, statement)

    async def identities(_state, ids):
        return {i: [_ROWS[i]] if i in _ROWS else [f"A|e:{-i}", f"C|e:{-i}"] for i in ids}

    monkeypatch.setattr(nodes, "identities_of", identities)
    ids = [-1, -2, *_ROWS]
    token = temp_tables.bind(h.session)
    try:
        state = SimpleNamespace(model_db=_Registry())
        model, own = await graph_tools_router.imputed_reads(ids, h.model, state, "r")
        assert model == []
        found = []
        for rel_type, statement in own:
            assert rel_type == "KNOWS"
            over = seam.label_map(h.model, h.session)
            tree, ordered, graph_vars = cypher_to_sql(parse_cypher(statement, over), over, {})
            tree = apply_graph_rewrites(tree, graph_vars, over)
            tree = seam.expand(tree, over, h.model, h.session)
            put = await node_numbers.put(tree, h.state, "analyst", over, ordered, {})
            tree = built_as_read(put.tree)
            plain = tree.sql(dialect="postgres")
            role = {"id": "analyst", "capabilities": [], "domain_access": ["*"]}
            assert validate_sql(tree, CompilationContext(), _GOVERNED, role, []) == [], statement
            refused = validate_sql(plain, CompilationContext(), _GOVERNED, role, [])
            across = "(a:Person)" in statement and "(b:Pet)" in statement
            assert [v.code for v in refused] == (["V002"] if across else []), statement
            # What it reads, its ends asked for by the harness's own numbers of them.
            rows = await h.read(statement.partition(" WHERE ")[0] + " RETURN r", {})
            found += [(r["r"]["start"], r["r"]["end"]) for r in rows]
    finally:
        temp_tables.unbind(token)
    assert sorted(found) == [
        ("A|e:1", "C|e:2"),
        ("A|e:1", "Person|1"),
        ("Person|1", "Person|2"),
        ("Person|1", "Pet|1"),
    ]
    # Removed, it is read for no longer; the type's others are.
    await _made(h, "MATCH (:Person)-[r:KNOWS]->(:Pet) DELETE r")
    token = temp_tables.bind(h.session)
    try:
        _, left = await graph_tools_router.imputed_reads(ids, h.model, state, "r")
    finally:
        temp_tables.unbind(token)
    assert left == [read for read in own if "(b:Pet)" not in read[1]]


async def _made(h: Session, statement: str) -> None:
    made = await seam.write(statement, {}, h.model, h.session, h.state, h.read, h.write)
    assert made is not None, statement


class _Registry:
    """The control plane's node numbers: ``_ROWS``."""

    @asynccontextmanager
    async def acquire(self):
        async def execute_core(_statement):
            held = [
                SimpleNamespace(_mapping={"id": i, "label": identity.partition("|")[0]})
                for i, identity in _ROWS.items()
            ]
            return SimpleNamespace(fetchall=lambda: held)

        yield SimpleNamespace(execute_core=execute_core)
