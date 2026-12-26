# Copyright (c) 2026 Kenneth Stott
# Canary: 2e8c5b71-4f9a-4d16-b3e0-a7c4d1f86b25
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Admin Dashboard's Use cards (REQ-2428 (4)).

How the acting org is used over the period the dashboard's switch chose, and the period before
it: read from the org's own query audit rows (:mod:`provisa.audit.usage_summary`), gated on the
``observability`` right. While the query audit log is off it records no statements, so the read
is refused as having no data rather than answered empty (REQ-596, as the ops reports are).
"""

# Requirements: REQ-2428

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Request

from provisa.api.admin.capabilities import require_capability_request
from provisa.api.errors import ApiError
from provisa.audit.level import query_log_on
from provisa.audit.pipeline import QUERY_LOG_SETTING, AuditLogOff
from provisa.audit.usage_summary import PERIOD_HOURS
from provisa.audit.usage_summary import read_usage as _read_usage
from provisa.core.request_context import require_current_org
from provisa.security.rights import Capability

router = APIRouter()

_REPORT = "admin dashboard use"


def _record_pool():
    """The acting org's record in this region — where its query_audit_log lives (REQ-1922)."""
    from provisa.api.app import state

    assert state.record_db is not None
    return state.record_db


@router.get("/admin/dashboard/usage")
async def read_usage(request: Request, period: str) -> dict:
    require_capability_request(request, Capability.OBSERVABILITY.value)
    if period not in PERIOD_HOURS:
        raise ApiError(
            400,
            "dashboard.unknown_period",
            f"Unknown period {period!r}; one of {', '.join(PERIOD_HOURS)}",
            period=period,
        )
    if not query_log_on():
        refused = AuditLogOff(_REPORT)
        raise ApiError(409, refused.code, str(refused), setting=QUERY_LOG_SETTING)
    async with _record_pool().acquire() as conn:
        return await _read_usage(conn, require_current_org(), period, datetime.now(timezone.utc))
