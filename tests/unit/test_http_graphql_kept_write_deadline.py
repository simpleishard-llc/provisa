# Copyright (c) 2026 Kenneth Stott
# Canary: 7c2f4e91-3b6a-4d58-9e0f-1a8d5c6b2e47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404 (review): a kept read of a MySQL, Oracle or SQL Server source whose deadline passes
while Python writes its rows is the request's timeout, as it is on Python's own path.

The source's rows are read; no statement is in flight, so the deadline's watchdog raises
``DeadlinePassed`` in the run's own thread once its grace passes (``Deadline._at_expiry``), where
the thread is: writing a batch of up to ``_STREAM_BATCH_ROWS`` rows. On Python's own path that
raise ends the request as its timeout (``endpoint._StreamedField.rows``: ``Unanswered`` of it,
re-raised as the request's answer; a 504). The kept run must say its time ran out
(``Job.expired``), not hand the request back to Python as an encoder's failure
(``Job.refused``): handed back, Python reads the whole request again under a new deadline."""

# Requirements: REQ-2404

from __future__ import annotations

import time
from typing import Any

import pytest

from provisa.api import http_graphql, kept_reads
from provisa.compiler.sql_types import ColumnRef
from provisa.executor import json_encoders

pytestmark = [pytest.mark.unit]


class _Stream:
    column_types = None

    def __init__(self, batches: list[list[tuple]]) -> None:
        self._batches = list(batches)
        self.closed = False

    async def fetch(self, size: int) -> list[tuple]:  # noqa: ARG002
        return self._batches.pop(0) if self._batches else []

    async def close(self) -> None:
        self.closed = True


class _Driver:
    def __init__(self, stream: _Stream) -> None:
        self.stream = stream

    async def open_stream(self, statement: Any) -> _Stream:  # noqa: ARG002
        return self.stream


class _Statement:
    def bound(self, style: Any, values: list[Any]) -> tuple[Any, list[Any]]:
        return style, values


class _Job:
    """A run with little time, which says how it ended."""

    def __init__(self, reader: Any) -> None:
        self.reader = reader
        self.remaining_s = 0.2
        self.pool_wait_left_s = 0.2
        self.pool_wait_s = 0.2
        self.timed_out = False
        self.said: str | None = None
        self.error: BaseException | None = None
        self.sent: list[bytes] = []

    def values(self) -> list[Any]:
        return [1]

    def begin(self, deadline: Any) -> bool:  # noqa: ARG002
        return True

    def send(self, text: bytes, read: int) -> bool:  # noqa: ARG002
        self.sent.append(text)
        return True

    def done(
        self,
        text: bytes,
        read: int,  # noqa: ARG002
        rows: int,  # noqa: ARG002
        warnings: list[str],  # noqa: ARG002
        joined: dict[str, int],  # noqa: ARG002
    ) -> bool:
        raise AssertionError("the run was answered after its deadline's raise")

    def expired(self) -> bool:
        self.timed_out = True
        return True

    def refused(self, said: str) -> bool:
        self.said = said
        return True

    def raised(self, said: str, error: BaseException) -> bool:  # noqa: ARG002
        self.error = error
        return True


def _until_raised(*_: Any, **__: Any) -> Any:
    """Writing that outlasts the run's deadline: it ends only when the deadline's own raise does."""
    from provisa.core import request_deadline

    deadline = request_deadline.current()
    assert deadline is not None
    stop = time.monotonic() + 10
    while time.monotonic() < stop:
        time.sleep(0.002)
    raise AssertionError("the deadline's raise never landed")


@pytest.mark.parametrize("kind", ["rows", "one"])
def test_a_deadline_that_passes_while_rows_are_written_is_the_requests_timeout(monkeypatch, kind):
    # Writing a batch: rows go through _encoded, one row by its key through graphql_field.
    monkeypatch.setattr(
        json_encoders, "_encoded" if kind == "rows" else "graphql_field", _until_raised
    )
    stream = _Stream([[(1,)]])
    read = http_graphql._DriverRead(
        _Driver(stream),
        _Statement(),
        "format",
        [ColumnRef(None, "id", "id", None)],
        None,
        kind,
        None,
        None,
    )
    job = _Job(read)
    kept_reads.run(job)
    assert job.said is None, f"handed back to Python as an encoder's failure: {job.said!r}"
    assert job.error is None, f"handed to Python as the read's failure: {job.error!r}"
    assert job.timed_out, "not answered as the request's timeout"
    assert job.sent == []
    assert stream.closed
