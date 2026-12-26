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

from provisa.api import http_graphql, kept_reads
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
        # What is left of its source's pool wait once taken from the line, and the whole wait.
        self.pool_wait_left_s = 10.0
        self.pool_wait_s = 10.0
        self.answered: bytes | None = None
        self.joined: dict[str, int] | None = None
        self.said: str | None = None
        self.error: BaseException | None = None

    def values(self) -> list[Any]:
        return [1]

    def begin(self, deadline: Any) -> bool:  # noqa: ARG002
        return True

    def send(self, text: bytes, read: int) -> bool:  # noqa: ARG002
        raise AssertionError("a single row is written whole")

    def done(
        self,
        text: bytes,
        read: int,  # noqa: ARG002
        rows: int,  # noqa: ARG002
        warnings: list[str],  # noqa: ARG002
        joined: dict[str, int],
    ) -> bool:
        self.answered = text
        self.joined = joined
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
    kept_reads.run(job)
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


# -- an encoder's failure writing rows as they come ------------------------------------------------


class _Rows(_Job):
    """A run of a list root, whose rows are written as they come."""

    def __init__(self, reader: Any) -> None:
        super().__init__(reader)
        self.sent: list[bytes] = []

    def send(self, text: bytes, read: int) -> bool:  # noqa: ARG002
        self.sent.append(text)
        return True


@pytest.mark.parametrize("kind", ["rows", "one"])
def test_the_rows_of_each_relationship_are_told_for_the_query_stats(kind):
    """REQ-2441: the adapter counts them in the read's stats, as Python's path does."""
    columns = [
        ColumnRef(None, "id", "id", None),
        ColumnRef(None, "name", "name", "customer", cardinality="many-to-one"),
    ]
    read = http_graphql._DriverRead(
        _Driver(_Stream([[(1, "x")]])), _Statement(), "format", columns, None, kind, None, None
    )
    job = _Rows(read)
    kept_reads.run(job)
    assert job.error is None and job.said is None
    assert job.joined == {"customer": 1}


def test_an_encoder_failure_writing_rows_is_pythons_own_not_the_reads_failure():
    """On Python's own path a root whose first rows its encoder cannot write fails the request as
    it lands (``endpoint._StreamedField.rows``: ``Unanswered``): a 500, "Internal server error",
    its type ``EncoderFailed``, and no audit row of the statement. Handed back as the read's own
    failure, the request would be answered as a read that failed instead."""
    from provisa.executor.json_encoders import EncoderFailed

    # A to-many relationship joined to a root whose rows are not numbered: the encoder cannot
    # nest it (EncoderFailed), which is no refusal.
    columns = [
        ColumnRef(None, "id", "id", None),
        ColumnRef(None, "line", "line", "id", cardinality="one-to-many", is_agg=True),
    ]
    stream = _Stream([[(1, "x")]])
    read = http_graphql._DriverRead(
        _Driver(stream), _Statement(), "format", columns, None, "rows", None, None
    )
    job = _Rows(read)
    kept_reads.run(job)
    assert job.error is None, f"handed to Python as the read's failure: {job.error!r}"
    assert job.sent == []
    assert job.said == str(
        EncoderFailed("a to-many relationship is joined to a root whose rows are not numbered")
    )
    assert stream.closed


# -- a run whose deadline passes -------------------------------------------------------------------


class _Late:
    """A source's driver that fails as its run's deadline passes: with ``exc``, or, when None, not
    at all until the deadline's own raise ends it."""

    def __init__(self, exc: BaseException | None) -> None:
        self.exc = exc

    async def open_stream(self, statement: Any) -> _Stream:  # noqa: ARG002
        import time

        from provisa.core import request_deadline

        deadline = request_deadline.current()
        assert deadline is not None
        while self.exc is None or not deadline.fired:
            time.sleep(0.002)
        raise self.exc


class _Timed(_Job):
    """A run with little time, which says whether it was answered as expired."""

    def __init__(self, reader: Any) -> None:
        super().__init__(reader)
        self.remaining_s = 0.2
        self.timed_out = False

    def expired(self) -> bool:
        self.timed_out = True
        return True


def _late(exc: BaseException | None) -> _Timed:
    read = http_graphql._DriverRead(
        _Late(exc), _Statement(), "format", [], None, "rows", None, None
    )
    job = _Timed(read)
    kept_reads.run(job)
    return job


