# Copyright (c) 2026 Kenneth Stott
# Canary: 2e7b9c40-81d6-4f3a-a5c2-6b0d9e14f873
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2176: a principal has one ephemeral graph session in an environment, the same on every
client.

Its tables are in the store under the principal's own schema and what it knows of them in one
control-plane row, read for each statement under a lock -- shared for a statement with no write
clause, exclusive for one with -- and written back, its generation advanced, by a statement that
changed it. So every tab, connection and worker a statement reaches sees what every earlier
statement made. It ends when the principal clears it, when its retention after last use lapses,
or when the principal's rights -- its roles, or their grants -- change; switching the role it acts
as is no change. The Cypher page reads its labels and types with their counts.
"""

# Requirements: REQ-2176

from __future__ import annotations

import asyncio
import contextvars
import json
import threading
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import insert, select
from starlette.requests import Request

from provisa.api import graph_session
from provisa.api.rest import cypher_session
from provisa.compiler import temp_tables
from provisa.compiler.temp_tables import TempSession
from provisa.core.schema_org import graph_sessions, roles as roles_table, user_role_assignments
from provisa.ephemeral import seam, store
from tests.unit.ephemeral_harness import Session

pytestmark = [pytest.mark.asyncio(loop_scope="session")]

_MODEL = {"Person": ({"id": "INTEGER", "name": "TEXT"}, "(1, 'Ada'), (2, 'Bo')")}


@pytest.fixture
def dbs(control_plane):
    return control_plane.org(holds="model"), control_plane.org(holds="state")


@pytest.fixture
def ended(monkeypatch):
    """The principal's store schema dropped, as temp_exec.end drops it."""
    from provisa.pgwire import temp_exec

    gone: list[str] = []

    async def end(session, _state):
        gone.append(session.id)
        session.tables.clear()
        session.extensions.clear()
        session.stored = False

    monkeypatch.setattr(temp_exec, "end", end)
    return gone


def _state(dbs, harness: Session | None = None) -> SimpleNamespace:
    model_db, state_db = dbs
    engine = (
        harness.state.federation_engine
        if harness is not None
        else SimpleNamespace(engine=SimpleNamespace(name="duckdb"))
    )
    return SimpleNamespace(
        federation_engine=engine,
        model_db=model_db,
        tenant_db=state_db,
        roles={"analyst": {"id": "analyst", "domain_access": ["sales"]}},
        held_entitlements={},
        role_build_inputs={
            "tables": [
                {
                    "id": 1,
                    "domain_id": "sales",
                    "columns": [{"column_name": "name", "visible_to": ["analyst"]}],
                }
            ],
            "rls_rules": [],
            "metrics": [],
        },
        org_registry=SimpleNamespace(
            runtimes=lambda: [SimpleNamespace(org_id="default", env=None)]
        ),
    )


async def _run(state, h: Session, statement: str, user="ada", claims=("analyst",), **params):
    """One statement of ``user``'s, in its graph session, as a surface runs it."""
    from provisa.cypher.parser import writes_in

    async with graph_session.session_for(
        state, user, list(claims), writes=writes_in(statement)
    ) as held:
        h.session = held.session
        made = await seam.write(statement, params, h.model, h.session, h.state, h.read, h.write)
        answer = made if made is not None else await h.read(statement, params)
    return answer, held


async def _filled(dbs, monkeypatch) -> tuple[SimpleNamespace, Session]:
    h = Session(monkeypatch, _MODEL)
    state = _state(dbs, h)
    await _run(state, h, "CREATE (:Note {text: 'hello'})")
    await _run(state, h, "CREATE (:Note {text: 'world'})")
    await _run(state, h, "MATCH (p:Person) WHERE p.id = 1 SET p:Starred")
    await _run(
        state,
        h,
        "MATCH (a:Note), (b:Note) WHERE a.text = 'hello' AND b.text = 'world' "
        "CREATE (a)-[:NEXT]->(b)",
    )
    return state, h


async def _row(dbs, user="ada"):
    async with dbs[1].acquire() as conn:
        return (
            await conn.execute_core(select(graph_sessions).where(graph_sessions.c.user_id == user))
        ).first()


