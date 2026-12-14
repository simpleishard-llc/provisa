# Copyright (c) 2026 Kenneth Stott
# Canary: 3022b050-3674-44c1-8765-bc1ac57b7595
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006 (amended 2026-12-01): a visitor waiting for a demo slot sees their place in line.

The page sends a ticket with its open and with each status ask while it waits. The demo's template
process, running the open, answers the status with the place its sandbox's process holds in the
supervisor's start queue (``queued``). While the template's own process waits to start, the UI
server answers the status itself, from the supervisor: ``sandbox.demo_queued`` with the place, or
``sandbox.demo_not_ready`` once its start has begun."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from provisa.api import demo_sandbox, demo_sandbox_router, sandbox_process
from provisa.api.sandbox_tier import template_org_id

DEMO = "weblogs"
TEMPLATE = template_org_id(DEMO)
SANDBOX = "sbx0123456789ab"
TICKET = "3f2b8c1e-0d4a-4b7e-9a51-2c6f0e8d7b19"
PLACE = {"position": 2, "estimated_seconds": 90}
#: httpx's own client, before any test points the UI server's at a mock supervisor.
_REAL_CLIENT = httpx.AsyncClient


def _supervisor_answering(monkeypatch, answers: dict[str, httpx.Response]) -> list[str]:
    """sandbox_process's supervisor client answering ``answers`` by org; the orgs asked."""
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        org = request.url.path.rsplit("/", 1)[1]
        asked.append(org)
        return answers[org]

    monkeypatch.setattr(
        sandbox_process,
        "_supervisor_client",
        lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(handler), base_url="https://10.0.0.7:8000"
        ),
    )
    return asked


async def test_a_sandbox_process_waiting_to_start_has_its_place_from_the_supervisor(monkeypatch):
    _supervisor_answering(
        monkeypatch,
        {
            SANDBOX: httpx.Response(
                200,
                json={"org": SANDBOX, "port": 8201, "pid": None, "ready": False, "queued": PLACE},
            ),
        },
    )
    assert await sandbox_process.queue_place(SANDBOX) == PLACE


async def test_a_template_waiting_for_its_turn_has_its_place_from_the_supervisor(monkeypatch):
    up = {"org": TEMPLATE, "port": 8200, "pid": 7, "ready": True, "queued": None, "turn": PLACE}
    _supervisor_answering(monkeypatch, {TEMPLATE: httpx.Response(200, json=up)})
    assert await sandbox_process.template_turn(TEMPLATE) == PLACE


@pytest.mark.parametrize("under_supervisor", [True, False])
async def test_the_status_of_a_demo_whose_template_waits_for_its_turn_says_its_place(
    monkeypatch, under_supervisor
):
    """Its own process up, its template not yet given its turn: the visitor waits in line, and was
    told only that the demo was starting (cloud.provisa.dev, 2026-12-14)."""
    from types import SimpleNamespace

    from provisa.api import demo_templates

    builds = demo_templates.TemplateBuilds()
    for name in ("another", DEMO):
        builds.add(SimpleNamespace(name=name, order=None), build=True)
    monkeypatch.setattr(demo_templates, "template_builds", builds)
    monkeypatch.setattr(demo_sandbox, "supervised", lambda: under_supervisor)
    asked: list[str] = []

    async def turn(org_id: str) -> dict:
        asked.append(org_id)
        return PLACE

    monkeypatch.setattr(sandbox_process, "template_turn", turn)
    demo = demo_templates.PublishedDemo(name=DEMO, title="Weblogs", directory=Path("/d/v1"))
    if under_supervisor:
        # Its process holds its own template alone: the line is the supervisor's.
        assert await demo_sandbox._turn_place(demo) == PLACE
        assert asked == [TEMPLATE]
    else:
        assert await demo_sandbox._turn_place(demo) == {"position": 2, "estimated_seconds": None}
        assert asked == []
    builds.record(DEMO, True)
    builds._waiting.clear()
    assert await demo_sandbox._turn_place(demo) is None


