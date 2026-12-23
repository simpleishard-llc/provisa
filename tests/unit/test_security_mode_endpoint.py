# Copyright (c) 2026 Kenneth Stott
# Canary: 9d2e6a40-7b13-4c85-a0f9-3e8b5d71c264
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The security posture is a deployment setting, and its endpoint is gated like one (REQ-1913).

``/admin/security`` reads and sets ``security.mode`` — standard, or high, where data endpoints
refuse every client that cannot decrypt results itself. It carried no authorization check: any
signed-in caller could read it and change it. It is the platform administrator's, the mode is
stored in the control plane, and the anonymous caller of a deployment with no auth provider cannot
change it."""

# Requirements: REQ-1913, REQ-693, REQ-1337, REQ-2410

from __future__ import annotations

import types

import pytest

import provisa.api.app  # noqa: F401 - imported before any test narrows process state
from provisa.api.admin import security_router
from provisa.api.errors import ApiError
from provisa.core import deployment_settings, settings_registry
from tests.role_state import RoleState


@pytest.fixture
def caller(tmp_path, monkeypatch, control_plane):
    import provisa.api.admin.capabilities as capmod

    monkeypatch.delenv("PROVISA_SECURITY_MODE", raising=False)
    monkeypatch.delenv(settings_registry.IGNORE_STORED_ENV, raising=False)
    cfg = tmp_path / "provisa.yaml"
    cfg.write_text("sources: []\n")
    monkeypatch.setenv("PROVISA_CONFIG", str(cfg))
    monkeypatch.setattr(settings_registry, "_config", {})
    monkeypatch.setattr(settings_registry, "_frozen", None)
    db = control_plane.platform
    monkeypatch.setattr(deployment_settings, "_held", None)
    monkeypatch.setattr(deployment_settings, "_db", db)
    for name in ("PROVISA_AUDIT_FAILURE_LEVEL", "PROVISA_AUDIT_QUERY_LOG"):
        monkeypatch.delenv(name, raising=False)
    model_db = control_plane.org()  # the administrative trail is the deployment org's (REQ-2410)
    state = RoleState(admin_db=db, roles={}, platform_model_db=model_db, org_id="default")
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)
    caps: set[str] = set()
    monkeypatch.setattr(capmod, "_resolved_capabilities", lambda identity, state: caps)

    def _as(*rights: str, body: dict | None = None, user: str = "alice"):
        caps.clear()
        caps.update(rights)

        async def _json():
            return body

        return types.SimpleNamespace(
            state=types.SimpleNamespace(identity=types.SimpleNamespace(user_id=user, roles=[])),
            json=_json,
        )

    yield types.SimpleNamespace(as_=_as, config=cfg, db=db, model_db=model_db)


PLATFORM_ADMIN = ("platform_settings", "cross_org")


@pytest.mark.parametrize(
    "rights",
    [("query_development",), ("org_settings",), ("platform_settings", "org_settings")],
    ids=["analyst", "multitenant-org-admin", "single-tenant-org-admin"],
)
async def test_only_a_platform_administrator_changes_the_security_mode(caller, rights):
    with pytest.raises(ApiError) as err:
        await security_router.set_security(caller.as_(*rights, body={"mode": "high"}))
    assert (err.value.status_code, err.value.code) == (403, "platform.control_plane_role_required")
    assert settings_registry.resolve("security.mode") == ("standard", "default")


async def test_only_a_platform_administrator_reads_the_security_mode(caller):
    with pytest.raises(ApiError) as err:
        await security_router.get_security(caller.as_("query_development"))
    assert err.value.status_code == 403
    assert (await security_router.get_security(caller.as_(*PLATFORM_ADMIN)))["mode"] == "standard"


async def test_the_mode_is_stored_in_the_control_plane(caller):
    before = caller.config.read_text()
    result = await security_router.set_security(caller.as_(*PLATFORM_ADMIN, body={"mode": "high"}))
    assert result == {"success": True, "restart_required": True}
    assert settings_registry.resolve("security.mode") == ("high", "stored")
    assert (await security_router.get_security(caller.as_(*PLATFORM_ADMIN)))["mode"] == "high"
    assert caller.config.read_text() == before


async def test_an_unknown_mode_is_refused(caller):
    with pytest.raises(ApiError) as err:
        await security_router.set_security(caller.as_(*PLATFORM_ADMIN, body={"mode": "paranoid"}))
    assert (err.value.status_code, err.value.code) == (400, "security.unknown_mode")


async def test_the_anonymous_caller_reads_but_cannot_change_the_mode(caller):
    """No auth provider: the anonymous caller is admitted to the admin pages, and a guarded
    setting — one that can cut clients off — is still not its to change."""
    anonymous = caller.as_(user="anonymous", body={"mode": "high"})
    assert (await security_router.get_security(anonymous))["mode"] == "standard"
    with pytest.raises(ApiError) as err:
        await security_router.set_security(anonymous)
    assert (err.value.status_code, err.value.code) == (403, "settings.auth_required")
    assert err.value.params == {"field": "security.mode", "reason": "auth_required"}


# -- the mode and the audit failure level (REQ-2410) ------------------------------------------------


def _trail(db) -> list[tuple]:
    from sqlalchemy import select

    from provisa.core.schema_org import admin_audit_log as log

    with db.engine.connect() as conn:
        return [tuple(r) for r in conn.execute(select(log.c.action, log.c.actor_id, log.c.detail))]


@pytest.mark.parametrize(
    ("stored", "reason", "other"),
    [
        ({"audit.failure_level": "best_effort"}, "high_security_audit", "audit.failure_level"),
        ({"audit.query_log": False}, "audit_log_off", "audit.query_log"),
    ],
)
async def test_a_mode_the_next_start_would_stop_on_is_refused(caller, stored, reason, other):
    settings_registry.store(caller.db, stored, updated_by="grace")
    with pytest.raises(ApiError) as err:
        await security_router.set_security(caller.as_(*PLATFORM_ADMIN, body={"mode": "high"}))
    assert err.value.params["reason"] == reason
    assert {err.value.params["field"], err.value.params["other"]} == {"security.mode", other}
    assert settings_registry.resolve("security.mode") == ("standard", "default")
    assert _trail(caller.model_db) == []
    settings_registry.freeze()  # the next start


async def test_the_level_the_mode_changes_is_in_the_administrative_trail(caller):
    for mode, was, now in (
        ("high", "best_effort", "guaranteed"),
        ("standard", "guaranteed", "best_effort"),
    ):
        await security_router.set_security(caller.as_(*PLATFORM_ADMIN, body={"mode": mode}))
        assert _trail(caller.model_db)[-1] == (
            "audit_failure_level_changed",
            "alice",
            {"from": was, "to": now, "by": "security.mode"},
        )
    await security_router.set_security(caller.as_(*PLATFORM_ADMIN, body={"mode": "standard"}))
    assert len(_trail(caller.model_db)) == 2  # nothing changed


async def test_a_mode_that_changes_no_level_leaves_no_entry(caller):
    settings_registry.store(caller.db, {"audit.failure_level": "guaranteed"}, updated_by="grace")
    await security_router.set_security(caller.as_(*PLATFORM_ADMIN, body={"mode": "high"}))
    assert _trail(caller.model_db) == []