# --- one graph, every client -------------------------------------------------------------------


async def test_every_statement_of_a_principal_sees_what_its_earlier_ones_made(dbs, monkeypatch):
    # Each statement loads the session from its row: a second tab, connection or worker is
    # another load of the same row.
    state, h = await _filled(dbs, monkeypatch)
    texts, _ = await _run(state, h, "MATCH (n:Note) RETURN n.text AS t ORDER BY t")
    assert texts == [{"t": "hello"}, {"t": "world"}]
    starred, _ = await _run(state, h, "MATCH (p:Starred) RETURN p.name AS name")
    assert starred == [{"name": "Ada"}]
    nexts, _ = await _run(state, h, "MATCH (:Note)-[r:NEXT]->(b:Note) RETURN b.text AS t")
    assert nexts == [{"t": "world"}]


async def test_its_store_schema_is_the_principals_own_on_every_statement(dbs, monkeypatch):
    state, h = await _filled(dbs, monkeypatch)
    _, first = await _run(state, h, "MATCH (n:Note) RETURN n.text AS t")
    _, second = await _run(state, h, "CREATE (:Note {text: 'again'})")
    _, other = await _run(state, h, "MATCH (p:Person) RETURN p.name AS name", user="bo")
    assert first.session.id == second.session.id == graph_session.session_id("ada")
    assert other.session.id == graph_session.session_id("bo") != first.session.id
    assert first.session.kept


async def test_a_statement_that_changed_it_advances_its_generation_and_a_read_does_not(
    dbs, monkeypatch
):
    state, h = await _filled(dbs, monkeypatch)
    before = (await _row(dbs)).generation
    _, read = await _run(state, h, "MATCH (n:Note) RETURN n.text AS t")
    assert not read.changed and (await _row(dbs)).generation == before
    _, wrote = await _run(state, h, "CREATE (:Note {text: 'third'})")
    assert wrote.changed and (await _row(dbs)).generation == before + 1


async def test_another_principal_never_reaches_it(dbs, monkeypatch):
    state, h = await _filled(dbs, monkeypatch)
    async with graph_session.session_for(state, "bo", ["analyst"], writes=False) as held:
        assert store.graph(held.session).empty and not held.session.tables


async def test_a_statement_made_within_one_is_in_its_session_already(dbs):
    state = _state(dbs)
    async with graph_session.session_for(state, "ada", ["analyst"], writes=True) as outer:
        assert temp_tables.current() is outer.session
        async with graph_session.session_for(state, "ada", ["analyst"], writes=False) as inner:
            assert inner is outer
    assert temp_tables.current() is None


async def test_what_a_failed_statement_landed_is_undone(dbs, monkeypatch):
    # REQ-2176, amended 2026-12-25: a statement that fails leaves the graph session as it was.
    h = Session(monkeypatch, _MODEL)
    state = _state(dbs, h)
    await _run(state, h, "CREATE (:Note {text: 'before'})")
    with pytest.raises(RuntimeError, match="after landing"):
        async with graph_session.session_for(state, "ada", ["analyst"], writes=True) as held:
            h.session = held.session
            await seam.write(
                "CREATE (:Note {text: 'gone'})", {}, h.model, h.session, h.state, h.read, h.write
            )
            raise RuntimeError("after landing")
    texts, _ = await _run(state, h, "MATCH (n:Note) RETURN n.text AS t")
    assert texts == [{"t": "before"}]


# --- the lock -----------------------------------------------------------------------------------


def _in_thread(coro_fn) -> threading.Thread:
    ctx = contextvars.copy_context()
    thread = threading.Thread(target=lambda: ctx.run(asyncio.run, coro_fn()))
    thread.start()
    return thread


