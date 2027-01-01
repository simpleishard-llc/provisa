# Copyright (c) 2026 Kenneth Stott
# Canary: 4b8e2d71-9c3a-4f56-b0e7-6a1d5c9f3e28
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2267, REQ-2006: a demo template org, and a visitor sandbox cloned from it, prepare their
built-in (remote GraphQL) source from code in their own folder.

A built-in source's save writes its code under its org's folder
(``code/builtin/<source id>/<content hash>``) and records the code's content hash in the source's
mapping; ``builtin.prepare`` reads the code from the org's folder and refuses it by both hashes
when it is not what the save recorded. On the
sandbox VM every template and sandbox process exited 3 at startup:

    BundleRefused: source graphql-demo: its built-in code is e3b0c442... (the hash of nothing),
    not the e5bd1fe8... its save recorded

- A template's rebuild from its demo's configuration (``rebuild_template``, reset) keeps the seeded
  graphql-demo source with the hash an earlier build recorded, while its folder may be fresh: the
  code was not there.
- A visitor's sandbox is cloned from the template's model (env_copy.clone_model) with that record,
  while its folder held no code."""

# Requirements: REQ-2267, REQ-2006

from __future__ import annotations

import contextlib
import shutil
from types import SimpleNamespace

import pytest
from sqlalchemy import insert, select

from provisa.codesource import attach, pgwire_sidecar, source as code_source
from provisa.codesource import worker as w
from provisa.core import org_files
from provisa.core.models import GraphQLRemoteConfig
from provisa.core.request_context import reset_current_org, set_current_org
from provisa.federation import codehost_connectors
from provisa.federation.codehost_connectors import DuckDBCodeHostConnector
from tests.pg_control_plane import ORG
from tests.unit.test_graphql_code_source import remote  # noqa: F401 -- the fixture endpoint

pytestmark = pytest.mark.unit

_TEMPLATE = "sbxtplstarthere"
_VISITOR = "sbx0123456789ab"
_SOURCE = "graphql-demo"


def _context(tmp_path, org_id: str) -> code_source.Context:
    return code_source.Context(
        cache_root=tmp_path / "cache",
        registries=[],
        egress=[],
        admin_db=None,
        org_id=org_id,
        model_db=None,
        bundles=tmp_path / "cache" / "code-bundles",
    )


@pytest.fixture
def tier(tmp_path, monkeypatch):
    """The sandbox tier's data folder: the template org's folder ready, its source's code
    written there by a save (as an earlier build wrote it), and the mapping that save recorded."""
    monkeypatch.setattr(org_files, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(code_source, "_prepared", {})
    monkeypatch.setattr(codehost_connectors, "_DEV", {})
    monkeypatch.setattr(pgwire_sidecar, "_listeners", {})
    monkeypatch.setattr(pgwire_sidecar, "_sidecars", {})
    org_files.folder(_TEMPLATE).mkdir(parents=True)
    yield SimpleNamespace(tmp=tmp_path)
    w.pool.stop_source(_SOURCE)


async def _saved_mapping(tmp_path, url: str) -> dict:
    """The mapping a save of graphql-demo in the template org records, its code written there."""
    mapping: dict = {"namespace": ""}
    await attach.seed_config_declared_builtin(
        _SOURCE,
        "graphql_remote",
        mapping,
        url,
        _context(tmp_path, _TEMPLATE),
        GraphQLRemoteConfig(),
        base_url=None,
    )
    assert mapping["code"] == {"kind": "builtin"}
    return mapping


# -- the template: its model rebuilt on a fresh folder --------------------------------------------


@pytest.fixture
def no_vault(monkeypatch):
    from provisa.core import secrets_store

    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)


async def test_a_template_rebuilt_on_a_fresh_folder_prepares_its_builtin_source(
    tier,
    remote,  # noqa: F811
    control_plane,
    no_vault,
    monkeypatch,
):
    """The template's model keeps graphql-demo's recorded hash through its rebuild; its folder is
    fresh. The build's startup seed writes the code into the folder again and prepares it."""
    from provisa.api import demo_templates
    from provisa.core import config_loader
    from provisa.core.schema_org import metadata

    mapping = await _saved_mapping(tier.tmp, remote.url)
    # A fresh disk under the shared control plane: the template's folder holds nothing.
    shutil.rmtree(org_files.folder(_TEMPLATE))
    org_files.folder(_TEMPLATE).mkdir(parents=True)
    code_source.forget(_SOURCE)

    # The template's model store (the plane's org schema stands in for the template's).
    plane = control_plane.org()
    sources = metadata.tables["sources"]
    token = set_current_org(ORG)
    try:
        async with plane.acquire() as conn:
            await conn.execute_core(insert(sources).values(id="__derived__", type="postgresql"))
            await conn.execute_core(
                insert(sources).values(
                    id=_SOURCE, type="graphql_remote", path=remote.url, mapping=mapping
                )
            )

        async def _reset_only(seed, conn, engine, **_kw):
            # rebuild_from_config(reset=True) removes the model first; the apply of the demo's
            # configuration, which declares no graphql-demo, adds nothing this test reads.
            await config_loader.reset_model(conn)
            return []

        monkeypatch.setattr(config_loader, "rebuild_from_config", _reset_only)
        async with plane.acquire() as conn:
            await demo_templates.rebuild_template(tier.tmp / "demo", None, conn, None)
        async with plane.acquire() as conn:
            row = (
                await conn.execute_core(select(sources.c.mapping).where(sources.c.id == _SOURCE))
            ).fetchone()
        assert row is not None, "the rebuild keeps the seeded graphql-demo source"
        kept = dict(row[0])

        ctx = _context(tier.tmp, _TEMPLATE)

        async def _ctx(_state):
            return ctx

        monkeypatch.setattr(code_source, "context_for", _ctx)
        monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: _TEMPLATE)
        connector = DuckDBCodeHostConnector("graphql_remote")
        state = SimpleNamespace(
            runtime_sources={
                _SOURCE: {
                    "type": "graphql_remote",
                    "mapping": kept,
                    "path": remote.url,
                    "base_url": None,
                }
            },
            federation_engine=SimpleNamespace(
                engine=SimpleNamespace(scan_connectors={"graphql_remote": connector})
            ),
            tables=[
                {
                    "source_id": _SOURCE,
                    "schema_name": "graphql_remote",
                    "table_name": "authors",
                    "id": 1,
                    "cache_ttl": None,
                    "columns": [],
                }
            ],
            model_db=plane,
            config=SimpleNamespace(graphql_remote=GraphQLRemoteConfig()),
        )
        await attach._prepare_dev(state)  # exited 3 with BundleRefused content_changed

        assert connector.dev_ready(_SOURCE)
        assert kept["content_hash"] == mapping["content_hash"]  # the same code, written again
        async with plane.acquire() as conn:
            row = (
                await conn.execute_core(select(sources.c.mapping).where(sources.c.id == _SOURCE))
            ).fetchone()
        assert row[0]["content_hash"] == mapping["content_hash"]
    finally:
        reset_current_org(token)


