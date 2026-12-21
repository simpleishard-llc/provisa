# Copyright (c) 2026 Kenneth Stott
# Canary: 2b7f4a90-e1c6-4d35-8f02-6a9d3c5e7b18
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A worker's per-source state follows the ``sources`` rows its model reload reads (REQ-1914).

The worker that registers, changes or deletes a source updates its own pool and maps in the
mutation. Every other worker reaches the same state when its schema build reads the rows:

* the first build records the rows and touches nothing (the boot built the state from them);
* an added or changed source is (re)built — a changed one after its old pool is dropped;
* a deleted source loses its pool and its entries;
* a source the config declares is built from the config's entry, where its credentials are;
* a failure to build source state is logged and does not stop the schema build;
* a retired source (REQ-2248) is not a registered source: the rows a build reads leave it out,
  so it is given no state, and a restored one is built on the next pass;
* an added source this worker published no catalog for -- one put back after it was withdrawn
  (REQ-1921), or registered on another worker -- is attached by this worker's engine, under the
  catalog name the build published for it."""

# Requirements: REQ-1914, REQ-1921, REQ-2248

from __future__ import annotations

import ast
import asyncio
import contextlib
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sqlalchemy import insert

from provisa.api import model_reload
from provisa.api.org_runtime import OrgRuntime
from provisa.core.models import Source, SourceType
from provisa.core.repositories import source as source_repo
from provisa.core.repositories.retirement import RETIRED_MARK
from provisa.core.schema_org import sources
from tests.bound_statements import held_remote


def _row(sid: str, host: str = "db1") -> dict:
    return {
        "id": sid,
        "type": "postgresql",
        "host": host,
        "port": 5432,
        "base_url": None,
        "mapping": {},
        "download_from": None,
        "database": "d",
        "username": "u",
        "password_ref": "",
        "path": None,
        "federation_hints": {},
        "binding": "own",
        "synthetic": None,
        "description": "",
        # REQ-1919: the pool's settings are the row's.
        "pool_min": 1,
        "pool_max": 5,
        "use_pgbouncer": False,
        "pgbouncer_port": 6432,
    }


@pytest.fixture
def worker(monkeypatch):
    """A worker's state with one runtime, and the pool builder recorded instead of dialled."""
    runtime = OrgRuntime(org_id="acme")
    runtime.source_pools = SimpleNamespace(remove=AsyncMock(), behind=lambda _versions: set())
    attached: list[tuple[str, str | None]] = []
    released: list[tuple[str, str]] = []
    engine = SimpleNamespace(
        register_source=lambda source, _pw, catalog_name=None, made_at=None: attached.append(
            (source.id, catalog_name)
        ),
        release_source=lambda sid, catalog: released.append((sid, catalog)),
    )
    state = SimpleNamespace(
        _active_runtime=lambda: runtime,
        source_pools=runtime.source_pools,
        source_catalogs=runtime.source_catalogs,
        federation_engine=engine,
        graphql_remote_sources=held_remote({}),
        openapi_specs=held_remote({}),
        grpc_remote_sources=held_remote({}),
        config=None,
    )
    built: list[list[Source]] = []

    async def _build(config, extra_sources=None, *, made_at):
        assert list(config.sources) == []
        built.append(list(extra_sources or []))
        # As the build publishes them (_populate_source_catalog_names).
        for source in extra_sources or []:
            runtime.source_catalogs[source.id] = f"acme_{source.id}"

    monkeypatch.setattr("provisa.api.app.state", state)
    monkeypatch.setattr("provisa.api.app_loaders._build_source_pools_and_enums", _build)
    # No organisation vault here: the sources' credentials are plain values.
    monkeypatch.setattr("provisa.core.secrets_store.bound_to_request_org", contextlib.nullcontext)
    return SimpleNamespace(
        state=state, runtime=runtime, built=built, attached=attached, released=released
    )


def _reconcile(rows: list[dict]) -> None:
    asyncio.run(model_reload.reconcile_sources({r["id"]: r for r in rows}))


