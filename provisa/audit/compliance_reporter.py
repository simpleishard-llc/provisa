# Copyright (c) 2026 Kenneth Stott
# Canary: 40d1dfef-4d97-4dab-b69e-a25199ba83be
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Compliance reporting for enterprise tier (REQ-074)."""

# Requirements: REQ-074, REQ-2410

from __future__ import annotations

import csv
import io
import json
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import select

from provisa.audit.query_log import statements_run

if TYPE_CHECKING:
    from provisa.core.database import Connection

_AUDIT_COLUMNS = (
    "id",
    "tenant_id",
    "user_id",
    "role_id",
    "query_hash",
    "table_ids",
    "source",
    "status_code",
    "duration_ms",
    "logged_at",
    "outcome",  # REQ-2410: recorded, or unknown (started, its outcome not in the log)
)


def _row_to_dict(row: dict) -> dict:
    d = dict(row)
    # Serialize non-JSON-native types
    if isinstance(d.get("logged_at"), datetime):
        d["logged_at"] = d["logged_at"].isoformat()
    if isinstance(d.get("tenant_id"), object) and not isinstance(
        d.get("tenant_id"), (str, type(None))
    ):
        d["tenant_id"] = str(d["tenant_id"])
    if isinstance(d.get("table_ids"), list):
        d["table_ids"] = list(d["table_ids"])
    if isinstance(d.get("id"), int):
        d["id"] = d["id"]
    return d


async def export_audit_log(  # REQ-074
    conn: "Connection",
    tenant_id: str | None,
    start_ts: datetime,
    end_ts: datetime,
    format: str = "json",
) -> str:
    run = statements_run().c
    result = await conn.execute_core(
        select(*(run[name] for name in _AUDIT_COLUMNS))
        .where(run.tenant_id == tenant_id)
        .where(run.logged_at >= start_ts)
        .where(run.logged_at <= end_ts)
        .order_by(run.logged_at.asc())
    )

    records = [_row_to_dict(dict(r._mapping)) for r in result.fetchall()]

    if format == "json":
        return json.dumps(records, default=str)

    if format == "csv":
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=list(_AUDIT_COLUMNS))
        writer.writeheader()
        writer.writerows(records)
        return buf.getvalue()

    raise ValueError(f"Unsupported format: {format!r}")
