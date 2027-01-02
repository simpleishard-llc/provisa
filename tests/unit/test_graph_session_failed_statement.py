# Copyright (c) 2026 Kenneth Stott
# Canary: 5a0c7e13-94bd-4e26-8f71-b2d6c30e9a48
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2176 (amended 2026-12-25): a statement that fails at any point, its RETURN included, leaves
the principal's graph session as it was, so what the session holds is what its kept statements
built and its script (REQ-2446) rebuilds it. Model data it wrote before it failed stays written,
and its answer says so."""

# Requirements: REQ-2176, REQ-2446, REQ-2448

from __future__ import annotations

from types import SimpleNamespace

import networkx as nx
import pytest
from fastapi.responses import JSONResponse

from provisa.api import graph_session
from provisa.api.rest import cypher_session
from provisa.cypher.parser import split_cypher_statements, writes_in
from provisa.graph_analytics import catalog
from tests.unit import test_cypher_page_session as page
from tests.unit.ephemeral_harness import Session
from tests.unit.gds_graphs import compiled_graph, nodes_of, scored
from tests.unit.test_cypher_page_session import _body, _http_session, _request, _row, _state

pytestmark = [pytest.mark.asyncio(loop_scope="session")]

dbs = page.dbs

_PETS = {"Pets": ({"id": "INTEGER", "name": "TEXT"}, "(1, 'Rex'), (2, 'Tom'), (3, 'Ivy')")}
_CARED = (
    "MATCH (p:Pets) MERGE (e:Carer {name: 'Eve'}) MERGE (p)-[:CARED_FOR_BY]->(e) "
    "RETURN p.name AS name"
)

#: A session holding rows of every kind of table: a bigint, a JSON and a text column, a
#: relationship with a property, tags on model nodes, a property of one, and an index.
_BUILT = [
    "CREATE (:Note {n: 9007199254740993, any: 1, t: 'a'})-[:NEXT {w: 1}]->(:Note {n: 2, t: 'b'})",
    "CREATE (:Note {n: 3, any: 'x'})",
    "MATCH (p:Pets) WHERE p.id = 1 SET p:Starred",
    "MATCH (p:Pets) WHERE p.id = 1 SET p.mood = 'calm'",
    "CREATE INDEX note_n FOR (n:Note) ON (n.n)",
]

_WRITES = {
    "create": "CREATE (:Note {n: 4})",
    "create_new_column": "CREATE (:Note {n: 4, more: 'm'})",
    "create_widening_a_number": "CREATE (:Note {n: 4.5})",
    "create_widening_to_json": "CREATE (:Note {t: [1, 'a']})",
    "create_new_label": "CREATE (:Fresh {n: 4})-[:NEW {a: 1}]->(:Fresh)",
    "create_unlabeled": "CREATE ({n: 4})",
    "create_on_model_nodes": "MATCH (p:Pets) CREATE (p)-[:NEXT {w: 2}]->(:Note {n: p.id})",
    "merge": "MATCH (p:Pets) MERGE (p)-[:LIKES]->(:Fresh {n: 1})",
    "merge_held": "MERGE (n:Note {n: 2}) ON MATCH SET n.t = 'z'",
    "set_property": "MATCH (n:Note) SET n.any = 5, n.t = 'q'",
    "set_new_property": "MATCH (n:Note) SET n.more = 1",
    "set_relationship_property": "MATCH (:Note)-[r:NEXT]->(:Note) SET r.w = 7",
    "set_label": "MATCH (n:Note) SET n:Extra",
    "set_tag": "MATCH (p:Pets) SET p:Starred:Seen",
    "set_model_property": "MATCH (p:Pets) SET p.mood = 'wild'",
    "remove_property": "MATCH (n:Note) REMOVE n.any",
    "remove_label": "MATCH (n:Note) REMOVE n:Note",
    "remove_tag": "MATCH (p:Starred) REMOVE p:Starred",
    "delete_relationship": "MATCH (:Note)-[r:NEXT]->(:Note) DELETE r",
    "delete": "MATCH (n:Note) DETACH DELETE n",
    "create_index": "CREATE INDEX note_t FOR (n:Note) ON (n.t)",
    "drop_index": "DROP INDEX note_n",
}

#: Those a session holding nothing takes: the others read a label only the session gives.
_FIRST = [
    *(f for f in _WRITES if f.startswith("create") and f != "create_index"),
    "merge",
    "set_tag",
    "set_model_property",
]


class Failed(Exception):
    pass


def _physical(h: Session) -> dict:
    """The session's tables as the store holds them: columns, rows and indexes."""
    held = {}
    for (table,) in h.duck.execute(
        "SELECT table_name FROM duckdb_tables() WHERE schema_name = 'main'"
    ).fetchall():
        read = h.duck.execute(f'SELECT * FROM "{table}"')
        held[table] = (
            [(d[0], str(d[1])) for d in read.description],
            sorted(map(repr, read.fetchall())),
        )
    indexes = h.duck.execute("SELECT index_name, sql FROM duckdb_indexes()").fetchall()
    return {"tables": held, "indexes": sorted(indexes)}