def test_the_first_build_records_the_rows_and_builds_nothing(worker):
    _reconcile([_row("a"), _row("b")])
    assert worker.built == []
    worker.runtime.source_pools.remove.assert_not_awaited()
    assert set(worker.runtime.source_rows) == {"a", "b"}


def test_unchanged_rows_build_nothing(worker):
    _reconcile([_row("a")])
    _reconcile([_row("a")])
    assert worker.built == []


def test_a_source_another_worker_registered_is_built_here(worker):
    _reconcile([_row("a")])
    _reconcile([_row("a"), _row("b")])
    # Only the new source: an unchanged one is not contacted, so a registered source whose
    # server is down does not hold up (or fail) the build of the one just added.
    assert [[s.id for s in batch] for batch in worker.built] == [["b"]]
    worker.runtime.source_pools.remove.assert_not_awaited()  # nothing existing is torn down
    assert set(worker.runtime.source_rows) == {"a", "b"}


def test_a_source_put_back_is_attached_by_this_workers_engine(worker):
    """REQ-1921: withdrawn, a source leaves the rows a build reads and is detached; put back, it
    is added again, and every worker's engine attaches it through the stamp -- this one's too."""
    _reconcile([_row("a"), _row("b")])
    worker.runtime.source_catalogs.update(a="acme_a", b="acme_b")
    _reconcile([_row("a")])  # b withdrawn: its catalog forgotten here
    assert "b" not in worker.runtime.source_catalogs
    _reconcile([_row("a"), _row("b")])  # b put back
    assert worker.attached == [("b", "acme_b")]


def test_a_source_this_worker_already_attached_is_not_attached_again(worker):
    """The worker that registered a source published its catalog and attached it in the
    mutation: its next build does not attach it a second time."""
    _reconcile([_row("a")])
    worker.runtime.source_catalogs["b"] = "acme_b"  # create_source on this worker
    _reconcile([_row("a"), _row("b")])
    assert worker.attached == []


def test_a_source_another_worker_changed_gets_a_new_pool(worker):
    _reconcile([_row("a", host="db1")])
    _reconcile([_row("a", host="db2")])
    worker.runtime.source_pools.remove.assert_awaited_once_with("a")
    assert [s.host for s in worker.built[0]] == ["db2"]


@pytest.mark.parametrize(
    "change, released",
    [
        ({"host": "db2"}, [("a", "acme_a")]),
        ({"base_url": "https://other.example"}, [("a", "acme_a")]),
        ({"mapping": {"k": "v"}}, [("a", "acme_a")]),
        ({"pool_max": 9}, []),  # sizes the pool: it reads the same database
        ({"description": "said better"}, []),
    ],
)
def test_a_moved_source_is_taken_off_this_workers_engine(worker, change, released):
    """REQ-1914: the engine's attach is of the connection before, and goes before the model that
    names the new one is in force. Its other source's stands."""
    _reconcile([_row("a"), _row("b")])
    worker.runtime.source_catalogs.update(a="acme_a", b="acme_b")
    _reconcile([{**_row("a"), **change}, _row("b")])
    assert worker.released == released


def test_a_moved_source_is_attached_again_from_the_rows_just_read(worker):
    """REQ-1914: an engine's catalog is every worker's, and the worker that saved the change may
    not have lived to make it again: each worker that meets the change does, from the rows its
    build read, unless it was made from rows as new (``attach_record``)."""
    made: list[tuple[str, str, int | None]] = []
    worker.state.federation_engine.register_source = (
        lambda source, _pw, catalog_name=None, made_at=None: made.append(
            (source.host, catalog_name, made_at)
        )
    )
    _reconcile([_row("a"), _row("b")])
    worker.runtime.source_catalogs.update(a="acme_a", b="acme_b")
    worker.runtime.sources_at = 7
    _reconcile([_row("a", host="db2"), _row("b")])
    assert made == [("db2", "acme_a", 7)]


