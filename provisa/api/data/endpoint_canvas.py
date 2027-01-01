# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8a1c64-7d2e-4b90-a5c3-e61d9b0f2a47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The SQL page's Canvas endpoints (REQ-2429): ``POST /data/sql/canvas`` answers what the Canvas
draws of a statement, and ``POST /data/sql/canvas/edit`` applies one Canvas edit to it. Nothing
is governed or run: the statement is read and written for the acting role's model, and the UI
never parses SQL itself. ``GET /data/table-routes`` (REQ-1955) answers how tables connect."""

# Requirements: REQ-2429, REQ-1955, REQ-2506

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Header, Query, Request
from pydantic import BaseModel

from provisa.api.errors import ApiError

router = APIRouter(prefix="/data", tags=["data"])


class CanvasRequest(BaseModel):
    sql: str


class CanvasEditRequest(BaseModel):
    sql: str
    edit: dict[str, Any]


def _context(raw_request: Request, x_provisa_role: str | None):
    from provisa.api.acting_role import acting_role
    from provisa.api.app import state

    role_id = acting_role(raw_request, x_provisa_role, None, "org_admin")
    ctx = state.contexts.get(role_id)
    if ctx is None:
        raise ApiError(
            400, "data.no_schema_for_role", f"No schema for role {role_id!r}", role_id=role_id
        )
    return ctx


@router.post("/sql/canvas")
async def sql_canvas_endpoint(
    raw_request: Request, request: CanvasRequest, x_provisa_role: str | None = Header(None)
) -> dict:
    """What the Canvas draws of ``sql`` (sql_canvas.canvas_of)."""
    from provisa.api.data.sql_canvas import canvas_of

    return canvas_of(request.sql, _context(raw_request, x_provisa_role))


@router.post("/sql/canvas/edit")
async def sql_canvas_edit_endpoint(
    raw_request: Request, request: CanvasEditRequest, x_provisa_role: str | None = Header(None)
) -> dict:
    """``sql`` with one Canvas edit applied (sql_canvas.edit_statement), and what the Canvas
    draws of it. An edit the statement cannot take is refused (400) with its reason."""
    from provisa.api.data.sql_canvas import CanvasEditRefused, canvas_of, edit_statement

    ctx = _context(raw_request, x_provisa_role)
    try:
        sql = edit_statement(request.sql, ctx, request.edit)
    except CanvasEditRefused as exc:
        raise ApiError(400, "data.canvas_edit_refused", str(exc), reason=str(exc)) from exc
    return {"sql": sql, "canvas": canvas_of(sql, ctx)}


@router.get("/table-routes")
async def table_routes_endpoint(
    raw_request: Request,
    tables: Annotated[list[int], Query()],
    domains: Annotated[list[str] | None, Query()] = None,
    joined: Annotated[list[str] | None, Query()] = None,
    x_provisa_role: str | None = Header(None),
) -> dict:
    """How two or more tables connect along the relationships the role may traverse
    (compiler.table_paths, the one path finder): the routes, fewest in-between tables first, and
    whether a bound cut them short. No route is an empty list. No query runs.

    ``tables`` are registered tables' ids. ``domains`` limits the in-between tables to those
    domains: left out, to none; one empty name (``domains=``), to no domain at all. Each
    ``joined`` is a set of places in ``tables`` joined already (``0,2``), which counts as one
    table."""
    from provisa.api.data.sql_canvas import route_answer
    from provisa.compiler.table_paths import MAX_BETWEEN, find_routes

    ctx = _context(raw_request, x_provisa_role)
    within = None if domains is None else [d for d in domains if d]
    try:
        groups = [[int(p) for p in places.split(",")] for places in joined or []]
        if any(p not in range(len(tables)) for places in groups for p in places):
            raise ValueError("joined names a place outside tables")
        found = find_routes(ctx, tables, domains=within, joined=groups)
    except ValueError as exc:
        raise ApiError(400, "data.table_routes_refused", str(exc), reason=str(exc)) from exc
    return {
        "routes": [route_answer(ctx, r) for r in found.routes],
        "cut": found.cut,
        "maxBetween": MAX_BETWEEN,
    }