async def _script(state, user="ada") -> str:
    return await graph_session.script(state, user, ["analyst"])


async def _kept(state, dbs, h: Session) -> tuple:
    row = await _row(dbs)
    return _physical(h), row.tables, row.graph, row.stored, await _script(state)


async def _run(state, h: Session, statement: str, user="ada", *, fails=False, **params):
    """One statement of ``user``'s, as HTTP and Bolt run it; ``fails``: once it is done, before it
    is answered."""
    async with graph_session.session_for(
        state, user, ["analyst"], writes=writes_in(statement)
    ) as held:
        h.session = held.session
        made = await graph_session.write(
            statement, params, h.model, h.session, h.state, h.read, h.write
        )
        if fails:
            raise Failed(statement)
        return made if made is not None else await h.read(statement, params)


def _returns_fail(h: Session, monkeypatch) -> None:
    """A read returning ``boom`` is refused by the engine, as a RETURN it cannot bind is."""
    real = h.read

    async def read(query, params):
        if "AS boom" in query:
            raise Failed("Binder Error: photo_urls")
        return await real(query, params)

    monkeypatch.setattr(h, "read", read)


@pytest.fixture(params=[True, False], ids=["in_place", "landed_whole"])
def ada(dbs, monkeypatch, request):
    h = Session(monkeypatch, _PETS, in_place=request.param)
    _returns_fail(h, monkeypatch)
    return _state(dbs, h), h


# --- the reported statement ---------------------------------------------------------------------


async def test_a_merge_whose_return_fails_leaves_no_relationship(ada, dbs):
    state, h = ada
    with pytest.raises(Failed):
        await _run(state, h, _CARED.replace("p.name AS name", "p.name AS boom"))
    row = await _row(dbs)
    assert (row.tables, row.stored, row.graph["types"], row.graph["rel_ends"]) == (
        [],
        False,
        [],
        {},
    )
    assert _physical(h) == {"tables": {}, "indexes": []}
    assert await _script(state) == ""


async def test_the_statement_without_the_failing_return_is_in_the_script_which_rebuilds_it(
    ada, dbs, monkeypatch
):
    state, h = ada
    with pytest.raises(Failed):
        await _run(state, h, _CARED.replace("p.name AS name", "p.name AS boom"))
    await _run(state, h, _CARED)
    text = await _script(state)
    assert text == f"{_CARED};\n"
    built, row = _physical(h), await _row(dbs)
    assert len(built["tables"]["cypher__rels"][1]) == 3

    again = Session(monkeypatch, _PETS, in_place=h.rows is not None)
    other = _state(dbs, again)
    for statement in split_cypher_statements(text):
        await _run(other, again, statement, user="bo")
    replayed = await _row(dbs, "bo")
    assert _physical(again) == built
    assert (replayed.tables, replayed.graph) == (row.tables, row.graph)


# --- every write form ---------------------------------------------------------------------------