# -- the visitor's sandbox: cloned from the template's model --------------------------------------


@pytest.fixture
def opening(tier, monkeypatch):
    """``demo_sandbox._prepare`` with the control plane, the model clone and the replica copies
    stood in: what is left is its folder's preparation from the template's."""
    from provisa.api import app, demo_replicas, demo_sandbox, demo_templates
    from provisa.api.admin import orgs_router
    from provisa.codesource import uploads
    from provisa.core import demo_secrets, env_copy, env_store, org_provisioning, redis_location

    async def _nothing(*_a, **_kw):
        return None

    monkeypatch.setattr(orgs_router, "_admin_pool", lambda: None)
    monkeypatch.setattr(orgs_router, "_pool", lambda: None)
    monkeypatch.setattr(app.state, "admin_db", None)
    monkeypatch.setattr(org_provisioning, "provision_org", _nothing)
    monkeypatch.setattr(env_store, "ensure_prod", _nothing)
    # The clone carries the template's mapping as it is: the test holds it.
    monkeypatch.setattr(env_copy, "clone_model", _nothing)
    monkeypatch.setattr(uploads, "copy", _nothing)
    monkeypatch.setattr(demo_secrets, "seed", _nothing)
    monkeypatch.setattr(redis_location, "redis_url", lambda: "redis://unused:6379/0")
    monkeypatch.setattr(demo_templates, "template_seed", lambda _org: SimpleNamespace())

    async def _no_builds(*_a, **_kw):
        return []

    monkeypatch.setattr(demo_sandbox, "carry_landed_data", _no_builds)
    monkeypatch.setattr(demo_replicas, "bitemporal_view_builds", lambda _seed: {})
    monkeypatch.setattr(demo_replicas, "built_view_tables", lambda _seed: {})

    async def _no_library_tables(_template_org):
        return {}

    monkeypatch.setattr(demo_replicas, "built_library_tables", _no_library_tables)
    demo = demo_templates.PublishedDemo(
        name="starthere", title="Start here", directory=tier.tmp / "demo"
    )
    return SimpleNamespace(demo=demo, prepare=demo_sandbox._prepare)


async def test_a_visitor_sandbox_cloned_from_the_template_prepares_its_builtin_source(
    tier,
    opening,
    remote,  # noqa: F811
):
    mapping = await _saved_mapping(tier.tmp, remote.url)
    await opening.prepare(opening.demo, _VISITOR, "visitor", environments_rows=False)

    # Its model is the template's: graphql-demo's mapping, the template's recorded hash in it.
    ready = await code_source.prepare(
        _SOURCE, "graphql_remote", dict(mapping), _context(tier.tmp, _VISITOR)
    )
    assert ready.content_hash == mapping["content_hash"]
    assert ready.manifest.export("authors") is not None


