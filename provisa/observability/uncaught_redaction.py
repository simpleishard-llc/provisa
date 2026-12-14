# Copyright (c) 2026 Kenneth Stott
# Canary: fe72ccaf-8a70-4e99-bda2-70c84cf1579b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An error nothing catches is redacted as a log line is (REQ-2087).

Python writes one to stderr itself, past every logging handler: what ends the process (a start that
fails), what ends a thread, and what a finaliser raises. Importing :mod:`provisa` puts these in the
place of Python's own writers, so every Provisa process (server, workers, CLI) has them from its
first line. Each writes what Python's would, redacted."""

# Requirements: REQ-2087

from __future__ import annotations

import sys
import threading
import traceback
from types import TracebackType


def _write(
    heading: str,
    error: BaseException | None,
    kind: type[BaseException],
    trace: TracebackType | None,
) -> None:
    said = heading + "".join(traceback.format_exception(kind, error, trace))
    try:
        # Read here: importing provisa must not import the redaction rules with it.
        from provisa.core.request_context import current_org
        from provisa.security.redaction import redact

        said = redact(said, current_org.get())
    except BaseException as exc:  # noqa: BLE001 - Python would print the error itself, unredacted
        said = (
            f"{heading}{kind.__name__}: its text is withheld, as it could not be redacted "
            f"({type(exc).__name__})\n"
        )
    if sys.stderr is not None:  # a process started without one
        sys.stderr.write(said)
        sys.stderr.flush()


def _uncaught(kind: type[BaseException], error: BaseException, trace: TracebackType | None) -> None:
    _write("", error, kind, trace)


def _uncaught_on_a_thread(args: threading.ExceptHookArgs) -> None:
    if args.exc_type is SystemExit:  # a thread may end itself so, and Python says nothing of it
        return
    name = threading.get_ident() if args.thread is None else args.thread.name
    _write(f"Exception in thread {name}:\n", args.exc_value, args.exc_type, args.exc_traceback)


def _unraisable(args: sys.UnraisableHookArgs) -> None:
    said = args.err_msg or "Exception ignored in"
    _write(f"{said}: {args.object!r}\n", args.exc_value, args.exc_type, args.exc_traceback)


def install() -> None:
    """Put the three in place. Idempotent."""
    sys.excepthook = _uncaught
    threading.excepthook = _uncaught_on_a_thread
    sys.unraisablehook = _unraisable
