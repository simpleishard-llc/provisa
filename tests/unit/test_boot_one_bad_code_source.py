# Copyright (c) 2026 Kenneth Stott
# Canary: 1b518b49-9016-4d1f-9a5b-7d34c02e6ada
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""One code source that cannot be prepared never stops the server (REQ-2267), and a built-in
source's stored tables are given no ``@table`` tags (REQ-1375).

cloud.provisa.dev did not start: its ``graphql-demo`` tables were stored before
``registered_tables.source_tags_applied`` was recorded, so each held it unset, and the schema
build's first prepare of the source looked for each one's ``@table`` function to take its tags
from. ``animal_breed`` is a parameterised read, which the code serves as a query, so it has none:

    CodeTableRefused: Table 'animal_breed': its source's code has no @table function 'animal_breed'

A built-in type supplies no tags (its descriptor has no ``supplied_tags``), so nothing waits for
its code; and whatever refuses one source at a schema build is that source's alone."""

# Requirements: REQ-2267, REQ-1375
from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import insert, select, update

from provisa.codesource import attach, pgwire_sidecar
from provisa.codesource import source as code_source
from provisa.codesource import table as code_table
from provisa.codesource.manifest import QUERY, TABLE, Export, Manifest
from provisa.core.models import Column, Table
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import domains, registered_tables, sources
from provisa.federation import codehost_connectors
from provisa.federation.codehost_connectors import DuckDBCodeHostConnector
from provisa.federation.trino_connectors import TrinoCodeHostConnector
from tests.unit.test_builtin_demo_attach_names import (
    _graphql_manifest,
    _petstore_manifest,
    _registered,
)

pytestmark = pytest.mark.unit

_ORG = "default"


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(codehost_connectors, "_DEV", {})
    monkeypatch.setattr(pgwire_sidecar, "_listeners", {})
    monkeypatch.setattr(pgwire_sidecar, "_sidecars", {})
    monkeypatch.setattr(code_table, "_settled", set())
    monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: _ORG)


@pytest.fixture
def store(control_plane):
    """The org's model store, with a domain."""
    with control_plane.engine().begin() as c:
        c.exec_driver_sql('SET LOCAL search_path TO "org_default"')
        c.execute(insert(domains).values(id="d", description=""))
    return control_plane.org()


async def _register(store, source_id: str, source_type: str, names) -> None:
    """The source and its tables, registered with no code read (the seed, a config apply)."""
    async with store.acquire() as conn:
        await conn.execute_core(insert(sources).values(id=source_id, type=source_type))
        for name in sorted(names):
            await table_repo.upsert(
                conn,
                Table(
                    source_id=source_id,
                    domain_id="d",
                    schema_name=source_type,
                    table_name=name,
                    columns=[Column(name="id", data_type="integer", visible_to=[])],
                ),
            )


async def _marks(store, source_id: str) -> dict[str, bool]:
    async with store.acquire() as conn:
        rows = (
            await conn.execute_core(
                select(
                    registered_tables.c.table_name, registered_tables.c.source_tags_applied
                ).where(registered_tables.c.source_id == source_id)
            )
        ).fetchall()
    return {r.table_name: r.source_tags_applied for r in rows}


def _context(store, tmp_path) -> code_source.Context:
    return code_source.Context(
        cache_root=tmp_path,
        registries=[],
        egress=[],
        admin_db=None,  # type: ignore[arg-type]
        org_id=_ORG,
        model_db=store,
        bundles=tmp_path / "code-bundles",
    )


@pytest.fixture
def code(monkeypatch, store, tmp_path):
    """Each source's code, by source id: the manifest its install and read give, or what they
    raise. Everything after them is the real path."""
    manifests: dict[str, Manifest | Exception] = {}

    async def _read(source_id, source_type, mapping, ctx):
        found = manifests[source_id]
        if isinstance(found, Exception):
            raise found
        return code_source.Prepared(source_id, f"hash-{source_id}", found, None, ctx.org_id)  # type: ignore[arg-type]

    async def _ctx(_state):
        return _context(store, tmp_path)

    monkeypatch.setattr(code_source, "_prepare", _read)
    monkeypatch.setattr(code_source, "context_for", _ctx)
    return manifests


def _state(connector, source_type: str, tables: dict[str, list[str]], register=None):
    return SimpleNamespace(
        runtime_sources={
            sid: {"id": sid, "type": source_type, "password_ref": "", "mapping": {"mode": "dev"}}
            for sid in tables
        },
        source_catalogs={sid: sid.replace("-", "_") for sid in tables},
        tables=[
            {"source_id": sid, "schema_name": "lab", "table_name": name}
            for sid, names in tables.items()
            for name in names
        ],
        federation_engine=SimpleNamespace(
            engine=SimpleNamespace(scan_connectors={source_type: connector}),
            register_source=register,
        ),
        model_db=None,
        config=SimpleNamespace(graphql_remote=None),
        _active_runtime=lambda: SimpleNamespace(runtime_sources_at=1),
    )


