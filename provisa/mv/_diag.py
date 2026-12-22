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
import faulthandler
import io
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager

log = logging.getLogger("provisa.diag")


def say(msg: str, *args: object) -> None:
    log.warning("DIAG " + msg, *args)


def _tasks(label: str) -> None:
    say("%s: still running; every task's stack follows", label)
    for task in asyncio.all_tasks():
        buf = io.StringIO()
        task.print_stack(file=buf)
        say("task %s:\n%s", task.get_name(), buf.getvalue())


@contextmanager
def watched(label: str, after_s: float = 60.0) -> Iterator[None]:
    """Log ``label``'s start and end; past ``after_s`` every task's stack, and every thread's
    (faulthandler, in case the loop's thread is blocked)."""
    say("%s: begins", label)
    loop = asyncio.get_running_loop()
    handles = [loop.call_later(after_s * n, _tasks, label) for n in (1, 4)]
    faulthandler.dump_traceback_later(after_s * 1.5, repeat=False, file=sys.stderr)
    try:
        yield
    except BaseException as exc:
        say("%s: raised %r", label, exc)
        raise
    finally:
        faulthandler.cancel_dump_traceback_later()
        for handle in handles:
            handle.cancel()
        say("%s: ends", label)