async def test_a_sandbox_process_not_yet_asked_for_has_no_place(monkeypatch):
    _supervisor_answering(
        monkeypatch,
        {
            SANDBOX: httpx.Response(
                404, json={"detail": "none", "code": "sandbox.no_process", "params": {}}
            )
        },
    )
    assert await sandbox_process.queue_place(SANDBOX) is None


async def test_any_other_refusal_of_the_supervisor_is_passed_on(monkeypatch):
    from provisa.api.errors import ApiError

    _supervisor_answering(
        monkeypatch,
        {
            SANDBOX: httpx.Response(
                400, json={"detail": "no", "code": "sandbox.not_sandbox_org", "params": {}}
            )
        },
    )
    with pytest.raises(ApiError) as refused:
        await sandbox_process.queue_place(SANDBOX)
    assert refused.value.code == "sandbox.not_sandbox_org"


async def test_the_open_under_way_with_a_ticket_is_asked_its_place(monkeypatch):
    """The ticket names the sandbox its open is opening for as long as the open lasts; the status
    with that ticket asks the supervisor about that sandbox alone."""
    monkeypatch.setattr(demo_sandbox, "supervised", lambda: True)
    asked: list[str] = []

    async def place(org_id: str) -> dict:
        asked.append(org_id)
        return PLACE

    async def none_ahead(_demo: str) -> None:
        return None

    monkeypatch.setattr(sandbox_process, "queue_place", place)
    monkeypatch.setattr(sandbox_process, "claim", none_ahead)
    seen: dict[str, object] = {}
    release = asyncio.Event()

    async def opening(name: str, org_id: str, *, kind: str, user_id: str | None):
        seen["org_id"] = org_id
        seen["during"] = await demo_sandbox._queue_place(TICKET)
        await release.wait()
        return demo_sandbox.OpenedSandbox(org_id=org_id, demo=name, user_id="v", token="t")

    monkeypatch.setattr(demo_sandbox, "_open", opening)
    opened = asyncio.ensure_future(
        demo_sandbox.open_sandbox(DEMO, kind=demo_sandbox.VISITOR, ticket=TICKET)
    )
    while "during" not in seen:
        await asyncio.sleep(0.01)
    assert seen["during"] == PLACE
    assert await demo_sandbox._queue_place("another-ticket-0001") is None
    assert await demo_sandbox._queue_place(None) is None
    release.set()
    assert (await opened).org_id == seen["org_id"]
    assert asked == [seen["org_id"]]
    # Over: the ticket names nothing.
    assert await demo_sandbox._queue_place(TICKET) is None
    assert TICKET not in demo_sandbox._ticketed


async def test_an_unsupervised_tier_has_nothing_waiting_to_start(monkeypatch):
    monkeypatch.setattr(demo_sandbox, "supervised", lambda: False)
    monkeypatch.setitem(demo_sandbox._ticketed, TICKET, SANDBOX)

    async def place(_org_id: str) -> dict:
        raise AssertionError("no supervisor to ask")

    monkeypatch.setattr(sandbox_process, "queue_place", place)
    assert await demo_sandbox._queue_place(TICKET) is None


def test_the_status_route_passes_the_ticket_and_refuses_a_malformed_one(monkeypatch):
    got: list[tuple[str, str | None]] = []

    async def status(name: str, ticket: str | None = None) -> dict:
        got.append((name, ticket))
        return {"demo": name, "ready": False, "state": "ready", "places_free": 3, "queued": PLACE}

    monkeypatch.setattr(demo_sandbox, "demo_status", status)
    monkeypatch.setattr(demo_sandbox_router, "_require_tier", lambda: None)
    app = FastAPI()
    app.include_router(demo_sandbox_router.router)
    client = TestClient(app)
    answer = client.get(f"/public/demos/{DEMO}/status", params={"ticket": TICKET})
    assert answer.status_code == 200
    assert answer.json()["queued"] == PLACE
    assert client.get(f"/public/demos/{DEMO}/status").status_code == 200
    assert got == [(DEMO, TICKET), (DEMO, None)]
    assert client.get(f"/public/demos/{DEMO}/status", params={"ticket": "x/y"}).status_code == 422


