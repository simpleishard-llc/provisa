# Copyright (c) 2026 Kenneth Stott
# Canary: 47c2e9b1-6f38-4d05-a19e-8b3d0c7f5e24
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Admin API: discovery on a BI source (REQ-2495).

``POST /admin/discover/bi/{source_id}`` reads the source's models and keeps what they propose
(provisa/discovery/bi_proposals.py): its relationships join the relationship candidates
(``/admin/discover/candidates``), its terms a glossary scan's drafts, its backing tables and
metrics the proposals listed here, each accepted or rejected by a person.
"""

# Requirements: REQ-2495
from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING, cast

from fastapi import APIRouter, Request

from provisa.api.admin.capabilities import require_capability_request
from provisa.api.app import state
from provisa.api.errors import ApiError
from provisa.discovery import bi_proposals

if TYPE_CHECKING:
    from provisa.core.database import Connection

router = APIRouter(prefix="/admin/discover/bi")


def _caller(request: Request) -> str | None:
    identity = getattr(request.state, "identity", None)
    return None if identity is None else getattr(identity, "user_id", None)


@router.post("/{source_id}")
async def discover(request: Request, source_id: str) -> dict:
    """Read the BI source's models and keep what they propose."""
    require_capability_request(request, "create_relationship")
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as _conn:
        try:
            kept = await bi_proposals.discover(
                state, cast("Connection", _conn), source_id, _caller(request)
            )
        except bi_proposals.ProposalRefused as exc:
            raise ApiError(409, "discovery.bi_refused", str(exc), reason=str(exc)) from exc
    return {"models": [asdict(k) for k in kept]}


@router.get("/proposals")
async def proposals(request: Request, source_id: str | None = None) -> list[dict]:
    """The backing tables and metrics BI sources proposed, with their decisions."""
    require_capability_request(request, "create_relationship")
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as _conn:
        return await bi_proposals.listed(cast("Connection", _conn), source_id)


@router.post("/proposals/{proposal_id}/accept")
async def accept(request: Request, proposal_id: int) -> dict:
    """Accept a proposal: a metric is saved; a backing table must be registered by now."""
    require_capability_request(request, "create_view")
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as _conn:
        try:
            return await bi_proposals.accept(
                cast("Connection", _conn), proposal_id, _caller(request)
            )
        except bi_proposals.ProposalRefused as exc:
            raise ApiError(409, "discovery.bi_refused", str(exc), reason=str(exc)) from exc


@router.post("/proposals/{proposal_id}/reject")
async def reject(request: Request, proposal_id: int) -> dict:
    """Reject a proposal."""
    require_capability_request(request, "create_view")
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as _conn:
        try:
            await bi_proposals.reject(cast("Connection", _conn), proposal_id, _caller(request))
        except bi_proposals.ProposalRefused as exc:
            raise ApiError(409, "discovery.bi_refused", str(exc), reason=str(exc)) from exc
    return {"id": proposal_id, "status": bi_proposals.REJECTED}
