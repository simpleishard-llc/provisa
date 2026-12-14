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

On the worker that stores it, before its own pool or attach follows; on every other worker, where
the engine's attaches are shared, as a statement is sent: the control plane holds the version of
each source's connection."""

# Requirements: REQ-1914, REQ-2307

from __future__ import annotations

import asyncio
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

    async def _remove(source_id: str) -> None:
        await _ask("pool")
        await removes(source_id)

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

    monkeypatch.setattr(backend, "execute", _execute)
    for terminal in (
        "execute_sync",
        "execute_stream",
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


@PROD
@pytest.mark.parametrize("shared", [True, False])
async def test_another_workers_change_is_known_as_a_statement_is_sent_to_a_shared_engine(
    state,  # noqa: F811
    engine_sent,
    monkeypatch,
    shared,
) -> None:
    monkeypatch.setattr(
        type(state.federation_engine.engine.backend), "attaches_shared", shared, raising=False
    )
    monkeypatch.setattr(type(state.federation_engine), "require", lambda *_a: None)
    await _build(state, masked=False, then=_unchanged)
    orders, stock = _sends(state, engine_sent), _sends(state, engine_sent, STOCK)
    assert not any(send(t) for send in (orders, stock) for t in TERMINALS)
    await _write(state, _pointed_at("h2"), None)
    # This worker's own attaches stay where its rows were until it has read the change.
    assert {t: orders(t) for t in TERMINALS} == dict.fromkeys(TERMINALS, shared)
    assert not any(stock(t) for t in TERMINALS)
    await _watched(1)
    after = _sends(state, engine_sent)
    assert not any(after(t) for t in TERMINALS)


def test_only_an_engine_inside_each_worker_keeps_attaches_of_its_own() -> None:
    import importlib
    import pkgutil

    import provisa.federation
    from provisa.federation.backend import EngineBackend

    for module in pkgutil.iter_modules(provisa.federation.__path__):
        if module.name.endswith("_backend"):
            importlib.import_module(f"provisa.federation.{module.name}")

    def _all(kind: type) -> set[type]:
        return {kind}.union(*(_all(k) for k in kind.__subclasses__()))

    own = {k.__name__ for k in _all(EngineBackend) if not getattr(k, "attaches_shared")}
    assert own == {"DuckDBBackend"}


# -- the version the control plane keeps -----------------------------------------------------------


async def _versions(db: Any) -> dict[str, int]:
    async with db.acquire() as conn:
        read = await source_version.read_on(conn)
    assert await source_version.read_named(db, read) == read
    assert source_version.read_named_sync(db, read) == read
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