@pytest.mark.parametrize("form", _WRITES)
async def test_a_failed_write_leaves_the_session_as_it_was(ada, dbs, form):
    state, h = ada
    for statement in _BUILT:
        await _run(state, h, statement)
    before = await _kept(state, dbs, h)
    generation = (await _row(dbs)).generation
    with pytest.raises(Failed):
        await _run(state, h, _WRITES[form], fails=True)
    assert await _kept(state, dbs, h) == before
    # No later state is given a generation the failed statement read under.
    assert (await _row(dbs)).generation > generation
    # The session goes on: the same write is then done, once, and kept.
    await _run(state, h, _WRITES[form])
    assert (await _script(state)).endswith(f"{_WRITES[form]};\n")


@pytest.mark.parametrize("form", _FIRST)
async def test_a_failed_first_write_leaves_a_session_holding_nothing(ada, dbs, form):
    state, h = ada
    with pytest.raises(Failed):
        await _run(state, h, _WRITES[form], fails=True)
    row = await _row(dbs)
    assert _physical(h) == {"tables": {}, "indexes": []}
    assert (row.tables, row.stored) == ([], False) and await _script(state) == ""


async def test_every_write_of_a_statement_is_undone(ada, dbs):
    state, h = ada
    for statement in _BUILT:
        await _run(state, h, statement)
    before = await _kept(state, dbs, h)
    with pytest.raises(Failed):
        await _run(
            state,
            h,
            "MATCH (n:Note) SET n.t = 'one', n.more = 2 WITH n CREATE (n)-[:NEXT]->(m:Note {n: 1.5}) "
            "WITH n, m SET m:Extra WITH n DETACH DELETE n RETURN 1 AS boom",
        )
    assert await _kept(state, dbs, h) == before


async def test_a_value_the_script_cannot_hold_fails_its_statement_whole(ada, dbs, monkeypatch):
    state, h = ada
    await _run(state, h, "CREATE (:Note {n: 1})")
    before = await _kept(state, dbs, h)

    def literals(_statement, _params):
        raise Failed("no literal")

    monkeypatch.setattr("provisa.cypher.script.literals", literals)
    with pytest.raises(Failed):
        await _run(state, h, "CREATE (:Note {n: 2})")
    assert await _kept(state, dbs, h) == before


async def test_a_clear_in_a_statement_that_fails_is_undone(ada, dbs):
    state, h = ada
    for statement in _BUILT:
        await _run(state, h, statement)
    before = await _kept(state, dbs, h)
    with pytest.raises(Failed):
        async with graph_session.session_for(state, "ada", ["analyst"], writes=True) as held:
            h.session = held.session
            await graph_session.clear(state, "ada")
            assert _physical(h)["tables"] == {}
            await graph_session.write(
                "CREATE (:Note {n: 'after'})", {}, h.model, h.session, h.state, h.read, h.write
            )
            raise Failed("after the clear")
    assert await _kept(state, dbs, h) == before


# --- model data ---------------------------------------------------------------------------------


async def test_a_mixed_statement_that_fails_keeps_its_model_part_alone_and_says_so(ada, dbs):
    state, h = ada
    await _run(state, h, "CREATE (:Note {n: 1})")
    before = await _kept(state, dbs, h)
    with pytest.raises(Failed) as caught:
        await _run(
            state, h, "CREATE (p:Pets {id: 9, name: 'New'}), (m:Note {n: 2}) RETURN 1 AS boom"
        )
    assert str(caught.value) == f"Binder Error: photo_urls {graph_session.MODEL_PART_KEPT}"
    assert h.duck.execute("SELECT name FROM s.pets WHERE id = 9").fetchall() == [("New",)]
    assert await _kept(state, dbs, h) == before


async def test_a_statement_of_the_session_alone_says_nothing_of_the_model(ada):
    state, h = ada
    with pytest.raises(Failed) as caught:
        await _run(state, h, "CREATE (:Note {n: 2}) RETURN 1 AS boom")
    assert str(caught.value) == "Binder Error: photo_urls"


@pytest.mark.parametrize("exc", [ValueError("no"), ValueError(), KeyError(3)])
async def test_a_fault_not_told_to_the_client_still_says_the_model_part_is_kept(exc):
    assert graph_session.internal_failure("An error.", exc) == "An error."
    graph_session.say_model_part(exc)
    said = f"An error. {graph_session.MODEL_PART_KEPT}"
    assert graph_session.internal_failure("An error.", exc) == said


