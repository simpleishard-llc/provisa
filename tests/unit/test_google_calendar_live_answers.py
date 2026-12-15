# Copyright (c) 2026 Kenneth Stott
# Canary: 624f6afb-3f92-486f-97ff-bf9397a67906
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Google Calendar and Tasks as they answer, read and written (REQ-1994).

A cancelled occurrence is a row while its series is on the calendar, and none once the series is
deleted; a series is always written with the time zone Google expands it in; a task named by id
alone is found in whichever of the account's lists holds it, however Google refuses it in the
others.
"""

# Requirements: REQ-1994
from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from provisa.google_workspace import calendar_read
from provisa.google_workspace.calendar_write import GoogleWriter
from provisa.google_workspace.gmail import GmailRefused
from provisa.google_workspace.workspace_api import WorkspaceApi

pytestmark = pytest.mark.asyncio

ADA = "ada@example.test"
EVENTS = "/calendar/v3/calendars/primary/events"
LISTS = "/tasks/v1/users/@me/lists"

MOVED = {
    "id": "s1_20261014T080000Z",
    "status": "confirmed",
    "summary": "Stand-up (moved)",
    "recurringEventId": "s1",
    "originalStartTime": {"dateTime": "2026-10-14T08:00:00Z"},
    "start": {"dateTime": "2026-10-14T10:00:00Z"},
    "end": {"dateTime": "2026-10-14T10:15:00Z"},
}
#: A cancelled occurrence holds its own id, its series and its original start; nothing else of it
#: is promised (Events resource, ``status``).
CANCELLED = {
    "id": "s1_20261015T080000Z",
    "status": "cancelled",
    "recurringEventId": "s1",
    "originalStartTime": {"dateTime": "2026-10-15T08:00:00Z"},
}
SERIES = {
    "id": "s1",
    "status": "confirmed",
    "summary": "Stand-up",
    "recurrence": ["RRULE:FREQ=DAILY;COUNT=3"],
    "start": {"dateTime": "2026-10-13T08:00:00Z", "timeZone": "UTC"},
    "end": {"dateTime": "2026-10-13T08:15:00Z", "timeZone": "UTC"},
}


class _Google:
    """Answers by method, path and page token; anything else is not found."""

    def __init__(self) -> None:
        self.answers: dict[tuple[str, str, str | None], tuple[int, Any]] = {}
        self.asked: list[tuple[str, str, Any]] = []
        self.params: list[dict[str, str]] = []

    def says(self, method: str, path: str, body: Any, *, page=None, status: int = 200) -> None:
        self.answers[(method, path, page)] = (status, body)

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content) if request.content else None
        self.asked.append((request.method, path, body))
        self.params.append(dict(request.url.params))
        key = (request.method, path, request.url.params.get("pageToken"))
        status, answer = self.answers.get(
            key, (404, {"error": {"errors": [{"reason": "notFound"}]}})
        )
        return httpx.Response(status, json=answer)


@pytest.fixture
async def google():
    stub = _Google()
    async with httpx.AsyncClient(transport=httpx.MockTransport(stub.handle)) as client:

        async def token() -> str:
            return "token"

        stub.api = WorkspaceApi(ADA, token, client)  # type: ignore[attr-defined]
        stub.writer = GoogleWriter(stub.api, send_updates=False)  # type: ignore[attr-defined]
        yield stub


async def _event_rows(google) -> dict[str, dict]:
    google.says("GET", "/calendar/v3/users/me/calendarList", {"items": [{"id": "primary"}]})
    batches = [batch async for batch in calendar_read.account_rows(google.api, "events")]
    return {row["id"]: row for batch in batches for row in batch}


# -- events ------------------------------------------------------------------------------------


async def test_a_live_series_has_its_moved_and_its_cancelled_occurrence(google):
    """Google lists them in no stated order: here the series comes a page after its exceptions."""
    google.says("GET", EVENTS, {"items": [CANCELLED, MOVED], "nextPageToken": "2"})
    google.says("GET", EVENTS, {"items": [SERIES]}, page="2")
    rows = await _event_rows(google)
    assert {i: r["kind"] for i, r in rows.items()} == {
        SERIES["id"]: "series_master",
        MOVED["id"]: "exception",
        CANCELLED["id"]: "exception",
    }
    assert (rows[MOVED["id"]]["title"], rows[MOVED["id"]]["is_cancelled"]) == (
        "Stand-up (moved)",
        False,
    )
    cancelled = rows[CANCELLED["id"]]
    assert (cancelled["series_id"], cancelled["is_cancelled"]) == ("s1", True)
    assert cancelled["original_start_at"].isoformat() == "2026-10-15T08:00:00+00:00"


async def test_a_deleted_series_leaves_no_occurrence_behind(google):
    """Deleting a series cancels its exceptions with it: none of them is on the calendar."""
    moved = {**MOVED, "status": "cancelled"}
    dead = {"id": "s1", "status": "cancelled"}
    google.says("GET", EVENTS, {"items": [dead, moved, CANCELLED]})
    assert await _event_rows(google) == {}


async def test_an_occurrence_is_found_past_an_empty_page(google):
    instances = f"{EVENTS}/s1/instances"
    google.says("GET", instances, {"items": [], "nextPageToken": "2"})
    google.says("GET", instances, {"items": [MOVED]}, page="2")
    (found,) = await google.writer.find_events(
        {"calendar_id": "primary", "series_id": "s1", "original_start_at": "2026-10-14T08:00:00Z"}
    )
    assert found.row["id"] == MOVED["id"]


async def test_a_series_written_without_a_time_zone_is_expanded_in_utc(google):
    """Google requires the zone of a recurring event; its times are written in UTC."""
    google.says("POST", EVENTS, {"id": "s1"})
    await google.writer.insert_event(
        {
            "calendar_id": "primary",
            "title": "Stand-up",
            "start_at": "2026-10-13T08:00:00Z",
            "end_at": "2026-10-13T08:15:00Z",
            "recurrence": "RRULE:FREQ=DAILY;COUNT=3",
        }
    )
    body = google.asked[-1][2]
    assert (body["start"], body["end"]) == (SERIES["start"], SERIES["end"])


async def test_a_series_keeps_the_time_zone_it_states(google):
    google.says("POST", EVENTS, {"id": "s1"})
    await google.writer.insert_event(
        {
            "calendar_id": "primary",
            "start_at": "2026-10-13T08:00:00Z",
            "end_at": "2026-10-13T08:15:00Z",
            "start_time_zone": "Europe/London",
            "recurrence": "RRULE:FREQ=DAILY;COUNT=3",
        }
    )
    body = google.asked[-1][2]
    assert (body["start"]["timeZone"], body["end"]["timeZone"]) == ("Europe/London",) * 2


async def test_an_all_day_series_has_no_time_zone(google):
    google.says("POST", EVENTS, {"id": "s1"})
    await google.writer.insert_event(
        {
            "calendar_id": "primary",
            "is_all_day": True,
            "start_date": "2026-10-13",
            "end_date": "2026-10-14",
            "recurrence": "RRULE:FREQ=DAILY;COUNT=3",
        }
    )
    body = google.asked[-1][2]
    assert (body["start"], body["end"]) == ({"date": "2026-10-13"}, {"date": "2026-10-14"})


#: One occurrence of an all-day daily series, as ``events.instances`` gives it: its original
#: start is a day (``originalStartTime.date``, "yyyy-mm-dd", if this is an all-day event).
ALL_DAY = {
    "id": "s2_20261014",
    "status": "confirmed",
    "summary": "Leave",
    "recurringEventId": "s2",
    "originalStartTime": {"date": "2026-10-14"},
    "start": {"date": "2026-10-14"},
    "end": {"date": "2026-10-15"},
}


async def test_an_all_day_occurrence_is_named_by_its_original_start_date(google):
    """An occurrence of an all-day series has no original start time, only its day: the write
    names it by series_id and original_start_date, and Google is asked for that day."""
    instances = f"{EVENTS}/s2/instances"
    google.says("GET", instances, {"items": [ALL_DAY]})
    google.says("PATCH", f"{EVENTS}/{ALL_DAY['id']}", ALL_DAY)
    (found,) = await google.writer.find_events(
        {"calendar_id": "primary", "series_id": "s2", "original_start_date": "2026-10-14"}
    )
    assert google.params[-1]["originalStart"] == "2026-10-14"
    assert (found.row["id"], found.row["original_start_date"].isoformat()) == (
        ALL_DAY["id"],
        "2026-10-14",
    )
    assert found.row["original_start_at"] is None
    await google.writer.update_event(found.handle, {"title": "Leave (half day)"})
    assert google.asked[-1] == (
        "PATCH",
        f"{EVENTS}/{ALL_DAY['id']}",
        {"summary": "Leave (half day)"},
    )


async def test_an_occurrence_whose_original_start_is_not_the_one_named_is_no_row(google):
    """Only the occurrence whose original start is the one named is written, whatever else the
    answer holds."""
    google.says("GET", f"{EVENTS}/s2/instances", {"items": [ALL_DAY]})
    assert (
        await google.writer.find_events(
            {"calendar_id": "primary", "series_id": "s2", "original_start_date": "2026-10-15"}
        )
        == []
    )
    google.says("GET", f"{EVENTS}/s1/instances", {"items": [MOVED]})
    assert (
        await google.writer.find_events(
            {
                "calendar_id": "primary",
                "series_id": "s1",
                "original_start_at": "2026-10-15T08:00:00Z",
            }
        )
        == []
    )


# -- tasks -------------------------------------------------------------------------------------


@pytest.fixture
def two_lists(google):
    """Two task lists, on two pages. The first does not hold t1, and says so with a 400, as a
    malformed request is answered; the second holds it."""
    google.says("GET", LISTS, {"items": [{"id": "l1"}], "nextPageToken": "2"})
    google.says("GET", LISTS, {"items": [{"id": "l2"}]}, page="2")
    invalid = {"error": {"errors": [{"reason": "invalid"}]}}
    google.says("GET", "/tasks/v1/lists/l1/tasks/t1", invalid, status=400)
    google.says("GET", "/tasks/v1/lists/l1/tasks", {"items": [{"id": "other"}]})
    task = {"id": "t1", "title": "Call", "status": "needsAction"}
    google.says("GET", "/tasks/v1/lists/l2/tasks/t1", task)
    google.says("PATCH", "/tasks/v1/lists/l2/tasks/t1", task)
    return google


async def test_a_task_is_found_in_whichever_list_holds_it(two_lists):
    writer = two_lists.writer
    (found,) = await writer.find_tasks({"id": "t1"})
    assert (found.row["id"], found.row["task_list_id"]) == ("t1", "l2")
    await writer.update_task(found.handle, {"status": "done"})
    assert two_lists.asked[-1] == (
        "PATCH",
        "/tasks/v1/lists/l2/tasks/t1",
        {"status": "completed"},
    )


async def test_a_task_not_in_the_list_named_is_no_row(two_lists):
    assert await two_lists.writer.find_tasks({"id": "t1", "task_list_id": "l1"}) == []


async def test_a_task_the_list_holds_and_google_refuses_is_a_refusal(two_lists):
    two_lists.says("GET", "/tasks/v1/lists/l1/tasks", {"items": [{"id": "t1"}]})
    with pytest.raises(GmailRefused, match="tasks.get"):
        await two_lists.writer.find_tasks({"id": "t1"})


#: A task assigned to the account from a document, as ``tasks.list`` gives it with
#: ``showAssigned``: its ``assignmentInfo`` is output only (Tasks API, Task resource).
ASSIGNED = {
    "id": "t9",
    "title": "Review section 2",
    "status": "needsAction",
    "assignmentInfo": {
        "linkToTask": "https://docs.google.com/document/d/doc1/edit?disco=AAAA",
        "surfaceType": "DOCUMENT",
        "driveResourceInfo": {"driveFileId": "doc1", "resourceKey": ""},
    },
}


class _AssignedTasks(_Google):
    """Google's ``tasks.list``: a task assigned from Docs or Chat is in the answer only when
    ``showAssigned`` is asked for (its default is false)."""

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/tasks/v1/lists/l1/tasks":
            self.params.append(dict(request.url.params))
            own = {"id": "t1", "title": "Call", "status": "needsAction"}
            shown = request.url.params.get("showAssigned") == "true"
            return httpx.Response(200, json={"items": [own, *([ASSIGNED] if shown else [])]})
        return super().handle(request)


async def test_the_tasks_read_holds_the_tasks_assigned_to_the_account():
    stub = _AssignedTasks()
    stub.says("GET", LISTS, {"items": [{"id": "l1"}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(stub.handle)) as client:

        async def token() -> str:
            return "token"

        api = WorkspaceApi(ADA, token, client)
        batches = [batch async for batch in calendar_read.account_rows(api, "tasks")]
    rows = {row["id"]: row for batch in batches for row in batch}
    assert set(rows) == {"t1", "t9"}
    assert rows["t9"]["assignment_info"] == ASSIGNED["assignmentInfo"]
    assert rows["t1"]["assignment_info"] is None
