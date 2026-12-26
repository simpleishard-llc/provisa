# Copyright (c) 2026 Kenneth Stott
# Canary: 2c0b6502-cc44-4c02-b245-41a1edb14fc1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A changed source waits for the model read with the change, from the moment the change is stored.

On the worker that stores it, before its own pool or attach follows; on every other worker from
when it knows, which the one that stored it waits for (tests/unit/test_source_watch.py)."""

# Requirements: REQ-1914, REQ-2307

from __future__ import annotations

import asyncio
import threading
from typing import Any
from unittest.mock import MagicMock

import pytest
import pytest_asyncio
from sqlalchemy import select, update

from provisa.core import config_stamp, source_version
from provisa.core.repositories import source as source_repo
from provisa.core.schema_org import sources
from tests.unit.test_rebuild_beside_the_model import (  # noqa: F401 -- fixtures
    ORDERS,
    REFUSED,
    STOCK,
    _asked,
    _build,
    _config,
    _connected,
    _on_a_thread,
    _planned,
    _pointed_at,
    _refuses,
    _unchanged,
    _watched,
    _write,
    sent,
    state,
)

PROD = pytest.mark.parametrize("state", ["prod"], indirect=True)


# -- the worker that stores the change -------------------------------------------------------------


@pytest_asyncio.fixture
async def on_every_move(state, sent, monkeypatch) -> dict[str, list[Any]]:  # noqa: F811
    """What a read of each source is answered at every step that moves a connection of a worker
    whose boot built its model and its pools, by step."""
    from provisa.api.admin import schema_mutation
    from provisa.core import config_loader

    answers: dict[str, list[Any]] = {}

    async def _ask(step: str) -> None:
        answers.setdefault(step, []).append(
            (
                await asyncio.to_thread(_asked, state, ORDERS, sent),
                await asyncio.to_thread(_asked, state, STOCK, sent),
            )
        )

    def _ask_here(step: str) -> None:
        answers.setdefault(step, []).append(
            (_asked(state, ORDERS, sent), _asked(state, STOCK, sent))
        )

    await _build(state, masked=False, then=_unchanged)
    await _connected(state)
    pools = state.source_pools
    adds, removes = pools.add, pools.remove

    async def _add(*args: Any, **named: Any) -> None:
        await adds(*args, **named)
        await _ask("pool")

    async def _remove(*source_ids: str) -> None:
        await _ask("pool")
        await removes(*source_ids)

    monkeypatch.setattr(pools, "add", _add)
    monkeypatch.setattr(pools, "remove", _remove)
    monkeypatch.setattr(
        schema_mutation, "_register_source_on_engine", lambda *_a: _ask_here("attach")
    )
    monkeypatch.setattr(
        config_loader, "register_sources", lambda *_a, **_k: _ask_here("attach") or []
    )
    return answers


def _config_of(**changes: Any) -> Any:
    from provisa.core.config_loader import parse_config_dict

    return parse_config_dict(_config(**changes))


@PROD
async def test_an_edited_source_is_refused_before_this_workers_connections_follow(
    state,  # noqa: F811
    sent,  # noqa: F811
    on_every_move,
    monkeypatch,
) -> None:
    from provisa.api.admin import schema_mutation
    from provisa.api.admin.schema_mutation import Mutation
    from provisa.api.admin.types import SourceInput

    monkeypatch.setattr("provisa.api.admin.capabilities.require_capability", lambda *_a, **_k: None)

    async def _rebuilt() -> bool:
        await _build(state, masked=True, then=_unchanged, database="elsewhere")
        return True

    monkeypatch.setattr(schema_mutation, "_rebuild_schemas", _rebuilt)
    mutation: Any = Mutation()
    saved = await mutation.update_source(
        MagicMock(),
        SourceInput(
            id="crm",
            type="postgresql",
            host="h",
            port=5432,
            database="elsewhere",
            username="",
            password="",
        ),
    )
    assert saved.success, saved.message
    assert set(on_every_move) == {"pool", "attach"}
    for step, answers in on_every_move.items():
        assert set(answers) == {(REFUSED, ("d", False))}, step
    assert _asked(state, ORDERS, sent) == ("elsewhere", True)


@PROD
@pytest.mark.parametrize("how", ["left", "cancelled"])
async def test_what_follows_a_save_is_done_whatever_becomes_of_its_request(
    state,  # noqa: F811
    sent,  # noqa: F811
    on_every_move,
    monkeypatch,
    how,
) -> None:
    """The request ends once the source is stored and before this worker's pools are of it."""
    from provisa.api.admin import schema_mutation
    from provisa.api.admin.schema_mutation import Mutation
    from provisa.api.admin.types import SourceInput
    from provisa.api.org_runtime import count_source_moves
    from provisa.core import request_deadline

    monkeypatch.setattr("provisa.api.admin.capabilities.require_capability", lambda *_a, **_k: None)
    request: list[Any] = []

    async def _counted(*args: Any) -> None:
        deadline, task = request
        if how == "left":
            deadline.expire("the client left")
        else:
            task.cancel()
        await asyncio.sleep(1.0)  # the raise and the cancel have had their time
        await count_source_moves(*args)

    async def _rebuilt() -> bool:
        await _build(state, masked=True, then=_unchanged, database="elsewhere")
        return True

    monkeypatch.setattr("provisa.api.org_runtime.count_source_moves", _counted)
    monkeypatch.setattr(schema_mutation, "_rebuild_schemas", _rebuilt)
    mutation: Any = Mutation()
    edited = SourceInput(
        id="crm",
        type="postgresql",
        host="h",
        port=5432,
        database="elsewhere",
        username="",
        password="",
    )

    async def _request() -> None:
        with request_deadline.within(60) as deadline:
            request[:] = [deadline, asyncio.current_task()]
            await mutation.update_source(MagicMock(), edited)
            request_deadline.check()

    with pytest.raises(TimeoutError):
        await asyncio.to_thread(_on_a_thread_raising, state, _request)
    assert set(on_every_move) == {"pool", "attach"}
    assert _asked(state, ORDERS, sent) == ("elsewhere", True)


