# Copyright (c) 2026 Kenneth Stott
# Canary: 3a8f1c6d-27e4-4b09-95d3-c84e0b7a2f61
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Power BI APIs a Power BI source reads (REQ-2495), as a service principal.

The service principal signs in with the client credentials grant at its tenant's token endpoint,
once for the Power BI REST API (scope ``https://analysis.windows.net/powerbi/api/.default``) and
once for the Fabric REST API (scope ``https://api.fabric.microsoft.com/.default``). Then:

- the admin scanner: ``POST admin/workspaces/getInfo`` with the source's workspaces, at most
  :data:`SCAN_BATCH` a call, ``GET admin/workspaces/scanStatus/{id}`` until it has succeeded, and
  ``GET admin/workspaces/scanResult/{id}``;
- each semantic model's definition: Fabric ``POST workspaces/{ws}/semanticModels/{id}/getDefinition
  ?format=TMSL``, a long running operation followed to its result where it answers 202, by the id
  its ``x-ms-operation-id`` header gives (Microsoft: "can be used to construct the operation status
  URL", learn.microsoft.com/en-us/rest/api/fabric/articles/long-running-operation);
- the activity log: ``GET admin/activityevents`` one UTC day at a time (the API's own rule), each
  day's next page asked for by its ``continuationToken``, over the source's last
  ``activity_days`` days (at most :data:`ACTIVITY_DAYS_KEPT`, what Power BI keeps).

An answer's own addresses (``continuationUri``, ``Location``) are not followed: Power BI names a
regional host in them (``wabi-...-redirect.analysis.windows.net``). Every request is made at the
source's own address, which is where its credential is sent.

Nothing is guessed: an answer that fails, or a scan or operation that does not finish within its
bound, is refused by name.
"""

# Requirements: REQ-2495
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

import httpx

from provisa.core.url_redaction import shown_address  # REQ-1575
from provisa.security.redaction import note_token_answer

#: The Power BI REST API's scope, and the Fabric REST API's.
POWER_BI_SCOPE = "https://analysis.windows.net/powerbi/api/.default"
FABRIC_SCOPE = "https://api.fabric.microsoft.com/.default"
#: The most workspaces one ``getInfo`` call takes (Microsoft: "up to 100 workspaces").
SCAN_BATCH = 100
#: The days of activity Power BI keeps (Microsoft: "within the last 28 days").
ACTIVITY_DAYS_KEPT = 28
#: How many times a scan's status or an operation is asked for before it is refused, and the
#: pause between asks where the answer states no Retry-After.
POLLS = 60
PAUSE_S = 5.0

Pause = Callable[[float], Awaitable[None]]


class PowerBIRefused(RuntimeError):
    """A Power BI or Fabric call that failed, by what it asked."""


@dataclass(frozen=True)
class Settings:
    """Where the source reads and as whom: the Power BI REST root (the source's ``path``), the
    Fabric REST root, the token endpoint of the service principal's tenant, its client id and
    secret (the secret read now), the workspaces read, and the days of activity read."""

    api_url: str
    fabric_url: str
    token_url: str
    client_id: str
    client_secret: str
    workspaces: tuple[str, ...]
    activity_days: int

    def __post_init__(self) -> None:
        checked_scope(self.workspaces, self.activity_days)


def checked_scope(workspaces: tuple[str, ...], activity_days: int) -> None:
    """Refused by name unless some workspaces are read and the days of activity are ones Power BI
    keeps."""
    if not 1 <= activity_days <= ACTIVITY_DAYS_KEPT:
        raise ValueError(
            f"activity_days is {activity_days}: Power BI keeps 1 to {ACTIVITY_DAYS_KEPT} days "
            "of activity"
        )
    if not workspaces:
        raise ValueError("a Power BI source names the workspaces it reads")


def _checked(resp: httpx.Response, what: str) -> httpx.Response:
    if resp.status_code >= 400:
        raise PowerBIRefused(
            f"{what} at {shown_address(str(resp.request.url))} answered {resp.status_code}: "
            f"{resp.text}"
        )
    return resp


async def token(client: httpx.AsyncClient, settings: Settings, scope: str) -> str:
    """A bearer token for the service principal, for ``scope``. The request, whose body holds the
    client secret, follows no redirect."""
    resp = await client.post(
        settings.token_url,
        data={
            "grant_type": "client_credentials",
            "client_id": settings.client_id,
            "client_secret": settings.client_secret,
            "scope": scope,
        },
        follow_redirects=False,
    )
    if resp.is_redirect:
        raise PowerBIRefused(
            f"the service principal's sign-in at {shown_address(settings.token_url)} answered "
            f"{resp.status_code}, a redirect, which is not followed"
        )
    body = _checked(resp, "the service principal's sign-in").json()
    if "access_token" not in body:
        raise PowerBIRefused("the service principal's sign-in answered no access_token")
    note_token_answer(body, f"{settings.token_url} {settings.client_id} {scope}")  # REQ-2087
    return body["access_token"]


def _retry_after(resp: httpx.Response) -> float:
    stated = resp.headers.get("Retry-After")
    if stated is None:
        return PAUSE_S
    return float(stated)


async def _scan_batch(
    client: httpx.AsyncClient, settings: Settings, headers: dict, ids: list[str], pause: Pause
) -> dict[str, Any]:
    started = _checked(
        await client.post(
            f"{settings.api_url}/admin/workspaces/getInfo",
            params={
                "lineage": "True",
                "datasourceDetails": "True",
                "datasetSchema": "True",
                "datasetExpressions": "True",
            },
            json={"workspaces": ids},
            headers=headers,
        ),
        "the scan's start",
    ).json()
    scan_id = started["id"]
    for _ in range(POLLS):
        status = _checked(
            await client.get(
                f"{settings.api_url}/admin/workspaces/scanStatus/{scan_id}", headers=headers
            ),
            f"scan {scan_id}'s status",
        )
        state = status.json()["status"]
        if state == "Succeeded":
            return _checked(
                await client.get(
                    f"{settings.api_url}/admin/workspaces/scanResult/{scan_id}", headers=headers
                ),
                f"scan {scan_id}'s result",
            ).json()
        if state not in ("NotStarted", "Running"):
            raise PowerBIRefused(f"scan {scan_id} ended {state}: {status.text}")
        await pause(_retry_after(status))
    raise PowerBIRefused(f"scan {scan_id} did not finish within {POLLS} looks")


async def scan(
    client: httpx.AsyncClient, settings: Settings, power_bi_token: str, pause: Pause
) -> dict[str, Any]:
    """The scanner's result for the source's workspaces, the batches' answers joined."""
    headers = {"Authorization": f"Bearer {power_bi_token}"}
    workspaces: list[dict] = []
    instances: list[dict] = []
    ids = list(settings.workspaces)
    for start in range(0, len(ids), SCAN_BATCH):
        result = await _scan_batch(
            client, settings, headers, ids[start : start + SCAN_BATCH], pause
        )
        workspaces.extend(result["workspaces"])
        instances.extend(result.get("datasourceInstances", ()))
    return {"workspaces": workspaces, "datasourceInstances": instances}


async def definition(
    client: httpx.AsyncClient,
    settings: Settings,
    fabric_token: str,
    workspace_id: str,
    model_id: str,
    pause: Pause,
) -> dict[str, Any]:
    """A semantic model's TMSL definition answer."""
    headers = {"Authorization": f"Bearer {fabric_token}"}
    what = f"semantic model {model_id}'s definition"
    resp = _checked(
        await client.post(
            f"{settings.fabric_url}/workspaces/{workspace_id}/semanticModels/{model_id}"
            "/getDefinition",
            params={"format": "TMSL"},
            headers=headers,
        ),
        what,
    )
    if resp.status_code == 200:
        return resp.json()
    if "x-ms-operation-id" not in resp.headers:
        raise PowerBIRefused(f"{what} answered {resp.status_code} with no x-ms-operation-id")
    operation = (
        f"{settings.fabric_url}/operations/{quote(resp.headers['x-ms-operation-id'], safe='')}"
    )
    wait = _retry_after(resp)
    for _ in range(POLLS):
        await pause(wait)
        state = _checked(await client.get(operation, headers=headers), what)
        status = state.json()["status"]
        if status == "Succeeded":
            return _checked(await client.get(f"{operation}/result", headers=headers), what).json()
        if status not in ("NotStarted", "Running"):
            raise PowerBIRefused(f"{what} ended {status}: {state.text}")
        wait = _retry_after(state)
    raise PowerBIRefused(f"{what} did not finish within {POLLS} looks")


def _days(now: datetime, days: int) -> list[tuple[str, str]]:
    first = (now - timedelta(days=days - 1)).date()
    out = []
    for i in range(days):
        day = first + timedelta(days=i)
        out.append((f"'{day.isoformat()}T00:00:00.000Z'", f"'{day.isoformat()}T23:59:59.999Z'"))
    return out


def _next_page(settings: Settings, page: dict[str, Any], what: str) -> str | None:
    """Where the page after ``page`` is asked for, None after the last: the source's own address
    with the token alone, quoted, no date range beside it (Microsoft's sample:
    learn.microsoft.com/en-us/fabric/enterprise/powerbi/service-admin-auditing). The token comes
    percent-encoded and is sent as it came: only what is not encoded yet is."""
    token = page.get("continuationToken")
    if page.get("lastResultSet") is True or (token is None and page.get("continuationUri") is None):
        return None
    if token is None:
        raise PowerBIRefused(f"{what} names a next page with no continuationToken")
    return f"{settings.api_url}/admin/activityevents?continuationToken='{quote(token, safe='%')}'"


async def activity(
    client: httpx.AsyncClient, settings: Settings, power_bi_token: str, now: datetime
) -> list[dict[str, Any]]:
    """The activity log's events over the source's last ``activity_days`` UTC days to ``now``."""
    headers = {"Authorization": f"Bearer {power_bi_token}"}
    events: list[dict[str, Any]] = []
    for start, end in _days(now.astimezone(UTC), settings.activity_days):
        what = f"the activity log from {start}"
        page = _checked(
            await client.get(
                f"{settings.api_url}/admin/activityevents",
                params={"startDateTime": start, "endDateTime": end},
                headers=headers,
            ),
            what,
        ).json()
        while True:
            events.extend(page["activityEventEntities"])
            following = _next_page(settings, page, what)
            if following is None:
                break
            page = _checked(await client.get(following, headers=headers), what).json()
    return events


async def read(
    client: httpx.AsyncClient, settings: Settings, now: datetime, pause: Pause = asyncio.sleep
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """One read: the scan result, each semantic model's definition by id, and the events."""
    power_bi = await token(client, settings, POWER_BI_SCOPE)
    fabric = await token(client, settings, FABRIC_SCOPE)
    result = await scan(client, settings, power_bi, pause)
    definitions = {}
    for w in result["workspaces"]:
        for d in w.get("datasets", ()):
            definitions[d["id"]] = await definition(
                client, settings, fabric, w["id"], d["id"], pause
            )
    events = await activity(client, settings, power_bi, now)
    return result, definitions, events
