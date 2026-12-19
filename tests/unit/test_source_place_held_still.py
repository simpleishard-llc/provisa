# Copyright (c) 2026 Kenneth Stott
# Canary: 521f944f-e3be-425d-99d4-f9a3a078d50f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1895 (amended 2026-12-16): a version and its registration are one value; an API source's
credential and binding are its place; a cloned environment compares its own API rows; a governed
write is asked again once it holds its pooled connection, while no attach moves."""

# Requirements: REQ-1895, REQ-1914

from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.api.errors import SourceBeingRebuilt
from provisa.core import source_version
from provisa.executor.pool import RemoteEntries
from tests.bound_statements import pg


class _Model:
    """A model read at stamp 10, on a worker that has not raised the source yet."""

    read_at = 10

    def refuse_source(self, source: str, held_at: int | None = None) -> None:
        del source, held_at  # the worker still holds version 5: nothing newer than the model

    def refuse_entry(self, source: str, version: int) -> None:
        self.refuse_source(source, version)
        if version > self.read_at:
            raise SourceBeingRebuilt(source)


# -- a version and its registration are one value -----------------------------------------------


def test_old_model_never_takes_the_new_places_entry_while_it_is_held() -> None:
    """Another thread holds the new place's registration while a call reads the old one: the call
    gets the old entry with its own version, or is refused, never the new entry under the old
    version."""
    held = RemoteEntries()
    held.hold("s", {"url": "old"}, version=5)

    class _Racing(dict):
        def __getitem__(self, key: str) -> Any:  # noqa: ANN401
            value = dict.__getitem__(self, key)
            held.hold("s", {"url": "new"}, version=20)  # meanwhile, on another thread
            return value

    held._held = _Racing(held._held)  # noqa: SLF001
    try:
        entry = held.of(_Model()).get("s")  # pyright: ignore[reportArgumentType]
    except SourceBeingRebuilt:
        return
    assert entry["url"] == "old", f"model read at 10 got the entry made at 20: {entry}"


def test_a_registration_held_after_the_model_is_refused_to_it() -> None:
    held = RemoteEntries()
    held.hold("s", {"url": "old"}, version=5)
    held.hold("s", {"url": "new"}, version=20)
    with pytest.raises(SourceBeingRebuilt):
        held.of(_Model()).get("s")  # pyright: ignore[reportArgumentType]


# -- an API source's credential and binding are its place ----------------------------------------


def test_a_changed_api_credential_moves_the_source() -> None:
    # api_sources.auth changed at stamp 50 (the account its calls read), nothing else
    versions = source_version._versions([("s", "own", {}, {"auth": 50})], 60, [])  # noqa: SLF001
    assert versions["s"] == 50, versions


def test_a_changed_api_binding_moves_the_source() -> None:
    versions = source_version._versions([("s", "own", {}, {"binding": 40})], 60, [])  # noqa: SLF001
    assert versions["s"] == 40, versions


def _source(**fields: Any) -> SimpleNamespace:  # noqa: ANN401
    base = {"type": "openapi", "host": "", "port": 0, "database": "", "username": ""}
    return SimpleNamespace(**{**base, **fields})


def test_an_api_sources_replica_place_holds_its_api_row() -> None:
    from provisa.federation.replica_converge import _place

    assert _place(_source(api_place="a")) != _place(_source(api_place="b"))


def test_a_source_with_no_api_row_keeps_its_place() -> None:
    from provisa.federation.replica_converge import _place

    assert _place(_source(api_place=None)) == _place(_source())


class _Rows:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def fetchall(self) -> list[Any]:
        return self._rows


class _Conn:
    def __init__(self, rows: list[Any]) -> None:
        self.rows = rows

    async def execute_core(self, _stmt: Any) -> _Rows:  # noqa: ANN401
        return _Rows(self.rows)


def _api_row(auth: bytes | None, base_url: str = "https://a.example") -> SimpleNamespace:
    return SimpleNamespace(id="api", type="openapi", base_url=base_url, auth=auth)


async def _place_of(row: SimpleNamespace) -> str | None:
    from provisa.core.models import Source
    from provisa.federation.registry_view import _attach_api_places

    sources = [Source(id="api", type="openapi"), Source(id="db", type="postgresql")]
    await _attach_api_places(sources, _Conn([row]))
    assert sources[1].api_place is None  # a source with no API row has none
    return sources[0].api_place


@pytest.mark.asyncio
async def test_a_registered_api_source_carries_its_base_url_and_credential() -> None:
    first = await _place_of(_api_row(b"cred-1"))
    assert first is not None
    assert await _place_of(_api_row(b"cred-2")) != first
    assert await _place_of(_api_row(b"cred-1", "https://b.example")) != first
    assert await _place_of(_api_row(b"cred-1")) == first
    assert "cred-1" not in first


def test_the_api_sources_rows_move_the_registry_generation() -> None:
    from provisa.core import registry_generation

    assert "api_sources" in registry_generation.TABLES


# -- a cloned environment compares its own API rows ----------------------------------------------


def test_a_cloned_env_whose_api_row_differs_from_prods_is_named() -> None:
    from provisa.api.model_reload import other_api_places

    prod = {
        "same": SimpleNamespace(type="openapi", base_url="https://a", auth={"token": "t"}),
        "url": SimpleNamespace(type="openapi", base_url="https://a", auth=None),
        "cred": SimpleNamespace(type="openapi", base_url="https://a", auth={"token": "t"}),
    }
    env = {
        "same": SimpleNamespace(type="openapi", base_url="https://a", auth={"token": "t"}),
        "url": SimpleNamespace(type="openapi", base_url="https://b", auth=None),
        "cred": SimpleNamespace(type="openapi", base_url="https://a", auth={"token": "u"}),
        "env-only": SimpleNamespace(type="openapi", base_url="https://c", auth=None),
    }
    assert other_api_places(prod, env) == {"url", "cred"}


# -- a governed write is asked again on its connection, while no attach moves ---------------------


class _Cursor:
    def __init__(self) -> None:
        self.executed: list[Any] = []

    def execute(self, sql: str, params: Any = None) -> None:  # noqa: ANN401
        self.executed.append((sql, params))

    def fetch_arrow_table(self) -> str:
        return "table"

    def adbc_cancel(self) -> None:
        pass


class _MovingPool:
    """Hands out a connection after the source has moved: the write waited for it meanwhile."""

    def __init__(self, moved: list[bool]) -> None:
        self.cursor = _Cursor()
        self.moved = moved
        self.discarded = 0

    def getconn(self) -> Any:  # noqa: ANN401
        self.moved.append(True)
        return SimpleNamespace(cursor=lambda: self.cursor)

    def putconn(self, _con: Any) -> None:  # noqa: ANN401
        pass

    def discard(self, _con: Any) -> None:  # noqa: ANN401
        self.discarded += 1


def _runtime() -> Any:  # noqa: ANN401
    from provisa.federation.file_locks import ReadersWriterGate
    from provisa.federation.pg_runtime import PgFederationRuntime

    runtime = PgFederationRuntime.__new__(PgFederationRuntime)
    runtime._dbx_relations = {}  # pyright: ignore[reportAttributeAccessIssue]
    runtime._dbx_lock = threading.Lock()  # pyright: ignore[reportAttributeAccessIssue]
    runtime._attach_gate = ReadersWriterGate()  # pyright: ignore[reportAttributeAccessIssue]
    return runtime


def test_a_write_is_asked_again_once_it_has_its_connection(monkeypatch) -> None:
    from provisa.federation import pg_runtime

    moved: list[bool] = []

    def ask() -> None:
        if moved:
            raise SourceBeingRebuilt("s")

    monkeypatch.setattr(pg_runtime, "kept_write", lambda: ask)
    runtime = _runtime()
    pool = _MovingPool(moved)
    runtime._get_adbc_pool = lambda: pool  # pyright: ignore[reportAttributeAccessIssue]
    with pytest.raises(SourceBeingRebuilt):
        runtime.run_arrow(pg("INSERT INTO t VALUES (1)"))
    assert pool.cursor.executed == []  # refused before it ran
    assert pool.discarded == 1


def test_no_attach_of_the_process_moves_while_a_write_runs(monkeypatch) -> None:
    runtime = _runtime()
    released: list[str] = []
    monkeypatch.setattr(
        runtime, "_release_source", lambda source_id, catalog: released.append(source_id)
    )
    holding, done = threading.Event(), threading.Event()

    def write() -> None:
        with runtime._write_held(lambda: None):
            holding.set()
            done.wait(5)

    writer = threading.Thread(target=write)
    writer.start()
    assert holding.wait(5)
    mover = threading.Thread(target=runtime.release_source, args=("s", "cat"))
    mover.start()
    mover.join(0.3)
    assert released == [], "the attach moved under a running write"
    done.set()
    writer.join(5)
    mover.join(5)
    assert released == ["s"]


def test_a_read_holds_no_attach_still() -> None:
    runtime = _runtime()
    with runtime._write_held(None), runtime._attach_gate.write():
        pass  # a read and a move do not wait on each other


class _MovedHandles:
    """The sources at a plan's version once its source has moved: refused."""

    def has(self, source_id: str) -> bool:
        return True

    def get(self, source_id: str) -> Any:  # noqa: ANN401
        raise SourceBeingRebuilt(source_id)


