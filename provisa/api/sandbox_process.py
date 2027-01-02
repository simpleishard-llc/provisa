# Copyright (c) 2026 Kenneth Stott
# Canary: 74e1f46a-9825-4350-b7b2-fe89a717297b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A sandbox opened across two processes (REQ-2006, amended 2026-11-30).

Under process-per-sandbox (provisa/sandbox_supervisor.py, ``PROVISA_SANDBOX_SUPERVISOR_URL`` set) a
sandbox is opened in its template's process, which writes the sandbox's DuckDB file from the
template's data and closes it, then asks the supervisor to start the sandbox's own process. That
process builds the sandbox's runtime and finishes the open through ``POST`` :data:`OPEN_PATH`: its
person's grants and attributes, its record and environments, its ready mark and its visitor's
token, which it answers to the template's process, which answers it to the visitor. A DuckDB file is
never open in two processes at the same time.

The internal routes take no bearer (the open is before any sign-in): each is refused unless it
carries the key the supervisor gave its children (:data:`KEY_HEADER`), and in any process but the
sandbox's own."""

# Requirements: REQ-2006

from __future__ import annotations

import hmac
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, Request

from provisa.api.errors import ApiError
from provisa.security.redaction import note_live_credential

#: The sandbox's own process finishes its open here.
OPEN_PATH = "/internal/sandbox-process/open"
#: And starts warming its tour here, once the open is handed to its visitor.
WARM_PATH = "/internal/sandbox-process/warm"
#: A template's process says where it is with its template here, and its supervisor gives it its
#: turn to prepare it here (provisa/sandbox_template_order.py).
TEMPLATE_PATH = "/internal/sandbox-process/template"
PREPARE_PATH = "/internal/sandbox-process/template/prepare"
#: The supervisor has its designated process run the tier's once-only work here: the reapers and
#: the VM idle stop (sandbox_supervisor.Housekeeping).
HOUSEKEEP_PATH = "/internal/sandbox-process/housekeep"
#: The header the supervisor's key travels in.
KEY_HEADER = "x-provisa-sandbox-key"
#: How long a template's process waits for the supervisor and then for the sandbox's own process
#: to finish its open: under the UI server's proxy timeout's ceiling, as the open's own wait is
#: (demo_sandbox.OPEN_WAIT_S).
CALL_TIMEOUT_S = 300.0
_CONNECT_TIMEOUT_S = 10.0

router = APIRouter(tags=["demo sandboxes"])


def supervised() -> bool:
    """Whether this sandbox tier runs a process per template and per sandbox: the supervisor's
    address is set (REQ-2006, amended 2026-11-30). Unset, one process serves every org of the tier
    and opens each sandbox whole."""
    return "PROVISA_SANDBOX_SUPERVISOR_URL" in os.environ


def require_own_process(org_id: str) -> None:
    """Refuse by name unless this is the process the supervisor started for ``org_id``."""
    from provisa.api.sandbox_tier import own_org

    own = own_org()
    if own != org_id:
        raise ApiError(
            421,
            "sandbox.wrong_process",
            f"Org {org_id!r} is served by its own process of the sandbox tier, not {own!r}'s",
            org=org_id,
        )


class SandboxProcessFailed(Exception):
    """The supervisor or a sandbox's own process answered something other than success, in words
    that are not an API refusal: its status and its text."""

    def __init__(self, what: str, status: int, text: str) -> None:
        self.status = status
        super().__init__(f"{what} answered {status}: {text}")


def _refusal(what: str, answer: httpx.Response) -> Exception:
    """A failed answer as the refusal it carries (the API's coded shape), else by its text."""
    try:
        body = answer.json()
    except ValueError:
        return SandboxProcessFailed(what, answer.status_code, answer.text)
    # The shape every ApiError is answered with (app._api_error_handler), the supervisor's too.
    if isinstance(body, dict) and {"detail", "code", "params"} <= body.keys():
        return ApiError(answer.status_code, body["code"], str(body["detail"]), **body["params"])
    return SandboxProcessFailed(what, answer.status_code, answer.text)


def _supervisor_client() -> httpx.AsyncClient:
    url = os.environ["PROVISA_SANDBOX_SUPERVISOR_URL"]
    return httpx.AsyncClient(
        base_url=url,
        timeout=httpx.Timeout(CALL_TIMEOUT_S, connect=_CONNECT_TIMEOUT_S),
        # The supervisor's certificate names the sandbox host, as its children's do.
        verify=not url.startswith("https://"),
    )


