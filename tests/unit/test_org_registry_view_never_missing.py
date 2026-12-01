# Copyright (c) 2026 Kenneth Stott
# Canary: f49e5fe4-32f1-4842-97d6-c315183f36af
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The root org's registry view is never missing to another session (REQ-1301, REQ-2006).

Every process of the sandbox tier (process-per-sandbox: a template's, each sandbox's) boots whole:
it rebuilds the view and then reads every provisa-admin table's keys back on a connection of its
own (startup_seed._resolve_pk_from_sources), the view among them. On cloud, after the sandbox
schemas were reset and the tier restarted, sandbox processes failed at boot and the vulnerabilities
demo's open answered 500 with "provisa-admin table org_default.org_registry is registered but has
no relation 'org_registry' to read its keys from": the view had been taken away under that read,

- by a peer's rebuild, whose DROP VIEW and CREATE VIEW each committed on their own, and
- by a reap, whose DROP SCHEMA ... CASCADE of the reaped org took the view with it, rebuilt only
  after the org's other teardown.

Each test holds the writer just after the statement that takes the view away and reads the view
from another session, as a peer process does, on the test's own PostgreSQL."""

# Requirements: REQ-1301, REQ-2006

from __future__ import annotations

import asyncio
import threading

import pytest
from sqlalchemy import text

from provisa.core import database as core_database
from provisa.core.db import init_schema
from provisa.core.org_registry_view import VIEW_NAME, refresh_org_registry_view
from provisa.transpiler.metadata_settings import CLIENT_ROLE
from tests.pg_control_plane import SCHEMA_SQL

_ROOT_SCHEMA = "org_default"
_GONE = "r2006gone"
_READ_LIMIT_S = 20.0


def _prepare(plane) -> None:
    """Org ``default`` (the root) and org ``_GONE``, each laid out, and what registering the view
    needs: the provisa-admin source and the meta domain in the root, the client role it is granted
    to."""
    asyncio.run(init_schema(plane.org(_GONE), SCHEMA_SQL, org_id=_GONE))
    with plane.engine().begin() as conn:
        conn.execute(text("INSERT INTO orgs (id, name) VALUES (:i, 'Gone')"), {"i": _GONE})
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


def _read_from_a_peer(plane) -> str:
    """The view's columns read as a peer process's key read reads them (reflect_columns_many, on a
    connection of its own): ``found``, ``missing``, or ``blocked`` past the limit."""
    seen: list[str] = []

    def _read() -> None:
        async def _reflect() -> dict:
            async with plane.org("default").acquire() as conn:
                return await conn.reflect_columns_many([VIEW_NAME], schema=_ROOT_SCHEMA)

        seen.append("found" if VIEW_NAME in asyncio.run(_reflect()) else "missing")

    reader = threading.Thread(target=_read)
    reader.start()
    reader.join(timeout=_READ_LIMIT_S)
    return seen[0] if seen else "blocked"


def _hold_after(monkeypatch, plane, statement: str) -> list[str]:
    """Read the view from a peer once, right after this thread's first ``statement`` (a prefix)
    has run; what the peer saw."""
    seen: list[str] = []
    writer = threading.get_ident()
    execute = core_database.Connection.execute

    async def _execute(self, sql, *args, **kwargs):
        result = await execute(self, sql, *args, **kwargs)
        if not seen and threading.get_ident() == writer and str(sql).startswith(statement):
            seen.append(_read_from_a_peer(plane))
        return result

    monkeypatch.setattr(core_database.Connection, "execute", _execute)
    return seen


def _view_names_gone(plane) -> bool:
    with plane.engine().begin() as conn:
        definition = conn.execute(
            text("SELECT pg_get_viewdef(:v)"), {"v": f"{_ROOT_SCHEMA}.{VIEW_NAME}"}
        ).scalar_one()
    return f"org_{_GONE}" in definition


def test_a_peer_never_finds_the_view_missing_while_it_is_rebuilt(control_plane, monkeypatch):
    _prepare(control_plane)
    model_db, admin_db = control_plane.org("default"), control_plane.platform
    asyncio.run(refresh_org_registry_view(model_db=model_db, admin_db=admin_db))

    seen = _hold_after(monkeypatch, control_plane, f"DROP VIEW IF EXISTS {_ROOT_SCHEMA}.")
    asyncio.run(refresh_org_registry_view(model_db=model_db, admin_db=admin_db))

    assert seen == ["found"]


def test_a_peer_never_finds_the_view_missing_while_an_org_is_destroyed(control_plane, monkeypatch):
    """destroy_org (a reap, a delete): the org's schema goes, and the view that named it is made
    again without it, with no moment between in which another session finds no view."""
    from provisa.api import app
    from provisa.api.admin import orgs_router
    from provisa.core import env_store, region_purge
    from provisa.federation import pgwire_replica
    from provisa.scheduler import jobs

    _prepare(control_plane)
    model_db, admin_db = control_plane.org("default"), control_plane.platform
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
    asyncio.run(orgs_router._refresh_root_registry_view())
    assert _view_names_gone(control_plane)

    seen = _hold_after(monkeypatch, control_plane, f"DROP SCHEMA IF EXISTS org_{_GONE} ")
    asyncio.run(orgs_router.destroy_org(_GONE))

    assert seen == ["found"]
    assert _read_from_a_peer(control_plane) == "found"
    assert not _view_names_gone(control_plane)


@pytest.mark.parametrize("dropping", ["", "x; DROP TABLE orgs", "a-b"])
def test_an_org_id_that_is_no_org_id_is_refused_before_anything_is_dropped(control_plane, dropping):
    with pytest.raises(ValueError):
        asyncio.run(
            refresh_org_registry_view(
                model_db=control_plane.org("default"),
                admin_db=control_plane.platform,
                dropping=dropping,
            )
        )
