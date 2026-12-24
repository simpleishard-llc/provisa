# Copyright (c) 2026 Kenneth Stott
# Canary: d9aa39d3-0d9e-4e15-a1c1-48add4077e3c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""POST /events/ingest/{source_id}/{table} — governed HTTP push receiver (Phase AS, REQ-333).

External services (e.g. OTEL Collector, Fluentd) POST JSON to this endpoint.
Provisa extracts column values using steward-declared dot-notation paths,
applies type coercion, and writes one row to the ingest backing table per event. The events of one
request are saved whole or not at all (REQ-335).
"""

from __future__ import annotations

import logging
from typing import Any, cast

from fastapi import APIRouter, Request
from sqlalchemy import text
from sqlalchemy.engine import Engine

from provisa.api.errors import ApiError

# Requirements: REQ-331, REQ-333, REQ-334, REQ-335

log = logging.getLogger(__name__)

router = APIRouter(prefix="/data/ingest", tags=["ingest"])


@router.post("/{source_id}/{table}", status_code=202)
async def ingest_event(  # REQ-331, REQ-333, REQ-335
    source_id: str,
    table: str,
    request: Request,
) -> dict[str, str]:
    """Accept a JSON payload and write extracted column values to the ingest table.

    The backing table and column definitions must exist in AppState.ingest_tables.
    Returns 404 if the source/table is unknown, 503 if no engine is available, 400 naming the
    position of an item that is not a JSON object. A request that fails has saved none of its
    events, so sending it again stores nothing twice.
    """
    from provisa.api.app import state

    # Parse JSON first — invalid body is a 400 regardless of source registration.
    try:
        body: Any = await request.json()
    except Exception as exc:
        raise ApiError(400, "ingest.invalid_json", "Request body must be valid JSON") from exc

    # Validate source and table are registered ingest targets
    source_tables = state.ingest_tables.get(source_id)
    if source_tables is None:
        raise ApiError(
            404,
            "ingest.source_not_found",
            f"Ingest source {source_id!r} not found",
            source_id=source_id,
        )

    columns = source_tables.get(table)
    if columns is None:
        raise ApiError(
            404,
            "ingest.table_not_found",
            f"Ingest table {table!r} not found for source {source_id!r}",
            table=table,
            source_id=source_id,
        )

    engine = state.ingest_engines.get(source_id)
    if engine is None:
        raise ApiError(
            503,
            "ingest.engine_unavailable",
            f"No engine available for ingest source {source_id!r}",
            source_id=source_id,
        )

    # Support both a single event dict and a list of events
    events: list[Any] = body if isinstance(body, list) else [body]

    for position, event in enumerate(events, start=1):
        if not isinstance(event, dict):
            raise ApiError(
                400,
                "ingest.item_not_object",
                f"item {position} of the request is not a JSON object; no event was saved",
                position=str(position),
            )
    rows = [_extract_row(event, columns) for event in events]
    if rows and state.approval_hook is not None:
        await _require_approval(state, request.state.role, source_id, table, rows)
    # Surface insert failures — never report "accepted" for rows that did not persist.
    await _insert_rows(cast("Engine", engine), table, rows)
    return {"status": "accepted", "inserted": str(len(rows))}


async def _require_approval(
    state: Any, role_id: str, source_id: str, table: str, rows: list[dict[str, Any]]
) -> None:  # REQ-203
    """The approval hook asked for the write of ``rows``, as for any write of the table, before the
    first is written: denied, or a row outside the filter it adds, none is. Each refusal is a
    ``PermissionError``, the app's 403 naming it."""
    from provisa.api.role_surface import role_surface
    from provisa.audit.pipeline import write_denial
    from provisa.compiler.write_admission import hold_rows
    from provisa.core.request_context import session_vars_for
    from provisa.pgwire._pipeline import ApprovalDenied, approved_load
    from provisa.pgwire.governed_plan import role_governance

    push = f"INGEST {source_id}.{table}"  # as it is recorded if it is refused (REQ-1386)
    registered = next(
        (t for t in state.tables if (t["source_id"], t["table_name"]) == (source_id, table)), None
    )
    if registered is None:
        # Out of service: the model in force does not say whether the hook covers it.
        await write_denial(push, role_id, None, None, state)
        raise ApprovalDenied(f"table {table!r} is not in service")
    surface = role_surface(state, role_id)
    gov = None if surface is None else role_governance(state, surface, role_id)
    columns = list(rows[0])
    rule = await approved_load(push, role_id, state, gov, registered["id"], columns)
    if rule is not None:
        assert gov is not None  # a role served no data has any filter refused
        try:
            hold_rows(
                gov,
                registered["id"],
                table,
                rule,
                columns,
                [list(row.values()) for row in rows],
                session_vars_for(state.roles.get(role_id)),
                kind="ingest into",
                label="approval filter",
            )
        except PermissionError:
            await write_denial(push, role_id, None, None, state, named=[registered["id"]])
            raise


def _extract_row(
    payload: dict[str, Any], columns: list[dict[str, Any]]
) -> dict[str, Any]:  # REQ-334
    """Extract column values from *payload* using dot-notation paths.

    For columns without a ``path``, falls back to top-level key lookup by
    ``column_name``.  Missing paths yield ``None``.
    """
    from provisa.ingest.ddl import extract_value

    row: dict[str, Any] = {}
    for col in columns:
        raw_name = col.get("column_name") or col.get("name", "")
        name = raw_name if isinstance(raw_name, str) else ""
        if not name or name.startswith("_"):
            continue
        raw_path = col.get("path") or name
        path = raw_path if isinstance(raw_path, str) else name
        row[name] = extract_value(payload, path)
    return row


#: The rows sent to the store in one call, between two looks at the request's deadline.
_BATCH_ROWS = 1000


# Async only to keep the awaitable call-site contract; runs synchronously on the request thread.
async def _insert_rows(engine: Engine, table: str, rows: list[dict[str, Any]]) -> None:
    """Write ``rows``, each holding the same columns, in batches in one transaction: all are saved
    or none is. A batch is one statement sent with every row's values (``executemany``, which
    psycopg runs as a pipeline), so each value is converted to its column's type as it is in an
    INSERT of one row. PostgreSQL's COPY would not: it refuses 1.0 for an integer column, and
    stores true in a text column as ``t``. Posts to one table commit in the order their rows are
    numbered (:func:`provisa.ingest.ddl.commit_order`)."""
    if not rows or not rows[0]:
        return
    names = list(rows[0])
    cols = ", ".join(names)
    placeholders = ", ".join(f":{k}" for k in names)
    # CURRENT_TIMESTAMP is standard SQL and valid on both Postgres and SQLite (NOW() is
    # Postgres-only syntax and is rejected by SQLite) -- REQ-1745's tenant_db-mirroring default
    # can land an ingest engine on either dialect.
    stmt = text(
        f"INSERT INTO {table} ({cols}, _received_at, _updated_at) "  # noqa: S608
        f"VALUES ({placeholders}, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
    )
    from provisa.core.database import bounded_connection, deadline_execute
    from provisa.ingest.ddl import commit_order

    # REQ-336: the rows draw the numbers a subscription follows in the order the posts commit.
    _, ordered = commit_order(engine.dialect.name)
    with bounded_connection(engine, begin=True) as conn:
        if ordered is not None:
            deadline_execute(conn, text(ordered.format(table=table)))
        for start in range(0, len(rows), _BATCH_ROWS):
            deadline_execute(conn, stmt, rows[start : start + _BATCH_ROWS])