def test_a_moved_source_the_engine_cannot_attach_is_refused_by_name(worker):
    """Its catalog is of the connection before: no read of the model naming the new one reaches
    it, and why is shown on the source."""

    def _refused(_source, _pw, catalog_name=None, made_at=None):
        raise RuntimeError("coordinator refused the catalog")

    worker.state.federation_engine.register_source = _refused
    worker.state.source_pools.has = lambda _sid: True
    _reconcile([_row("a"), _row("b")])
    worker.runtime.source_catalogs.update(a="acme_a", b="acme_b")
    _reconcile([_row("a", host="db2"), _row("b")])
    assert worker.runtime.unreached_sources == {"a"}
    assert worker.runtime.attach_failures == {"a": "coordinator refused the catalog"}


def test_an_attach_that_cannot_be_removed_does_not_stop_the_reload(worker, caplog):
    def _fails(_sid, _catalog):
        raise RuntimeError("still read")

    worker.state.federation_engine.release_source = _fails
    _reconcile([_row("a")])
    worker.runtime.source_catalogs["a"] = "acme_a"
    _reconcile([_row("a", host="db2")])
    assert "the engine's attach of source a was not removed" in caplog.text
    assert [[s.id for s in batch] for batch in worker.built] == [["a"]]


def test_a_cloned_environment_is_built_again_once_prods_source_moves(worker, monkeypatch):
    """REQ-1529: it reads its unchanged sources under prod's catalog names, and prod's attach is
    of prod's new connection now. Built in full, it has names of its own and is left alone."""
    from provisa.api.org_runtime import OrgRegistry, runtime_key

    registry, plane = OrgRegistry(), SimpleNamespace()
    prod, clone = worker.runtime, OrgRuntime(org_id="acme", env="qa")
    for rt in (prod, clone):
        rt.model_db = rt.tenant_db = plane
        registry.set(runtime_key("acme", rt.env), rt)
        rt.source_catalogs["a"] = "org_acme__a"
    worker.state.org_registry, worker.state.admin_db = registry, None
    worker.state.org_id = "default"
    _reconcile([_row("a")])
    clone.source_rows = dict(prod.source_rows)

    def renewals() -> list:
        return [t for t in model_reload.targets() if t.name.endswith("no longer prod's")]

    assert renewals() == []
    _reconcile([_row("a", host="db2")])
    prod.source_catalogs["a"] = "org_acme__a"  # its name does not follow its connection
    [renewal] = renewals()
    asyncio.run(renewal.reload())
    assert registry.get(runtime_key("acme", "qa")) is None  # its next request builds it
    assert registry.get(runtime_key("acme")) is prod

    built = OrgRuntime(org_id="acme", env="qa")
    built.model_db = built.tenant_db = plane
    built.source_rows = dict(clone.source_rows)
    built.source_catalogs["a"] = "org_acme_env_qa__a"
    registry.set(runtime_key("acme", "qa"), built)
    assert renewals() == []


def test_a_change_that_is_not_to_the_connection_builds_nothing(worker):
    _reconcile([_row("a")])
    _reconcile([{**_row("a"), "description": "renamed in the catalog"}])
    assert worker.built == []


@pytest.mark.parametrize(
    ("env", "change", "refused"),
    [
        ("test", {"host": "db2"}, {"a"}),
        ("test", {"pool_max": 9}, set()),  # the same database
        ("test", {"binding": "unbound"}, set()),  # refused as unbound
        ("prod", {"host": "db2"}, set()),  # its engine's attach is its own
    ],
)
def test_an_environments_moved_source_with_no_pool_is_refused(worker, env, change, refused):
    worker.runtime.env = env
    worker.state.source_pools.has = lambda _sid: False  # no server answers
    _reconcile([_row("a"), _row("b")])
    _reconcile([{**_row("a"), **change}, _row("b")])
    assert worker.runtime.unreached_sources == refused
    _reconcile([_row("b")])  # deleted
    assert worker.runtime.unreached_sources == set()


def test_a_source_another_worker_deleted_loses_its_pool_and_entries(worker):
    _reconcile([_row("a"), _row("b")])
    worker.runtime.source_types.update(a="postgresql", b="postgresql")
    worker.runtime.source_catalogs.update(a="a", b="b")
    worker.state.graphql_remote_sources.hold("b", {}, version=0)
    worker.runtime.pg_enums_by_source.update(a=({"mood": ["sad"]}, {}), b=({"size": ["s"]}, {}))
    _reconcile([_row("a")])
    worker.runtime.source_pools.remove.assert_awaited_once_with("b")
    assert set(worker.runtime.pg_enums_by_source) == {"a"}
    assert set(worker.runtime.pg_enum_types) == {"mood"}
    assert worker.runtime.source_types == {"a": "postgresql"}
    assert worker.runtime.source_catalogs == {"a": "a"}
    assert worker.state.graphql_remote_sources == {}
    assert worker.built == []
    assert set(worker.runtime.source_rows) == {"a"}


