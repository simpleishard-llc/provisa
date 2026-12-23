# Copyright (c) 2026 Kenneth Stott
# Canary: 9e676b8b-804b-48db-820a-f26823ccf518
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1914: a statement takes its source's driver, or its registry entry, for the version of the
source its plan was compiled under, each time it is sent."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.api import org_runtime
from provisa.api.errors import SourceBeingRebuilt
from provisa.executor.pool import SourcePool
from provisa.executor.result import QueryResult
from provisa.federation.runtime import EngineRuntime
from provisa.pgwire import _pipeline
from provisa.transpiler.bind_style import TREE
from provisa.transpiler.router import Route
from provisa.transpiler.transpile import lowered_statement

pytestmark = pytest.mark.asyncio

READ_AT, MOVED_AT = 5, 7


class _NoApiRows:
    """A connection that holds no ``api_sources`` row (registry_view._attach_api_places)."""

    async def execute_core(self, _stmt: object) -> Any:  # noqa: ANN401
        return SimpleNamespace(fetchall=lambda: [])


class _Db:
    def acquire(self) -> Any:  # noqa: ANN401
        class _Conn:
            async def __aenter__(self) -> object:
                return _NoApiRows()

            async def __aexit__(self, *_exc: object) -> None:
                return None

        return _Conn()


class _State:
    """One org's runtime, its model read at ``READ_AT``."""

    def __init__(self) -> None:
        self.runtime = org_runtime.OrgRuntime(org_id="default")
        self.runtime.sources_at = READ_AT
        self.source_pools = SourcePool()
        self.source_types = {"code": "python"}
        self.tables = [{"id": 1, "source_id": "code", "table_name": "t", "columns": []}]
        self.schema_boot_id, self.schema_version = "b", 1
        self.federation_engine = object.__new__(EngineRuntime)
        self.model_db = _Db()

    def _active_runtime(self) -> org_runtime.OrgRuntime:
        return self.runtime

    @property
    def read(self) -> org_runtime.SourcesRead:
        return org_runtime.SourcesRead(self.runtime, READ_AT)


def _plan(state: _State, source_id: str, sql: str = "SELECT 1 AS x", **kw: Any) -> Any:  # noqa: ANN401
    return _pipeline._Plan(
        approval_asked=False,
        route=Route.DIRECT,
        sql=sql,
        source_id=source_id,
        dialect="postgres",
        direct=lowered_statement(sql, "postgres", generated=False),
        stamp=_pipeline._mint_stamp(),
        sources=frozenset({source_id}),
        sources_read=state.read,
        **kw,
    )


class _Driver:
    bind_style = TREE
    supports_streaming = True

    def __init__(self, place: str, fails: bool = False) -> None:
        self.place, self.fails, self.sent = place, fails, 0

    async def execute(self, _statement: object) -> QueryResult:
        self.sent += 1
        if self.fails:
            raise ConnectionRefusedError("down")
        return QueryResult(rows=[(self.place,)], column_names=["x"])

    async def open_stream(self, _statement: object) -> object:
        self.sent += 1
        return object()

    async def execute_ddl(self, _statement: object) -> None:
        self.sent += 1

    async def close(self) -> None:
        return None


async def test_a_driver_is_handed_out_for_the_version_it_is_of() -> None:
    state, driver = _State(), _Driver("a")
    await state.source_pools.add_driver("crm", driver, "postgres", made_at=READ_AT)  # type: ignore[arg-type]
    handles = state.source_pools.of(state.read)
    assert handles.get("crm") is driver

    state.runtime.raise_source_versions({"crm": MOVED_AT})
    for take in (handles.execute, handles.open_stream, handles.execute_ddl):
        with pytest.raises(SourceBeingRebuilt):
            await take("crm", None)  # type: ignore[arg-type]
    assert driver.sent == 0


