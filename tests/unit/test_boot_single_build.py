# Copyright (c) 2026 Kenneth Stott
# Canary: 58d2dc37-417f-4d65-8fdf-9e17238103a3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The boot builds the model once, PROVISA_IDP or not.

A boot that auto-configures its identity provider (REQ-1267, REQ-1472) used to build the model,
then write the auth section, then build it all again to pick the auth section up: two full builds,
about 108 s each on a coordinator. The auth section is written to the config before the one build,
so that build is the one that serves it.
"""

# Requirements: REQ-1267, REQ-1472, REQ-1900

from __future__ import annotations

import logging

import pytest
import yaml


async def _boot(provider, tmp_path, monkeypatch, existing=None):
    """Run the once-per-launch boot with every build recorded; returns the builds' views of the
    config file and the accounts seeding calls."""
    import provisa.api.app as app_mod
    import provisa.api.setup_router as setup_mod

    cfg_path = tmp_path / "provisa.yaml"
    if existing is not None:
        cfg_path.write_text(yaml.safe_dump(existing))
    builds: list[dict] = []
    seeded: list[str] = []

    async def _load_and_build(config_path=None, *, apply=True):
        path = config_path or str(cfg_path)
        with open(path) as f:
            builds.append(yaml.safe_load(f) or {})

    async def _noop(*_a, **_k):
        return None

    async def _seed(provider_name, _pool):
        seeded.append(provider_name)

    monkeypatch.setenv("PROVISA_IDP", provider)
    monkeypatch.setattr("provisa.api.admin._config_io.config_path", lambda: cfg_path)
    monkeypatch.setattr(
        "provisa.api.admin._config_io.read_config",
        lambda: yaml.safe_load(cfg_path.read_text()) if cfg_path.exists() else {},
    )
    monkeypatch.setattr(
        "provisa.api.admin._config_io.read_config_for_setup",
        lambda: yaml.safe_load(cfg_path.read_text()) if cfg_path.exists() else {},
    )
    monkeypatch.setattr(app_mod, "config_path_str", lambda: str(cfg_path))
    monkeypatch.setattr(app_mod, "_load_and_build", _load_and_build)
    monkeypatch.setattr(app_mod, "_auto_register_graphql_demo", _noop)
    monkeypatch.setattr(app_mod, "_seed_sandbox_org", _noop)
    monkeypatch.setattr("provisa.core.local_install.set_public_url", lambda _db: None)
    monkeypatch.setattr(setup_mod, "_seed_idp_accounts", _seed)
    monkeypatch.setattr(app_mod.state, "admin_db", object(), raising=False)

    await app_mod._once_per_launch(logging.getLogger("test"))
    return builds, seeded


@pytest.mark.asyncio
async def test_a_boot_that_configures_its_identity_provider_builds_once(tmp_path, monkeypatch):
    builds, seeded = await _boot("basic", tmp_path, monkeypatch)

    assert len(builds) == 1, f"the boot built the model {len(builds)} times"
    # The IdP config takes effect: the one build reads the auth section the boot wrote.
    assert builds[0]["auth"]["provider"] == "basic"
    assert builds[0]["auth"]["jwt_secret"]
    # A fresh configuration seeds its accounts once, after the build has the stores up.
    assert seeded == ["basic"]


@pytest.mark.asyncio
async def test_a_boot_that_reconciles_a_configured_provider_builds_once(tmp_path, monkeypatch):
    """REQ-1472: the reconcile path (a configured provider missing its signing key) also writes the
    config; the one build serves the reconciled section, and no accounts are seeded."""
    existing = {"auth": {"provider": "keycloak", "assignments_source": "provisa"}}

    builds, seeded = await _boot("firebase", tmp_path, monkeypatch, existing=existing)

    assert len(builds) == 1, f"the boot built the model {len(builds)} times"
    assert builds[0]["auth"]["provider"] == "keycloak"
    assert builds[0]["auth"]["jwt_secret"]
    assert seeded == []


@pytest.mark.asyncio
async def test_a_boot_with_a_settled_provider_builds_once_and_writes_nothing(tmp_path, monkeypatch):
    existing = {
        "auth": {"provider": "keycloak", "assignments_source": "provisa", "jwt_secret": "set"}
    }

    builds, seeded = await _boot("firebase", tmp_path, monkeypatch, existing=existing)

    assert len(builds) == 1
    assert builds[0] == existing
    assert seeded == []