def test_a_withdrawn_source_leaves_runtime_sources(worker):
    """REQ-1921: a withdrawn source leaves the rows a build reads and its entry must be removed
    from ``runtime_sources`` so ``_walk_registry`` cannot build a source object that then crashes
    at ``state.source_catalogs[src.id]`` (the catalog was already popped by reconcile_sources)."""
    _reconcile([_row("a"), _row("b")])
    worker.runtime.source_catalogs.update(a="acme_a", b="acme_b")
    worker.runtime.source_types.update(a="postgresql", b="postgresql")
    worker.runtime.runtime_sources["b"] = _row("b")
    _reconcile([_row("a")])  # b withdrawn: removed from rows
    assert "b" not in worker.runtime.runtime_sources


def test_a_source_dropped_takes_its_tables_out_with_its_type(worker, monkeypatch):
    """A source leaves the rows a build reads (withdrawn, deleted, REQ-1921) and its type leaves
    ``source_types`` here: its tables leave the published ``tables`` in the same step, so no
    reader between this reconcile and the build's publish meets a table whose source has no type
    (``is_native_read`` reads ``source_types[table["source_id"]]``)."""
    from provisa.api.data.materialization import is_native_read

    # No synthetic store here: what one takes off a source is test_rebuild_beside_the_model.py's.
    monkeypatch.setattr(model_reload, "_take_off_source", AsyncMock())
    _reconcile([_row("a"), _row("b")])
    worker.runtime.source_types.update(a="postgresql", b="postgresql")
    kept = {"id": 1, "source_id": "a", "schema_name": "public", "table_name": "orders"}
    dropped = {"id": 2, "source_id": "b", "schema_name": "public", "table_name": "items"}
    worker.runtime.tables = [kept, dropped]
    _reconcile([_row("a")])
    assert worker.runtime.source_types == {"a": "postgresql"}
    assert worker.runtime.tables == [kept]
    assert [
        is_native_read(t, worker.runtime.source_types, worker.state) for t in worker.runtime.tables
    ] == [False]


def test_a_source_another_worker_deleted_is_detached_from_this_workers_engine(worker, monkeypatch):
    """The deleting worker detaches the source from its engine (``_drop_source_on_engine``).
    Every other worker learns of the deletion only from its model reload, and must detach it
    from ITS engine too — an in-process engine (DuckDB's attach, a pgwire replica endpoint) is
    per worker, so a catalog left attached here outlives the source on this worker."""
    dropped: list[tuple[str, str | None]] = []
    stopped: list[str] = []
    worker.state.federation_engine = SimpleNamespace(
        drop_source=lambda sid, catalog_name=None: dropped.append((sid, catalog_name))
    )
    worker.state.source_catalogs = worker.runtime.source_catalogs
    monkeypatch.setattr("provisa.federation.pgwire_replica.stop_endpoint", stopped.append)
    _reconcile([_row("a"), _row("b")])
    worker.runtime.source_catalogs.update(a="a_cat", b="b_cat")
    _reconcile([_row("a")])
    # detached under the catalog name it was attached under, before that name is forgotten
    assert dropped == [("b", "b_cat")]
    assert stopped == ["b"]
    assert worker.runtime.source_catalogs == {"a": "a_cat"}


def test_a_built_in_source_is_never_reconciled(worker):
    _reconcile([_row("a")])
    _reconcile([_row("a"), _row("provisa-admin")])
    assert worker.built == []


