# Copyright (c) 2026 Kenneth Stott
# Canary: 5a7c1e90-3b28-4d6f-8e14-c95d20b7f386
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The bytes a caller was sent are on the audit row of the statement they answer (REQ-1174): a row
waits for its answer, a refusal does not, an answer of several statements is shared among them and
a GraphQL request counts once."""

# Requirements: REQ-1174

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from typing import Any

import pytest

from provisa.audit.context import audit_identity_scope, current_answer
from provisa.audit.writer import AuditRecord, AuditWriter
from provisa.usage.delivery import Answer, answering, by_frame, shared
from tests.unit.test_audit_log_setting import _record as _audit_record


@pytest.fixture
def rows(monkeypatch):
    """The rows the writer inserted, by user, once :func:`landed` has waited for it."""
    written: list[dict] = []

    async def insert(_db: object, batch: list[dict]) -> None:
        written.extend(batch)

    async def nothing(*_args: object) -> None:
        return None

    writer = AuditWriter(
        insert=insert, meter=nothing, env_stage=nothing, deployed_commit=nothing, interval_s=0.01
    ).start()
    monkeypatch.setattr("provisa.audit.writer.audit_writer", lambda: writer)

    def landed() -> dict[str, int | None]:
        assert writer.flush(5.0), writer.status()
        return {row["user_id"]: row["bytes_sent"] for row in written}

    landed.enqueue = writer.enqueue  # type: ignore[attr-defined]
    landed.writer, landed.written = writer, written  # type: ignore[attr-defined]
    yield landed
    writer.close(5.0)


def _record(user: str, *, status: int = 200, rows: int = 1, language: str = "sql") -> AuditRecord:
    made = _audit_record(status, query_log=True, meter_pool=None)
    return replace(made, user_id=user, row_count=rows, language=language, answer=current_answer())


def _asked(answer: Answer):
    """A caller's statements, answered with ``answer``."""
    return audit_identity_scope("ann", "http", answer)


def test_a_row_waits_for_its_answer_and_has_its_bytes(rows):
    answer = Answer()
    with _asked(answer):
        rows.enqueue(_record("ann"))
    assert rows() == {}
    answer.sent(40)
    answer.sent(2)
    answer.done()
    assert rows() == {"ann": 42}


def test_a_refusal_or_a_failure_is_written_at_once_with_no_bytes(rows):
    answer = Answer()
    with _asked(answer):
        rows.enqueue(_record("refused", status=403))
        rows.enqueue(_record("failed", status=500))
    assert rows() == {"refused": None, "failed": None}


def test_a_row_of_no_answer_or_of_one_that_is_over_has_no_bytes(rows):
    rows.enqueue(_record("scheduler"))
    answer = Answer()
    answer.sent(9)
    answer.done()
    with _asked(answer):
        rows.enqueue(_record("late"))
    assert rows() == {"scheduler": None, "late": None}


def test_an_answer_dropped_before_its_end_leaves_its_row(rows):
    with audit_identity_scope("ann", "flight"), answering(Answer()) as answer:
        rows.enqueue(_record("ann"))
        parts = answer.streaming([b"12345", b"678"], len)
        del answer
    assert next(parts) == b"12345"
    assert rows() == {}
    parts.close()  # the client left after the first part
    del parts
    assert rows() == {"ann": 5}


def test_a_failure_while_answering_leaves_the_rows_made(rows):
    with (
        pytest.raises(RuntimeError),
        audit_identity_scope("ann", "flight"),
        answering(Answer()) as answer,
    ):
        rows.enqueue(_record("ann"))
        answer.sent(3)
        raise RuntimeError("the client left")
    assert rows() == {"ann": 3}


def test_an_answer_of_several_statements_is_shared_by_their_rows(rows):
    with audit_identity_scope("ann", "flight"), answering(Answer()) as answer:
        rows.enqueue(_record("ann", rows=3))
        rows.enqueue(_record("bob", rows=1))
        answer.sent(101)
    assert rows() == {"ann": 75, "bob": 26}


