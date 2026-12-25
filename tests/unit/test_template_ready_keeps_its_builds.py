# Copyright (c) 2026 Kenneth Stott
# Canary: e370bc26-8a11-405f-8231-0370bc81d908
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An imported template keeps what its preparation built when its runtime is built (REQ-2006).

The demo image's node imports a template and serves it as built, with no runtime. The first open of
a demo that carries a replica builds the template's runtime to compare the replica's definition, and
that build rebuilt the template's model from its demo's configuration: every table was registered
again, and the build record of every view went with the one it replaced. The entity views' records
are carried next, so reviews, groupexposure, hasuramigration and cloudpolicy were refused: "holds
these entity views as not built: ... (no record)" (run 51291467491)."""

# Requirements: REQ-2006, REQ-2281, REQ-1919

from __future__ import annotations

import contextlib
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest
import yaml
from sqlalchemy import insert, select

from provisa.api import app, demo_replicas, demo_sandbox, demo_templates
from provisa.api.org_runtime import OrgRuntime
from provisa.core import config_loader, org_files, secrets_store
from provisa.core.db import init_schema
from provisa.core.request_context import reset_current_org, set_current_org
from provisa.core.schema_org import metadata, mv_build_state
from provisa.entities import views
from provisa.entities.served import VIEW_SCHEMA, stored_view_of
from provisa.federation.query_residency import note_stored_views
from provisa.core.view_builds import view_build_id
from provisa.mv.coordination import built_at, ensure_mv_row, record_build
from provisa.mv.models import MVDefinition
from provisa.mv.registry import MVRegistry
from provisa.security import sandbox_egress
from provisa.security.sandbox_egress import source_fields
from tests.helpers import stand_in_plan
from tests.pg_control_plane import SCHEMA_SQL

pytestmark = pytest.mark.unit

_DEMO = Path(__file__).resolve().parents[2] / "demo" / "named" / "agentdata"
_TEMPLATE = "sbxtplagentdata"
_SANDBOX = "sbx0c4f"


@pytest.fixture
async def template(control_plane, monkeypatch):
    """The template's model store, bound as its runtime build binds it."""

    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    # The demo's source carries no secret reference: the apply needs no org vault bound.
    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)
    monkeypatch.setenv("AGENTDATA_PG_NS", "")
    monkeypatch.setattr(demo_templates, "from_image", lambda: False)
    monkeypatch.setattr("provisa.api.admin.orgs_router._pool", lambda: control_plane.org(_TEMPLATE))
    plane = control_plane.org(_TEMPLATE)
    for org in (_TEMPLATE, _SANDBOX):
        await init_schema(control_plane.org(org), SCHEMA_SQL, org_id=org)
    async with plane.acquire() as conn:
        # The built-in source views register on, which the startup seed creates first.
        await conn.execute_core(
            insert(metadata.tables["sources"]).values(id="__derived__", type="postgresql")
        )
    # The runtime being built, which the apply asks for the names of the org's catalogs.
    registry = app.state.org_registry
    registry.set(_TEMPLATE, OrgRuntime(org_id=_TEMPLATE))
    token = set_current_org(_TEMPLATE)
    yield plane
    reset_current_org(token)
    registry.invalidate(_TEMPLATE)
    sandbox_egress.forget(_TEMPLATE)


def _seed():
    return config_loader.parse_config_dict(
        config_loader.views_as_tables(yaml.safe_load((_DEMO / "config.yaml").read_text()))
    )


async def _runtime_built(plane) -> list[str]:
    """What a build of the template's runtime does to its model: rebuilt from its configuration,
    then its entity views registered. The views' build ids."""
    seed = _seed()
    # What a template's sources may reach: what its demo declares.
    sandbox_egress.set_demo_destinations(_TEMPLATE, [source_fields(src) for src in seed.sources])
    async with plane.acquire() as conn:
        await demo_templates.rebuild_template(_DEMO, seed, conn, None)
    async with plane.acquire() as conn, conn.transaction():
        await views.sync(conn)
        # A golden record is a plain view, which no build stores (REQ-2281, amended 2026-12-25).
        return [
            view_build_id(VIEW_SCHEMA, name)
            for name, row in (await views.registered(conn)).items()
            if stored_view_of(row) is not None
        ]