async def test_writes_to_one_session_are_done_one_at_a_time(dbs):
    state = _state(dbs)
    async with graph_session.session_for(state, "ada", ["analyst"], writes=True):
        pass  # the row exists
    order: list[str] = []
    first_in = threading.Event()

    async def first():
        async with graph_session.session_for(state, "ada", ["analyst"], writes=True):
            order.append("first in")
            first_in.set()
            time.sleep(0.5)
            order.append("first out")

    async def second():
        first_in.wait()
        async with graph_session.session_for(state, "ada", ["analyst"], writes=True):
            order.append("second in")

    threads = [_in_thread(first), _in_thread(second)]
    for t in threads:
        t.join(timeout=30)
    assert order == ["first in", "first out", "second in"]


async def test_reads_of_one_session_do_not_wait_for_each_other(dbs):
    state = _state(dbs)
    async with graph_session.session_for(state, "ada", ["analyst"], writes=False):
        pass
    order: list[str] = []
    first_in = threading.Event()
    second_done = threading.Event()

    async def first():
        async with graph_session.session_for(state, "ada", ["analyst"], writes=False):
            order.append("first in")
            first_in.set()
            second_done.wait(timeout=10)
            order.append("first out")

    async def second():
        first_in.wait()
        async with graph_session.session_for(state, "ada", ["analyst"], writes=False):
            order.append("second in")
        second_done.set()

    threads = [_in_thread(first), _in_thread(second)]
    for t in threads:
        t.join(timeout=30)
    assert order == ["first in", "second in", "first out"]


def _held_while(state, *, writer_writes: bool, reader_writes: bool) -> list[str]:
    """The order of a statement holding ada's session (``writer_writes``) and another statement
    (``reader_writes``) begun while it holds it."""
    order: list[str] = []
    first_in = threading.Event()
    second_done = threading.Event()

    async def first():
        async with graph_session.session_for(state, "ada", ["analyst"], writes=writer_writes):
            order.append("first in")
            first_in.set()
            second_done.wait(timeout=1.5)
            order.append("first out")

    async def second():
        first_in.wait()
        async with graph_session.session_for(state, "ada", ["analyst"], writes=reader_writes):
            order.append("second in")
        second_done.set()

    threads = [_in_thread(first), _in_thread(second)]
    for t in threads:
        t.join(timeout=30)
    return order


async def test_a_read_of_a_session_holding_nothing_takes_no_lock(dbs):
    state = _state(dbs)
    async with graph_session.session_for(state, "ada", ["analyst"], writes=True):
        pass  # the row exists, holding nothing
    # A statement with no write clause reads the model alone: a write held meanwhile changes
    # nothing it reads, so it does not wait for one.
    assert _held_while(state, writer_writes=True, reader_writes=False) == [
        "first in",
        "second in",
        "first out",
    ]


async def test_a_read_of_a_session_holding_objects_waits_for_a_write(dbs, monkeypatch):
    state, _h = await _filled(dbs, monkeypatch)
    assert _held_while(state, writer_writes=True, reader_writes=False) == [
        "first in",
        "first out",
        "second in",
    ]


async def test_a_read_of_a_session_holding_nothing_binds_it_and_leaves_its_row(dbs):
    state = _state(dbs)
    async with graph_session.session_for(state, "ada", ["analyst"], writes=True):
        pass
    row = await _row(dbs)
    async with graph_session.session_for(state, "ada", ["analyst"], writes=False) as held:
        assert temp_tables.current() is held.session
        assert held.session.id == graph_session.session_id("ada") and held.session.kept
        assert held.session.generation == row.generation and not held.session.tables
        assert store.graph(held.session).empty and not held.exclusive
    assert temp_tables.current() is None
    after = await _row(dbs)
    assert (after.generation, after.used_at, after.rights) == (
        row.generation,
        row.used_at,
        row.rights,
    )


async def test_a_read_of_a_session_holding_nothing_renews_a_stale_use_mark(dbs):
    from sqlalchemy import update

    state = _state(dbs)
    async with graph_session.session_for(state, "ada", ["analyst"], writes=True):
        pass
    stale = datetime.now(UTC) - timedelta(hours=2)
    async with dbs[1].acquire() as conn:
        await conn.execute_core(
            update(graph_sessions).where(graph_sessions.c.user_id == "ada").values(used_at=stale)
        )
    async with graph_session.session_for(state, "ada", ["analyst"], writes=False):
        pass
    assert (await _row(dbs)).used_at > stale + timedelta(hours=1)