async def test_a_driver_older_than_its_source_is_refused_to_the_newer_model_too() -> None:
    state = _State()
    await state.source_pools.add_driver("crm", _Driver("a"), "postgres", made_at=READ_AT)  # type: ignore[arg-type]
    state.runtime.raise_source_versions({"crm": MOVED_AT})
    newer = org_runtime.SourcesRead(state.runtime, MOVED_AT)
    assert state.source_pools.behind(state.runtime.source_versions_now) == {"crm"}
    with pytest.raises(SourceBeingRebuilt):
        state.source_pools.of(newer).get("crm")

    await state.source_pools.remove("crm")
    again = _Driver("b")
    await state.source_pools.add_driver("crm", again, "postgres", made_at=MOVED_AT)  # type: ignore[arg-type]
    assert state.source_pools.behind(state.runtime.source_versions_now) == set()
    assert state.source_pools.of(newer).get("crm") is again


async def test_a_source_connected_before_it_is_stored_serves_once_it_is() -> None:
    state = _State()
    await state.source_pools.add_driver("crm", _Driver("a"), "postgres", made_at=0)  # type: ignore[arg-type]
    state.runtime.raise_source_versions({"crm": READ_AT})
    with pytest.raises(SourceBeingRebuilt):
        state.source_pools.of(state.read).get("crm")
    state.source_pools.stored("crm", READ_AT)
    state.source_pools.of(state.read).get("crm")


async def test_a_statement_sent_again_takes_its_driver_again(monkeypatch) -> None:
    from provisa.executor import direct

    monkeypatch.setattr(direct, "_retry_budget", lambda: 30.0)
    monkeypatch.setattr(direct, "_backoff_secs", lambda _attempt: 0.1)
    state, first, second = _State(), _Driver("a", fails=True), _Driver("b")
    pools = state.source_pools
    await pools.add_driver("crm", first, "postgres", made_at=READ_AT)  # type: ignore[arg-type]
    asked = asyncio.create_task(_pipeline._run_plan_terminal(_plan(state, "crm"), state))
    while not first.sent:
        await asyncio.sleep(0)
    state.runtime.raise_source_versions({"crm": MOVED_AT})
    await pools.remove("crm")
    await pools.add_driver("crm", second, "postgres", made_at=MOVED_AT)  # type: ignore[arg-type]
    with pytest.raises(SourceBeingRebuilt):
        await asked
    assert second.sent == 0


def _stored_newer(state: _State, monkeypatch, prepared: list[str]) -> None:
    """The store holds the code source as it is since ``MOVED_AT``, which no one here has read."""
    from provisa.codesource import source as code_source
    from provisa.core import source_version
    from provisa.core.repositories import source as source_repo
    from provisa.federation import registry_view

    async def _rows(_conn: object) -> list:
        return []

    async def _nothing(*_args: object) -> None:
        return None

    async def _versions(_conn: object, _known: object = ()) -> dict[str, int]:
        return {"code": MOVED_AT}

    async def _prepare(_id: str, _type: str, mapping: dict, _context: object) -> SimpleNamespace:
        prepared.append(mapping["at"])
        return SimpleNamespace(at=mapping["at"])

    row = SimpleNamespace(id="code", type=SimpleNamespace(value="python"), mapping={"at": "b"})
    monkeypatch.setattr(source_repo, "list_in_production", _rows)
    monkeypatch.setattr(registry_view, "_source_rows", lambda _rows: [row])
    monkeypatch.setattr(registry_view, "_attach_file_glob_tables", _nothing)
    monkeypatch.setattr(source_version, "read_on", _versions)
    monkeypatch.setattr(code_source, "prepare", _prepare)
    monkeypatch.setattr(code_source, "context_for", _nothing)


async def test_a_code_read_takes_its_source_as_its_plan_has_it(monkeypatch) -> None:
    import provisa.api.app as app_module
    from provisa.codesource import direct

    state, prepared = _State(), []
    monkeypatch.setattr(app_module, "state", state)
    _stored_newer(state, monkeypatch, prepared)
    driver = direct.CodeDriver()
    driver.bind_source("code")
    await state.source_pools.add_driver("code", driver, "duckdb", made_at=READ_AT)
    plan = _plan(state, "code", "SELECT * FROM t")
    plan.refuse_moved()  # nothing is known of it yet
    with pytest.raises(SourceBeingRebuilt):
        await _pipeline._run_plan_terminal(plan, state)
    assert prepared == []