def _view(mv_id: str) -> MVDefinition:
    return MVDefinition(
        id=mv_id,
        source_tables=[],
        target_catalog="mat_store",
        target_schema="replicas",
        target_table=mv_id,
        sql="SELECT 1 AS x",
    )


async def _prepared(plane) -> list[str]:
    ids = await _runtime_built(plane)
    assert ids
    for mv_id in ids:
        await ensure_mv_row(plane, plane, _view(mv_id))
        await record_build(plane, mv_id, row_count=1)
    return ids


async def _recorded(plane) -> set[str]:
    async with plane.acquire() as conn:
        return {r[0] for r in await conn.execute_core(select(mv_build_state.c.mv_id))}


async def test_an_imported_templates_runtime_build_keeps_the_record_a_sandbox_is_given(
    template, monkeypatch
):
    ids = await _prepared(template)
    monkeypatch.setattr(demo_templates, "from_image", lambda: True)

    await _runtime_built(template)

    carried = await demo_replicas.carry_entity_view_builds(_TEMPLATE, _SANDBOX)
    assert sorted(b["mv_id"] for b in carried) == sorted(ids)


async def test_a_new_sandboxs_first_read_of_its_entities_is_dated_by_its_templates_builds(
    template, control_plane, monkeypatch, tmp_path
):
    """REQ-1920, REQ-2281: a sandbox is opened with the rows of its template's entity views, and
    its first read of them is answered. The rows were copied without the record of their builds,
    and the realcustomers tour was refused (ViewAgeUnknown) until the sandbox's own first refresh
    (run 50732798876)."""
    ids = await _prepared(template)
    monkeypatch.setenv("PROVISA_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(demo_templates, "template_seed", lambda _org: _seed())
    monkeypatch.setattr("provisa.api.demo_region_seed.regional", lambda: False)
    for org in (_TEMPLATE, _SANDBOX):
        org_files.folder(org).mkdir(parents=True)
    schema = demo_replicas._replicas_schema(_TEMPLATE)
    with duckdb.connect(str(demo_replicas._store_path(_TEMPLATE))) as con:
        con.execute(f'CREATE SCHEMA "{schema}"')
        con.execute(f'CREATE TABLE "{schema}"."__derived____entities__customer" AS SELECT 1 AS x')

    await demo_sandbox.carry_landed_data(_TEMPLATE, _SANDBOX, _seed(), "agentdata")

    registry = MVRegistry()
    for mv_id in ids:
        registry.register(_view(mv_id))
    state = SimpleNamespace(mv_registry=registry, tenant_db=control_plane.org(_SANDBOX))
    plan = stand_in_plan(stored_views=tuple(ids))
    await note_stored_views(state, plan)
    built = await built_at(template, ids)
    assert sorted(built) == sorted(ids)
    assert plan.views_read == {registry.get(i).name: at for i, at in built.items()}


async def test_a_tier_that_prepares_its_own_templates_rebuilds_from_the_configuration(template):
    """Its demo's files may have changed under the same version, and its stores moved."""
    await _prepared(template)

    await _runtime_built(template)

    assert await _recorded(template) == set()


async def test_a_template_is_judged_by_the_entity_views_its_model_registers(template, monkeypatch):
    """What an open asks of the record, asked before the template is recorded ready: judged by the
    views this process had loaded, one it had not loaded passed."""
    ids = await _prepared(template)
    state = SimpleNamespace(mv_registry=MVRegistry(), model_db=template, tenant_db=template)
    monkeypatch.setattr(app, "state", state)
    monkeypatch.setattr(demo_templates, "template_seed", lambda _org: _seed())
    assert await demo_templates.entity_views_unbuilt(_TEMPLATE) == []
    async with template.acquire() as conn:
        await conn.execute_core(mv_build_state.delete().where(mv_build_state.c.mv_id == ids[0]))
    (unbuilt,) = await demo_templates.entity_views_unbuilt(_TEMPLATE)
    assert unbuilt.startswith(f"{ids[0]}: ")