def test_a_source_the_config_declares_is_built_from_its_row(worker):
    """REQ-1919: after the seed the store alone owns the model — a source the file declares is
    built from its row, so an admin's edit governs and the file's declaration is not read."""
    declared = Source(
        id="a",
        type=SourceType.postgresql,
        host="file-host",
        port=5432,
        database="d",
        username="u",
        password="${env:PG_PASSWORD}",
    )
    worker.state.config = SimpleNamespace(sources=[declared], domains=[])
    _reconcile([_row("a", host="db1")])
    _reconcile([_row("a", host="db2")])
    (built,) = worker.built[0]
    assert (built.host, built.password) == ("db2", "")


def test_a_failure_to_build_source_state_does_not_stop_the_schema_build(
    worker, monkeypatch, caplog
):
    async def _refused(config, extra_sources=None, *, made_at):
        raise RuntimeError("the vault could not be opened")

    monkeypatch.setattr("provisa.api.app_loaders._build_source_pools_and_enums", _refused)
    _reconcile([_row("a")])
    with caplog.at_level(logging.ERROR):
        _reconcile([_row("a"), _row("b")])  # does not raise
    assert "source state could not be brought in line" in caplog.text
    # Not recorded: the next build finds `b` still unbuilt and tries again.
    assert set(worker.runtime.source_rows) == {"a"}


# --- REQ-2248: a retired source is not a registered source ---------------------------------------


async def _register(conn, sid: str) -> None:
    await conn.execute_core(
        insert(sources).values(
            id=sid, type="postgresql", host="db1", port=5432, database="d", username="u"
        )
    )


async def _pass(db) -> dict[str, dict]:
    """One schema build's source step: the rows it reads, then this worker brought in line."""
    async with db.acquire() as conn:
        rows = await model_reload.registered_source_rows(conn)
    await model_reload.reconcile_sources(rows)
    return rows


@pytest.fixture
async def plane(control_plane):
    """A control plane holding the sources ``kept`` and ``old``."""
    db = control_plane.org()
    async with db.acquire() as conn:
        await _register(conn, "kept")
        await _register(conn, "old")
    return db


async def test_a_retired_source_is_not_among_the_rows_a_build_reads(plane):
    async with plane.acquire() as conn:
        assert await source_repo.delete(conn, "old", reason="moved")
        rows = await model_reload.registered_source_rows(conn)
    assert "kept" in rows
    assert "old" not in rows
    assert not [sid for sid in rows if RETIRED_MARK in sid]


async def test_a_source_added_after_another_was_retired_is_built_here(plane, worker, caplog):
    """Another worker retires ``old`` and registers ``new``. This worker's next build raises
    nothing, builds ``new`` and holds nothing for the retired source."""
    await _pass(plane)  # this worker's first build: both sources in service
    worker.runtime.source_types.update(kept="postgresql", old="postgresql")
    async with plane.acquire() as conn:
        assert await source_repo.delete(conn, "old", reason="moved")
        await _register(conn, "new")
    with caplog.at_level(logging.ERROR):
        await _pass(plane)
    assert "source state could not be brought in line" not in caplog.text
    assert [[s.id for s in batch] for batch in worker.built] == [["new"]]
    worker.runtime.source_pools.remove.assert_awaited_once_with("old")
    assert {"kept", "new"} <= set(worker.runtime.source_rows)
    assert "old" not in worker.runtime.source_rows
    assert "old" not in worker.runtime.source_types
    assert not [sid for sid in worker.runtime.source_rows if RETIRED_MARK in sid]


async def test_a_runtime_that_never_saw_the_retired_source_builds_the_next_one(
    plane, worker, caplog
):
    """A runtime whose first build comes after the retirement: the retired source was never
    known to it, and a source registered afterwards is still built."""
    async with plane.acquire() as conn:
        assert await source_repo.delete(conn, "old", reason="moved")
    await _pass(plane)  # the first build, with the retired row in the store
    assert not [sid for sid in worker.runtime.source_rows if RETIRED_MARK in sid]
    async with plane.acquire() as conn:
        await _register(conn, "new")
    with caplog.at_level(logging.ERROR):
        await _pass(plane)
    assert "source state could not be brought in line" not in caplog.text
    assert [[s.id for s in batch] for batch in worker.built] == [["new"]]
    assert "new" in worker.runtime.source_rows


