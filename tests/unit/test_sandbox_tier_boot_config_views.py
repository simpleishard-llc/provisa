# Copyright (c) 2026 Kenneth Stott
# Canary: 2db39d27-3e0b-40a1-9d5e-c0787c9801a0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The sandbox tier's boot names why a config view was not registered (REQ-2006, REQ-939).

The sandbox tier (``PROVISA_SANDBOX_TIER=true``, ``PROVISA_ENGINE=duckdb``) builds the
deployment's org from config/provisa-install.yaml at startup. Its schema build registers each
config view's build under its MV target, the store the DuckDB engine attaches. On
cloud.provisa.dev (2026-11-30) the image's extension directory had been staged for an earlier
provisa-duckdb-ext release, so the connection did not know the ``provisa`` repository its patched
postgres extension loads from (ExtensionNotStaged). The registration is a tolerated startup step:
it registered nothing, and the boot stopped at the readable-inputs check with "config view
'dim_pet' (view_sql, materialize: true) was not registered by the schema build", naming no cause.
The check now names the registration's failure."""

# Requirements: REQ-2006, REQ-939

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import insert

from provisa.core.config_loader import read_config_with_includes
from provisa.mv.readable_inputs import config_table_views
from provisa.mv.registry import MVRegistry

_INSTALL = Path(__file__).resolve().parents[2] / "config" / "provisa-install.yaml"


def _install_config() -> dict:
    return read_config_with_includes(_INSTALL)


def _dim_pet(raw: dict) -> dict:
    return next(t for t in raw["tables"] if t.get("table") == "dim_pet")


@pytest.fixture
def install_model(control_plane):
    """The deployment org's store holding dim_pet as the install config's seed writes it."""
    from provisa.core.schema_org import domains, registered_tables, sources

    entry = _dim_pet(_install_config())
    with control_plane.engine().begin() as c:
        c.exec_driver_sql('SET LOCAL search_path TO "org_default"')
        c.execute(insert(domains).values(id=entry["domain_id"], description=""))
        c.execute(insert(sources).values(id=entry["source_id"], type="derived"))
        c.execute(
            insert(registered_tables).values(
                source_id=entry["source_id"],
                domain_id=entry["domain_id"],
                schema_name=entry["schema"],
                table_name=entry["table"],
                view_sql=entry["view_sql"],
                materialize=entry["materialize"],
            )
        )
    return control_plane.org()


@pytest.fixture
def unstaged_duckdb_engine(tmp_path, monkeypatch, control_plane):
    """The sandbox tier's engine on cloud: DuckDB storing its MVs in PostgreSQL, opened on an
    extension directory staged without the ``provisa`` repository's trust anchor."""
    import provisa.api.app  # noqa: F401
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
    from provisa.federation.engine import build_engine

    monkeypatch.setenv("PROVISA_DATA_DIR", str(tmp_path / "data"))
    from provisa.federation.duckdb_extensions import MANIFEST, running_version_platform

    # As an image baked from an earlier provisa-duckdb-ext left it: a manifest naming
    # postgres_scanner, and no trust anchor of the repository the code loads it from.
    stale = tmp_path / "duckdb-ext"
    raw_version, platform = running_version_platform()
    (stale / raw_version / platform).mkdir(parents=True)
    (stale / raw_version / platform / MANIFEST).write_text(
        json.dumps(
            {
                "duckdb": raw_version,
                "platform": platform,
                "release": "0.3.0",
                "extensions": ["postgres_scanner"],
            }
        )
    )
    monkeypatch.setenv("PROVISA_DUCKDB_EXT_DIR", str(stale))
    engine = build_engine("duckdb")
    engine.backend._runtime = DuckDBFederationRuntime(materialize_dsn=control_plane.url)
    yield engine
    engine.backend.close(None)


@pytest.mark.asyncio
async def test_the_boot_names_why_the_install_configs_dim_pet_was_not_registered(
    install_model, unstaged_duckdb_engine, monkeypatch
):
    import provisa.api.app as appmod
    from provisa.api import app_rebuild
    from provisa.core.engine_memory import ExtensionNotStaged

    # No registered source to attach: the store's attach alone is what fails.
    walk_state = SimpleNamespace(org_id="default", config=None)
    state = appmod.state
    monkeypatch.setattr(state, "mv_registry", MVRegistry(), raising=False)
    monkeypatch.setattr(state, "view_sql_map", {}, raising=False)
    monkeypatch.setattr(state, "bitemporal_view_reads", {}, raising=False)
    monkeypatch.setattr(state, "stored_view_reads", set(), raising=False)
    monkeypatch.setattr(state, "view_registration_failure", None, raising=False)
    backend = unstaged_duckdb_engine.backend
    monkeypatch.setattr(
        state,
        "federation_engine",
        SimpleNamespace(
            materialize_store_target=lambda org: backend.materialize_store_target(walk_state, org),
            engine=unstaged_duckdb_engine,
        ),
        raising=False,
    )

    async with install_model.acquire() as conn:
        await app_rebuild._register_user_views_in_state(conn, None, [], [])

    # The boot's readable-inputs check (app._load_and_build) reads the config's table views.
    with pytest.raises(RuntimeError) as raised:
        config_table_views(state, {"tables": [_dim_pet(_install_config())]})
    message = str(raised.value)
    assert message.startswith(
        "config view 'dim_pet' (view_sql, materialize: true) was not registered by the schema "
        "build: its view registration failed: DuckDB extension 'postgres' loads from the "
        "'provisa' repository"
    )
    assert isinstance(raised.value.__cause__, ExtensionNotStaged)


@pytest.mark.asyncio
async def test_a_build_whose_registration_ran_holds_no_failure(install_model, monkeypatch):
    """A registration that ran leaves no failure behind for the check to name."""
    import provisa.api.app as appmod
    from provisa.api import app_rebuild

    state = appmod.state
    monkeypatch.setattr(state, "mv_registry", MVRegistry(), raising=False)
    monkeypatch.setattr(state, "view_sql_map", {}, raising=False)
    monkeypatch.setattr(state, "bitemporal_view_reads", {}, raising=False)
    monkeypatch.setattr(state, "stored_view_reads", set(), raising=False)
    monkeypatch.setattr(state, "view_registration_failure", RuntimeError("earlier"), raising=False)
    monkeypatch.setattr(
        state,
        "federation_engine",
        SimpleNamespace(
            materialize_store_target=lambda org: ("mat_store", "org_default_mv_cache"),
            engine=SimpleNamespace(catalog_qualified=True),
        ),
        raising=False,
    )
    async with install_model.acquire() as conn:
        await app_rebuild._register_user_views_in_state(conn, None, [], [])

    assert state.view_registration_failure is None
    views = config_table_views(state, {"tables": [_dim_pet(_install_config())]})
    assert [mv.id for mv in views] == ["view-views.dim_pet"]
