# Copyright (c) 2026 Kenneth Stott
# Canary: 7d2c9f41-6b0e-4a83-9e57-c1f4a8d36b20
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Writing a query from a question asks for the right its page asks for (REQ-2469, amended
2026-12-24): ``POST /query/nl`` spends the organization's AI model, so a signed-in caller without
``query_development`` is refused by name, before a job is made or the model is reached."""

# Requirements: REQ-2469, REQ-354

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from provisa.api.rest import nl_router
from provisa.auth.models import AuthIdentity

pytestmark = pytest.mark.asyncio

_ROLES = {
    "asker": {"id": "asker", "capabilities": ["usage", "chat"], "domain_access": ["*"]},
    "developer": {
        "id": "developer",
        "capabilities": ["usage", "query_development"],
        "domain_access": ["*"],
    },
}


class _Limiter:
    """The rate limiter, counting what it is asked."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def allow(self, key, _limit, _window):
        self.asked.append(key)
        return True, 0.0


@pytest.fixture
def nl(monkeypatch):
    """The router, called by whoever ``caller`` holds: an identity of one role, or None where the
    deployment has no sign-in."""
    import provisa.api.app as app_mod

    ran: list[str] = []
    models: list[object] = []
    jobs: dict = {}
    caller = SimpleNamespace(role="developer", user_id="ana")

    async def _put(job):
        jobs[job.job_id] = job

    async def _run_job(_job_id, _nl_query, role, *_rest):
        ran.append(role)

    async def _llm(state):
        models.append(state)
        return object()

    limiter = _Limiter()
    monkeypatch.setattr(nl_router, "_run_job", _run_job)
    monkeypatch.setattr(nl_router, "_get_llm", _llm)
    monkeypatch.setattr(nl_router, "_job_store", SimpleNamespace(put=_put))
    state = SimpleNamespace(
        rate_limiter=limiter,
        config=SimpleNamespace(nl=SimpleNamespace(rate_limit=5)),
        security_high=False,
        roles=_ROLES,
    )
    monkeypatch.setattr(app_mod, "state", state, raising=False)

    app = FastAPI()

    @app.middleware("http")
    async def _authenticated(request, call_next):
        request.state.role = caller.role
        request.state.identity = AuthIdentity(
            user_id=caller.user_id,
            email=None,
            display_name=None,
            roles=[caller.role],
            raw_claims={},
            acting_roles=[caller.role],
        )
        return await call_next(request)

    app.include_router(nl_router.router)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    return SimpleNamespace(
        client=client, caller=caller, ran=ran, models=models, jobs=jobs, limiter=limiter
    )


async def _settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0.01)


async def test_a_question_without_query_development_is_refused_before_the_model(nl):
    nl.caller.role = "asker"
    resp = await nl.client.post("/query/nl", json={"q": "count orders"})
    await _settle()
    assert resp.status_code == 403, resp.text
    assert "query_development" in resp.text
    assert nl.jobs == {} and nl.models == [] and nl.ran == []
    assert nl.limiter.asked == [], "a refused question counted against the role's limit"


async def test_a_question_with_query_development_runs(nl):
    resp = await nl.client.post("/query/nl", json={"q": "count orders"})
    await _settle()
    assert resp.status_code == 202, resp.text
    assert nl.ran == ["developer"] and len(nl.models) == 1


async def test_a_deployment_with_no_sign_in_still_answers(nl):
    nl.caller.role, nl.caller.user_id = "asker", "anonymous"
    resp = await nl.client.post("/query/nl", json={"q": "count orders"})
    await _settle()
    assert resp.status_code == 202, resp.text
    assert nl.ran == ["asker"]