@dataclass(frozen=True)
class Started:
    """A sandbox's own process, ready: its port, and how it and its demo's template's process came
    up (sandbox_supervisor.Supervisor.start_record: ``waited_s``, ``start_s``, ``ready_at``)."""

    port: int
    start: dict[str, float]
    template_start: dict[str, float]


async def start(org_id: str, demo: str) -> Started:
    """Ask the supervisor for sandbox ``org_id``'s own process, started when it has none and
    answered once it is ready. ``demo``: the demo it is opened from, so the supervisor
    keeps that demo's template's process while the sandbox is open (REQ-2006, amended
    2026-12-08)."""
    async with _supervisor_client() as client:
        answer = await client.put(f"/children/{org_id}", params={"demo": demo})
    if answer.status_code != 200:
        raise _refusal(f"the sandbox supervisor, starting {org_id}'s process,", answer)
    body = answer.json()
    return Started(int(body["port"]), body["start"], body["template_start"])


async def queue_place(org_id: str) -> dict[str, int | None] | None:
    """``org_id``'s process's place in the supervisor's start queue (``position``,
    ``estimated_seconds``) while it waits to start; None when it is starting, ready, or not yet
    asked for (the supervisor holds no process for it). Starts nothing."""
    return await _waits(org_id, "queued")


async def template_turn(template_org: str) -> dict[str, int | None] | None:
    """Demo template ``template_org``'s place among those waiting for their turn to be prepared
    (sandbox_template_order.TemplateOrder.place); None when it does not wait for one."""
    return await _waits(template_org, "turn")


async def _waits(org_id: str, line: str) -> dict[str, int | None] | None:
    """``org_id``'s place in the supervisor's ``line``, as its process is now."""
    async with _supervisor_client() as client:
        answer = await client.get(f"/children/{org_id}")
    if answer.status_code == 404 and answer.json().get("code") == "sandbox.no_process":
        return None
    if answer.status_code != 200:
        raise _refusal(f"the sandbox supervisor, asked for {org_id}'s process,", answer)
    return answer.json()[line]


async def claim(demo: str) -> str | None:
    """The sandbox whose process the supervisor started ahead for this open of ``demo``
    (sandbox_supervisor.Supervisor.start_ahead) or keeps for the next one (``keep_next``), now this
    open's; None when there is neither."""
    async with _supervisor_client() as client:
        answer = await client.post(f"/ahead/{demo}")
    if answer.status_code != 200:
        raise _refusal(f"the sandbox supervisor, asked for {demo}'s sandbox started ahead,", answer)
    return answer.json()["org"]


async def stop(org_id: str) -> None:
    """Ask the supervisor to stop ``org_id``'s own process, if it has one."""
    async with _supervisor_client() as client:
        answer = await client.delete(f"/children/{org_id}")
    if answer.status_code != 200:
        raise _refusal(f"the sandbox supervisor, stopping {org_id}'s process,", answer)


def _open_key() -> str:
    """The key the supervisor made and gave this process: what its calls are known by."""
    from provisa.sandbox_supervisor import OPEN_KEY_ENV

    return note_live_credential("sandbox_key", os.environ[OPEN_KEY_ENV], platform=True)


async def call(port: int, path: str, body: dict[str, Any]) -> dict[str, Any]:
    """``POST`` ``body`` to ``path`` of the sandbox process on ``port``, with the supervisor's key;
    its answer."""
    from provisa.sandbox_supervisor import child_url, child_verify

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(CALL_TIMEOUT_S, connect=_CONNECT_TIMEOUT_S), verify=child_verify()
    ) as client:
        answer = await client.post(
            f"{child_url(port)}{path}",
            json=body,
            headers={KEY_HEADER: _open_key()},
        )
    if answer.status_code != 200:
        raise _refusal(f"the sandbox process on port {port}, at {path},", answer)
    return answer.json()


def _require_key(request: Request) -> None:
    """Refuse a request that does not carry the supervisor's key, as an unknown route is."""
    given = request.headers.get(KEY_HEADER)
    if given is None or not hmac.compare_digest(given, _open_key()):
        raise ApiError(404, "sandbox.not_found", "Not found")