def test_a_graphql_requests_own_row_has_all_the_bytes_and_its_fields_none(rows):
    with audit_identity_scope("ann", "flight"), answering(Answer()) as answer:
        rows.enqueue(_record("field a", rows=3))
        rows.enqueue(_record("field b", rows=1))
        rows.enqueue(_record("request", rows=4, language="graphql"))
        answer.sent(100)
    assert rows() == {"field a": None, "field b": None, "request": 100}


@pytest.mark.parametrize("weights", [[0, 0, 0], [1, 1, 1], [5, 0, 2], [7]])
@pytest.mark.parametrize("n_bytes", [0, 1, 100, 1_000_003])
def test_the_shares_add_up_to_what_was_sent(n_bytes, weights):
    shares = shared(n_bytes, weights)
    assert sum(shares) == n_bytes and min(shares) >= 0


def test_an_identity_bound_inside_an_answer_is_part_of_it():
    answer = Answer()
    with _asked(answer), audit_identity_scope("ann", "mcp"):
        assert current_answer() is answer
    assert current_answer() is None


async def test_each_frame_of_a_subscription_answers_what_was_read_for_it(rows):
    answer = Answer()

    async def frames():
        for user in ("first", "second"):
            rows.enqueue(_record(user))
            yield user.encode()

    with _asked(answer):
        async for frame in by_frame(frames()):
            answer.sent(len(frame))
    assert rows() == {"first": 5, "second": 6}


@pytest.mark.parametrize(
    ("headers", "parts", "recorded"),
    [
        ([(b"content-length", b"9")], [b"123456789"], 9),
        ([], [b"1234", b"567", b""], 7),
        ([], [b"1234"], 4),
    ],
    ids=["declared", "streamed", "one part"],
)
async def test_an_http_answers_bytes_are_its_bodys(rows, headers, parts, recorded):
    async def app(scope, _receive, send):
        with audit_identity_scope("ann", "http", scope["state"]["answer"]):
            rows.enqueue(_record("ann"))
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        for at, body in enumerate(parts, 1):
            await send({"type": "http.response.body", "body": body, "more_body": at < len(parts)})
            if at == len(parts):  # work the request left running is no part of its answer
                with audit_identity_scope("ann", "http", scope["state"]["answer"]):
                    rows.enqueue(_record("after"))

    async def send(_message):
        pass

    await _http(app)({"type": "http"}, None, send)
    assert rows() == {"ann": recorded, "after": None}


def _http(app):
    """``app`` under what counts its answers and its org's bytes."""
    from provisa.core.egress import AnswerMiddleware, EgressMeterMiddleware

    return AnswerMiddleware(EgressMeterMiddleware(app))


class _Server:
    """uvicorn, as an application sees it: takes what it is sent until ``takes`` bytes of body,
    where its client is gone; drops the rest without a word, and says so to who waits to hear."""

    def __init__(self, takes: int) -> None:
        self.left = asyncio.Event()
        self.takes = takes
        self.taken = 0

    async def receive(self):
        await self.left.wait()
        return {"type": "http.disconnect"}

    async def send(self, message):
        body = message.get("body", b"")
        if self.left.is_set():
            return
        if self.taken + len(body) > self.takes:
            # As a transport whose write failed: its loss is told on the loop's next turn.
            asyncio.get_running_loop().call_soon(self.left.set)
            return
        self.taken += len(body)


