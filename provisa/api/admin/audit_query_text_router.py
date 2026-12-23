# Copyright (c) 2026 Kenneth Stott
# Canary: 1c7e9a42-5d3b-4f86-b0a7-6e2d8c4f1b59
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The statement text behind a row of the ops `queries` report (REQ-1910, REQ-689).

The report is a view over ``query_audit_log`` and exposes the statement's hash, never its text:
the text is stored encrypted and a view cannot decrypt it. One statement's text is read here, by
its audit row id, through the audit log's own read path (``provisa.audit.query_log.read_query_text``)
and gated on ``view_governance`` — the right to see an org's security posture, which the
statements its members ran are part of.
"""

# Requirements: REQ-1910, REQ-689

from __future__ import annotations

from fastapi import APIRouter, Request

from provisa.api.admin.capabilities import require_capability_request
from provisa.api.errors import ApiError
from provisa.audit.query_log import read_query_text
from provisa.encryption.runtime import encryption_service
from provisa.security.rights import Capability

router = APIRouter()


def _record_pool():
    """The acting org's record in this region — where its query_audit_log lives (REQ-1922)."""
    from provisa.api.app import state

    assert state.record_db is not None
    return state.record_db


async def _reads_its_tables(request: Request, audit_id: int) -> bool:
    """Whether the caller is served every column of every table audit row ``audit_id`` read."""
    import types

    from sqlalchemy import select

    from provisa.api.admin.catalog_scope import catalog_scope
    from provisa.api.admin.read_rights import serves_every_column
    from provisa.api.app import state
    from provisa.audit.query_log import statements_run

    scope = catalog_scope(types.SimpleNamespace(context={"request": request}))
    if scope.whole:
        return True
    run = statements_run().c
    async with _record_pool().acquire() as conn:
        row = (await conn.execute_core(select(run.table_ids).where(run.id == audit_id))).fetchone()
    if row is None:
        return True  # no such row: answered as missing by the read itself
    assert state.model_db is not None, "the org's model store is bound with its runtime"
    async with state.model_db.acquire() as conn:
        for table_id in row[0] or []:
            if not await serves_every_column(conn, scope, int(table_id)):
                return False
    return True


@router.get("/admin/audit/queries/{audit_id}/text")
async def read_statement_text(request: Request, audit_id: int) -> dict:
    require_capability_request(request, Capability.VIEW_GOVERNANCE.value)
    # REQ-2152: the text names columns of every table the statement read; it is told only to a
    # caller served every column of each, and is otherwise answered as no such statement.
    if not await _reads_its_tables(request, audit_id):
        raise ApiError(404, "audit.statement_not_found", f"No audited statement {audit_id}")
    text = await read_query_text(_record_pool(), audit_id, encryption_service())
    if text is None:
        raise ApiError(404, "audit.statement_not_found", f"No audited statement {audit_id}")
    return {"id": audit_id, "query_text": text}