def _demo_of(body: dict[str, Any]) -> Any:
    """The published demo version the template's process opened the sandbox from."""
    from provisa.api.demo_templates import PublishedDemo

    demo = body["demo"]
    return PublishedDemo(
        name=demo["name"],
        title=demo["title"],
        directory=Path(demo["directory"]),
        order=demo["order"],
    )


def demo_body(demo: Any) -> dict[str, Any]:
    """:func:`_demo_of`'s ``demo``, from the template's process."""
    return {
        "name": demo.name,
        "title": demo.title,
        "directory": str(demo.directory),
        "order": demo.order,
    }


@router.post(OPEN_PATH)
async def open_here(request: Request) -> dict[str, Any]:
    """Finish the open of the sandbox this process was started for: its DuckDB file was written and
    closed by its template's process a moment ago. Its visitor's token, None for a named sandbox,
    and its stages here with the seconds each took, for the open's one line in the log."""
    from provisa.api import build_after_answer
    from provisa.api.demo_sandbox import OpenTimes, finish_in_own_process
    from provisa.api.demo_templates import preload_embedding_models
    from provisa.api.sandbox_tier import SANDBOX_DEMO_ENV

    if not supervised():
        raise ApiError(404, "sandbox.not_found", "Not found")
    _require_key(request)
    body = await request.json()
    require_own_process(body["org_id"])
    demo = _demo_of(body)
    with OpenTimes() as times, build_after_answer.after_an_open():
        token = await finish_in_own_process(
            demo,
            body["org_id"],
            body["person"],
            body["kind"],
            body["carried"],
        )
    if os.environ.get(SANDBOX_DEMO_ENV) == "":
        # Started before any open, it learns its demo from this one.
        preload_embedding_models(demo)
    return {"token": token, "stages": times.stages}


@router.post(WARM_PATH)
async def warm_here(request: Request) -> dict[str, Any]:
    """Start warming the tour of the sandbox this process was started for, with its person's
    credential."""
    from provisa.api import demo_warmup

    if not supervised():
        raise ApiError(404, "sandbox.not_found", "Not found")
    _require_key(request)
    body = await request.json()
    require_own_process(body["org_id"])
    demo_warmup.warm_tour(request.app, body["org_id"], body["demo"], body["headers"])
    return {"warming": body["org_id"]}


def _require_template_process() -> None:
    """Refuse by name unless this is a demo template's own process."""
    from provisa.api.sandbox_tier import is_template_org, own_org

    own = own_org()
    if own is None or not is_template_org(own):
        raise ApiError(
            421,
            "sandbox.wrong_process",
            f"This process is not a demo template's own; it serves {own!r}",
            org=own,
        )


@router.get(TEMPLATE_PATH)
async def template_here(request: Request) -> dict[str, Any]:
    """Where this template's process is with its template (demo_templates.preparation_report)."""
    from provisa.api.demo_templates import preparation_report

    if not supervised():
        raise ApiError(404, "sandbox.not_found", "Not found")
    _require_key(request)
    _require_template_process()
    return preparation_report()


@router.post(HOUSEKEEP_PATH)
async def housekeep_here(request: Request) -> dict[str, Any]:
    """The supervisor designates this template's process for the tier's once-only work
    (demo_sandbox.housekeep), with when it last saw any of its processes asked for and whether
    templates are being prepared, and when it started; the sandboxes reaped."""
    from datetime import datetime

    from provisa.api.demo_sandbox import housekeep

    if not supervised():
        raise ApiError(404, "sandbox.not_found", "Not found")
    _require_key(request)
    _require_template_process()
    body = await request.json()
    reaped = await housekeep(
        datetime.fromisoformat(body["last_used"]),
        bool(body["busy"]),
        datetime.fromisoformat(body["started"]),
    )
    return {"reaped": reaped}


@router.post(PREPARE_PATH)
async def prepare_here(request: Request) -> dict[str, Any]:
    """The supervisor gives this template's process its turn to prepare its template
    (demo_templates.grant_preparation); where it is after."""
    from provisa.api.demo_templates import grant_preparation

    if not supervised():
        raise ApiError(404, "sandbox.not_found", "Not found")
    _require_key(request)
    _require_template_process()
    return grant_preparation()