async def test_a_read_after_a_change_of_rights_begins_the_session_anew(dbs):
    state = _state(dbs)
    async with graph_session.session_for(state, "ada", ["analyst"], writes=True):
        pass
    before = await _row(dbs)
    async with graph_session.session_for(state, "ada", ["analyst", "auditor"], writes=False):
        pass
    after = await _row(dbs)
    assert after.rights == graph_session.rights(state, ["analyst", "auditor"]) != before.rights
    assert after.generation > before.generation


async def test_a_first_read_begins_the_principals_row(dbs):
    state = _state(dbs)
    async with graph_session.session_for(state, "ada", ["analyst"], writes=False):
        pass
    assert (await _row(dbs)).rights == graph_session.rights(state, ["analyst"])


async def test_a_read_is_never_parsed_as_a_write(dbs, monkeypatch):
    from provisa.ephemeral import then

    def parsed(statement):
        raise AssertionError(f"a read was parsed as a write: {statement}")

    monkeypatch.setattr(then, "split_of", parsed)
    h = Session(monkeypatch, _MODEL)
    session = TempSession(kept=True)
    made = await seam.write(
        "MATCH (p:Person) RETURN p.name AS name", {}, h.model, session, h.state, h.read, h.write
    )
    assert made is None


# --- its end ------------------------------------------------------------------------------------


async def test_clearing_ends_it_and_the_next_statement_begins_a_new_one(dbs, monkeypatch, ended):
    state, h = await _filled(dbs, monkeypatch)
    await graph_session.clear(state, "ada")
    assert ended == [graph_session.session_id("ada")]
    assert await _row(dbs) is None
    _, held = await _run(state, h, "MATCH (p:Person) RETURN p.name AS name")
    assert store.graph(held.session).empty


async def test_a_plan_kept_before_a_clear_is_not_served_to_the_session_after_it(
    dbs, monkeypatch, ended
):
    """The principal's session id is fixed, so a cleared session's generation must not restart
    where it began: a governed plan kept under the old key would meet different tables."""
    from provisa.pgwire.governed_plan import PlanSlot
    from tests.unit.test_governed_plan_stages import _slot_state

    plans = _slot_state()
    sql = "SELECT 1"

    async def read_plan():
        async with graph_session.session_for(state, "ada", ["analyst"], writes=False):
            slot = PlanSlot(
                plans,
                "sql",
                "analyst",
                sql,
                temp_tables.slot_key(),
                held=(plans.surfaces["analyst"],),
            )
            assert temp_tables.slot_key(), "the session holds tables, so its plans are keyed"
            return slot.cached(), slot

    state, h = await _filled(dbs, monkeypatch)
    _, slot = await read_plan()
    slot.keep("plan")
    assert (await read_plan())[0] == "plan"
    await graph_session.clear(state, "ada")
    # As many writes as _filled made, so a generation counted from 0 again meets its old value.
    for x in range(4):
        await _run(state, h, f"CREATE (:Other {{x: {x}}})")
    assert (await read_plan())[0] is None


async def test_one_unused_past_its_retention_is_ended(dbs, monkeypatch, ended):
    state, _h = await _filled(dbs, monkeypatch)
    assert await graph_session.sweep(state, datetime.now(UTC) + timedelta(days=6)) == []
    assert await graph_session.sweep(state, datetime.now(UTC) + timedelta(days=8)) == ["ada"]
    assert ended == [graph_session.session_id("ada")] and await _row(dbs) is None


async def test_holding_other_roles_ends_it_at_the_next_statement(dbs, monkeypatch, ended):
    state, h = await _filled(dbs, monkeypatch)
    _, held = await _run(
        state, h, "MATCH (p:Person) RETURN p.name AS name", claims=("analyst", "auditor")
    )
    assert ended == [graph_session.session_id("ada")]
    assert store.graph(held.session).empty