async def test_a_code_write_takes_its_source_as_its_plan_has_it(monkeypatch) -> None:
    from provisa.codesource import writes

    state, prepared, called = _State(), [], []
    _stored_newer(state, monkeypatch, prepared)
    monkeypatch.setattr(writes, "_call", lambda *args: called.append(args))
    write = writes.CodeWrite(state.tables[0], writes.INSERT, None, {}, [])
    write.rows = [{"x": 1}]
    plan = _plan(state, "code", writes_tables=True, code_write=(write, None))
    plan.refuse_moved()
    with pytest.raises(SourceBeingRebuilt):
        await _pipeline._run_plan_terminal(plan, state)
    assert (prepared, called) == ([], [])


@pytest.mark.parametrize("source_type", ["google_workspace", "microsoft_365"])
async def test_a_mail_write_takes_its_source_as_its_plan_has_it(monkeypatch, source_type) -> None:
    from provisa.api.data.pgwire_write import ensure_write_pool
    from provisa.federation import registry_view

    state = _State()
    state.source_types["mail"] = source_type
    asked: list[object] = []

    async def _entry(_state: object, source_id: str, versions: object) -> object:
        asked.append(versions)
        versions.refuse_source(source_id)  # type: ignore[attr-defined]
        raise LookupError("the entry is reached")

    monkeypatch.setattr(registry_view, "registered_source", _entry)
    read = state.read
    await ensure_write_pool(state, "mail", read)
    writer: Any = state.source_pools.of(read).get("mail")
    with pytest.raises(LookupError):
        await writer._accounts()
    assert asked == [read]
    state.runtime.raise_source_versions({"mail": MOVED_AT})
    with pytest.raises(SourceBeingRebuilt):
        await writer._accounts()


async def test_a_pool_opened_as_its_source_moved_is_opened_again(monkeypatch) -> None:
    from provisa.api.data import pgwire_write

    state = _State()
    await state.source_pools.add_driver("sf", _Driver("a"), "postgres", made_at=READ_AT)  # type: ignore[arg-type]
    assert await pgwire_write._held(state, "sf", state.read)
    state.runtime.raise_source_versions({"sf": MOVED_AT})
    newer = org_runtime.SourcesRead(state.runtime, MOVED_AT)
    assert not await pgwire_write._held(state, "sf", newer)
    assert not state.source_pools.has("sf")


async def test_what_is_kept_of_an_api_table_is_kept_under_its_sources_version(monkeypatch) -> None:
    from provisa.api_source import fill_cache

    monkeypatch.setattr(fill_cache, "source_cache_location", lambda *_a: None)
    endpoint: Any = SimpleNamespace(source_id="api", table_name="orders", columns=[])
    state = _State()
    before = fill_cache.fill_table(state, endpoint, None)
    state.runtime.raise_source_versions({"api": MOVED_AT})
    with pytest.raises(SourceBeingRebuilt):
        fill_cache.fill_table(state, endpoint, None)
    state.runtime.sources_at = MOVED_AT
    assert fill_cache.fill_table(state, endpoint, None).name != before.name


async def test_work_read_on_the_model_before_keeps_its_answers_under_that_model() -> None:
    from provisa.api.app import state

    runtime = state._active_runtime()
    held = runtime.served_model
    try:
        runtime.model_stamp = runtime.sources_at = READ_AT
        before = runtime.served_model
        runtime.served_model = before.to_build_on()
        runtime.sources_at = MOVED_AT  # in force, its stamp not recorded yet
        assert state.model_stamp == MOVED_AT
        runtime.model_stamp = MOVED_AT
        with runtime.reading(before):
            assert state.model_stamp == READ_AT
        assert state.model_stamp == MOVED_AT
    finally:
        runtime.served_model = held
