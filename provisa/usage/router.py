# Copyright (c) 2026 Kenneth Stott
# Canary: 0b9e4d27-c6f1-4a83-9d5e-71a2f8c03e64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The usage export for a billing system (REQ-1174): ``ops.usage_by_principal`` for a period, as
CSV, one line for each principal, data product, surface, stage and day. Provisa does not invoice.

It is taken with the ``observability`` right, by a role that reads every column the export has:
the rows are read through the governed pipeline as that role, as any query of the table is.
"""

# Requirements: REQ-1174

from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Header, Query, Request, Response

from provisa.api.admin.capabilities import require_capability_request
from provisa.api.errors import ApiError
from provisa.audit.level import query_log_on
from provisa.audit.pipeline import QUERY_LOG_SETTING, AuditLogOff
from provisa.core.csv_export import csv_export
from provisa.security.rights import Capability

router = APIRouter()

REPORT = "usage_by_principal"
#: The export's columns, in order: the table's own, but for its row key.
COLUMNS = (
    "day",
    "user_id",
    "user_name",
    "product_id",
    "source",
    "stage",
    "query_count",
    "row_count",
    "bytes_sent",
)
#: What tells one line from every other, in the order the lines are in.
_KEY = ("day", "user_id", "product_id", "source", "stage")


@router.get("/admin/usage/export")
async def export_usage(
    request: Request,
    first: Annotated[date, Query(alias="from")],
    last: Annotated[date, Query(alias="to")],
    x_provisa_role: str | None = Header(None),
) -> Response:
    """The usage of the days ``from`` to ``to``, both included, in UTC."""
    from provisa.api.acting_role import acting_role
    from provisa.profiler.run import PROFILE_ROLE

    require_capability_request(request, Capability.OBSERVABILITY.value)
    if not query_log_on():
        refused = AuditLogOff(REPORT)
        raise ApiError(409, refused.code, str(refused), setting=QUERY_LOG_SETTING)
    rows = await _usage(acting_role(request, x_provisa_role, None, PROFILE_ROLE), first, last)
    return Response(
        content=csv_export(COLUMNS, rows),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="usage-{first}-{last}.csv"'},
    )


async def _usage(role: str, first: date, last: date) -> list[tuple[Any, ...]]:
    from provisa.api.app import state
    from provisa.discovery.gather import _governed_as, _published_as

    table_id = next(
        t["id"] for t in state.tables if (t["domain_id"], t["table_name"]) == ("ops", REPORT)
    )
    published = _published_as(state, role, table_id)
    if published is None or not set(COLUMNS) <= published[1].keys():
        raise ApiError(
            403,
            "usage.not_readable",
            f"Role {role!r} does not read every column of ops.{REPORT}",
            role=role,
        )
    relation, name = published
    columns = ", ".join(f'"{name[column]}"' for column in COLUMNS)
    order = ", ".join(f'"{name[column]}"' for column in _KEY)
    # Days as ISO dates: ordered as their text is.
    rows = await _governed_as(
        f'SELECT {columns}, COUNT(*) OVER () FROM {relation} WHERE "{name["day"]}" '
        f"BETWEEN '{first}' AND '{last}' ORDER BY {order}",
        role,
    )
    if rows and rows[0][-1] != len(rows):
        raise ApiError(
            409,
            "usage.cut",
            f"The period has {rows[0][-1]} lines and role {role!r} is answered {len(rows)} at "
            "most: export a shorter one",
            lines=rows[0][-1],
            limit=len(rows),
        )
    return [row[:-1] for row in rows]