@pytest.mark.parametrize("threaded", [False, True], ids=["in place", "on a request thread"])
@pytest.mark.parametrize("streamed", [False, True], ids=["whole", "in parts"])
@pytest.mark.parametrize("takes", [0, 100_000, 3_000_000, 10_000_000])
async def test_a_client_that_leaves_is_never_counted_more_than_it_was_sent(
    rows, threaded, streamed, takes
):
    from provisa.core.egress import AnswerMiddleware
    from provisa.core.request_thread import RequestThreadMiddleware

    size = 10_000_000
    sizes = [500_000] * 20 if streamed else [size]

    async def app(scope, receive, send):
        listening = None if threaded else asyncio.create_task(receive())
        with audit_identity_scope("ann", "http", scope["state"]["answer"]):
            rows.enqueue(_record("ann"))
        length = (b"content-length", str(size).encode())
        await send({"type": "http.response.start", "status": 200, "headers": [length]})
        for at, n in enumerate(sizes, 1):
            body = {"type": "http.response.body", "body": b"x" * n, "more_body": at < len(sizes)}
            await send(body)
        if listening is not None:
            listening.cancel()

    server = _Server(takes)
    asked = iter([{"type": "http.request", "body": b"", "more_body": False}])

    async def receive():
        return next(asked, None) or await server.receive()

    served = AnswerMiddleware(RequestThreadMiddleware(app)) if threaded else AnswerMiddleware(app)
    if not threaded:
        next(asked)
    await served(
        {"type": "http", "method": "GET", "path": "/x", "headers": []}, receive, server.send
    )
    recorded = rows()["ann"]
    assert recorded <= server.taken
    assert recorded >= server.taken - 512 * 1024
    if takes >= size:
        assert recorded == size


async def test_a_head_requests_answer_has_no_bytes(rows):
    async def app(scope, _receive, send):
        with audit_identity_scope("ann", "http", scope["state"]["answer"]):
            rows.enqueue(_record("ann"))
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"123"})

    async def send(_message):
        pass

    await _http(app)({"type": "http", "method": "HEAD"}, None, send)
    assert rows() == {"ann": 0}


def test_a_writer_that_closes_writes_what_answers_hold(rows):
    answer, late = Answer(), Answer()
    with _asked(answer):
        rows.enqueue(_record("ann"))
    answer.sent(5)
    late.sent(7)
    rows.writer._closing = True  # as one closing, before its queues do
    with _asked(late):
        rows.enqueue(_record("late"))
    assert rows.writer.close(5.0) == 0
    assert {row["user_id"]: row["bytes_sent"] for row in rows.written} == {"ann": 5, "late": None}
    answer.sent(5)
    answer.done()  # the answer goes on, and nothing is left to hand over


def test_a_writer_told_of_a_stop_waits_for_no_answer(rows):
    answer = Answer()
    with _asked(answer):
        rows.enqueue(_record("ann"))
    answer.sent(5)
    rows.writer.keep_from_now()
    until = time.monotonic() + 10
    while not rows():
        assert time.monotonic() < until
        time.sleep(0.05)
    assert rows() == {"ann": 5}


def test_a_record_that_cannot_be_handed_over_keeps_no_other_back(rows, monkeypatch):
    real = rows.writer.hand_over

    def refuses_the_first(record, event):
        if record.user_id == "first":
            raise RuntimeError("no")
        real(record, event)

    monkeypatch.setattr(rows.writer, "hand_over", refuses_the_first)
    answer = Answer()
    with _asked(answer):
        rows.enqueue(_record("first"))
        rows.enqueue(_record("second"))
    answer.sent(4)
    with pytest.raises(RuntimeError, match="no"):
        answer.done()
    assert rows() == {"second": 2}


async def test_the_statements_of_a_chat_are_on_the_record_as_it_goes_on(rows, monkeypatch):
    """Each of its events is an answer: a chat may last for as long as its model thinks."""
    from types import SimpleNamespace

    from provisa.api.mcp import chat, status

    async def turn(*_args, **_kwargs):
        rows.enqueue(_record("first"))
        yield {"type": "tool_result"}
        seen.append(rows())
        yield {"type": "done"}

    async def no_agent(*_args):
        return None

    async def body():
        return {"messages": []}

    seen: list[dict] = []
    monkeypatch.setattr(chat, "run_chat", turn)
    monkeypatch.setattr(status, "_agent_of", no_agent)
    monkeypatch.setattr(status, "require_capability_request", lambda *_args: None)
    request: Any = SimpleNamespace(state=SimpleNamespace(role="analyst"), json=body)
    answer = Answer()

    async def send(message):
        answer.sent(len(message.get("body", b"")))

    async def receive():
        await asyncio.Event().wait()

    with _asked(answer):
        response = await status.mcp_chat(request)
        await response({"type": "http", "asgi": {"spec_version": "2.3"}}, receive, send)
    assert seen == [{"first": len(b'data: {"type": "tool_result"}\n\n')}]
