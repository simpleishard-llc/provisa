# Copyright (c) 2026 Kenneth Stott
# Canary: f4573ebe-1215-4c67-bef5-a44bdbccae3e
#
# This source code is licensed under the Business Source License 1.1
"""What the Sources form asks about a Logs source (REQ-1996): the formats it may name, and what
its files hold before it is saved -- the files its glob matches, the columns its format gives,
the first rows. Refused by name where the files may not be read (``provisa.logs.roots``)."""

# Requirements: REQ-1996
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel

from provisa.api.admin.capabilities import require_capability_request
from provisa.api.errors import ApiError
from provisa.logparse import catalog
from provisa.logs import preview as logs_preview
from provisa.logs import settings as logs_settings
from provisa.logs.presets import preset_catalog
from provisa.logs.roots import LogPathRefused

router = APIRouter(prefix="/admin/logs", tags=["admin", "sources"])

#: How many rows a preview shows.
PREVIEW_ROWS = 20


class PreviewBody(BaseModel):
    #: One log's settings, as its source's mapping states them.
    mapping: dict[str, Any]


@router.get("/formats")
async def formats(request: Request) -> dict:
    require_capability_request(request, "source_registration")
    return {"formats": catalog(), "presets": preset_catalog()}


@router.post("/preview")
async def preview(request: Request, body: PreviewBody) -> dict:
    require_capability_request(request, "source_registration")
    try:
        settings = logs_settings.parse(body.mapping)
    except logs_settings.InvalidLogsSource as invalid:
        raise ApiError(400, "logs.invalid", str(invalid), None, error=str(invalid)) from None
    from provisa.core.secrets_store import bound_to_request_org

    async with bound_to_request_org():
        if settings.via is not None:
            return await _via_preview(settings)
        try:
            return await asyncio.to_thread(logs_preview.preview, settings, PREVIEW_ROWS)
        except logs_settings.InvalidLogsSource as invalid:
            raise ApiError(400, "logs.invalid", str(invalid), None, error=str(invalid)) from None
        except LogPathRefused as refused:
            raise ApiError(
                403, "logs.path_refused", str(refused), None, reason=str(refused)
            ) from None


async def _via_preview(settings: logs_settings.LogsSettings) -> dict:
    """The columns and the first rows of a log a registered source keeps (REQ-2451)."""
    from provisa.api.app import state
    from provisa.federation.registry_view import registered_sources
    from provisa.logs.via import LogUnreadable, ViaLog

    holder = next((s for s in await registered_sources(state) if s.id == settings.via), None)
    if holder is None:
        reason = f"no source {settings.via} is registered to read it via"
        raise ApiError(400, "logs.invalid", reason, None, error=reason)
    try:
        rows = await ViaLog(state, settings.preset or "", holder, settings).sample(PREVIEW_ROWS)
    except LogUnreadable as unreadable:
        reason = str(unreadable)
        raise ApiError(400, "logs.invalid", reason, None, error=reason) from None
    return logs_preview.answer([], logs_preview.columns(settings), rows)