def _code(*names: str) -> Manifest:
    return Manifest(tuple(Export(n, TABLE, "", (), None) for n in names), {})


# -- one source's failure is its own ---------------------------------------------------------------


async def test_a_stored_table_with_no_function_leaves_the_server_starting_and_others_served(
    store, code, caplog
):
    await _register(store, "bad-src", "python", ["gone"])
    await _register(store, "good-src", "python", ["scores"])
    code["bad-src"] = _code("renamed")
    code["good-src"] = _code("scores")
    connector = DuckDBCodeHostConnector("python")
    state = _state(connector, "python", {"bad-src": ["gone"], "good-src": ["scores"]})

    await attach.prepare(state)

    assert not connector.dev_ready("bad-src")
    assert connector.dev_source("good-src").prepared.manifest is code["good-src"]
    assert await _marks(store, "good-src") == {"scores": True}
    # The refused table is not marked: it waits for code that has its function.
    assert await _marks(store, "bad-src") == {"gone": False}
    (record,) = [r for r in caplog.records if r.name == attach.log.name]
    assert "'bad-src'" in record.getMessage()
    assert "no @table function 'gone'" in str(record.exc_info[1])

    # A schema build after its code is corrected serves it.
    code["bad-src"] = _code("gone")
    await attach.prepare(state)
    assert connector.dev_ready("bad-src") and connector.dev_ready("good-src")


async def test_a_source_that_fails_to_prepare_for_any_reason_is_skipped_by_name(code, caplog):
    code["bad-src"] = OSError("its package could not be unpacked")
    code["good-src"] = _code("scores")
    connector = DuckDBCodeHostConnector("python")
    await attach.prepare(
        _state(connector, "python", {"bad-src": ["scores"], "good-src": ["scores"]})
    )
    assert not connector.dev_ready("bad-src")
    assert connector.dev_ready("good-src")
    (record,) = [r for r in caplog.records if r.name == attach.log.name]
    assert "'bad-src'" in record.getMessage()


async def test_a_sidecar_that_does_not_start_leaves_trinos_other_catalogs_created(code, caplog):
    """On Trino the schema build creates each source's catalog, which starts its sidecar."""
    code["bad-src"] = code["good-src"] = _code("scores")
    created: list[str] = []

    def _create(source, password, catalog_name, made_at):
        if source.id == "bad-src":
            raise RuntimeError("its sidecar ended before it listened")
        created.append(catalog_name)

    connector = TrinoCodeHostConnector("python")
    await attach.prepare(
        _state(connector, "python", {"bad-src": ["scores"], "good-src": ["scores"]}, _create)
    )
    assert created == ["good_src"]
    assert connector.dev_ready("good-src")
    assert not connector.dev_ready("bad-src")
    (record,) = [r for r in caplog.records if r.name == attach.log.name]
    assert "'bad-src'" in record.getMessage()


# -- the demo's built-in sources -------------------------------------------------------------------


@pytest.fixture(params=["openapi", "graphql_remote"])
def demo_source(request, tmp_path, monkeypatch):
    """Each of the demo's built-in sources: its id, its type and its code's manifest, written from
    the demo's own spec or schema as a save writes it."""
    if request.param == "openapi":
        return "petstore-api", "openapi", _petstore_manifest(tmp_path / "code")
    return "graphql-demo", "graphql_remote", _graphql_manifest(tmp_path / "code", monkeypatch)


@pytest.mark.parametrize("stored_before_the_mark", [False, True])
async def test_the_demos_built_in_tables_are_prepared_under_their_stored_names(
    store, code, tmp_path, demo_source, stored_before_the_mark
):
    """Fresh install, and a store whose rows predate ``source_tags_applied`` (it holds them unset):
    the source is prepared, and each stored table is a table or a query of its code by name."""
    source_id, source_type, manifest = demo_source
    names = _registered(source_id)
    await _register(store, source_id, source_type, names)
    marks = await _marks(store, source_id)
    assert marks == dict.fromkeys(names, True)  # a built-in supplies none: nothing to wait for
    assert set(marks) <= {e.name for e in manifest.exports if e.kind in (TABLE, QUERY)}
    if stored_before_the_mark:
        async with store.acquire() as conn:
            await conn.execute_core(update(registered_tables).values(source_tags_applied=False))

    code[source_id] = manifest
    ready = await code_source.prepare(source_id, source_type, {}, _context(store, tmp_path))
    assert ready.manifest is manifest
