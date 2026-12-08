# Copyright (c) 2026 Kenneth Stott
# Canary: 3bca53ef-b98a-45ff-b55d-670a99ccf448
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The root org's registry view leaves out the sandbox tier's orgs (REQ-1301, amended 2026-12-08).

Demo templates and visitor sandboxes come and go by the minute. The view named each one's schema,
so every open and every reap rebuilt it under the one lock every org's schema drop takes: a reap's
DROP SCHEMA ... CASCADE ran inside the rebuild's transaction, and opens queued behind reaps. The view
now never names a sandbox-tier org, so opening one does not rebuild it, and a reap drops the
sandbox's schema with the view left as it is."""

# Requirements: REQ-1301

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import text

from provisa.core.db import init_schema
from provisa.core.org_registry_view import VIEW_NAME, build_view_sql, refresh_org_registry_view
from provisa.transpiler.metadata_settings import CLIENT_ROLE
from tests.pg_control_plane import SCHEMA_SQL

_ROOT_SCHEMA = "org_default"
_ORDINARY = "r1301acme"
_SANDBOX = "sbx0123456789ab"
_TEMPLATE = "sbxtplfiles"


def test_the_view_sql_leaves_out_every_sandbox_tier_org():
    sql = build_view_sql(root_schema="org_root", admin_schema="public", org_schemas={})
    assert "WHERE o.id NOT LIKE 'sbx%'" in sql


def _prepare(plane) -> None:
    """Root, an ordinary org, a visitor sandbox and a demo template, each with its schema, and what
    registering the view needs: the provisa-admin source and the meta domain in the root, the
    client role it is granted to."""
    for org_id in (_ORDINARY, _SANDBOX, _TEMPLATE):
        asyncio.run(init_schema(plane.org(org_id), SCHEMA_SQL, org_id=org_id))
    with plane.engine().begin() as conn:
        for org_id in (_ORDINARY, _SANDBOX, _TEMPLATE):
            conn.execute(text("INSERT INTO orgs (id, name) VALUES (:i, :i)"), {"i": org_id})
        conn.execute(
            text(
                f"INSERT INTO {_ROOT_SCHEMA}.sources (id, type) VALUES ('provisa-admin', 'postgres')"
                " ON CONFLICT DO NOTHING"
            )
        )
        conn.execute(
            text(f"INSERT INTO {_ROOT_SCHEMA}.domains (id) VALUES ('meta') ON CONFLICT DO NOTHING")
        )
        conn.execute(
            text(
                f"DO $$ BEGIN CREATE ROLE {CLIENT_ROLE} NOLOGIN NOINHERIT; "
                "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
            )
        )


def _definition(plane) -> str:
    with plane.engine().begin() as conn:
        return conn.execute(
            text("SELECT pg_get_viewdef(:v)"), {"v": f"{_ROOT_SCHEMA}.{VIEW_NAME}"}
        ).scalar_one()


def _org_ids_in_view(plane) -> set[str]:
    with plane.engine().begin() as conn:
        rows = conn.execute(text(f"SELECT org_id FROM {_ROOT_SCHEMA}.{VIEW_NAME}")).fetchall()
    return {r[0] for r in rows}


def test_a_sandbox_tier_org_is_neither_named_nor_listed_by_the_view(control_plane):
    _prepare(control_plane)
    asyncio.run(
        refresh_org_registry_view(
            model_db=control_plane.org("default"), admin_db=control_plane.platform
        )
    )

    definition = _definition(control_plane)
    assert f"org_{_ORDINARY}" in definition
    assert f"org_{_SANDBOX}" not in definition
    assert f"org_{_TEMPLATE}" not in definition
    listed = _org_ids_in_view(control_plane)
    assert _ORDINARY in listed
    assert _SANDBOX not in listed and _TEMPLATE not in listed


def test_a_sandbox_opened_after_the_rebuild_is_not_listed_either(control_plane):
    """An open no longer rebuilds the view, so its org row alone must not surface in it."""
    _prepare(control_plane)
    asyncio.run(
        refresh_org_registry_view(
            model_db=control_plane.org("default"), admin_db=control_plane.platform
        )
    )
    later = "sbxfedcba987654"
    with control_plane.engine().begin() as conn:
        conn.execute(text("INSERT INTO orgs (id, name) VALUES (:i, :i)"), {"i": later})

    assert later not in _org_ids_in_view(control_plane)


def _schema_exists(plane, schema: str) -> bool:
    with plane.engine().begin() as conn:
        return (
            conn.execute(text("SELECT to_regnamespace(:s)"), {"s": schema}).scalar_one() is not None
        )


