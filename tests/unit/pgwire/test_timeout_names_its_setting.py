# Copyright (c) 2026 Kenneth Stott
# Canary: 57f3fa2c-8814-4b3d-81e3-edc2ce27fe36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1905: a pgwire statement that outran its request timeout is answered 57014 with the
timeout's own message, naming the transport and the setting -- not the text of the source's
cancel (PostgreSQL's "canceling statement due to user request"), which the driver raised once the
deadline cancelled the statement through it."""

# Requirements: REQ-1905

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from provisa.core import request_deadline
from provisa.pgwire.server import ProvisaHandler


class _Canceled(psycopg.errors.QueryCanceled):
    """The source's cancel, as psycopg raises it: 57014 and PostgreSQL's primary message."""

    def __str__(self) -> str:
        return "canceling statement due to user request"


def _handler(deadline: request_deadline.Deadline | None) -> tuple[Any, list[tuple]]:
    sent: list[tuple] = []
    handler: Any = ProvisaHandler.__new__(ProvisaHandler)
    handler._deadline = deadline
    handler._send_pg_error = lambda *args: sent.append(args)
    return handler, sent


def _expired() -> request_deadline.Deadline:
    deadline = request_deadline.open_request("pgwire")
    deadline.expires = 0.0
    assert deadline.fired
    return deadline


def _source_cancel_under(deadline: request_deadline.Deadline) -> BaseException:
    try:
        try:
            raise _Canceled()
        except _Canceled as exc:
            raise deadline.expired_error() from exc
    except TimeoutError as exc:
        return exc


@pytest.mark.parametrize("raised", ["the deadline's error", "the driver's error"])
def test_a_statement_ended_by_its_request_timeout_names_the_transport_and_setting(raised):
    deadline = _expired()
    try:
        error = _source_cancel_under(deadline)
        if raised == "the driver's error":
            error = error.__cause__
        handler, sent = _handler(deadline)
        handler.send_error(error)
        ((severity, sqlstate, message, *_),) = sent
        assert (severity, sqlstate) == ("ERROR", "57014")
        assert "pgwire" in message and "limits.request_timeouts.pgwire" in message, message
    finally:
        deadline.stop()


def test_a_cancel_request_keeps_postgresql_s_own_text():
    deadline = request_deadline.open_request("pgwire")
    try:
        deadline.expire("canceling statement due to user request")
        handler, sent = _handler(deadline)
        handler.send_error(_Canceled())
        ((_, sqlstate, message, *_),) = sent
        assert (sqlstate, message) == ("57014", "canceling statement due to user request")
    finally:
        deadline.stop()
