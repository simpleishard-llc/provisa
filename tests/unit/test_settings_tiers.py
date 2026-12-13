# Copyright (c) 2026 Kenneth Stott
# Canary: c8a43d19-6e07-4b52-9f8c-2d5e7a1b0f36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The cache tiers' settings are stored in the control plane (REQ-1913).

``/admin/cache-storage`` used to write the hot-table, warm-table, materialized-view and Redis
settings into the config file of the node that served the save, and to hand the Redis address
back with its password in it. They are operator settings now: stored, validated, resolved in the
one order, and a credential is never returned."""

# Requirements: REQ-1913, REQ-230, REQ-231, REQ-240, REQ-543, REQ-917

from __future__ import annotations

import types

import pytest
import yaml

import provisa.api.app  # noqa: F401 - imported before any test narrows process state
from provisa.api.errors import ApiError
from provisa.api.org_runtime import OrgRegistry
from provisa.core import deployment_settings, settings_registry


@pytest.fixture
def deployment(tmp_path, monkeypatch, control_plane):
    import provisa.api.admin.capabilities as capmod
    from provisa.encryption import runtime

    for s in settings_registry.all_settings():
        if s.env:
            monkeypatch.delenv(s.env, raising=False)
    monkeypatch.delenv(settings_registry.IGNORE_STORED_ENV, raising=False)
    cfg = tmp_path / "provisa.yaml"
    cfg.write_text(yaml.safe_dump({"sources": [], "replication": {"hot_threshold": 150}}))
    monkeypatch.setenv("PROVISA_CONFIG", str(cfg))
    monkeypatch.setattr(settings_registry, "_config", yaml.safe_load(cfg.read_text()))
    monkeypatch.setattr(settings_registry, "_frozen", None)
    monkeypatch.setattr(runtime, "_service", None)
    db = control_plane.platform
    monkeypatch.setattr(deployment_settings, "_held", None)
    monkeypatch.setattr(deployment_settings, "_db", db)
    state = types.SimpleNamespace(
        admin_db=db,
        roles={},
        # A setting's first store in a process applies it to every runtime held (json_forms).
        org_registry=OrgRegistry(),
        federation_engine=types.SimpleNamespace(
            engine=types.SimpleNamespace(default_materialize_store=lambda: None)
        ),
    )
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)
    monkeypatch.setattr(
        capmod, "_resolved_capabilities", lambda identity, state: {"platform_settings", "cross_org"}
    )

    def _request(body: dict | None = None):
        async def _json():
            return body

        return types.SimpleNamespace(
            state=types.SimpleNamespace(identity=types.SimpleNamespace(user_id="alice", roles=[])),
            json=_json,
        )

    yield types.SimpleNamespace(db=db, config=cfg, request=_request)


def test_the_defaults_are_the_config_models(deployment):
    from provisa.core.models import (
        HotTablesConfig,
        MaterializedViewsConfig,
        ProvisaConfig,
        ReplicationConfig,
    )
    from provisa.core.settings_registry import UnknownSetting

    for field in ("auto_threshold", "max_bytes"):
        assert settings_registry.setting(f"hot_tables.{field}").default == (
            HotTablesConfig.model_fields[field].default
        )
    # The warm tier is gone: its promotion settings became replication.hot_* (REQ-826), and its
    # filesystem read-cache settings reached no engine and were removed (REQ-238).
    assert "warm_tables" not in ProvisaConfig.model_fields
    for field in ("fs_cache_enabled", "fs_cache_directories", "fs_cache_max_sizes"):
        with pytest.raises(UnknownSetting):
            settings_registry.setting(f"warm_tables.{field}")
    # REQ-826: when a busy table is replicated. The fixture's config file states the threshold.
    for field in ("hot_interval", "hot_max_rows"):
        assert settings_registry.resolve(f"replication.{field}") == (
            ReplicationConfig.model_fields[field].default,
            "default",
        ), field
    assert settings_registry.resolve("replication.hot_threshold") == (150, "config")
    assert settings_registry.resolve("materialized_views.default_ttl") == (
        MaterializedViewsConfig.model_fields["default_ttl"].default,
        "default",
    )


async def test_saving_stores_the_tier_settings_and_leaves_the_config_file_alone(deployment):
    from provisa.api.admin.settings_router import set_cache_storage

    before = deployment.config.read_text()
    result = await set_cache_storage(
        deployment.request(
            {
                "cache": {"enabled": False, "default_ttl": 45},
                # REQ-1327: not this door's, so not stored by it (the org saves them).
                "hot_tables": {"auto_threshold": 500},
                "replication": {"hot_threshold": 250},
                "materialized_views": {"default_ttl": 900},
            }
        )
    )
    assert result["success"] is True and result["restart_required"] is True
    stored = settings_registry.resolve
    assert stored("cache.enabled") == (False, "stored")
    assert stored("cache.default_ttl") == (45, "stored")
    assert stored("hot_tables.auto_threshold").source == "default"
    assert stored("replication.hot_threshold") == (150, "config")
    assert stored("materialized_views.default_ttl") == (900, "stored")
    assert "replication.hot_threshold" not in result["updated"]
    assert deployment.config.read_text() == before


async def test_a_value_that_cannot_be_used_is_refused_naming_the_field(deployment):
    from provisa.api.admin.settings_router import set_cache_storage

    with pytest.raises(ApiError) as err:
        await set_cache_storage(
            deployment.request(
                {"cache": {"default_ttl": 45}, "materialized_views": {"default_ttl": "many"}}
            )
        )
    assert (err.value.status_code, err.value.params["field"]) == (
        400,
        "materialized_views.default_ttl",
    )
    assert settings_registry.resolve("cache.default_ttl").source == "default"


async def test_the_page_reads_back_what_was_saved(deployment):
    from provisa.api.admin.settings_router import get_cache_storage, set_cache_storage

    first = await get_cache_storage(deployment.request())
    # The response cache is ON unless turned off; the page used to report it off when unset.
    assert first["cache"]["enabled"] is True
    # REQ-1327: hot tables and replication are the org's, read from GET /admin/settings.
    assert "replication" not in first and "hot_tables" not in first
    await set_cache_storage(deployment.request({"materialized_views": {"default_ttl": 120}}))
    after = await get_cache_storage(deployment.request())
    assert after["materialized_views"]["default_ttl"] == 120


async def test_the_redis_address_is_never_returned_with_its_password(deployment):
    from provisa.api.admin.settings_router import get_cache_storage, set_cache_storage

    await set_cache_storage(
        deployment.request({"cache": {"redis_url": "rediss://user:hunter2@cache.example:6380/0"}})
    )
    page = await get_cache_storage(deployment.request())
    assert page["cache"]["redis_url"] == "rediss://user@cache.example:6380/0"
    assert "hunter2" not in repr(page)
    # Saving the page back unchanged posts the address without its password: the stored one stands.
    await set_cache_storage(
        deployment.request({"cache": {"redis_url": page["cache"]["redis_url"]}})
    )
    assert settings_registry.resolve("cache.redis_url") == (
        "rediss://user:hunter2@cache.example:6380/0",
        "stored",
    )
    # A blank address clears the stored one (back to the embedded Redis when nothing else sets it).
    await set_cache_storage(deployment.request({"cache": {"redis_url": ""}}))
    assert settings_registry.resolve("cache.redis_url") == (None, "default")


async def test_the_store_addresses_are_never_returned_with_their_passwords(deployment):
    from provisa.api.admin._config_io import read_config
    from provisa.api.admin.settings_router import get_cache_storage, set_cache_storage

    mat = "postgresql://svc:hunter2@pg.example:5432/mat"
    ops = "postgresql://ops:s3cret@pg.example:5432/ops"
    await set_cache_storage(
        deployment.request({"materialize": {"store_url": mat}, "ops": {"store_url": ops}})
    )
    page = await get_cache_storage(deployment.request())
    assert page["materialize"]["store_url"] == "postgresql://svc@pg.example:5432/mat"
    assert page["ops"]["store_url"] == "postgresql://ops@pg.example:5432/ops"
    assert "hunter2" not in repr(page) and "s3cret" not in repr(page)
    # Saving the page back unchanged keeps the stored credentials.
    await set_cache_storage(
        deployment.request(
            {
                "materialize": {"store_url": page["materialize"]["store_url"]},
                "ops": {"store_url": page["ops"]["store_url"]},
            }
        )
    )
    cfg = read_config()
    assert cfg["materialize_store_url"] == mat
    assert cfg["ops_store_url"] == ops


def test_the_hot_tier_refreshes_on_its_own_interval_else_the_view_ttl(deployment):
    """REQ-231: with no interval of its own the hot tier follows the materialized-view TTL."""
    from provisa.cache import hot_tables

    assert hot_tables.refresh_interval() == 300
    settings_registry.store(deployment.db, {"materialized_views.default_ttl": 120}, updated_by="a")
    assert hot_tables.refresh_interval() == 120
    settings_registry.store(deployment.db, {"hot_tables.refresh_interval": 30}, updated_by="a")
    assert hot_tables.refresh_interval() == 30
    assert hot_tables.max_rows() == settings_registry.value("hot_tables.auto_threshold")
    settings_registry.store(deployment.db, {"hot_tables.max_rows": 50}, updated_by="a")
    assert hot_tables.max_rows() == 50
