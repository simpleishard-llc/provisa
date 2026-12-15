# Copyright (c) 2026 Kenneth Stott
# Canary: 518e3f3c-5d1a-4266-863f-f8a2d69b842e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: a kept read of a MySQL, Oracle or SQL Server source whose rows were read whole but
whose answer cannot be written is the request's on Python's own path, never the read's failure.

On Python's own path a ``_by_pk`` root that matched two rows reads its rows to the end (the audit
row says 200, ``_pipeline._drained``) and then fails writing its one row
(``json_encoders.single_row_body``): the failure escapes the request, and the app answers it as
any unhandled one (500, "Internal server error"). Handed to Python as the read's own failure
(``_bind_failure``), it is raised as the read begins instead (``handed_failure.raise_for_read``):
the audit row says 500 and the answer names the error, as a read that failed does."""

# Requirements: REQ-2404

from __future__ import annotations

from typing import Any

import pytest

from provisa.api import http_graphql
from provisa.compiler.sql_types import ColumnRef

pytestmark = [pytest.mark.unit]


class _Stream:
    """A source's cursor: ``batches`` one after another, then none."""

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
    """A run as the adapter's line hands it to a thread of Python's."""

    def __init__(self, reader: Any) -> None:
        self.reader = reader
        self.remaining_s = 30.0
        self.answered: bytes | None = None
        self.said: str | None = None
        self.error: BaseException | None = None

    def values(self) -> list[Any]:
        return [1]

    def begin(self, deadline: Any) -> bool:  # noqa: ARG002
        return True

    def send(self, text: bytes, read: int) -> bool:  # noqa: ARG002
        raise AssertionError("a single row is written whole")

    def done(self, text: bytes, read: int, rows: int, warnings: list[str]) -> bool:  # noqa: ARG002
        self.answered = text
        return True

    def expired(self) -> bool:
        raise AssertionError("the run's time did not run out")

    def refused(self, said: str) -> bool:
        self.said = said
        return True

    def raised(self, said: str, error: BaseException) -> bool:  # noqa: ARG002
        self.error = error
        return True


def _by_pk(rows: list[tuple]) -> tuple[_Job, _Stream]:
    stream = _Stream([rows])
    read = http_graphql._DriverRead(
        _Driver(stream),
        _Statement(),
        "format",
        [ColumnRef(None, "id", "id", None)],
        None,
        "one",
        None,
        None,
    )
    job = _Job(read)
    http_graphql._run(job)
    return job, stream


def test_one_row_by_its_key_is_written_as_pythons_path_writes_it():
    job, stream = _by_pk([(1,)])
    assert job.answered == b'{"id":1}'
    assert job.error is None and job.said is None
    assert stream.closed


def test_a_key_that_matched_two_rows_is_not_handed_back_as_the_reads_failure():
    job, stream = _by_pk([(1,), (1,)])
    assert job.answered is None
    # The read succeeded: what failed is writing its answer, which Python's own path fails at
    # after the read, not as it begins.
    assert job.error is None, f"handed to Python as the read's failure: {job.error!r}"
    assert job.said is not None  # the request is Python's own, as an encoder's refusal is
    assert stream.closed