# ── the UI server, while the demo's template process waits ───────────────────


def _ui_server_answering(monkeypatch, answers: dict[str, httpx.Response]) -> list[str]:
    import provisa.ui_server as ui_server

    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        org = request.url.path.rsplit("/", 1)[1]
        asked.append(org)
        return answers[org]

    def client(**kwargs):
        return _REAL_CLIENT(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(ui_server.httpx, "AsyncClient", client)
    monkeypatch.setattr(ui_server, "SANDBOX_SUPERVISOR_URL", "https://10.0.0.7:8000")
    monkeypatch.setattr(ui_server, "SANDBOX_REGIONS_DEMOS", {})
    monkeypatch.setattr(ui_server, "_child_routes", {})
    return asked


def _child(ready: bool, queued: dict | None) -> httpx.Response:
    return httpx.Response(
        200, json={"org": TEMPLATE, "port": 8200, "pid": None, "ready": ready, "queued": queued}
    )


async def test_the_status_of_a_demo_whose_template_waits_in_line_says_its_place(monkeypatch):
    import provisa.ui_server as ui_server

    _ui_server_answering(monkeypatch, {TEMPLATE: _child(False, PLACE)})
    answer = await ui_server.status_while_starting("GET", f"public/demos/{DEMO}/status")
    assert answer is not None
    assert answer.status_code == 503
    assert json.loads(answer.body) == {
        "detail": f"The {DEMO} demo is waiting for a demo server to start it",
        "code": "sandbox.demo_queued",
        "params": {"demo": DEMO, **PLACE},
    }


async def test_the_status_of_a_demo_whose_template_has_begun_its_start_is_not_ready(
    monkeypatch,
):
    import provisa.ui_server as ui_server

    _ui_server_answering(monkeypatch, {TEMPLATE: _child(False, None)})
    answer = await ui_server.status_while_starting("GET", f"public/demos/{DEMO}/status")
    assert answer is not None
    assert answer.status_code == 503
    assert json.loads(answer.body)["code"] == "sandbox.demo_not_ready"


async def test_a_ready_unasked_or_routed_template_and_any_other_ask_go_on(monkeypatch):
    import provisa.ui_server as ui_server

    status = f"public/demos/{DEMO}/status"
    _ui_server_answering(monkeypatch, {TEMPLATE: _child(True, None)})
    assert await ui_server.status_while_starting("GET", status) is None
    _ui_server_answering(
        monkeypatch,
        {
            TEMPLATE: httpx.Response(
                404, json={"code": "sandbox.no_process", "detail": "", "params": {}}
            )
        },
    )
    assert await ui_server.status_while_starting("GET", status) is None
    asked = _ui_server_answering(monkeypatch, {})
    # An open, another path, a held route: the supervisor is not asked here.
    assert await ui_server.status_while_starting("POST", f"public/demos/{DEMO}") is None
    assert await ui_server.status_while_starting("GET", f"public/demos/{DEMO}") is None
    assert await ui_server.status_while_starting("GET", "data/sql") is None
    ui_server._child_routes[TEMPLATE] = ("https://10.0.0.7:8200", float("inf"))
    assert await ui_server.status_while_starting("GET", status) is None
    assert asked == []
    monkeypatch.setattr(ui_server, "SANDBOX_SUPERVISOR_URL", None)
    assert await ui_server.status_while_starting("GET", status) is None


async def test_a_supervisor_refusal_of_the_status_ask_is_passed_on(monkeypatch):
    import provisa.ui_server as ui_server

    body = {"detail": "no", "code": "sandbox.unknown_org", "params": {}}
    _ui_server_answering(monkeypatch, {TEMPLATE: httpx.Response(400, json=body)})
    with pytest.raises(ui_server.SandboxProcessRefused) as refused:
        await ui_server.status_while_starting("GET", f"public/demos/{DEMO}/status")
    assert (refused.value.status, refused.value.body) == (400, body)