# --- projected graphs ---------------------------------------------------------------------------


def _projected(name: str) -> catalog.Projection:
    graph = nx.MultiDiGraph()
    graph.add_node(1, labels=("Pet",), properties={})
    return catalog.Projection(name, compiled_graph(graph), {}, {}, {})


async def _projections(state) -> dict:
    async with graph_session.session_for(state, "ada", ["analyst"], writes=False):
        held = [await catalog.get(state, n) for n in await catalog.names(state)]
    return {p.name: (nodes_of(p.graph), p.created, p.modified) for p in held}


@pytest.mark.parametrize("writes", [True, False])
async def test_the_projections_of_a_failed_statement_are_undone(ada, writes):
    # A gds.graph.project is no write clause: its statement holds no lock on the session.
    state, _h = ada
    async with graph_session.session_for(state, "ada", ["analyst"], writes=False):
        await catalog.add(state, _projected("held"))
        await catalog.add(state, _projected("dropped"))
    before = await _projections(state)
    with pytest.raises(Failed):
        async with graph_session.session_for(state, "ada", ["analyst"], writes=writes):
            await catalog.add(state, _projected("added"))
            held = await catalog.get(state, "held")
            await catalog.mutate(state, "gds.x.mutate", held, "pr", *scored({1: 0.5}))
            await catalog.drop(state, "dropped")
            raise Failed("its RETURN")
    assert await _projections(state) == before


# --- over HTTP, Bolt and MCP --------------------------------------------------------------------


def _http(dbs, monkeypatch) -> Session:
    """The /data/cypher route, a read returning ``boom`` answered with the engine's refusal."""
    from provisa.api.rest import cypher_router

    h = _http_session(dbs, monkeypatch)
    real = cypher_router._answer

    async def answer(body, request, stats, *, internal=False, written_by=None):
        if internal and "AS boom" in body.query:
            return cypher_router.cypher_error(400, "cypher.engine_refused", "Binder Error")
        return await real(body, request, stats, internal=internal, written_by=written_by)

    monkeypatch.setattr(cypher_router, "_answer", answer)
    return h


async def _sent(query: str, results: str | None = None):
    from provisa.api.rest import cypher_router

    given = {} if results is None else {"results": results}
    return await cypher_router.cypher_query(
        cypher_router.CypherRequest(query=query, **given), _request(), None, None
    )


async def test_over_http_a_failed_return_leaves_nothing_and_says_no_change(dbs, monkeypatch):
    h = _http(dbs, monkeypatch)
    answer = await _sent("MATCH (p:Person) MERGE (p)-[:CARED_FOR_BY]->(:Carer) RETURN 1 AS boom")
    body = _body(answer)
    assert answer.status_code == 400 and body["detail"] == "Binder Error"
    assert "session_changed" not in body
    assert _physical(h)["tables"] == {}
    held = _body(await cypher_session.describe(_request()))
    assert (held["types"], held["empty"], held["statements"]) == ([], True, 0)
    assert bytes((await cypher_session.script(_request())).body) == b""


async def test_over_http_each_statement_is_undone_alone(dbs, monkeypatch):
    _http(dbs, monkeypatch)
    body = _body(
        await _sent(
            "CREATE (:Note {t: 'a'}); CREATE (:Note {t: 'b', more: 1}) RETURN 1 AS boom; "
            "CREATE (:Note {t: 'c'})",
            "each",
        )
    )
    assert [r["status"] for r in body["results"]] == [200, 400, 200]
    held = _body(await cypher_session.describe(_request()))
    assert held["labels"] == [{"label": "Note", "nodes": 2, "tagged_model_nodes": 0}]
    assert held["statements"] == 2
    script = bytes((await cypher_session.script(_request())).body).decode()
    assert script == "CREATE (:Note {t: 'a'});\nCREATE (:Note {t: 'c'});\n"


