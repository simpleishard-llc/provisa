# Copyright (c) 2026 Kenneth Stott
# Canary: 3a5c8f31-0229-43c4-98f3-6cdc866f0448
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Natural Language Query endpoints (Phase AV, REQ-354–359).

POST /query/nl         — submit NL query, return { job_id }
GET  /query/nl/mode    — what the acting role may choose an answer to use (REQ-603)
POST /query/nl/examples — example questions for the acting role's model (REQ-2427)
GET  /query/nl/{id}   — poll for result
GET  /query/nl/{id}/stream — SSE stream, one event per branch result
"""

# Requirements: REQ-354, REQ-355, REQ-356, REQ-357, REQ-358, REQ-359, REQ-369, REQ-370, REQ-2427

from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING, AsyncGenerator

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from provisa.api.app import AppState
    from provisa.executor.redirect import Delivery

from provisa.agents.contract import API, QUERY_CHOICES, QueryChoice, SentChoice, allowed_choice
from provisa.api.errors import ApiError
from provisa.api.json_response import AppJSONResponse as JSONResponse
from provisa.api.json_response import dumps
from provisa.nl.job import NlJob, make_job_store, new_job_id
from provisa.api.engine_error_names import client_value

log = logging.getLogger(__name__)

router = APIRouter()

# Module-level job store (one per process; shared across requests)
_job_store = make_job_store()


class NlRequest(BaseModel):
    q: str
    role: str = "default"
    strict: SentChoice = API  # REQ-603, REQ-1400: what its queries may use
    # REQ-1194: deliver each branch's result to the results store and answer its handle.
    redirect: bool = False
    redirect_format: str | None = None
    # REQ-2253: the domain filter's selection; absent is every domain the role reaches. A list,
    # not one joined string: the no-domain domain's id is the empty string.
    domains: list[str] | None = None


class NlExamplesRequest(BaseModel):
    # The page's language, as a language tag (en, zh-HK).
    language: str = Field(pattern=r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$", max_length=35)
    domains: list[str] | None = None  # REQ-2253, as NlRequest's


@router.post("/query/nl")
async def submit_nl_query(
    body: NlRequest, request: Request
) -> JSONResponse:  # REQ-354, REQ-355, REQ-356, REQ-369, REQ-370, REQ-2469
    """Submit an NL query. Returns job_id immediately; processing is async."""
    from provisa.api.admin.capabilities import require_capability_request
    from provisa.api.app import state

    # REQ-2469: the right the Ask your data page asks for, before anything is spent on the question.
    require_capability_request(request, "query_development")

    # REQ-370: NL rate limit (requests/min/role), enforced before any LLM call.
    limiter = getattr(state, "rate_limiter", None)
    nl_limit = state.config.nl.rate_limit if getattr(state, "config", None) else None
    # REQ-273: the job runs as the request's acting role; a body `role` that differs is refused.
    from provisa.api.acting_role import acting_role, sent_role

    role_id = acting_role(request, None, sent_role(body), "default")
    if limiter and nl_limit and role_id:
        allowed, retry_after = await limiter.allow(f"rl:nl:{role_id}", nl_limit, 60.0)
        if not allowed:
            return JSONResponse(
                status_code=429,
                content={"error": "rate_limited", "detail": "NL query rate limit exceeded"},
                headers={"Retry-After": str(max(1, int(retry_after + 0.999)))},
            )

    from provisa.executor.redirect import (
        RedirectFormatUnknown,
        delivery_from_request,
        parse_redirect_format,
    )

    try:
        delivery = delivery_from_request(
            force_redirect=body.redirect,
            redirect_format=(
                parse_redirect_format(body.redirect_format) if body.redirect_format else None
            ),
            threshold=None,
            role=role_id,
        )
    except RedirectFormatUnknown as exc:
        return JSONResponse(
            status_code=400,
            content={"error": "invalid_redirect_format", "detail": str(exc)},
        )

    from provisa.nl.runner import choice_in_force

    from provisa.nl.scope import selected_scope
    from provisa.security.rights import require_role

    # REQ-2253: the job works only within the selected domains the role reaches.
    scope = selected_scope(require_role(state.roles, role_id), body.domains)
    job_id = new_job_id()
    # REQ-603: a role that may not bypass the relationship guard is answered without any join.
    choice = choice_in_force(body.strict, role_id, state)
    job = NlJob(job_id=job_id, nl_query=body.q, role=role_id, strict=choice)
    await _job_store.put(job)

    llm = await _get_llm(state)
    from provisa.core.connection_loop import spawn_background

    # REQ-1882: the job outlives this request (the client polls or streams it), so it is detached;
    # from the request thread it runs on the process loop, whose default executor runs its parallel
    # LLM branches on real worker threads.
    spawn_background(
        _run_job(job_id, body.q, role_id, state, llm, choice, delivery, scope),
        name=f"nl-job:{job_id}",
    )

    return JSONResponse(status_code=202, content={"job_id": job_id})


@router.get("/query/nl/mode")
async def nl_mode(request: Request) -> JSONResponse:  # REQ-603
    """What the acting role(s) may choose an answer's queries to use: any join only where the role
    may bypass the relationship guard, by the one bypass rule (``nl_may_bypass``). Declared before ``/query/nl/{job_id}``, which would read "mode" as a
    job id."""
    from provisa.api.acting_role import acting_role
    from provisa.api.app import state
    from provisa.nl.runner import nl_may_bypass

    role_id = acting_role(request, None, None, "default")
    any_join = nl_may_bypass(role_id, state)
    choices = dict.fromkeys(allowed_choice(c, any_join) for c in QUERY_CHOICES)
    return JSONResponse(content={"choices": list(choices)})


@router.post("/query/nl/examples")
async def nl_examples(body: NlExamplesRequest, request: Request) -> JSONResponse:  # REQ-2427
    """The example questions the page offers the acting role, written by the language model that
    answers questions; none when no language model is set up."""
    from provisa.api.acting_role import acting_role
    from provisa.api.admin.capabilities import require_capability_request
    from provisa.api.app import state
    from provisa.nl.examples import examples_for
    from provisa.nl.scope import selected_scope
    from provisa.security.rights import require_role

    # REQ-2469: a page's questions are offered to whoever may ask one of an agent.
    require_capability_request(request, "chat")
    role_id = acting_role(request, None, None, "default")

    async def _admit() -> None:
        # REQ-370: the NL limit before any LLM call, counted apart from the reader's questions so
        # that opening the page takes none of them.
        nl_limit = state.config.nl.rate_limit
        if not nl_limit:
            return
        assert state.rate_limiter is not None  # built at startup, before any request
        allowed, retry_after = await state.rate_limiter.allow(
            f"rl:nl-examples:{role_id}", nl_limit, 60.0
        )
        if not allowed:
            seconds = max(1, int(retry_after + 0.999))
            raise ApiError(
                429,
                "commands.nl_rate_limited",
                f"NL query rate limit exceeded: retry in {seconds}s",
                headers={"Retry-After": str(seconds)},
                seconds=seconds,
            )

    examples = await examples_for(
        state,
        role_id,
        selected_scope(require_role(state.roles, role_id), body.domains),
        body.language,
        await _get_llm(state),
        _admit,
    )
    return JSONResponse(content={"examples": examples})


@router.get("/query/nl/{job_id}")
async def get_nl_result(job_id: str) -> JSONResponse:  # REQ-354, REQ-357
    """Poll for NL job result."""
    job = await _job_store.get(job_id)
    if job is None:
        return JSONResponse(status_code=404, content={"error": "Job not found"})
    return JSONResponse(content=job.to_dict())


@router.get("/query/nl/{job_id}/stream")
async def stream_nl_result(job_id: str) -> StreamingResponse:  # REQ-354, REQ-357, REQ-358
    """SSE stream: emits each branch result as it completes."""
    return StreamingResponse(
        _sse_generator(job_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _run_job(
    job_id: str,
    nl_query: str,
    role: str,
    app_state: AppState,
    llm,
    choice: QueryChoice,
    delivery: "Delivery | None",
    scope: "frozenset[str] | None",
) -> None:
    from provisa.nl.runner import run_nl_job

    try:
        await run_nl_job(
            job_id,
            nl_query,
            role,
            app_state,
            _job_store,
            llm,
            choice=choice,
            deliver=delivery,
            scope=scope,
        )
    except asyncio.CancelledError:
        # The worker is stopping: whoever streams the job from another is told it ended.
        await _job_store.set_state(job_id, "failed")
        raise
    except Exception as exc:
        log.exception("NL job %s failed: %s", job_id, exc)
        await _job_store.set_state(job_id, "failed")


async def _sse_generator(job_id: str) -> AsyncGenerator[str, None]:
    """Poll job store and emit SSE events for each completed branch, until the job ends, however
    long it takes. One whose worker was killed ends as not found, when its record expires."""
    emitted: set[str] = set()
    poll_interval = 0.5

    while True:
        job = await _job_store.get(job_id)
        if job is None:
            yield f"event: error\ndata: {json.dumps({'error': 'Job not found'})}\n\n"
            return

        for target, branch in job.branches.items():
            if target not in emitted:
                emitted.add(target)
                payload = {
                    "target": target,
                    **branch.to_dict(),
                    "error": client_value(branch.error),
                }
                yield f"event: branch\ndata: {dumps(payload).decode()}\n\n"

        if job.state in ("complete", "failed"):
            yield f"event: done\ndata: {json.dumps({'state': job.state})}\n\n"
            return

        await asyncio.sleep(poll_interval)


async def _get_llm(state):
    """Build the SQL-generation LLM client for the org bound to this request (REQ-1349).

    The org's ``ai_models.sql_generation`` override — the "LLM provider for NL" an org
    administrator sets on the Admin AI Models tab — is resolved here, per request, over the
    deployment config. No restart is involved: the next NL query uses the new provider.
    """
    from provisa.core.org_secrets import read_org_api_keys
    from provisa.core.org_settings import resolve_org_config
    from provisa.llm.client import ProvisaLLMClient

    cfg = await resolve_org_config(state.model_db)
    api_keys = await read_org_api_keys(state.model_db)
    return ProvisaLLMClient("sql_generation", config=cfg, api_keys=api_keys)
