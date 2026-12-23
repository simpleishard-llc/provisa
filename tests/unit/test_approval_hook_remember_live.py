# Copyright (c) 2026 Kenneth Stott
# Canary: 5c3a8e71-2f94-4d06-b1e7-9a4c0d6f8b23
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How long the approval hook's answers are remembered is an operator setting in the control plane
(REQ-203, REQ-1913): a change saved through the settings API holds on the next query, on the hook
already running, with no restart and no config upload."""

# Requirements: REQ-203, REQ-1913

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from provisa.api.admin.approval_hook_router import router
from provisa.auth.approval_hook import create_hook, load_approval_hook_config
from provisa.core import deployment_settings, settings_registry
from tests.role_state import RoleState
from tests.unit.test_approval_hook_connection import _Service
from tests.unit.test_approval_hook_remembered import _ask

REMEMBER_SETTING = "auth.approval_hook.remember_s"


@pytest.fixture
def stored_settings(monkeypatch, control_plane):
    """The settings store of a control plane of this test's own, the config naming no time."""
    monkeypatch.setattr(settings_registry, "_config", {})
    monkeypatch.setattr(settings_registry, "_frozen", None)
    monkeypatch.setattr(settings_registry, "_appliers", [])
    monkeypatch.delenv("PROVISA_APPROVAL_HOOK_REMEMBER_S", raising=False)
    monkeypatch.delenv(settings_registry.IGNORE_STORED_ENV, raising=False)
    db = control_plane.platform
    monkeypatch.setattr(deployment_settings, "_held", None)
    monkeypatch.setattr(deployment_settings, "_db", db)
    monkeypatch.setattr("provisa.api.app.state", RoleState(admin_db=db, roles={}), raising=False)
    return db


@pytest.fixture
def service():
    served = _Service(False)
    yield served
    served.remove()


@pytest.fixture
def client(tmp_path: Path, service, stored_settings):
    path = tmp_path / "provisa.yaml"
    hook = {**service.where, "timeout_ms": 5000}
    path.write_text(yaml.safe_dump({"sources": [], "auth": {"approval_hook": hook}}))
    app = FastAPI()
    app.include_router(router)
    with patch.dict(os.environ, {"PROVISA_CONFIG": str(path)}):
        yield TestClient(app), path


def test_a_saved_time_holds_on_the_next_query_with_no_restart(client, service):
    api, path = client
    block = yaml.safe_load(path.read_text())["auth"]["approval_hook"]
    config = load_approval_hook_config(block)
    assert config is not None
    hook = create_hook(config)  # the hook already running: it is not built again
    _ask(hook), _ask(hook)
    assert len(service.asked) == 2  # off: every query is asked

    saved = api.put("/admin/approval-hook", json={"remember_s": 5})
    assert saved.status_code == 200
    assert saved.json() == {"success": True, "remember_s": 5}
    assert settings_registry.resolve(REMEMBER_SETTING) == (5, "stored")
    assert yaml.safe_load(path.read_text())["auth"]["approval_hook"] == block  # not the file

    first, second = _ask(hook), _ask(hook)
    assert (first.remembered, second.remembered) == (False, True)
    assert len(service.asked) == 3

    api.put("/admin/approval-hook", json={"remember_s": 0})
    assert not _ask(hook).remembered
    assert len(service.asked) == 4


def test_a_changed_time_drops_what_was_remembered(client, service):
    api, path = client
    config = load_approval_hook_config(yaml.safe_load(path.read_text())["auth"]["approval_hook"])
    assert config is not None
    hook = create_hook(config)
    api.put("/admin/approval-hook", json={"remember_s": 5})
    _ask(hook)
    assert _ask(hook).remembered
    api.put("/admin/approval-hook", json={"remember_s": 4})
    assert not _ask(hook).remembered  # held under the old time: asked again
    assert _ask(hook).remembered
    assert len(service.asked) == 2


def test_the_page_reads_the_stored_time(client):
    api, path = client
    before = path.read_text()
    assert api.get("/admin/approval-hook").json()["remember_s"] == 0
    api.put("/admin/approval-hook", json={"remember_s": 7})
    assert settings_registry.resolve(REMEMBER_SETTING).source == "stored"
    assert path.read_text() == before
    assert api.get("/admin/approval-hook").json() == {
        "configured": True,
        "remember_s": 7,
        "remember_on_s": 5,
        "remember_max_s": 60,
    }


async def test_a_time_saved_on_the_settings_page_holds_on_the_next_query(
    client, service, monkeypatch
):
    """The settings catalog (PUT /admin/settings/catalog) stores the same setting: the running
    hook remembers from the next query, and the approval hook page reads it."""
    import types

    import provisa.api.admin.capabilities as capmod
    from provisa.api.admin import settings_catalog_router as catalog

    api, path = client
    config = load_approval_hook_config(yaml.safe_load(path.read_text())["auth"]["approval_hook"])
    assert config is not None
    hook = create_hook(config)
    _ask(hook)
    assert not _ask(hook).remembered

    rights = {"platform_settings", "cross_org"}
    monkeypatch.setattr(capmod, "_resolved_capabilities", lambda identity, state: rights)

    async def _json():
        return {"values": {REMEMBER_SETTING: 5}, "confirm": []}

    request = types.SimpleNamespace(
        state=types.SimpleNamespace(identity=types.SimpleNamespace(user_id="alice", roles=[])),
        json=_json,
    )
    saved = await catalog.put_catalog(request)  # type: ignore[arg-type]
    assert saved == {"updated": [REMEMBER_SETTING], "pending_restart": []}

    _ask(hook)
    assert _ask(hook).remembered
    assert len(service.asked) == 3
    assert api.get("/admin/approval-hook").json()["remember_s"] == 5


def test_the_time_is_listed_with_the_other_security_settings():
    s = settings_registry.setting(REMEMBER_SETTING)
    assert (s.card, s.effect, s.config_path) == (
        "security",
        "live",
        ("auth", "approval_hook", "remember_s"),
    )