def _on_a_thread_raising(state: Any, work: Any) -> None:  # noqa: F811
    """``_on_a_thread``, a cancelled request's end raised here as a timeout."""

    async def _run() -> None:
        try:
            await work()
        except asyncio.CancelledError as cancelled:
            raise TimeoutError from cancelled

    _on_a_thread(state, _run)


@PROD
async def test_an_applied_configurations_sources_are_refused_before_their_connections_follow(
    state,  # noqa: F811
    sent,  # noqa: F811
    on_every_move,
    monkeypatch,
) -> None:
    from provisa.api import app as app_module
    from provisa.api import app_loaders, startup_seed

    async def _nothing(*_a: Any, **_k: Any) -> None:
        return None

    rebuilds = app_module._rebuild_schemas
    seen: list[Any] = []

    async def _rebuilt() -> None:
        seen.append(await asyncio.to_thread(_asked, state, ORDERS, sent))
        await rebuilds(_config(masked=True, database="elsewhere"), converge=False)

    monkeypatch.setattr(app_module, "_rebuild_schemas", _rebuilt)
    monkeypatch.setattr(startup_seed, "_resolve_pk_from_sources", _nothing)
    monkeypatch.setattr(startup_seed, "_track_config_foreign_keys", _nothing)
    monkeypatch.setattr("provisa.api.admin.glossary_router.embed_terms", _nothing)
    await app_loaders.apply_configuration(
        _config_of(masked=True, database="elsewhere"), applied_by="ada"
    )
    assert on_every_move["attach"] == [(REFUSED, ("d", False))]
    assert seen == [REFUSED]


@PROD
async def test_a_model_read_before_the_save_and_put_in_force_after_it_is_refused(
    state,  # noqa: F811
) -> None:
    """A build under way as the save lands publishes a model of the source as it was."""
    from provisa.api.org_runtime import SourcesRead, count_source_moves

    await _build(state, masked=False, then=_unchanged)
    rt = state._active_runtime()
    stamp = (await config_stamp.read(state.model_db))[config_stamp.MODEL]
    with rt.building():
        rt.sources_at = stamp
        await _write(state, _pointed_at("h2"), None)
        await count_source_moves(state, state.model_db)
        rt.publish_model()
    read = SourcesRead(rt, rt.served_model.sources_at)
    assert _refuses(lambda: read.refuse_moved(["crm"]))
    assert not _refuses(lambda: read.refuse_moved(["erp"]))
    await _watched(1)
    read = SourcesRead(rt, rt.served_model.sources_at)
    assert not _refuses(lambda: read.refuse_moved(["crm"]))


