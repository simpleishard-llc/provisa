# Copyright (c) 2026 Kenneth Stott
# Canary: 4ee5e9ed-2da8-4825-913c-a4029089596c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A prepared demo template exported on one control plane and imported on another (REQ-2006).

The demo image carries each template prepared at build time: a build job exports each one from a
throwaway control plane (provisa.core.template_export), and the tier imports it at its start with a
file copy and a row insert. Imported, the template holds every row and file it was exported with:
its model, a profile run's own relation, its registry rows and readiness record, its sequences, and
its DuckDB store. An export of another org or another readiness version is refused by name, and so
is an import over a template already there."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import pytest
from sqlalchemy import insert, select, text

from provisa.core import template_export
from provisa.core.database import Database
from provisa.core.env_store import ensure_prod
from provisa.core.environments import org_schema
from provisa.core.org_files import NODES
from provisa.core.org_provisioning import provision_org
from provisa.core.schema_admin import demo_template_readiness, environments, orgs
from provisa.core.schema_org import metadata as org_metadata
from provisa.core.template_export import TemplateExportError, export_template, import_template
from tests.pg_control_plane import SCHEMA_SQL, clone

pytestmark = pytest.mark.unit

ORG = "sbxtpltiny"
VERSION = "tiny-1-abc@0.1.0@ddl"


def _planes(plane):
    tenant = Database(plane.engine(), name="tenant")
    return plane.platform, tenant


async def _prepared(platform: Database, tenant: Database, folder: Path) -> None:
    """A small prepared template: its org and prod, its schema laid out, a source, a profile run's
    relation, its readiness record and a DuckDB store in its folder."""
    async with platform.acquire() as conn:
        await conn.execute_core(
            insert(orgs).values(
                id=ORG,
                name="Demo template: tiny",
                created_by=None,
                provisioning_state="ready",
                seeded_demo=True,
            )
        )
    await ensure_prod(platform, ORG, None)
    await provision_org(tenant, SCHEMA_SQL, org_id=ORG)
    schema = org_schema(ORG)
    sources = org_metadata.tables["sources"].to_metadata(type(org_metadata)(), schema=schema)
    async with tenant.acquire() as conn, conn.transaction():
        await conn.execute_core(insert(sources).values(id="shop", type="postgresql"))
        await conn.execute_core(
            text(f'CREATE TABLE "{schema}"."orders_7_profile_runs" (run_id varchar, n bigint)')
        )
        await conn.execute_core(
            text(
                f'INSERT INTO "{schema}"."orders_7_profile_runs" VALUES '
                "('r1', 3), ('r2', NULL), (E'tab\\there', 9)"
            )
        )
    async with platform.acquire() as conn:
        await conn.execute_core(
            insert(demo_template_readiness).values(
                template_org=ORG, version=VERSION, replicas={"orders": 3}, views={}
            )
        )
    folder.mkdir(parents=True)
    store = duckdb.connect(str(folder / "materialize.duckdb"))
    store.execute("CREATE TABLE orders AS SELECT * FROM range(3) t(id)")
    store.close()
    (folder / "demo-note.txt").write_text("prepared at build time")
    # A node's pgwire run directory, its bin linked to this machine's bundle cache: never exported.
    bundle_bin = folder.parent / "bundle-cache" / "bin"
    bundle_bin.mkdir(parents=True)
    state = folder / NODES / "build-host" / "pgwire" / "engine-v1" / "shop"
    state.mkdir(parents=True)
    (state / "bin").symlink_to(bundle_bin.resolve())


@pytest.fixture
def second_plane(embedded_postgres, control_plane_template):
    plane = clone(embedded_postgres, control_plane_template)
    yield plane
    plane.close()


def _run(coro):
    return asyncio.run(coro)