def _destroy_without_region_stores(monkeypatch, plane) -> list[str | None]:
    """destroy_org wired to the test's planes; each registry-view rebuild it asks for, by the org
    it drops."""
    from provisa.api import app
    from provisa.api.admin import orgs_router
    from provisa.core import env_store, region_purge
    from provisa.federation import pgwire_replica
    from provisa.scheduler import jobs

    model_db, admin_db = plane.org("default"), plane.platform
    monkeypatch.setattr(app.state, "admin_db", admin_db, raising=False)
    monkeypatch.setattr(app.state, "model_db", model_db, raising=False)
    monkeypatch.setattr(orgs_router, "_pool", lambda: model_db)
    monkeypatch.setattr(orgs_router, "_redis_url", lambda: None)

    async def _envs(pool, org_id):
        return [{"name": "prod"}]

    async def _no_region_stores(*args, **kwargs):
        return None

    monkeypatch.setattr(env_store, "list_envs", _envs)
    monkeypatch.setattr(region_purge, "purge_org_regions", _no_region_stores)
    monkeypatch.setattr(jobs, "unschedule_org", lambda scheduler, org_id: None)
    monkeypatch.setattr(app.state.org_registry, "invalidate_org", lambda org_id: None)
    monkeypatch.setattr(pgwire_replica, "_ENDPOINTS", {})

    rebuilt: list[str | None] = []
    refresh = orgs_router._refresh_root_registry_view

    async def _recording(*, dropping: str | None = None) -> None:
        rebuilt.append(dropping)
        await refresh(dropping=dropping)

    monkeypatch.setattr(orgs_router, "_refresh_root_registry_view", _recording)
    return rebuilt


def test_reaping_a_sandbox_drops_its_schema_and_does_not_rebuild_the_view(
    control_plane, monkeypatch
):
    from provisa.api.admin import orgs_router

    _prepare(control_plane)
    rebuilt = _destroy_without_region_stores(monkeypatch, control_plane)
    asyncio.run(orgs_router._refresh_root_registry_view())
    rebuilt.clear()
    before = _definition(control_plane)

    asyncio.run(orgs_router.destroy_org(_SANDBOX))

    assert rebuilt == []
    assert not _schema_exists(control_plane, f"org_{_SANDBOX}")
    assert _definition(control_plane) == before
    assert _ORDINARY in _org_ids_in_view(control_plane)


def test_deleting_an_ordinary_org_still_rebuilds_the_view_without_it(control_plane, monkeypatch):
    from provisa.api.admin import orgs_router

    _prepare(control_plane)
    rebuilt = _destroy_without_region_stores(monkeypatch, control_plane)
    asyncio.run(orgs_router._refresh_root_registry_view())
    rebuilt.clear()

    asyncio.run(orgs_router.destroy_org(_ORDINARY))

    assert rebuilt == [_ORDINARY]
    assert not _schema_exists(control_plane, f"org_{_ORDINARY}")
    assert f"org_{_ORDINARY}" not in _definition(control_plane)


class _Conn:
    async def execute_core(self, stmt):
        return None

    @asynccontextmanager
    async def transaction(self):
        yield


class _Db:
    @asynccontextmanager
    async def acquire(self):
        yield _Conn()


def test_opening_a_sandbox_does_not_rebuild_the_view(monkeypatch):
    from provisa.api import app, demo_sandbox, demo_templates, effective_rows
    from provisa.api.admin import orgs_router
    from provisa.core import org_membership

    rebuilt: list[str | None] = []

    async def _refresh(*, dropping: str | None = None) -> None:
        rebuilt.append(dropping)

    async def _rebuild(org_id, build):
        return SimpleNamespace(model_db=_Db())

    async def _nothing(*args, **kwargs):
        return None

    monkeypatch.setattr(orgs_router, "_refresh_root_registry_view", _refresh)
    monkeypatch.setattr(orgs_router, "_admin_pool", lambda: _Db())
    monkeypatch.setattr(app.state, "org_registry", SimpleNamespace(rebuild=_rebuild))
    monkeypatch.setattr(org_membership, "record_membership", _nothing)
    monkeypatch.setattr(org_membership, "grant_org_roles", _nothing)
    monkeypatch.setattr(demo_templates, "demo_roles", lambda template_org: [])
    monkeypatch.setattr(effective_rows, "record_people", _nothing)
    monkeypatch.setattr(demo_sandbox, "_record", _nothing)
    monkeypatch.setattr(demo_sandbox, "_environments", _nothing)
    demo = demo_templates.PublishedDemo(name="files", title="Files", directory=Path("/nonexistent"))

    asyncio.run(
        demo_sandbox._finish(
            demo, _SANDBOX, "someone", demo_sandbox.NAMED, carried=[], rows_copied=True
        )
    )

    assert rebuilt == []