@PROD
async def test_a_source_to_be_connected_before_it_is_stored_is_refused_to_models_of_its_id(
    state,  # noqa: F811
) -> None:
    from provisa.api.org_runtime import SourcesRead, count_source_moves

    await _build(state, masked=False, then=_unchanged)
    rt = state._active_runtime()
    await count_source_moves(state, state.model_db, "crm")
    assert not _refuses(lambda: SourcesRead(rt, rt.sources_at).refuse_moved(["crm"]))
    async with state.model_db.acquire() as conn:
        await source_repo.discard(conn, "crm")
    await count_source_moves(state, state.model_db, "crm")
    assert _refuses(lambda: SourcesRead(rt, rt.sources_at).refuse_moved(["crm"]))


# -- work that reads where a source is by itself ---------------------------------------------------


async def _read_anew(state: Any) -> None:  # noqa: F811
    """What a rebuild of this worker does first: the rows it kept are read again from here on."""
    from provisa.api.app import read_build_stamps

    await read_build_stamps(state.model_db)


@PROD
async def test_a_source_read_where_it_is_now_is_refused_to_the_model_from_before(
    state,  # noqa: F811
) -> None:
    from provisa.federation.registry_view import registered_sources

    await _build(state, masked=False, then=_unchanged)
    orders, stock = _planned(state, ORDERS), _planned(state, STOCK)
    await _another_workers_save(state)
    await _read_anew(state)
    assert not _refuses(orders.refuse_moved)
    assert {s.id: s.host for s in await registered_sources(state)}["crm"] == "h2"
    assert _refuses(orders.refuse_moved)
    assert not _refuses(stock.refuse_moved)


@PROD
async def test_a_source_read_in_a_transaction_not_committed_refuses_nothing(
    state,  # noqa: F811
) -> None:
    from provisa.federation.registry_view import registered_sources

    await _build(state, masked=False, then=_unchanged)
    orders = _planned(state, ORDERS)

    class _GivenUp(Exception):
        pass

    with pytest.raises(_GivenUp):
        async with state.model_db.acquire() as conn, conn.transaction():
            await _pointed_at("h2")(conn)
            await registered_sources(state, conn)
            raise _GivenUp
    assert not _refuses(orders.refuse_moved)


_PIPELINE = {"inputCollection": "orders", "pipeline": [{"$match": {}}]}


@PROD
@pytest.mark.parametrize("kind", ["source_query", "code_command", "bound_command"])
async def test_a_command_runs_nothing_where_its_source_is_now_under_the_model_from_before(
    state,  # noqa: F811
    monkeypatch,
    kind,
) -> None:
    from provisa.executor.function_dispatch import dispatch_function

    ran: list[str] = []

    async def _prepare(*_a: Any, **_k: Any) -> Any:
        ran.append("prepared")
        raise AssertionError("a command was prepared where its source is now")

    def _batches(*_a: Any, **_k: Any) -> Any:
        ran.append("sent")
        return iter(())

    monkeypatch.setattr("provisa.codesource.source.prepare", _prepare)
    monkeypatch.setattr("provisa.mongodb.fetch.aggregate_row_batches", _batches)
    await _build(state, masked=False, then=_unchanged)
    fn: dict[str, Any] = {
        "name": "recent",
        "function_name": "recent",
        "schema_name": "shop",
        "source_id": "crm",
        "impl_kind": "source_query" if kind == "source_query" else "code_command",
        "binding": {
            "source_query": _PIPELINE,
            "code_command": {},
            "bound_command": {"source_id": "crm", "command": "recent"},
        }[kind],
        "arguments": [],
    }
    async with state.model_db.acquire() as conn:
        await conn.execute_core(
            update(sources).where(sources.c.id == "crm").values(host="h2", type="mongodb")
        )
    await _read_anew(state)

    async def _call() -> None:
        await dispatch_function(fn, {}, state, "analyst")

    assert await asyncio.to_thread(_refuses, lambda: _on_a_thread(state, _call))
    assert ran == []