def test_an_exported_template_imports_whole_on_another_control_plane(
    control_plane, second_plane, tmp_path
):
    platform, tenant = _planes(control_plane)
    folder = tmp_path / "built" / ORG
    _run(_prepared(platform, tenant, folder))
    out = tmp_path / "export" / "tiny"
    exported = _run(export_template(platform, tenant, ORG, folder, out))

    assert exported.version == VERSION
    assert exported.schemas[0] == org_schema(ORG)
    assert exported.tables[f"{org_schema(ORG)}.orders_7_profile_runs"]["rows"] == 3
    assert {"orgs", "environments", "demo_template_readiness"} <= set(exported.admin)
    assert not set(exported.admin) & template_export.NOT_CARRIED

    to_platform, to_tenant = _planes(second_plane)
    target = tmp_path / "tier" / ORG
    _run(import_template(to_platform, to_tenant, ORG, out, target, version=VERSION))

    schema = org_schema(ORG)

    async def _read():
        async with to_platform.acquire() as conn:
            org = (
                await conn.execute_core(
                    select(orgs.c.provisioning_state, orgs.c.seeded_demo).where(orgs.c.id == ORG)
                )
            ).one()
            ready = (
                await conn.execute_core(
                    select(
                        demo_template_readiness.c.version, demo_template_readiness.c.replicas
                    ).where(demo_template_readiness.c.template_org == ORG)
                )
            ).one()
            envs = (
                (
                    await conn.execute_core(
                        select(environments.c.name).where(environments.c.org_id == ORG)
                    )
                )
                .scalars()
                .all()
            )
        async with to_tenant.acquire() as conn:
            runs = (
                await conn.execute_core(
                    text(f'SELECT run_id, n FROM "{schema}"."orders_7_profile_runs" ORDER BY 1')
                )
            ).all()
            source = (
                await conn.execute_core(text(f'SELECT id, type FROM "{schema}".sources'))
            ).all()
            # Every model table the source plane held rows in holds the same count here.
            counts = {}
            for qualified, spec in exported.tables.items():
                s, _, name = qualified.partition(".")
                counts[qualified] = (
                    (
                        await conn.execute_core(text(f'SELECT count(*) FROM "{s}"."{name}"'))
                    ).scalar_one(),
                    spec["rows"],
                )
        return org, ready, envs, runs, source, counts

    org, ready, envs, runs, source, counts = _run(_read())
    assert tuple(org) == ("ready", True)
    assert ready.version == VERSION and ready.replicas == {"orders": 3}
    assert envs == ["prod"]
    assert [tuple(r) for r in runs] == [("r1", 3), ("r2", None), ("tab\there", 9)]
    assert ("shop", "postgresql") in [tuple(r) for r in source]
    assert all(held == want for held, want in counts.values()), {
        k: v for k, v in counts.items() if v[0] != v[1]
    }
    store = duckdb.connect(str(target / "materialize.duckdb"), read_only=True)
    try:
        assert store.execute("SELECT count(*) FROM orders").fetchone() == (3,)
    finally:
        store.close()
    assert (target / "demo-note.txt").read_text() == "prepared at build time"
    assert not (target / NODES).exists()


def test_an_import_of_another_readiness_version_is_refused_by_name(
    control_plane, second_plane, tmp_path
):
    platform, tenant = _planes(control_plane)
    folder = tmp_path / "built" / ORG
    _run(_prepared(platform, tenant, folder))
    out = tmp_path / "export" / "tiny"
    _run(export_template(platform, tenant, ORG, folder, out))
    to_platform, to_tenant = _planes(second_plane)
    with pytest.raises(TemplateExportError, match=f"{ORG}.*prepared for {VERSION}, not other"):
        _run(
            import_template(to_platform, to_tenant, ORG, out, tmp_path / "t" / ORG, version="other")
        )

    # Nothing was written: the org is not listed on the tier.
    async def _listed():
        async with to_platform.acquire() as conn:
            return (
                await conn.execute_core(select(orgs.c.id).where(orgs.c.id == ORG))
            ).scalar_one_or_none()

    assert _run(_listed()) is None


def test_an_import_over_a_template_already_there_is_refused(control_plane, tmp_path):
    platform, tenant = _planes(control_plane)
    folder = tmp_path / "built" / ORG
    _run(_prepared(platform, tenant, folder))
    out = tmp_path / "export" / "tiny"
    _run(export_template(platform, tenant, ORG, folder, out))
    with pytest.raises(TemplateExportError, match=f"template {ORG} is here already"):
        _run(import_template(platform, tenant, ORG, out, tmp_path / "t" / ORG, version=VERSION))


def test_a_template_never_recorded_ready_is_not_exported(control_plane, tmp_path):
    platform, tenant = _planes(control_plane)
    folder = tmp_path / "built" / ORG
    _run(_prepared(platform, tenant, folder))

    async def _unrecord():
        async with platform.acquire() as conn:
            await conn.execute_core(
                demo_template_readiness.delete().where(
                    demo_template_readiness.c.template_org == ORG
                )
            )

    _run(_unrecord())
    with pytest.raises(TemplateExportError, match=f"template {ORG} was never recorded ready"):
        _run(export_template(platform, tenant, ORG, folder, tmp_path / "export" / "tiny"))


def test_pg_dump_output_runs_inside_one_transaction():
    dump = (
        "\\restrict abc\n"
        "SET statement_timeout = 0;\n"
        "SELECT pg_catalog.set_config('search_path', '', false);\n"
        "CREATE TABLE x.y (a int);\n"
        "\\unrestrict abc\n"
    )
    assert template_export.local_sql(dump) == (
        "SET LOCAL statement_timeout = 0;\n"
        "SELECT pg_catalog.set_config('search_path', '', true);\n"
        "CREATE TABLE x.y (a int);\n"
    )


