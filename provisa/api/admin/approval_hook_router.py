# Copyright (c) 2026 Kenneth Stott
# Canary: 3f0d6c2a-8e41-4b7a-9d15-6a2c0b9e7f34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Admin REST endpoints for the approval hook's remembered approvals (REQ-203).

The time is the operator setting :data:`~provisa.auth.approval_hook.REMEMBER_SETTING`, stored in
the control plane (REQ-1913): a save holds on every worker's next query, with no restart."""

# Requirements: REQ-203, REQ-247, REQ-1913

from fastapi import APIRouter, Request

from provisa.api.admin._config_io import read_config
from provisa.api.admin._platform_guard import require_deployment_settings
from provisa.api.errors import ApiError
from provisa.auth.approval_hook import REMEMBER_ON_S, REMEMBER_SETTING
from provisa.core import settings_registry
from provisa.core.settings_registry import SettingInvalid

router = APIRouter()

_ANONYMOUS = "anonymous"


def _configured() -> bool:
    """Whether an approval hook is configured (``auth.approval_hook``)."""
    return bool((read_config().get("auth") or {}).get("approval_hook"))


@router.get("/admin/approval-hook")
async def get_approval_hook(request: Request):  # REQ-203, REQ-247
    """Whether an approval hook is configured and how long its answers are remembered (0: off)."""
    require_deployment_settings(request)  # REQ-1913: platform administrators, everywhere
    return {
        "configured": _configured(),
        "remember_s": settings_registry.value(REMEMBER_SETTING),
        "remember_on_s": REMEMBER_ON_S,
        "remember_max_s": settings_registry.setting(REMEMBER_SETTING).max,
    }


def _seconds(body: object) -> object:
    """The ``remember_s`` of a body that is a JSON object holding a number, else refused."""
    if not isinstance(body, dict):
        raise ApiError(
            400,
            "settings.approval_hook_remember",
            f"the body is a JSON object with remember_s, not {body!r}",
            field="remember_s",
        )
    seconds = body.get("remember_s")
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        raise ApiError(
            400,
            "settings.approval_hook_remember",
            f"remember_s takes a number of seconds, not {seconds!r}",
            field="remember_s",
        )
    return seconds


@router.put("/admin/approval-hook")
async def set_approval_hook(request: Request):  # REQ-203, REQ-247, REQ-1913
    """Store how long the approval hook's answers are remembered (``remember_s``, 0: off) as the
    operator setting, in the control plane. Every worker's hook reads it at each query."""
    from provisa.api.app import state

    require_deployment_settings(request)  # REQ-1913: platform administrators, everywhere
    try:
        body = await request.json()
    except ValueError as unread:
        raise ApiError(
            400,
            "settings.approval_hook_remember",
            "the body is a JSON object with remember_s, and it is not JSON",
            field="remember_s",
        ) from unread
    values = {REMEMBER_SETTING: _seconds(body)}
    try:
        settings_registry.validate(values)
    except SettingInvalid as refused:
        raise ApiError(
            400, "settings.approval_hook_remember", str(refused), field="remember_s"
        ) from refused
    if not _configured():
        raise ApiError(
            409,
            "settings.approval_hook_not_configured",
            "no approval hook is configured (auth.approval_hook): there are no approvals to remember",
        )
    assert state.admin_db is not None, "the settings store needs the platform control plane"
    identity = getattr(request.state, "identity", None)
    settings_registry.store(
        state.admin_db, values, updated_by=getattr(identity, "user_id", _ANONYMOUS)
    )
    return {"success": True, "remember_s": settings_registry.value(REMEMBER_SETTING)}
