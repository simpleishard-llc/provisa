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

A run of a MySQL, Oracle or SQL Server statement for the compiled adapter (``_run``) keeps what
it raised under a number; the adapter hands the request to Python with that number
(``_bind_failure``), and the request's read raises it (``handed_failure.raise_for_read``)."""

# Requirements: REQ-2404

from __future__ import annotations

import contextvars
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.api import http_graphql
from provisa.core import handed_failure

pytestmark = [pytest.mark.unit]


class _Refused(Exception):
    """What the source's driver raised."""


class _Reader:
    def __init__(self, exc: BaseException) -> None:
        self.exc = exc

    def answer(self, job: Any) -> None:  # noqa: ARG002 -- the driver fails before it reads
        raise self.exc


class _Job:
    """A run as the adapter's line hands it to a thread of Python's."""

    def __init__(self, exc: BaseException, *, waits: bool) -> None:
        self.reader = _Reader(exc)
        self.remaining_s = 30.0
        self.waits = waits
        self.kept: int | None = None

    def begin(self, deadline: Any) -> bool:  # noqa: ARG002
        return True

    def expired(self) -> bool:
        raise AssertionError("the run's time did not run out")

    def raised(self, said: str, kept: int) -> bool:  # noqa: ARG002
        self.kept = kept
        return self.waits


@pytest.fixture(autouse=True)
def _none_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http_graphql, "_raised", {})


def _handed_back(monkeypatch: pytest.MonkeyPatch, kept: int) -> BaseException:
    """What the request's read raises once the adapter hands it to Python with ``kept``."""
    adapter = SimpleNamespace(take_failure=lambda named: (0, "raised", "", str(kept), []))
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
    assert job.kept is not None
    # Meanwhile the source fails every other run, each for a request that no longer waits for it
    # (its client left, or its answer had begun): more than the most kept.
    for _ in range(http_graphql._RAISED_KEPT):
        http_graphql._run(_Job(_Refused("nobody waits for this"), waits=False))
    assert _handed_back(monkeypatch, job.kept) is waited


def test_an_error_no_request_waits_for_is_not_held():
    """What a run raised holds its frames, and with them the rows it had read."""
    http_graphql._run(_Job(_Refused("nobody waits for this"), waits=False))
    assert http_graphql._raised == {}
