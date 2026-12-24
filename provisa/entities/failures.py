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
words, and a driver's or an engine's error by its kind alone. A driver's text may hold the statement
it ran, its parameters or the row it failed on, and a build's rows hold digests of values."""

# Requirements: REQ-2281, REQ-2394

from __future__ import annotations

import sys

from provisa.core.pg_error import PostgresError


def failure_kind(exc: BaseException) -> str:
    """The kind of failure ``exc`` is: its class, with its SQLSTATE where it has one."""
    state = getattr(exc, "sqlstate", None) or getattr(getattr(exc, "orig", None), "sqlstate", None)
    kind = type(exc).__name__
    return kind if state is None else f"{kind} (SQLSTATE {state})"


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


def _drivers(exc: BaseException) -> list[BaseException]:
    """The drivers' errors among ``exc`` and what it was raised from, or while handling."""
    found, at = [], exc
    while at is not None:
        if _of_a_driver(at):
            found.append(at)
        at = at.__cause__ or (None if at.__suppress_context__ else at.__context__)
    return found


def holds_driver_text(exc: BaseException) -> bool:
    """Whether ``exc``, or what it was raised from, is a driver's or an engine's error."""
    return bool(_drivers(exc))


def failure_text(subject: str, exc: BaseException) -> str:
    """What the scan status of ``subject`` (``entity 'party'``) says of its refresh failed with
    ``exc``. A driver's error is its kind; one of Provisa's own that repeats a driver's text keeps
    its own words, with the kind in that text's place."""
    if _of_a_driver(exc):
        return f"{subject}: {failure_kind(exc)}"
    text = str(exc)
    for driver in _drivers(exc):
        # The whole text, else whichever of its lines is repeated (``replica_indexes.DuplicateKey``
        # holds the first).
        said = str(driver)
        lines = sorted({line.strip() for line in said.splitlines()}, key=len, reverse=True)
        for told in filter(None, (said, *lines)):
            text = text.replace(told, failure_kind(driver))
    return text
