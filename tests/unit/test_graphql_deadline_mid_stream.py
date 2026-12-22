# Copyright (c) 2026 Kenneth Stott
# Canary: 2d7e4b19-8c35-4f6a-b0e1-9a4c5f2e7d83
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A request deadline that passes while a GraphQL answer streams ends the document, not the
connection (REQ-1905, amended 2026-12-22; REQ-2399).

An answer the cache does not keep streams from its cursor once it passes the room held in the
process. When its request deadline passes mid-stream the client is answered a well-formed
document at status 200: the open list closed, a list root not reached null, and one errors entry
naming the transport (graphql) and the setting (limits.request_timeout). The body is never left
unterminated, and nothing is raised out of the request."""

# Requirements: REQ-1905, REQ-2399

from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any

import pytest

from provisa.api.data import endpoint as E
from provisa.api.request_timeout import serve_within_deadline
from provisa.core import request_deadline
from provisa.core.statement_warnings import collecting
from tests.unit.test_graphql_streamed_answer import (
    _FIELD_ARGS,
    _FLAT,
    _compiled,
    _Reads,
    _state,
    _store,
)

_TIMEOUT_S = 3.0  # room for the rows before the body streams on a loaded runner
_SETTING = "limits.request_timeout"
_BATCH = 1_000
# Rows past the room an answer the cache does not keep is held in (HELD_ANSWER_BYTES, 1 MiB, at
# about 32 bytes a row): the body is streaming once they are read.
_STREAMING_AT = 60_000


@pytest.fixture(autouse=True)
def _timeouts(monkeypatch):
    """GraphQL's request timeout is the default setting's, at three seconds."""
    monkeypatch.setattr("provisa.core.limits.request_timeout_for", lambda transport: _TIMEOUT_S)
    monkeypatch.setattr("provisa.core.limits.request_timeout_setting", lambda transport: _SETTING)


def _batch(start: int) -> list[tuple]:
    return [(i, f"name-{i:07d}") for i in range(start, start + _BATCH)]


async def _checked_between_batches():
    """A cursor the stream checks between batches (``StreamingQueryResult``), slow past the
    point its body is streaming: the deadline passes while a batch is read, in inline work no
    statement is registered for -- where only the watchdog's raise reaches."""
    start = 0
    while True:
        request_deadline.check()
        if start >= _STREAMING_AT:
            time.sleep(0.1)
        yield _batch(start)
        start += _BATCH


async def _cancelled_in_its_statement():
    """A cursor whose fetch past the point its body is streaming blocks in the source until the
    deadline cancels it through its driver."""
    start = 0
    while start < _STREAMING_AT:
        yield _batch(start)
        start += _BATCH
    cancelled = threading.Event()
    with request_deadline.cancel_on_deadline(cancelled.set):
        cancelled.wait(30)
    raise RuntimeError("canceling statement due to user request")
    yield  # pragma: no cover -- an async generator


class _Client:
    def __init__(self) -> None:
        self.messages: list[dict] = []

    async def send(self, message: dict) -> None:
        self.messages.append(message)


async def _receive() -> dict:
    return {"type": "http.request", "body": b"", "more_body": False}


def _serve(prepared: list) -> tuple[_Client, float]:
    """``prepared`` answered over HTTP under the request's own deadline, as the transport
    middleware serves it; the messages the client was sent and how long the request took."""
    client = _Client()
    store = _store()
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/data/graphql",
        "asgi": {"spec_version": "2.4"},
    }

    async def app(scope: Any, receive: Any, send: Any) -> None:
        with collecting():
            response = await E._streamed_answer(prepared, None, _state(store), "r", _FIELD_ARGS)
        await response(scope, receive, send)

    async def _run() -> None:
        with request_deadline.request("graphql") as deadline:
            await serve_within_deadline(app, scope, _receive, client.send, deadline)

    started = time.monotonic()
    asyncio.run(_run())
    return client, time.monotonic() - started


def _the_document(client: _Client) -> dict:
    """The body the client read: complete, and one JSON document."""
    assert client.messages[0]["type"] == "http.response.start"
    assert client.messages[0]["status"] == 200
    bodies = client.messages[1:]
    assert all(m["type"] == "http.response.body" for m in bodies)
    assert bodies[-1].get("more_body", False) is False, "the body was left unterminated"
    return json.loads(b"".join(m.get("body", b"") for m in bodies))


def _the_timeout(document: dict, path: str) -> None:
    assert document["errors"] == [
        {
            "message": f"graphql request exceeded its {_TIMEOUT_S:g}s request timeout ({_SETTING})",
            "path": [path],
        }
    ]


@pytest.mark.parametrize(
    "cursor",
    [_checked_between_batches, _cancelled_in_its_statement],
    ids=["checked-between-batches", "cancelled-in-its-statement"],
)
def test_a_deadline_passed_mid_stream_ends_the_document_with_the_timeout(monkeypatch, cursor):
    _Reads(
        monkeypatch,
        {
            "pets": lambda: (["id", "name"], None, cursor()),
            "owners": lambda: (["id", "name"], None, cursor()),
        },
    )
    prepared = [_compiled("pets", _FLAT), _compiled("owners", _FLAT)]
    client, elapsed = _serve(prepared)
    document = _the_document(client)
    _the_timeout(document, "pets")
    pets = document["data"]["pets"]
    assert len(pets) >= _STREAMING_AT
    assert pets == [{"id": i, "name": f"name-{i:07d}"} for i in range(len(pets))]
    assert document["data"]["owners"] is None  # a list the deadline left unread
    assert elapsed < _TIMEOUT_S + 3


def test_a_deadline_passed_in_a_later_root_closes_that_list(monkeypatch):
    """The deadline passes while a list root after the one that passed the held room streams:
    that list is closed and named in the error; the root before it is whole."""

    async def _whole():
        for start in range(0, _STREAMING_AT, _BATCH):
            yield _batch(start)

    _Reads(
        monkeypatch,
        {
            "pets": lambda: (["id", "name"], None, _whole()),
            "owners": lambda: (["id", "name"], None, _cancelled_in_its_statement()),
        },
    )
    prepared = [_compiled("pets", _FLAT), _compiled("owners", _FLAT)]
    client, _elapsed = _serve(prepared)
    document = _the_document(client)
    _the_timeout(document, "owners")
    assert len(document["data"]["pets"]) == _STREAMING_AT
    assert len(document["data"]["owners"]) == _STREAMING_AT
