# Copyright (c) 2026 Kenneth Stott
# Canary: 8a3fa58d-1869-4f7e-aa6f-1075d75986fe
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2394: what a failed entity refresh tells of its failure: a refusal of Provisa's own in its own
words, and a driver's or an engine's error by its kind, with the name of what the engine did not
find where that is why it refused the statement. A driver's text may hold the statement it ran, its
parameters or the row it failed on, and a build's rows hold digests of values: none of it is told."""

# Requirements: REQ-2281, REQ-2394

from __future__ import annotations

import sys

from provisa.core.pg_error import PostgresError
from provisa.security.source_errors import not_there


def failure_kind(exc: BaseException) -> str:
    """The kind of failure ``exc`` is: its class, with its SQLSTATE where it has one, and
    the table (or other thing) its statement names that the engine does not have."""
    state = getattr(exc, "sqlstate", None) or getattr(getattr(exc, "orig", None), "sqlstate", None)
    kind = type(exc).__name__
    if state is not None:
        kind = f"{kind} (SQLSTATE {state})"
    missing = not_there(getattr(exc, "orig", None) or exc)
    return kind if missing is None else f"{kind}: {missing}"


def _of_a_driver(exc: BaseException) -> bool:
    """Whether ``exc``'s text is a driver's or an engine's: raised by an installed package, or by
    the executor in an engine's words."""
    if isinstance(exc, PostgresError):
        return True
    module = type(exc).__module__
    root = module.partition(".")[0]
    if root == "sqlite3" or module.startswith("provisa.executor"):
        return True
    return root != "provisa" and root not in sys.stdlib_module_names


class OwnWords(Exception):
    """An error whose text is Provisa's own words alone: it repeats nothing of the error it was
    raised from, or tells that by its kind (:func:`failure_kind`)."""


def _drivers(exc: BaseException) -> list[BaseException]:
    """The drivers' errors among ``exc`` and all it was raised from or while handling, whether or
    not a traceback shows them (``raise ... from None``): any of their texts may be repeated."""
    found: list[BaseException] = []
    seen: set[int] = set()
    left: list[BaseException | None] = [exc]
    while left:
        at = left.pop(0)
        if at is None or id(at) in seen:
            continue
        seen.add(id(at))
        if _of_a_driver(at):
            found.append(at)
        left += [at.__cause__, at.__context__]
    return found


def holds_driver_text(exc: BaseException) -> bool:
    """Whether a traceback of ``exc`` may hold a driver's or an engine's text: an error it shows is
    a driver's, or is one of Provisa's own that may repeat a driver's (:class:`OwnWords`)."""
    at: BaseException | None = exc
    while at is not None:
        if _of_a_driver(at) or (not isinstance(at, OwnWords) and _drivers(at)):
            return True
        at = at.__cause__ or (None if at.__suppress_context__ else at.__context__)
    return False


def failure_text(subject: str, exc: BaseException) -> str:
    """What the scan status of ``subject`` (``entity 'party'``) says of its refresh failed with
    ``exc``. A failure a driver's error is behind is told by kind alone, ``exc``'s and the
    driver's: the driver's text may be repeated in ``exc``'s whole, cut short or reworded, so none
    of it is told. An error of Provisa's own words (:class:`OwnWords`), or with no driver behind
    it, is told in them."""
    if _of_a_driver(exc):
        return f"{subject}: {failure_kind(exc)}"
    drivers = _drivers(exc)
    if not drivers or isinstance(exc, OwnWords):
        return str(exc)
    return f"{subject}: {type(exc).__name__}: {failure_kind(drivers[0])}"