async def test_acting_as_another_of_its_roles_keeps_it(dbs, monkeypatch, ended):
    h = Session(monkeypatch, _MODEL)
    state = _state(dbs, h)
    await _run(state, h, "CREATE (:Note {text: 'x'})", claims=("analyst", "auditor"))
    # Its rights are the union of its roles, whichever it acts as.
    texts, _ = await _run(
        state, h, "MATCH (n:Note) RETURN n.text AS t", claims=("auditor", "analyst")
    )
    assert texts == [{"t": "x"}] and ended == []


async def test_a_change_of_a_roles_grants_ends_it_at_the_next_build(dbs, monkeypatch, ended):
    state, _h = await _filled(dbs, monkeypatch)
    assert await graph_session.sweep(state, datetime.now(UTC)) == []
    # The next build: its inputs are made anew, the analyst granted another column.
    state.role_build_inputs = {
        **state.role_build_inputs,
        "tables": [
            {
                "id": 1,
                "domain_id": "sales",
                "columns": [
                    {"column_name": "name", "visible_to": ["analyst"]},
                    {"column_name": "salary", "visible_to": ["analyst"]},
                ],
            }
        ],
    }
    state.role_build_inputs.pop("graph_session_role_prints", None)
    assert await graph_session.sweep(state, datetime.now(UTC)) == ["ada"]


async def test_a_change_of_the_roles_assigned_to_the_principal_ends_it(dbs, monkeypatch, ended):
    state, _h = await _filled(dbs, monkeypatch)
    async with dbs[0].acquire() as conn:
        await conn.execute_core(insert(roles_table).values(id="auditor", capabilities=[]))
        await conn.execute_core(
            insert(user_role_assignments).values(user_id="ada", role_id="auditor", domain_id="*")
        )
    assert await graph_session.sweep(state, datetime.now(UTC)) == ["ada"]


# --- a kept session's schema is no keeper's ------------------------------------------------------


async def test_a_kept_sessions_schema_is_never_recorded_for_a_keeper_and_an_unkept_one_is(
    dbs, monkeypatch
):
    from provisa.pgwire import temp_keeper

    recorded: list[str] = []

    async def note(_state, session, schema):
        assert not session.kept
        recorded.append(schema)

    monkeypatch.setattr(temp_keeper, "note_stored", note)
    landed: list[str] = []

    class _Replicator:
        def __init__(self, *_a, **_k):
            pass

        async def run(self, _progress):
            landed.append("rows")

    monkeypatch.setattr("provisa.federation.data_replicator.data_replicator", _Replicator)
    from provisa.pgwire import temp_exec

    backend = SimpleNamespace(replica_target=lambda *_a, **_k: object())
    state = SimpleNamespace(
        federation_engine=SimpleNamespace(engine=SimpleNamespace(backend=backend))
    )
    batch = temp_exec._batch([("a", "text")], [("x",)])
    kept, unkept = TempSession(kept=True), TempSession()
    await temp_exec._land(state, kept, "t", batch, [("a", "text")])
    await temp_exec._land(state, unkept, "t", batch, [("a", "text")])
    assert landed == ["rows", "rows"] and kept.stored and unkept.stored
    assert recorded == [temp_exec._schema(unkept)]


async def test_a_kept_session_refuses_a_keepers_record(dbs):
    from provisa.pgwire import temp_keeper

    with pytest.raises(AssertionError, match="its own sweep"):
        await temp_keeper.note_stored(_state(dbs), TempSession(kept=True), "s")


# --- the graph's JSON ---------------------------------------------------------------------------


async def test_the_graph_is_the_same_after_its_json(dbs, monkeypatch):
    _state_, h = await _filled(dbs, monkeypatch)
    g = store.graph(h.session)
    assert not g.empty and g.rel_pairs and g.node_keys
    again = store.graph_from_json(json.loads(json.dumps(store.graph_to_json(g))))
    assert again == g


# --- the page -----------------------------------------------------------------------------------


def _request(user="ada") -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/data/cypher/session",
            "headers": [],
            "query_string": b"",
            "state": {
                "identity": SimpleNamespace(user_id=user, roles=["analyst"], derived_roles={}),
                "role": "analyst",
            },
        }
    )


