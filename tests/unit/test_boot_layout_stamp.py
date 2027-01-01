# Copyright (c) 2026 Kenneth Stott
# Canary: 8d4f2a61-3c7e-4b95-a1d0-6e9b5f27c813
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The deployment boot lays its org's schema out only when the schema's layout stamp is not this
release's. PUT /admin/config runs the boot again inside a serving process (settings_router's
reload), beside that process's own readers and any other process on the same control plane;
schema.sql's ALTER TABLEs take AccessExclusive locks there, and a reader of
glossary_term_refs JOIN registered_tables (GET /data/sparql/vocabulary) deadlocked with them
(release 522, UI e2e swap lane run 51885721305: saphana's engine swap answered 500 twice). The
org-environment layout was gated on the stamp for the same deadlock (J710); the boot ran schema.sql
every time."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from provisa.audit import query_log
from provisa.audit.query_log import AUDIT_SCHEMA_SQL
from provisa.core import db


@pytest.fixture
def boot(control_plane, tmp_path, monkeypatch):
    """This process's control-plane bring-up (startup_seed._init_control_planes) on a control plane
    laid out as the deployment's, with each schema layout step recorded as it runs."""
    from provisa.api import app as app_mod
    from provisa.api import startup_seed
    from provisa.core import deployment_settings

    monkeypatch.setenv("PROVISA_CONFIG", str(tmp_path / "absent.yaml"))
    monkeypatch.setenv("PLATFORM_DATABASE_URL", control_plane.url)
    monkeypatch.setenv("TENANT_DATABASE_URL", control_plane.url)
    monkeypatch.setenv("ORG_ID", "default")
    monkeypatch.setenv("PROVISA_DATA_DIR", str(tmp_path / "data"))
    for name in (
        "org_id",
        "tenant_engine",
        "model_db",
        "tenant_db",
        "record_db",
        "admin_db",
        "platform_state_db",
    ):
        monkeypatch.setattr(app_mod.state, name, getattr(app_mod.state, name, None), raising=False)
    monkeypatch.setattr(deployment_settings, "_db", None)
    monkeypatch.setattr(deployment_settings, "_held", None)

    ran: list[str] = []
    real_init, real_audit = db.init_schema, query_log.init_audit_schema

    async def _init_schema(*args, **kwargs):
        ran.append("init_schema")
        return await real_init(*args, **kwargs)

    async def _init_audit_schema(*args, **kwargs):
        ran.append("init_audit_schema")
        return await real_audit(*args, **kwargs)

    monkeypatch.setattr(db, "init_schema", _init_schema)
    # Where the boot held its own reference to it (bound at import), it is recorded there too.
    monkeypatch.setattr(startup_seed, "init_schema", _init_schema, raising=False)
    monkeypatch.setattr(query_log, "init_audit_schema", _init_audit_schema)

    def _bring_up() -> None:
        from provisa.core.config_location import config_path_str

        asyncio.run(startup_seed._init_control_planes(config_path_str()))

    yield _bring_up, ran
    _close(app_mod)


def _close(app_mod) -> None:
    """Close what the bring-up opened on the control plane, before the plane is dropped."""
    from provisa.core import model_change

    state = app_mod.state
    if state.admin_db is not None:
        model_change.detach()
        asyncio.run(state.admin_db.close())
    if state.tenant_engine is not None:
        state.tenant_engine.dispose()


def test_a_boot_on_a_schema_laid_out_by_this_release_runs_no_ddl(boot):
    bring_up, ran = boot
    bring_up()  # lays the schema out if the plane's stamp is not this release's, and stamps it
    ran.clear()
    bring_up()  # the reload PUT /admin/config makes, beside a live runtime's readers
    assert ran == []


def test_a_boot_stamps_the_schema_it_lays_out(boot, control_plane):
    from provisa.api import app as app_mod

    bring_up, _ran = boot
    asyncio.run(_drop_stamp(control_plane.org()))
    bring_up()
    schema_sql = (Path(app_mod.__file__).parent.parent / "core" / "schema.sql").read_text()
    stamp = asyncio.run(db.read_layout_digest(control_plane.org(), "org_default"))
    assert stamp == db.layout_digest(schema_sql, AUDIT_SCHEMA_SQL)


async def _drop_stamp(pool) -> None:
    async with pool.acquire() as conn:
        await conn.execute('DELETE FROM "org_default".schema_layout')