@PROD
@pytest.mark.parametrize("source_type", ["openapi", "graphql_remote", "grpc_remote", "snowflake"])
async def test_an_operation_is_not_called_when_its_source_moved_as_its_offer_was_read(
    state,  # noqa: F811
    monkeypatch,
    source_type,
) -> None:
    from provisa.executor import source_operation

    await _build(state, masked=False, then=_unchanged)
    rt = state._active_runtime()
    called: list[str] = []

    async def _offered(*_a: Any) -> None:
        rt.raise_source_versions({"crm": rt.sources_at + 1})

    async def _called(*_a: Any) -> list[dict]:
        called.append("called")
        return []

    monkeypatch.setattr(source_operation, "offered_operation", _offered)
    monkeypatch.setattr(source_operation, "_source_type", lambda *_a: source_type)
    for name in ("_call_openapi", "_call_graphql", "_call_grpc"):
        monkeypatch.setattr(source_operation, name, _called)
    monkeypatch.setattr("provisa.executor.snowflake_objects.run", _called)

    async def _call() -> None:
        await source_operation.call_operation(state, "crm", "place", {}, "shop")

    assert await asyncio.to_thread(_refuses, lambda: _on_a_thread(state, _call))
    assert called == []


# -- another worker, on an engine whose attaches the workers share ---------------------------------


@pytest.fixture
def engine_sent(state, monkeypatch) -> list[str]:  # noqa: F811
    """The statements sent to the engine, none of them run."""
    from provisa.executor.result import QueryResult

    found: list[str] = []
    backend = type(state.federation_engine.engine.backend)

    async def _execute(_self: Any, _state: Any, statement: Any, **_k: Any) -> QueryResult:
        found.append(statement.text)
        return QueryResult(rows=[(1,)], column_names=["c"])

    def _other(_self: Any, _state: Any, *_a: Any, **_k: Any) -> Any:
        found.append("sent")
        return MagicMock()

    def _stream(_self: Any, _state: Any, *_a: Any, **_k: Any) -> Any:
        found.append("sent")
        return MagicMock(), iter(())

    monkeypatch.setattr(backend, "execute", _execute)
    monkeypatch.setattr(backend, "execute_stream", _stream)
    for terminal in (
        "execute_sync",
        "execute_arrow",
        "ctas_redirect",
        "write_result_file",
    ):
        monkeypatch.setattr(backend, terminal, _other)
    return found


def _sends(state: Any, found: list[str], statement: str = ORDERS) -> Any:  # noqa: F811
    """Plan ``statement`` for the engine, and return what sends it on each terminal."""
    from provisa.federation.execution_auth import plan_authorization
    from provisa.pgwire._pipeline import engine_statement

    plan = _planned(state, f"/* @provisa route=engine */ {statement}")
    engine = state.federation_engine

    def _on(terminal: str) -> bool:
        before = len(found)

        async def _work() -> None:
            auth, bound = plan_authorization(plan), engine_statement(plan, engine)
            if terminal == "execute":
                await engine.execute_engine(bound, authorization=auth)
            elif terminal == "sync":
                engine.execute_engine_sync(bound, authorization=auth)
            elif terminal == "stream":
                engine.execute_engine_stream(bound, authorization=auth)
            elif terminal == "arrow":
                engine.execute_engine_arrow(bound, authorization=auth)
            elif terminal == "file":
                engine.write_result_file(bound, "parquet", "x", authorization=auth)
            else:
                engine.ctas_redirect(plan.physical_tree, "parquet", [], authorization=auth)

        refused = _refuses(lambda: _on_a_thread(state, _work))
        assert len(found) == before + (0 if refused else 1)
        return refused

    return _on


TERMINALS = ("execute", "sync", "stream", "arrow", "file", "ctas")


async def _another_workers_save(state: Any) -> int:  # noqa: F811
    """Another worker stores ``crm`` at another place; the stamp it is stored at."""
    async with state.model_db.acquire() as conn:
        await _pointed_at("h2")(conn)
    return (await config_stamp.read(state.model_db))[config_stamp.MODEL]


@PROD
async def test_a_workers_reads_are_refused_from_when_it_knows_of_anothers_change(
    state,  # noqa: F811
    engine_sent,
    monkeypatch,
) -> None:
    monkeypatch.setattr(type(state.federation_engine), "require", lambda *_a: None)
    await _build(state, masked=False, then=_unchanged)
    orders, stock = _sends(state, engine_sent), _sends(state, engine_sent, STOCK)
    assert not any(send(t) for send in (orders, stock) for t in TERMINALS)
    stored = await _another_workers_save(state)
    state._active_runtime().raise_source_versions({"crm": stored})
    assert all(orders(t) for t in TERMINALS)
    assert not any(stock(t) for t in TERMINALS)
    await _watched(1)
    after = _sends(state, engine_sent)
    assert not any(after(t) for t in TERMINALS)