def _body(response) -> dict:
    return json.loads(bytes(response.body))


async def test_the_page_reads_its_labels_and_types_with_their_counts(dbs, monkeypatch):
    import provisa.api.app as appmod

    state, _h = await _filled(dbs, monkeypatch)
    monkeypatch.setattr(appmod, "state", state)
    body = _body(await cypher_session.describe(_request()))
    assert body == {
        "labels": [
            {"label": "Note", "nodes": 2, "tagged_model_nodes": 0},
            {"label": "Starred", "nodes": 0, "tagged_model_nodes": 1},
        ],
        "types": [{"type": "NEXT", "relationships": 1}],
        "statements": 0,  # made by the ephemeral layer alone, which keeps none
        "empty": False,
    }


async def test_a_new_principal_reads_an_empty_session(dbs, monkeypatch):
    import provisa.api.app as appmod

    monkeypatch.setattr(appmod, "state", _state(dbs))
    assert _body(await cypher_session.describe(_request("new"))) == {
        "labels": [],
        "types": [],
        "statements": 0,
        "empty": True,
    }


async def test_a_session_that_holds_only_a_projection_is_not_empty(dbs, monkeypatch):
    """REQ-2448: a gds projection is something the session holds, and clearing it frees it."""
    import networkx as nx

    import provisa.api.app as appmod
    from provisa.graph_analytics import catalog
    from tests.unit.gds_graphs import compiled_graph

    state = _state(dbs)
    monkeypatch.setattr(appmod, "state", state)
    async with graph_session.session_for(state, "ada", ["analyst"], writes=True):
        await catalog.add(
            state, catalog.Projection("g", compiled_graph(nx.MultiDiGraph()), {}, {}, {})
        )
    held = _body(await cypher_session.describe(_request()))
    assert held == {"labels": [], "types": [], "statements": 0, "empty": False}
    assert _body(await cypher_session.describe(_request("bo")))["empty"] is True
    assert _body(await cypher_session.clear(_request())) == {"cleared": True}
    assert _body(await cypher_session.describe(_request()))["empty"] is True


async def test_the_page_clears_it(dbs, monkeypatch, ended):
    import provisa.api.app as appmod

    state, _h = await _filled(dbs, monkeypatch)
    monkeypatch.setattr(appmod, "state", state)
    assert _body(await cypher_session.clear(_request())) == {"cleared": True}
    assert await _row(dbs) is None


async def test_a_cypher_answer_that_wrote_to_it_says_so(dbs, monkeypatch):
    import provisa.api.app as appmod
    from provisa.api.rest import cypher_router

    h = Session(monkeypatch, _MODEL)
    monkeypatch.setattr(appmod, "state", _state(dbs, h))
    monkeypatch.setattr(
        cypher_router, "role_surface", lambda _s, _r: SimpleNamespace(context=object())
    )
    monkeypatch.setattr(cypher_router, "_build_label_map", lambda *_a: h.model)

    real_write = seam.write

    async def write(statement, params, label_map, session, state, _read, _write):
        h.session = session
        return await real_write(statement, params, label_map, session, h.state, h.read, h.write)

    monkeypatch.setattr(seam, "write", write)
    answer = await cypher_router.cypher_query(
        cypher_router.CypherRequest(query="CREATE (:Note {text: 'x'})"), _request(), None, None
    )
    body = _body(answer)
    # What the write did, as the Bolt summary's stats name it (provisa.cypher.counters).
    assert body["counters"] == {
        "nodes-created": 1,
        "labels-added": 1,
        "properties-set": 1,
        "contains-updates": True,
    }
    assert body["session_changed"] is True


async def test_its_retention_is_a_setting_of_7_days():
    from provisa.core import settings_catalog

    declared = {s.key: s for s in settings_catalog.DECLARED}
    kept = declared["temp_tables.graph_session_retention_days"]
    assert (kept.default, kept.unit, kept.effect) == (7, "days", "live")


