# Copyright (c) 2026 Kenneth Stott
# Canary: 8aa8171a-b4bc-44cb-b36c-6603f0c52dec
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: the exception a source's Python driver raised for a kept read reaches the request
that waits for it, whatever other runs raised meanwhile, and is not held for a request that
does not.

A run of a MySQL, Oracle or SQL Server statement for the compiled adapter (``_run``) gives the
exception itself to the run's job, which the adapter drops with the run when no request waits for
it; the adapter hands the waiting request to Python with it (``_bind_failure``), and the request's
read raises it (``handed_failure.raise_for_read``). An encoder's refusal is said back instead, so
that the request is Python's own and answered as Python's path answers it."""

# Requirements: REQ-2404

from __future__ import annotations

import contextvars
import gc
import weakref
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.api import http_graphql
from provisa.core import handed_failure
from provisa.core.json_refusal import NonFiniteNumber

pytestmark = [pytest.mark.unit]


class _Refused(Exception):
    """What the source's driver raised."""


class _Reader:
    def __init__(self, exc: BaseException) -> None:
        self.exc = exc

    def answer(self, job: Any) -> None:  # noqa: ARG002 -- the driver fails before it reads
        raise self.exc


class _Job:
    """A run as the adapter's line hands it to a thread of Python's. ``waits``: whether its
    request still waits for it; one that does not is dropped, and what it was given with it."""

    def __init__(self, exc: BaseException, *, waits: bool) -> None:
        self.reader = _Reader(exc)
        self.remaining_s = 30.0
        self.waits = waits
        self.error: BaseException | None = None
        self.said: str | None = None

    def begin(self, deadline: Any) -> bool:  # noqa: ARG002
        return True

    def expired(self) -> bool:
        raise AssertionError("the run's time did not run out")

    def refused(self, said: str) -> bool:
        self.said = said
        return self.waits

    def raised(self, said: str, error: BaseException) -> bool:  # noqa: ARG002
        if self.waits:
            self.error = error
        return self.waits


def _handed_back(monkeypatch: pytest.MonkeyPatch, error: BaseException) -> BaseException:
    """What the request's read raises once the adapter hands it to Python with ``error``."""
    adapter = SimpleNamespace(take_failure=lambda named: (0, "raised", "", "", [], error))
    monkeypatch.setattr(http_graphql, "_serving", SimpleNamespace(adapter=adapter))

    def read() -> BaseException:
        http_graphql._bind_failure("named")
        with pytest.raises(BaseException) as raised:
            handed_failure.raise_for_read()
        return raised.value

    return contextvars.copy_context().run(read)


def test_the_error_a_request_waits_for_survives_the_raises_nobody_collects(monkeypatch):
    waited = _Refused("the source refused the statement")
    job = _Job(waited, waits=True)
    http_graphql._run(job)
    assert job.error is waited
    # Meanwhile the source fails every other run, each for a request that no longer waits for it
    # (its client left, or its answer had begun): more than any number a table could hold.
    for _ in range(8192):
        http_graphql._run(_Job(_Refused("nobody waits for this"), waits=False))
    assert _handed_back(monkeypatch, job.error) is waited


def test_an_error_no_request_waits_for_is_not_held():
    """What a run raised holds its frames, and with them the rows it had read."""
    job = _Job(_Refused("nobody waits for this"), waits=False)
    gone = weakref.ref(job.reader.exc)
    http_graphql._run(job)
    del job
    gc.collect()
    assert gone() is None


def test_an_encoders_refusal_is_said_back_not_raised():
    """The request goes to Python unhanded, which answers it as its own path does (422)."""
    refusal = NonFiniteNumber()
    job = _Job(refusal, waits=True)
    http_graphql._run(job)
    assert job.said == str(refusal)
    assert job.error is None
