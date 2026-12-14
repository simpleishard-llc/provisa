# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0c8e27-41f6-4b9a-9e3d-72a6b1f80c54
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A request whose deadline passes while its thread stands on one chosen line (REQ-1905).

The raise that ends a request lands between any two steps of its thread. A test of one such place
stops the thread there, with the real code running, starts the request's clock only then, and lets
the thread go once the watchdog has acted: nothing depends on repeating a race, nor on how fast
the machine is."""

from __future__ import annotations

import linecache
import sys
import threading
import time
from collections.abc import Callable
from types import FrameType

from provisa.core import request_deadline
from provisa.core.request_deadline import Deadline

#: What a place in a function is named by: the nth line run there, a line's text (and which of
#: the lines that read so), or the function's return.
Place = int | str | tuple[str, int]
RETURN = "<return>"


class Parked:
    """Holds the traced thread once, at ``place`` in the function ``qualname`` of a file whose path
    contains ``file``, until the watchdog has acted on the expired deadline several times."""

    def __init__(self, file: str, qualname: str, place: Place) -> None:
        self.file = file
        self.qualname = qualname
        self.place = place
        self.at: str | None = None
        self.reached = threading.Event()
        # What each of the watchdog's visits asked for next, while the thread was parked.
        self.visits: list[float | None] = []

    def __call__(self, frame: FrameType, event: str, arg: object) -> Callable | None:
        code = frame.f_code
        if self.at or code.co_qualname != self.qualname or self.file not in code.co_filename:
            return None
        run = matching = 0
        wanted = self.place if isinstance(self.place, tuple) else (self.place, 1)

        def here(frame: FrameType, event: str) -> bool:
            nonlocal run, matching
            if self.place == RETURN:
                return event == "return"
            if event != "line":
                return False
            run += 1
            if isinstance(self.place, int):
                return run == self.place
            text = linecache.getline(code.co_filename, frame.f_lineno).strip()
            matching += text == wanted[0]
            return matching == wanted[1]

        def step(frame: FrameType, event: str, arg: object) -> Callable:
            if self.at is None and here(frame, event):
                self.at = f"{self.qualname}:{frame.f_lineno}"
                self.reached.set()
                give_up = time.monotonic() + 30
                while len(self.visits) < 4 and time.monotonic() < give_up:
                    time.sleep(0.001)
            return step

        return step


def end_while(
    work: Callable[[], object],
    parked: Parked,
    monkeypatch,
    left: Callable[[], dict] = dict,
) -> dict:
    """Run ``work`` as a request whose deadline passes once the thread is parked, or once the work
    is over if it never is. ``left`` is asked on the request's own thread, after the request has
    ended, for what it left behind."""
    real = Deadline._at_expiry

    def visit(dl: Deadline) -> float | None:
        again = real(dl)
        if parked.at is not None:
            parked.visits.append(again)
        return again

    monkeypatch.setattr(Deadline, "_at_expiry", visit)
    seen: dict = {}
    begun: list[Deadline] = []

    def request() -> None:
        try:
            with request_deadline.within(300.0) as dl:
                begun.append(dl)
                sys.settrace(parked)
                try:
                    work()
                finally:
                    sys.settrace(None)
                seen["finished"] = True
                parked.reached.set()
                until = time.monotonic() + 20
                while time.monotonic() < until:
                    pass
                seen["ran on"] = True
        except Exception as exc:
            seen["error"] = exc
        finally:
            parked.reached.set()
        seen.update(left())

    thread = threading.Thread(target=request)
    thread.start()
    assert parked.reached.wait(60)
    begun[0]._restart_clock(0.0)
    thread.join(60)
    assert not thread.is_alive()
    return seen