@PROD
async def test_an_answer_is_refused_when_its_source_moved_before_it_came(
    state,  # noqa: F811
    monkeypatch,
) -> None:
    """Between a statement's sending and the head of its answer the engine finds its sources."""
    from provisa.executor.result import QueryResult, StreamingQueryResult

    monkeypatch.setattr(type(state.federation_engine), "require", lambda *_a: None)
    await _build(state, masked=False, then=_unchanged)
    rt = state._active_runtime()
    backend = type(state.federation_engine.engine.backend)
    moves = False
    released: list[str] = []

    def _answered() -> None:
        if moves:
            rt.raise_source_versions({"crm": rt.sources_at + 1})

    def _batches() -> Any:
        _answered()
        yield [(1,)]
        # Past the head, the engine reads where it began.
        rt.raise_source_versions({"crm": rt.sources_at + 1})
        yield [(2,)]

    async def _execute(*_a: Any, **_k: Any) -> QueryResult:
        _answered()
        return QueryResult(rows=[(1,)], column_names=["c"])

    def _now(*_a: Any, **_k: Any) -> Any:
        _answered()
        return {}

    monkeypatch.setattr(backend, "execute", _execute)
    for terminal in ("execute_arrow", "ctas_redirect", "write_result_file"):
        monkeypatch.setattr(backend, terminal, _now)
    monkeypatch.setattr(backend, "execute_stream", lambda *_a, **_k: ("schema", _batches()))
    monkeypatch.setattr(
        backend,
        "execute_sync",
        lambda *_a, **_k: StreamingQueryResult(
            _batches(), ["c"], on_release=lambda: released.append("released")
        ),
    )

    async def _reads() -> dict[str, bool]:
        from provisa.federation.execution_auth import plan_authorization
        from provisa.pgwire._pipeline import engine_statement

        engine = state.federation_engine
        plan = _planned(state, f"/* @provisa route=engine */ {ORDERS}")
        auth, bound = plan_authorization(plan), engine_statement(plan, engine)

        async def _awaited() -> None:
            await engine.execute_engine(bound, authorization=auth)

        def _written() -> None:
            engine.write_result_file(bound, "parquet", "x", authorization=auth)

        def _redirected() -> None:
            engine.ctas_redirect(plan.physical_tree, "parquet", [], authorization=auth)

        def _streamed() -> None:
            _schema, batches = engine.execute_engine_stream(bound, authorization=auth)
            assert list(batches) == [[(1,)], [(2,)]]

        def _drained() -> None:
            assert engine.execute_engine_sync(bound, authorization=auth).rows == [(1,), (2,)]

        found = {}
        for name, read in {
            "arrow": lambda: engine.execute_engine_arrow(bound, authorization=auth),
            "file": _written,
            "ctas": _redirected,
            "stream": _streamed,
            "sync": _drained,
        }.items():
            rt.source_versions_now = {}
            found[name] = _refuses(read)
        rt.source_versions_now = {}
        found["execute"] = _refuses(lambda: _on_a_thread(state, _awaited))
        rt.source_versions_now = {}
        return found

    assert await _reads() == dict.fromkeys(TERMINALS, False)
    moves = True
    assert await _reads() == dict.fromkeys(TERMINALS, True)
    assert released == ["released", "released"]