async def test_a_cached_answer_is_keyed_by_the_sessions_generation():
    from provisa.compiler.temp_tables import TempTable
    from provisa.pgwire._pipeline import _raw_cache_key

    unbound = _raw_cache_key("SELECT 1", [], "analyst", None)
    session = TempSession(id="p1", tables={"t": TempTable("t", [("a", "text")])}, kept=True)
    token = temp_tables.bind(session)
    try:
        first = _raw_cache_key("SELECT 1", [], "analyst", None)
        session.generation += 1
        second = _raw_cache_key("SELECT 1", [], "analyst", None)
    finally:
        temp_tables.unbind(token)
    assert len({unbound, first, second}) == 3
    # A statement read in no session keeps the key it had.
    assert _raw_cache_key("SELECT 1", [], "analyst", None) == unbound


async def test_its_store_schema_is_one_the_replica_guard_admits_a_landing_into():
    from provisa.federation.replica_address import is_replicas_schema, temp_schema

    schema = temp_schema("default", None, graph_session.session_id("ada"))
    assert is_replicas_schema(schema), schema
    assert graph_session.session_id("ada") != graph_session.session_id("bo")


# --- a session write's answer is a read's (maintainer 2026-12-22) ----------------------------

_THREE = (
    "CREATE (a:Gizmo {name: 'g'}), (b:Wobble {name: 'w'}), (c:Sprocket {name: 's'}), "
    "(a)-[r:FLONKS_TO]->(b), (b)-[q:ORBITS]->(c) RETURN "
)


def _http_session(dbs, monkeypatch, *, drawn: bool = True) -> Session:
    """The /data/cypher route over a harness session: its own write path, each read it makes of
    its own answered as the read path answers one (columns, rows keyed by name, graph_columns);
    ``drawn`` False, answered naming no graph_columns, as a CALL's answer is."""
    import provisa.api.app as appmod
    from fastapi.responses import JSONResponse

    from provisa.api.rest import cypher_router
    from provisa.api.rest.cypher_drawing import graph_columns
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.translator import cypher_to_sql

    h = Session(monkeypatch, _MODEL)
    monkeypatch.setattr(appmod, "state", _state(dbs, h))
    monkeypatch.setattr(
        cypher_router, "role_surface", lambda _s, _r: SimpleNamespace(context=object())
    )
    monkeypatch.setattr(cypher_router, "_build_label_map", lambda *_a: h.model)
    real_write, real_answer = seam.write, cypher_router._answer

    async def write(statement, params, label_map, session, _state, run_read, run_write):
        h.session = session
        return await real_write(statement, params, label_map, session, h.state, run_read, run_write)

    async def answer(body, request, stats, *, internal=False, written_by=None):
        if not internal:
            return await real_answer(body, request, stats)
        lm = seam.label_map(h.model, h.session)
        _, _, graph_vars = cypher_to_sql(parse_cypher(body.query, lm), lm, body.variables)
        rows = await h.read(body.query, body.variables)
        content = {"columns": list(rows[0]) if rows else [], "rows": rows, "type": "cypher"}
        if drawn:
            content["graph_columns"] = graph_columns(graph_vars)
        return JSONResponse(content=content)

    monkeypatch.setattr(seam, "write", write)
    monkeypatch.setattr(cypher_router, "_answer", answer)
    return h


async def _sent(query: str) -> dict:
    from provisa.api.rest import cypher_router

    return _body(
        await cypher_router.cypher_query(
            cypher_router.CypherRequest(query=query), _request(), None, None
        )
    )


def _node_of(label: str, name: str) -> dict:
    return {"label": label, "tableLabel": label, "properties": {"name": name}, "labels": [label]}


async def test_a_session_writes_return_answers_rows_keyed_by_its_names_and_draws_them(
    dbs, monkeypatch
):
    _http_session(dbs, monkeypatch)
    body = await _sent(_THREE + "a, b, c")
    assert body["columns"] == ["a", "b", "c"]
    (row,) = body["rows"]
    assert {k: {f: v for f, v in n.items() if f != "id"} for k, n in row.items()} == {
        "a": _node_of("Gizmo", "g"),
        "b": _node_of("Wobble", "w"),
        "c": _node_of("Sprocket", "s"),
    }
    assert body["graph_columns"] == {"a": "node", "b": "node", "c": "node"}


