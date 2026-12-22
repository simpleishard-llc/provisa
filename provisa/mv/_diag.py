# Copyright (c) 2026 Kenneth Stott
# Canary: 4e01c005-1de9-42fe-8369-091be4a4af22
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""WIP DIAGNOSTIC (r520-demo-bundles-views-2), removed before landing: stacks of a call that does
not end, and lines naming each step of a view build's record."""

from __future__ import annotations

import asyncio
import io
import logging
import sys
import threading
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

log = logging.getLogger("provisa.diag")

_WATCHES: dict[str, list[threading.Timer]] = {}


def say(msg: str, *args: object) -> None:
    log.warning("DIAG " + msg, *args)


def _chain(task: "asyncio.Task[Any]") -> str:
    """The awaits a task is parked in, outermost first, down to the future it waits on."""
    out = io.StringIO()
    coro: Any = task.get_coro()
    while coro is not None:
        frame = (
            getattr(coro, "cr_frame", None)
            or getattr(coro, "gi_frame", None)
            or getattr(coro, "ag_frame", None)
        )
        if frame is not None:
            out.write(f"  {frame.f_code.co_filename}:{frame.f_lineno} in {frame.f_code.co_name}\n")
        nxt = (
            getattr(coro, "cr_await", None)
            or getattr(coro, "gi_yieldfrom", None)
            or getattr(coro, "ag_await", None)
        )
        if nxt is None or not (
            hasattr(nxt, "cr_frame") or hasattr(nxt, "gi_frame") or hasattr(nxt, "ag_frame")
        ):
            if nxt is not None:
                out.write(f"  awaits {nxt!r}\n")
            break
        coro = nxt
    return out.getvalue()


def _dump(label: str, loop: "asyncio.AbstractEventLoop") -> None:
    say("%s: still running; every thread's stack follows", label)
    for ident, frame in sys._current_frames().items():
        say("thread %s:\n%s", ident, "".join(traceback.format_stack(frame)))
    try:
        tasks = asyncio.all_tasks(loop)
    except RuntimeError as exc:
        say("tasks of the loop not read: %r", exc)
        return
    for task in tasks:
        say("task %s:\n%s", task.get_name(), _chain(task))


def arm(label: str, after_s: float = 60.0) -> None:
    """Start watching ``label``: past ``after_s`` (and four times it) every thread's stack and every
    task's chain of awaits on the running loop are logged, from a thread of its own."""
    say("%s: begins", label)
    loop = asyncio.get_running_loop()
    timers = [threading.Timer(after_s * n, _dump, (label, loop)) for n in (1, 4)]
    for timer in timers:
        timer.daemon = True
        timer.start()
    for old in _WATCHES.pop(label, []):
        old.cancel()
    _WATCHES[label] = timers


def disarm(label: str, outcome: str = "ends") -> None:
    for timer in _WATCHES.pop(label, []):
        timer.cancel()
    say("%s: %s", label, outcome)


@contextmanager
def watched(label: str, after_s: float = 60.0) -> Iterator[None]:
    """Log ``label``'s start and end, and watch it (:func:`arm`) while it runs."""
    arm(label, after_s)
    outcome = "ends"
    try:
        yield
    except BaseException as exc:
        outcome = f"raised {exc!r}"
        raise
    finally:
        disarm(label, outcome)