@pytest.mark.parametrize("wrote", [True, False])
async def test_over_http_a_mixed_statement_says_its_model_part_is_kept(dbs, monkeypatch, wrote):
    """Where it wrote one: a governed write that changed no row leaves nothing to keep."""
    from provisa.api.rest import cypher_router
    from provisa.cypher import counters

    _http(dbs, monkeypatch)
    real, written = cypher_router._answer, []

    async def answer(body, request, stats, *, internal=False, written_by=None):
        if internal and writes_in(body.query):
            written.append(body.query)
            counters.count(nodes_created=int(wrote))  # as the governed write counts its rows
            return JSONResponse(content={"columns": [], "rows": []})
        return await real(body, request, stats, internal=internal, written_by=written_by)

    monkeypatch.setattr(cypher_router, "_answer", answer)
    query = "CREATE (p:Person {id: 9, name: 'New'}), (m:Note {n: 2}) RETURN 1 AS boom"
    (failed,) = _body(await _sent(query, "each"))["results"]
    assert len(written) == 1 and failed["status"] == 400
    if wrote:
        assert failed["body"]["model_part_kept"] is True
        assert failed["body"]["detail"] == f"Binder Error {graph_session.MODEL_PART_KEPT}"
    else:
        assert "model_part_kept" not in failed["body"]
        assert failed["body"]["detail"] == "Binder Error"


async def test_over_bolt_and_mcp_a_failed_return_leaves_nothing(ada, dbs, monkeypatch):
    # The Bolt server's own execution of a statement, which MCP's and Polly's run_cypher run too.
    from provisa.api.mcp import tools
    from provisa.bolt import session as bolt

    state, h = ada
    state.contexts = {"analyst": SimpleNamespace()}
    monkeypatch.setattr("provisa.api.app.state", state)
    monkeypatch.setattr(bolt, "_bolt_label_map", lambda *_a: h.model)
    monkeypatch.setattr(tools, "require_role", lambda *_a: None)
    real = graph_session.write

    async def write(text, params, model, session, _state_, _read, _write):
        h.session = session
        return await real(text, params, model, session, h.state, h.read, h.write)

    monkeypatch.setattr(graph_session, "write", write)
    with pytest.raises(Failed):
        await tools.run_cypher(
            state, "analyst", "CREATE (:Note) RETURN 1 AS boom", principal=("ada", ["analyst"])
        )
    assert _physical(h)["tables"] == {} and await _script(state) == ""
    assert (await _row(dbs)).tables == []


# --- SPARQL Update ------------------------------------------------------------------------------


@pytest.mark.parametrize("model_rows", [0, 1])
async def test_a_sparql_update_that_fails_leaves_the_session_as_it_was(
    dbs, monkeypatch, model_rows
):
    from provisa.api.rest import graph_write, sparql_router
    from tests.unit import test_sparql_update as sparql

    h = sparql._session(monkeypatch)
    state = _state(dbs, h)
    vocab = sparql._vocab(h)

    async def vocabulary(*_a):
        return vocab

    monkeypatch.setattr(sparql_router, "vocabulary_for", vocabulary)
    monkeypatch.setattr(sparql_router, "_build_label_map", lambda *_a: h.model)
    left = [model_rows] if model_rows else []

    async def run(_asts, *_a):
        if not left:
            raise Failed("the source refused")
        return SimpleNamespace(affected=left.pop())

    monkeypatch.setattr(graph_write, "run_graph_writes", run)
    row = f"INSERT DATA {{ <{sparql.P}/9> p:name 'Di' }}"
    text = ";\n".join(
        ["INSERT DATA { _:b a <urn:x:Thing> ; <urn:x:says> 'hi' }", *([row] * (model_rows + 1))]
    )
    answer = await sparql_router.answer_update(
        sparql.PREFIXES + text, _request(), SimpleNamespace(context=object()), "analyst", state
    )
    said = _body(answer)["detail"]
    assert answer.status_code == 500 and "the source refused" in said
    assert said.endswith(graph_session.MODEL_PART_KEPT) is bool(model_rows)
    assert _physical(h) == {"tables": {}, "indexes": []} and (await _row(dbs)).tables == []