async def test_a_template_with_no_builtin_source_opens_a_sandbox_with_none(tier, opening):
    await opening.prepare(opening.demo, _VISITOR, "visitor", environments_rows=False)
    assert not (org_files.folder(_VISITOR) / "code").exists()


# -- boot: a stale built-in record over an empty folder -------------------------------------------


def _booting(tmp_path, monkeypatch, mapping: dict, url: str, model_db=None):
    """A template org's boot (``attach._prepare_dev``) with graphql-demo's stored ``mapping``:
    the connector it names its dev-mode sources to, and the state it prepares."""
    ctx = _context(tmp_path, _TEMPLATE)

    async def _ctx(_state):
        return ctx

    monkeypatch.setattr(code_source, "context_for", _ctx)
    monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: _TEMPLATE)
    connector = DuckDBCodeHostConnector("graphql_remote")
    state = SimpleNamespace(
        runtime_sources={
            _SOURCE: {"type": "graphql_remote", "mapping": mapping, "path": url, "base_url": None}
        },
        federation_engine=SimpleNamespace(
            engine=SimpleNamespace(scan_connectors={"graphql_remote": connector})
        ),
        tables=[
            {
                "source_id": _SOURCE,
                "schema_name": "graphql_remote",
                "table_name": "authors",
                "id": 1,
                "cache_ttl": None,
                "columns": [],
            }
        ],
        model_db=model_db,
        config=SimpleNamespace(graphql_remote=GraphQLRemoteConfig()),
    )
    return connector, state


async def test_a_template_booting_on_an_empty_builtin_folder_writes_its_code_afresh(
    tier,
    remote,  # noqa: F811
    control_plane,
    no_vault,
    monkeypatch,
):
    """The template's stored graphql-demo record keeps the hash its save recorded and boot comes
    before any rebuild; its code folder is empty. Boot writes the built-in's code as a save does,
    records it in the model store and prepares it (it exited 3 with content_changed)."""
    from provisa.codesource import builtin
    from provisa.core.schema_org import metadata

    mapping = await _saved_mapping(tier.tmp, remote.url)
    source = builtin.code_directory(_TEMPLATE, _SOURCE, mapping["content_hash"]).parent
    shutil.rmtree(source)
    source.mkdir()  # made again, empty
    code_source.forget(_SOURCE)
    stale = dict(mapping)

    plane = control_plane.org()
    sources = metadata.tables["sources"]
    token = set_current_org(ORG)
    try:
        async with plane.acquire() as conn:
            await conn.execute_core(
                insert(sources).values(
                    id=_SOURCE, type="graphql_remote", path=remote.url, mapping=stale
                )
            )
        connector, state = _booting(tier.tmp, monkeypatch, stale, remote.url, model_db=plane)
        await attach._prepare_dev(state)

        assert connector.dev_ready(_SOURCE)
        assert stale["content_hash"] == mapping["content_hash"]  # the same code, written again
        async with plane.acquire() as conn:
            row = (
                await conn.execute_core(select(sources.c.mapping).where(sources.c.id == _SOURCE))
            ).fetchone()
        assert row is not None
        assert row[0]["content_hash"] == mapping["content_hash"]
    finally:
        reset_current_org(token)


async def test_a_template_booting_on_changed_builtin_code_is_still_refused(
    tier,
    remote,  # noqa: F811
    no_vault,
    monkeypatch,
    caplog,
):
    """Built-in code that is present and not what its save recorded stays refused by both hashes
    when the recorded code cannot be generated again (its remote's schema has changed since; the
    other case is test_builtin_code_each_server's): only an empty or absent folder is recorded
    afresh at boot. The refusal is the source's alone (REQ-2267): it is logged unavailable by name
    and not attached, and the boot goes on."""
    from provisa.codesource import builtin
    from provisa.codesource.bundle import BundleRefused
    from provisa.graphql_remote import introspect

    saved_schema = introspect.introspect_schema

    async def _changed_schema(url, auth):
        return {**await saved_schema(url, auth), "description": "changed since the save"}

    mapping = await _saved_mapping(tier.tmp, remote.url)
    directory = builtin.code_directory(_TEMPLATE, _SOURCE, mapping["content_hash"])
    (directory / "edited.py").write_text("# not what the save wrote\n")
    code_source.forget(_SOURCE)
    stored = dict(mapping)
    monkeypatch.setattr(introspect, "introspect_schema", _changed_schema)

    connector, state = _booting(tier.tmp, monkeypatch, stored, remote.url)
    await attach._prepare_dev(state)
    assert not connector.dev_ready(_SOURCE)
    (record,) = [r for r in caplog.records if r.name == attach.log.name and r.exc_info]
    assert repr(_SOURCE) in record.getMessage()
    refused = record.exc_info[1]
    assert isinstance(refused, BundleRefused)
    assert refused.code == "codesource.content_changed"
    assert stored == mapping  # nothing rewritten
    assert (directory / "edited.py").exists()