async def test_a_restored_source_is_built_on_the_next_pass(plane, worker, caplog):
    await _pass(plane)
    async with plane.acquire() as conn:
        assert await source_repo.delete(conn, "old", reason="moved")
    await _pass(plane)
    assert "old" not in worker.runtime.source_rows
    async with plane.acquire() as conn:
        retired = await source_repo.list_all(conn, retired=True)
        assert [r["retired_id"] for r in retired] == ["old"]
        assert await source_repo.restore(conn, retired[0]["id"])
    with caplog.at_level(logging.ERROR):
        await _pass(plane)
    assert "source state could not be brought in line" not in caplog.text
    assert [[s.id for s in batch] for batch in worker.built] == [["old"]]
    assert "old" in worker.runtime.source_rows


_SOURCES_TABLE_NAMES = {"sources", "sources_t", "_sources_t"}


def _whole_table_source_reads(code: str) -> list[int]:
    """The lines of ``code`` that select every row of the ``sources`` table: ``select(sources)``
    with no ``.where(...)`` on it, so retired rows included."""
    tree = ast.parse(code)
    filtered = {
        id(node.func.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "where"
    }
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "select"
        and len(node.args) == 1
        and isinstance(node.args[0], ast.Name)
        and node.args[0].id in _SOURCES_TABLE_NAMES
        and id(node) not in filtered
    ]


def test_a_whole_table_read_of_sources_is_recognised():
    code = (
        "async def build(conn):\n"
        "    every = await conn.execute_core(select(_sources_t))\n"
        "    live = await conn.execute_core(select(sources).where(sources.c.retired.is_(False)))\n"
    )
    assert _whole_table_source_reads(code) == [2]


@pytest.mark.parametrize(
    "module", ["provisa/api/app.py", "provisa/api/apply_dry_run.py", "provisa/api/model_reload.py"]
)
def test_what_builds_a_runtimes_source_state_reads_no_retired_row(module):
    """The schema build, the cloned environment's install and the configuration dry run each take
    their source rows from ``registered_source_rows``: none selects the whole ``sources`` table,
    which holds the retired rows under keys that are no source id (REQ-2248)."""
    code = (Path(__file__).parents[2] / module).read_text()
    assert _whole_table_source_reads(code) == []
    if module != "provisa/api/model_reload.py":
        assert "registered_source_rows(conn)" in code


@pytest.fixture
def kept(worker, monkeypatch):
    """The worker's runtime built without its kept source "a" (REQ-2031)."""

    async def _rows(_conn):
        return {"a": _row("a")}

    @contextlib.asynccontextmanager
    async def _acquire():
        yield object()

    async def _stamps(_conn):
        return {"model": 1}

    monkeypatch.setattr(model_reload, "registered_source_rows", _rows)
    monkeypatch.setattr("provisa.core.config_stamp.read_on", _stamps)
    worker.state.model_db = SimpleNamespace(acquire=_acquire)
    worker.state.source_pools.has = lambda sid: any(
        s.id == sid for batch in worker.built for s in batch
    )
    worker.runtime.kept_unconnected = {"a"}
    return worker


def test_a_kept_source_is_connected_once_for_the_builds_that_read_it(kept):  # REQ-2031, REQ-1921
    async def _builds():
        await asyncio.gather(
            *(model_reload.connect_kept_source(kept.state, "a") for _ in range(4)),
            model_reload.connect_kept_source(kept.state, "b"),  # connected at the runtime's build
        )

    asyncio.run(_builds())
    assert [[s.id for s in batch] for batch in kept.built] == [["a"]]
    assert kept.attached == [("a", "acme_a")]
    assert kept.runtime.kept_unconnected == set()


def test_a_kept_source_that_cannot_be_connected_fails_the_build_and_is_tried_again(kept):
    kept.state.source_pools.has = lambda _sid: False  # its server refused the pool
    for _ in range(2):
        with pytest.raises(model_reload.KeptSourceNotConnected, match="source 'a'"):
            asyncio.run(model_reload.connect_kept_source(kept.state, "a"))
    assert len(kept.built) == 2
    assert kept.runtime.kept_unconnected == {"a"}