@PROD
@pytest.mark.source_watch
async def test_a_read_asks_the_control_plane_nothing(state, engine_sent, monkeypatch) -> None:  # noqa: F811
    """REQ-2404: whether a source has moved is what the worker holds in memory."""
    from sqlalchemy import event

    monkeypatch.setattr(type(state.federation_engine), "require", lambda *_a: None)
    await _build(state, masked=False, then=_unchanged)
    watch = state._active_runtime().sources_watch
    assert watch is not None and watch.in_force()
    sends = _sends(state, engine_sent)
    assert not any(sends(t) for t in TERMINALS)
    asked: list[str] = []

    def _statement(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if threading.current_thread().name != "source-watch":
            asked.append(statement)

    engines = {state.model_db.engine, state.tenant_db.engine, state.admin_db.engine}
    for engine in engines:
        event.listen(engine, "before_cursor_execute", _statement)
    try:
        again = _sends(state, engine_sent)
        assert not any(again(t) for t in TERMINALS)
        assert asked == []
        async with state.model_db.acquire() as conn:
            await conn.execute_core(select(sources.c.id))
        assert asked  # what would have been counted
    finally:
        for engine in engines:
            event.remove(engine, "before_cursor_execute", _statement)


@PROD
@pytest.mark.source_watch
async def test_a_worker_that_cannot_ask_answers_nothing_from_what_the_workers_share(
    state,  # noqa: F811
    engine_sent,
    monkeypatch,
) -> None:
    from provisa.api.errors import SourcesUnconfirmed

    monkeypatch.setattr(type(state.federation_engine), "require", lambda *_a: None)
    await _build(state, masked=False, then=_unchanged)
    watch = state._active_runtime().sources_watch
    assert watch is not None
    plan = _planned(state, f"/* @provisa route=engine */ {ORDERS}")
    from provisa.federation.execution_auth import plan_authorization
    from provisa.pgwire._pipeline import engine_statement

    engine = state.federation_engine
    auth, bound = plan_authorization(plan), engine_statement(plan, engine)
    engine.execute_engine_sync(bound, authorization=auth)
    with monkeypatch.context() as lapsed:
        lapsed.setattr(watch, "in_force", lambda: False)
        with pytest.raises(SourcesUnconfirmed):
            engine.execute_engine_sync(bound, authorization=auth)
        # Its own pools move with its own model alone.
        assert auth.sources_read is not None
        auth.sources_read.refuse_moved(auth.sources)


@PROD
@pytest.mark.source_watch
async def test_a_rebuild_moves_no_attach_before_every_other_worker_knows(
    state,  # noqa: F811
    monkeypatch,
) -> None:
    """The worker that rebuilds is not the one that stored the change, which waits by itself."""
    from provisa.api.app import _rebuild_schemas
    from provisa.core.source_watch import SourceWatch

    await _build(state, masked=False, then=_unchanged)
    rt = state._active_runtime()
    backend = state.federation_engine.engine.backend
    walks: list[str] = []

    def _walked(_self: Any, found: Any, _config: Any, **_k: Any) -> bool:
        walks.append(found.runtime_sources["crm"]["database"])
        return True

    monkeypatch.setattr(type(backend), "_walk_registry", _walked)
    monkeypatch.setattr(backend, "_runtime", object())

    async def _statement() -> None:
        backend._attach_registered(state)  # what each of the engine's statements does first

    _on_a_thread(state, _statement)
    assert walks == ["d"]

    class _Reader:
        runtime_sources = {"crm": {}}

        def raise_source_versions(self, _versions: Any) -> None:
            return None

    reader = _Reader()
    third = SourceWatch(state.model_db, "third")
    third.add(reader)
    third.check()
    stored = await _another_workers_save(state)
    rebuild = asyncio.create_task(_rebuild_schemas(converge=False))
    ends = asyncio.get_running_loop().time() + 30
    while rt.source_versions_now.get("crm", 0) < stored:
        assert not rebuild.done() and asyncio.get_running_loop().time() < ends
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.5)
    _on_a_thread(state, _statement)
    assert not rebuild.done() and set(walks) == {"d"}
    walks.clear()
    third.check()
    await asyncio.wait_for(rebuild, 60)
    _on_a_thread(state, _statement)
    assert set(walks) == {"h2"}


def test_a_stored_view_is_refused_for_a_change_of_what_its_rows_come_from() -> None:
    from provisa.api.org_runtime import OrgRuntime, SourcesRead
    from provisa.core.models import DERIVED_SOURCE_ID

    rt = OrgRuntime(org_id="default")
    read = SourcesRead(rt, 5, frozenset({"crm"}))
    rt.raise_source_versions({"crm": 5, "erp": 6})
    assert not _refuses(lambda: read.refuse_moved([DERIVED_SOURCE_ID]))
    rt.raise_source_versions({"crm": 6})
    assert _refuses(lambda: read.refuse_moved([DERIVED_SOURCE_ID]))
    assert not _refuses(lambda: read.refuse_moved(["files"]))


# -- the version the control plane keeps -----------------------------------------------------------


async def _versions(db: Any) -> dict[str, int]:
    async with db.acquire() as conn:
        read = await source_version.read_on(conn)
        assert source_version.read_sync(conn.sa_connection) == read
    return read


async def _set(db: Any, **values: Any) -> None:
    async with db.acquire() as conn:
        await conn.execute_core(update(sources).where(sources.c.id == "crm").values(**values))