async def test_a_session_writes_returned_relationships_are_drawn_as_edges(dbs, monkeypatch):
    _http_session(dbs, monkeypatch)
    body = await _sent(_THREE + "r, q")
    assert body["columns"] == ["r", "q"]
    (row,) = body["rows"]
    assert {k: e["type"] for k, e in row.items()} == {"r": "FLONKS_TO", "q": "ORBITS"}
    assert row["r"]["identity"] != row["q"]["identity"]
    # Drawn as the rest's read draws them: its translation names each column it draws.
    assert set(body["graph_columns"]) == {"r", "q"}


async def test_a_session_write_returning_nothing_draws_nothing(dbs, monkeypatch):
    _http_session(dbs, monkeypatch)
    body = await _sent("CREATE (:Gizmo {name: 'g'})")
    assert (body["columns"], body["rows"], body["graph_columns"]) == ([], [], {})


async def test_a_session_write_over_a_model_read_answers_its_rest_drawn(dbs, monkeypatch):
    # Its head reads the model node first: the answer is still the rest's, the last read made.
    _http_session(dbs, monkeypatch)
    body = await _sent("MATCH (p:Person) WHERE p.id = 1 CREATE (g:Gizmo {name: p.name}) RETURN g")
    assert body["columns"] == ["g"]
    (row,) = body["rows"]
    assert {f: v for f, v in row["g"].items() if f != "id"} == _node_of("Gizmo", "Ada")
    assert body["graph_columns"] == {"g": "node"}


async def test_a_session_write_whose_rest_finds_nothing_answers_its_names_and_no_rows(
    dbs, monkeypatch
):
    _http_session(dbs, monkeypatch)
    body = await _sent("CREATE (a:Gizmo {name: 'g'}) WITH a WHERE a.name = 'x' RETURN a")
    assert (body["columns"], body["rows"], body["graph_columns"]) == (["a"], [], {"a": "node"})


async def test_a_session_write_whose_rest_names_no_drawn_columns_names_none(dbs, monkeypatch):
    # A read answering no graph_columns (a CALL's) draws nothing: the write's answer says the same.
    _http_session(dbs, monkeypatch, drawn=False)
    body = await _sent(_THREE + "a, b, c")
    assert body["columns"] == ["a", "b", "c"] and len(body["rows"]) == 1
    assert "graph_columns" not in body


async def test_the_sessions_indexes_are_listed_and_draw_nothing(dbs, monkeypatch):
    # REQ-2176: SHOW INDEXES answers columns no read of the graph gave.
    _http_session(dbs, monkeypatch)
    await _sent("CREATE (:Gizmo {name: 'g'})")
    await _sent("CREATE INDEX gizmo_name FOR (n:Gizmo) ON (n.name)")
    body = await _sent("SHOW INDEXES")
    assert [r["name"] for r in body["rows"] if not r["builtIn"]] == ["gizmo_name"]
    assert body["graph_columns"] == {}


async def test_a_match_over_the_sessions_labels_is_drawn_as_a_read_is(monkeypatch):
    # The read path (planned_read) draws the columns its translation over the session's overlay
    # names, and keys each row by them.
    from provisa.api.rest.cypher_drawing import graph_columns
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.translator import cypher_to_sql

    h = Session(monkeypatch, _MODEL)
    await seam.write(_THREE + "a", {}, h.model, h.session, h.state, h.read, h.write)
    query = "MATCH (n:Gizmo)-[r:FLONKS_TO]->(m:Wobble) RETURN n, r, m"
    lm = seam.label_map(h.model, h.session)
    _, _, graph_vars = cypher_to_sql(parse_cypher(query, lm), lm, {})
    assert set(graph_columns(graph_vars)) == {"n", "r", "m"}
    (row,) = seam.answered(await h.read(query, {}), h.session)
    assert (row["n"]["label"], row["r"]["type"], row["m"]["label"]) == (
        "Gizmo",
        "FLONKS_TO",
        "Wobble",
    )