def _moved_plan(**more: Any) -> Any:  # noqa: ANN401
    from provisa.transpiler.router import Route

    return SimpleNamespace(
        route=Route.DIRECT,
        direct=object(),
        direct_explain=None,
        cache_opt_in=False,
        source_id="s",
        handles=lambda _state: _MovedHandles(),
        **more,
    )


def test_a_graphql_read_is_kept_with_its_driver_only_at_its_plans_version() -> None:
    """The adapter's driver path takes the source's driver at the plan's version, so a read
    decided before the source moved is never kept with the new driver (or the old one)."""
    from provisa.api import http_graphql

    answered = SimpleNamespace(plan=_moved_plan(), compiled=SimpleNamespace(), libpq_columns=None)
    with pytest.raises(SourceBeingRebuilt):
        http_graphql._check_plan(answered, SimpleNamespace())  # noqa: SLF001
    field = SimpleNamespace(
        plan=_moved_plan(row_limit=SimpleNamespace(limit=1)),
        compiled=SimpleNamespace(single_row=False, is_aggregate=False, has_nodes=False),
    )
    with pytest.raises(SourceBeingRebuilt):
        http_graphql._check_cut([field], SimpleNamespace())  # noqa: SLF001


def test_a_raised_source_version_drops_every_kept_read(monkeypatch) -> None:
    """A read kept under the older model (and the driver it holds) is decided again once this
    worker raises a source's version."""
    from provisa.api import org_runtime
    from provisa.api.org_runtime import OrgRuntime

    moved: list[bool] = []
    monkeypatch.setattr(org_runtime.model_epochs, "moved", lambda: moved.append(True))
    runtime = OrgRuntime(org_id="default")
    runtime.source_versions_now = {"s": 3}
    runtime.raise_source_versions({"s": 3})
    assert moved == []  # nothing newer
    runtime.raise_source_versions({"s": 4})
    assert moved == [True]