async def _stored(control_plane: Any) -> Any:
    db = control_plane.org()
    async with db.acquire() as conn:
        for sid in ("crm", "erp"):
            await source_repo.save_row(
                conn,
                {"id": sid, "type": "postgresql", "host": "h", "port": 1, "database": "d"},
                update_columns=[],
            )
    return db


async def test_a_version_moves_with_what_a_read_reaches_and_with_nothing_else(
    control_plane,
) -> None:
    db = await _stored(control_plane)
    first = await _versions(db)
    for column in source_version.READS_FROM:
        assert column in sources.c
    await _set(db, description="other", pool_max=9)
    await _set(db, host="h")
    assert await _versions(db) == first
    await _set(db, host="elsewhere")
    moved = await _versions(db)
    assert moved["crm"] > first["crm"] and moved["erp"] == first["erp"]
    await _set(db, host="h")  # back where it was: not the source a model in between was read with
    assert (await _versions(db))["crm"] > moved["crm"]


@pytest.mark.parametrize(
    "credential",
    [
        {"password_ref": "${secret:account_b}"},
        {"username": "account_b"},
        {"mapping": {"auth": {"type": "bearer", "token": "${secret:account_b}"}}},
    ],
    ids=lambda changed: next(iter(changed)),
)
async def test_an_answer_cached_as_one_account_is_not_read_as_another(
    control_plane, credential
) -> None:
    """REQ-544: the response cache's scope carries the ``model`` stamp, which a change of a
    source's credential moves in its own transaction: an answer of the account before is under
    another scope than any read of a model holding the new one."""
    from types import SimpleNamespace

    from provisa.cache.key import raw_sql_cache_key
    from provisa.cache.store import RedisCacheStore
    from provisa.cache.tenancy import cache_tenant
    from provisa.core.request_context import reset_current_org, set_current_org

    db = await _stored(control_plane)
    await _set(
        db,
        username="account_a",
        password_ref="${secret:account_a}",
        mapping={"auth": {"type": "bearer", "token": "${secret:account_a}"}},
    )

    async def _scope() -> str:
        async with db.acquire() as conn:
            stored = await config_stamp.read_on(conn)
        return cache_tenant(SimpleNamespace(model_stamp=stored[config_stamp.MODEL]))

    store = RedisCacheStore(None)
    key = raw_sql_cache_key("SELECT id FROM crm.orders", [], "analyst", wire_formats=None)
    token = set_current_org("credential_org")
    try:
        before = await _scope()
        await store.set(key, b"account-a", 300, tenant_id=before)
        assert (held := await store.get(key, tenant_id=await _scope())) is not None
        assert held.data == b"account-a"
        await _set(db, **credential)
        assert await store.get(key, tenant_id=await _scope()) is None
    finally:
        reset_current_org(token)


async def test_a_source_made_again_retired_or_restored_at_an_id_has_a_newer_version(
    control_plane,
) -> None:
    db = await _stored(control_plane)
    last = (await _versions(db))["crm"]

    async def _newer(change: Any) -> None:
        nonlocal last
        async with db.acquire() as conn:
            await change(conn)
        now = (await _versions(db))["crm"]
        assert now > last
        last = now

    async def _made_again(conn: Any) -> None:
        row = {"id": "crm", "type": "postgresql", "host": "h", "port": 1, "database": "d"}
        await source_repo.discard(conn, "crm")
        await source_repo.save_row(conn, row, update_columns=[])

    async def _renamed_onto(conn: Any) -> None:
        await source_repo.discard(conn, "crm")
        await source_repo.rename(conn, "erp", "crm")

    await _newer(_made_again)
    await _newer(_renamed_onto)
    async with db.acquire() as conn:
        held = (await conn.execute_core(select(sources.c.id))).scalars().all()
    assert held == ["crm"]


async def test_a_retired_source_has_no_version_and_its_id_is_newer_than_every_model(
    control_plane,
) -> None:
    """REQ-2248: its row is kept under a key that is no source id."""
    db = await _stored(control_plane)
    last = (await _versions(db))["crm"]
    async with db.acquire() as conn:
        assert await source_repo.delete(conn, "crm", reason="not used")
        read = await source_version.read_on(conn, ["crm"])
    assert set(read) == {"crm", "erp"}
    assert read["crm"] > last
