# Copyright (c) 2026 Kenneth Stott
# Canary: 3f0d6c2a-8e41-4b7a-9d15-6a2c0b9e7f34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Admin REST endpoints for the approval hook's remembered approvals (REQ-203)."""

# Requirements: REQ-203, REQ-247

from fastapi import APIRouter, Request

from provisa.api.admin._config_io import config_path, read_config, write_config
from provisa.api.admin._platform_guard import require_deployment_settings
from provisa.api.errors import ApiError
from provisa.auth.approval_hook import REMEMBER_MAX_S, REMEMBER_ON_S, remember_seconds

router = APIRouter()


def _hook_block(cfg: dict) -> dict | None:
    """The ``auth.approval_hook`` block of ``cfg``; None when no hook is configured."""
    return (cfg.get("auth") or {}).get("approval_hook") or None


@router.get("/admin/approval-hook")
async def get_approval_hook(request: Request):  # REQ-203, REQ-247
    """Whether an approval hook is configured and how long its answers are remembered (0: off)."""
    require_deployment_settings(request)  # REQ-1913: platform administrators, everywhere
    block = _hook_block(read_config())
    return {
        "configured": block is not None,
        "remember_s": remember_seconds(block.get("remember_s", 0)) if block else 0.0,
        "remember_on_s": REMEMBER_ON_S,
        "remember_max_s": REMEMBER_MAX_S,
    }


@router.put("/admin/approval-hook")
async def set_approval_hook(request: Request):  # REQ-203, REQ-247
    """Store how long the approval hook's answers are remembered (``remember_s``, 0: off) in the
    configured hook's block. The hook is built with the model, so it holds after a restart."""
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
    if not isinstance(body, dict):
        raise ApiError(
            400,
            "settings.approval_hook_remember",
            f"the body is a JSON object with remember_s, not {body!r}",
            field="remember_s",
        )
    try:
        seconds = remember_seconds(body.get("remember_s"))
    except ValueError as refused:
        raise ApiError(
            400, "settings.approval_hook_remember", str(refused), field="remember_s"
        ) from refused
    path = config_path()
    cfg = read_config()
    block = _hook_block(cfg)
    if block is None:
        raise ApiError(
            409,
            "settings.approval_hook_not_configured",
            "no approval hook is configured (auth.approval_hook): there are no approvals to remember",
        )
    auth = dict(cfg["auth"])
    auth["approval_hook"] = {**block, "remember_s": seconds}
    write_config(path, {**cfg, "auth": auth})
    return {"success": True, "remember_s": seconds, "restart_required": True}
