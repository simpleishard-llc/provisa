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

from dataclasses import replace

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
    ("method", "headers", "parts", "recorded"),
    [
        ("POST", [(b"content-length", b"9")], [b"123456789"], 9),
        ("POST", [], [b"1234", b"567", b""], 7),
        ("POST", [], [b"1234"], 4),
        # A HEAD says the length of a body it does not send.
        ("HEAD", [(b"content-length", b"9")], [b""], 0),
    ],
    ids=["declared", "streamed", "one part", "head"],
)
async def test_an_http_answers_bytes_are_its_bodys(rows, method, headers, parts, recorded):
    from provisa.core.egress import EgressMeterMiddleware

    async def app(scope, _receive, send):
        with audit_identity_scope("ann", "http", scope["state"]["answer"]):
            rows.enqueue(_record("ann"))
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        for at, body in enumerate(parts, 1):
            await send({"type": "http.response.body", "body": body, "more_body": at < len(parts)})

    async def send(_message):
        pass

    await EgressMeterMiddleware(app)({"type": "http", "method": method}, None, send)
    assert rows() == {"ann": recorded}