async def _record_view(tenant: Database, **record) -> None:
    """The template's record of order_margins as ``record`` alone; none of it when empty."""
    schema = org_schema(ORG)
    builds = org_metadata.tables["mv_build_state"].to_metadata(type(org_metadata)(), schema=schema)
    async with tenant.acquire() as conn:
        await conn.execute_core(builds.delete())
        if not record:
            return
        await conn.execute_core(
            insert(builds).values(mv_id="view-views.view_order_margins", region="default", **record)
        )


_UNCONFIRMED = "SourcesUnconfirmed: the server cannot confirm its sources"
_HELD_UNTIL = datetime.now(UTC) + timedelta(hours=1)


@pytest.mark.parametrize(
    ("record", "why"),
    [
        ({"status": "stale", "last_error": _UNCONFIRMED}, _UNCONFIRMED),
        ({"status": "refreshing", "lease_until": _HELD_UNTIL}, "being refreshed"),
        ({"status": "refreshing", "lease_until": None}, "its refresh ended unfinished"),
    ],
    ids=["failed", "under-way", "abandoned"],
)
def test_a_template_holding_a_view_not_refreshed_is_not_exported(
    control_plane, tmp_path, record, why
):
    """The 521 demo image carried the provisioning demo's template with a view whose last refresh
    had failed, and every sandbox of it on the cloud was refused that view (2026-12-24)."""
    platform, tenant = _planes(control_plane)
    folder = tmp_path / "built" / ORG
    _run(_prepared(platform, tenant, folder))
    _run(_record_view(tenant, **record))
    out = tmp_path / "export" / "tiny"
    with pytest.raises(TemplateExportError) as refused:
        _run(export_template(platform, tenant, ORG, folder, out))
    assert ORG in str(refused.value)
    assert "view-views.view_order_margins" in str(refused.value) and why in str(refused.value)
    assert not out.exists()

    _run(_record_view(tenant, status="fresh"))  # refreshed since
    _run(export_template(platform, tenant, ORG, folder, out))


@pytest.fixture
def staged(control_plane, tmp_path, monkeypatch):
    """Template ORG prepared, as the build's own steps find it: its tier's data directory, the
    control plane's URL, and a configuration keeping order_margins as a bitemporal view."""
    from provisa.api import demo_replicas, demo_templates
    from provisa.core.demo_image import StagedDemos

    platform, tenant = _planes(control_plane)
    data = tmp_path / "data"
    _run(_prepared(platform, tenant, data / "orgs" / ORG))
    (data / "demo-bundles" / "tiny" / "1-abc").mkdir(parents=True)
    StagedDemos("c" * 40, {"tiny": "1-abc"}).write(data / "demo-bundles")
    engine = control_plane.engine()
    monkeypatch.setattr("provisa.core.database.create_engine_from_url", lambda _url: engine)
    monkeypatch.setattr(demo_templates, "portable_seed", lambda _org, _directory: object())
    monkeypatch.setattr(
        demo_replicas,
        "bitemporal_view_builds",
        lambda _config: {"view-views.view_order_margins": "mv_views__view_order_margins"},
    )
    return tenant, data


@pytest.mark.parametrize(
    "left",
    [
        {"status": "stale", "last_error": _UNCONFIRMED},
        {"status": "stale"},  # its row seeded, and no build of it ended
        None,
    ],
    ids=["failed", "never-built", "no-record"],
)
def test_the_preparation_waits_for_a_views_refresh_before_it_stops_the_tier(staged, left):
    """A log its bundle carries, no build of it recorded, is refused in every sandbox as one whose
    record names no definition is; the stopping tier starts no refresh of it."""
    from provisa.api import demo_template_prepare as prepare

    tenant, data = staged

    async def _leave() -> None:
        await _record_view(tenant, **(left or {}))

    _run(_leave())
    waits = []

    async def refreshed(seconds: float) -> None:
        waits.append(seconds)
        await _record_view(tenant, status="fresh")

    _run(prepare.settle_views("url", ["tiny"], data, 60, sleep=refreshed))
    assert len(waits) == 1

    _run(_leave())
    now = [0.0]

    async def never(seconds: float) -> None:
        now[0] += seconds

    with pytest.raises(prepare.PrepareError, match="tiny: view-views.view_order_margins"):
        _run(prepare.settle_views("url", ["tiny"], data, 60, clock=lambda: now[0], sleep=never))
    # And should the tier have stopped so, its template is not exported.
    out = data.parent / "out"
    with pytest.raises(prepare.PrepareError, match="tiny: .*view-views.view_order_margins"):
        _run(prepare.export_all("url", ["tiny"], data, out))
    assert not (out / "tiny").exists()


def test_a_view_a_later_refresh_left_as_built_is_settled(staged):
    """Its record names the finished build its rows are of, and says no refresh failed."""
    from provisa.api import demo_template_prepare as prepare

    tenant, data = staged
    _run(_record_view(tenant, status="stale", materialized_definition_version="sha256:d"))
    _run(prepare.settle_views("url", ["tiny"], data, 0))