def test_a_failure_as_the_deadline_passes_that_is_not_a_timeout_is_the_reads_own():
    """A source's pool whose own limit ends a wait for a connection as the run's deadline passes
    says none was returned (``BlockingPool.getconn``): on Python's own path that is the read's
    failure (``endpoint._answer_error``: a 500 naming it), never the request's timeout."""

    class PoolTimeout(RuntimeError):
        pass

    error = PoolTimeout("mysql: no connection returned within 0.2s (all 2 checked out)")
    job = _late(error)
    assert not job.timed_out, "answered as the request's timeout"
    assert job.error is error


def test_a_timeout_as_the_deadline_passes_is_the_requests_timeout():
    job = _late(TimeoutError("the statement was cancelled"))
    assert job.timed_out and job.error is None


def test_a_run_the_deadline_ends_is_the_requests_timeout():
    job = _late(None)
    assert job.timed_out and job.error is None


# -- a run taken from its line after part of its wait has passed ----------------------------------


class _Full:
    """A source's driver whose pool has every connection checked out: its stream waits for one
    as the pool has a borrower wait (``BlockingPool.getconn``)."""

    def __init__(self) -> None:
        from provisa.core.sync_pool import BlockingPool

        self.pool = BlockingPool(
            object, lambda _c: None, minsize=1, maxsize=1, wait_s=10.0, name="mysql"
        )
        self.pool.getconn()

    async def open_stream(self, statement: Any) -> _Stream:  # noqa: ARG002
        self.pool.getconn()
        raise AssertionError("no connection was returned")


def test_a_run_taken_late_waits_in_the_pool_only_for_what_is_left_of_its_wait():
    """REQ-2404: a run that waited 9.8 s of its 10 s in its source's line waits 0.2 s more in the
    pool, not 10 s again, and is told what a borrower of Python's own path that waited 10 s is."""
    import time

    driver = _Full()
    read = http_graphql._DriverRead(driver, _Statement(), "format", [], None, "rows", None, None)
    job = _Job(read)
    job.pool_wait_left_s = 0.2
    began = time.monotonic()
    kept_reads.run(job)
    assert time.monotonic() - began < 2.0, "waited the pool's whole wait again"
    assert job.error is not None and job.answered is None
    assert str(job.error) == str(driver.pool.timed_out(10.0))


# -- which limit ended a run's wait for a connection -----------------------------------------------


class _Told(_Timed):
    """A run with time to spare by its own clock, whose wait in its line was ``waited_s``."""

    def __init__(self, reader: Any, waited_s: float) -> None:
        super().__init__(reader)
        self.remaining_s = 30.0
        self.pool_wait_left_s = 0.0
        self.pool_wait_s = waited_s


def _waiting(waited_s: float) -> tuple[_Told, _Full]:
    driver = _Full()
    read = http_graphql._DriverRead(driver, _Statement(), "format", [], None, "rows", None, None)
    return _Told(read, waited_s), driver


def test_a_run_whose_deadline_ended_its_wait_in_the_pool_is_timed_out():
    """REQ-1905, REQ-2404: the run's wait was 2 s of the pool's 10 s, so its request's deadline is
    what ended it, though the pool gives up before the run's own clock has reached it."""
    job, _driver = _waiting(2.0)
    kept_reads.run(job)
    assert job.error is None, f"handed to Python as the read's failure: {job.error!r}"
    assert job.timed_out


def test_a_run_the_pools_own_limit_ended_is_told_what_the_pool_says():
    job, driver = _waiting(10.0)
    kept_reads.run(job)
    assert not job.timed_out, "answered as the request's timeout"
    assert str(job.error) == str(driver.pool.timed_out(10.0))


class _Line(_Full):
    """A driver every thread of whose line is busy (``MySQLDriver.no_connection``)."""

    _ACQUIRE_TIMEOUT = 10.0

    def no_connection(self, wait_s: float) -> BaseException:
        return self.pool.timed_out(wait_s)


@pytest.mark.parametrize(("waited_s", "timed_out"), [(2.0, True), (10.0, False)])
def test_a_run_no_thread_took_is_answered_by_what_ended_its_wait(waited_s, timed_out):
    driver = _Line()
    read = http_graphql._DriverRead(driver, _Statement(), "format", [], None, "rows", None, None)
    job = _Told(read, waited_s)
    kept_reads.untaken(job, waited_s)
    assert job.timed_out is timed_out
    if timed_out:
        assert job.error is None
    else:
        assert str(job.error) == str(driver.pool.timed_out(10.0))
