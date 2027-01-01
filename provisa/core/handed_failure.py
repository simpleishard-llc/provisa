# Copyright (c) 2026 Kenneth Stott
# Canary: 1f55ca52-df6f-4692-ba0d-7ebe41208b60
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The failure of a read a compiled adapter made, raised where Python would have met it (REQ-2404).

An adapter answers no error itself: it hands the request to Python with the failure its source gave
(docs/arch/compiled-operations.md, section 7). Python runs the request as it runs any, and the read
that failed raises that failure here instead of asking the source again, so the status, the body
and the audit record are what Python makes of it."""

# Requirements: REQ-2404

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass
class _Handed:
    read: int
    error: Callable[[], BaseException]
    begun: int = 0


_handed: ContextVar[_Handed | None] = ContextVar("provisa_handed_failure", default=None)


def bind(read: int, error: Callable[[], BaseException]) -> None:
    """The current request's read numbered ``read`` (from 0, as they begin) fails with
    ``error()``. The request's own context ends it."""
    _handed.set(_Handed(read, error))


@contextmanager
def handed(read: int, error: Callable[[], BaseException]) -> Generator[None]:
    """:func:`bind` for what is enclosed alone: a transport whose requests share one context."""
    token = _handed.set(_Handed(read, error))
    try:
        yield
    finally:
        _handed.reset(token)


def raise_for_read() -> None:
    """Called as a read of a source begins."""
    handed = _handed.get()
    if handed is None:
        return
    number, handed.begun = handed.begun, handed.begun + 1
    if number == handed.read:
        raise handed.error()
