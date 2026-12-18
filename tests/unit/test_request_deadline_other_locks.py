# Copyright (c) 2026 Kenneth Stott
# Canary: a8f3d1c6-0b57-4e92-8d4a-6c19e75b2f30
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A request ended while its thread takes a lock it shares with others leaves it free (REQ-1905).

Python's logging, its conditions (and the queues, events and futures made of them), its cookie
jar and some libraries take their locks in Python code. A raise landing between the lock and the
``try`` that gives it back left it held for good: every later log line of the process, say, waited
on it. Each test stops the request's thread at that place, with the real code running, until the
watchdog has acted (tests/parked_request.py)."""

# Requirements: REQ-1882, REQ-1905

from __future__ import annotations

import ast
import concurrent.futures
import gc
import http.cookiejar
import importlib
import io
import itertools
import logging
import math
import operator
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from provisa.core import request_deadline
from provisa.core.request_deadline import DeadlinePassed
from tests.parked_request import RETURN, Parked, Place, end_while

_names = itertools.count()


def _left_held(lock: Any) -> bool:
    """Whether ``lock`` is held with nobody in it (given back here, for the tests that follow).
    Asked on the thread that would be holding it."""
    owned = lock._is_owned() if hasattr(lock, "_is_owned") else lock.locked()
    if owned:
        lock.release()
    return owned


def _new_logger() -> logging.Logger:
    return logging.getLogger(f"deadline_lock_probe_{next(_names)}")


def _a_record(monkeypatch) -> tuple[Callable[[], object], Any]:
    handler = logging.StreamHandler(io.StringIO())
    record = logging.LogRecord("a", logging.INFO, __file__, 1, "line", None, None)
    return lambda: handler.handle(record), handler.lock


def _a_new_logger(monkeypatch) -> tuple[Callable[[], object], Any]:
    return _new_logger, logging._lock


def _a_first_level_check(monkeypatch) -> tuple[Callable[[], object], Any]:
    logger = _new_logger()
    return lambda: logger.isEnabledFor(logging.INFO), logging._lock


def _a_level_change(monkeypatch) -> tuple[Callable[[], object], Any]:
    logger = _new_logger()
    return lambda: logger.setLevel(logging.INFO), logging._lock


def _a_cookie_header(monkeypatch) -> tuple[Callable[[], object], Any]:
    jar = http.cookiejar.CookieJar()
    asked = urllib.request.Request("http://example.test/")
    return lambda: jar.add_cookie_header(asked), jar._cookies_lock


def _a_temporary_name(monkeypatch) -> tuple[Callable[[], object], Any]:
    monkeypatch.setattr(tempfile, "_name_sequence", None)
    return tempfile._get_candidate_names, tempfile._once_lock


def _a_poll(monkeypatch) -> tuple[Callable[[], object], Any]:
    process = subprocess.Popen([sys.executable, "-c", ""])
    return lambda: (process.poll(), process.wait()), process._waitpid_lock


def _a_kept_statement(monkeypatch) -> tuple[Callable[[], object], Any]:
    from sqlalchemy.util import LRUCache

    kept = LRUCache()
    return lambda: operator.setitem(kept, "a", 1), kept._mutex


def _a_wait_for_futures(monkeypatch) -> tuple[Callable[[], object], Any]:
    future: concurrent.futures.Future = concurrent.futures.Future()
    future.set_result(1)
    return lambda: concurrent.futures.wait([future]), future._condition._lock


_TAKEN = [
    (_a_record, "logging", "Handler.handle", "try:"),
    (_a_record, "logging", "Handler.release", 1),
    (_a_new_logger, "logging", "Manager.getLogger", "try:"),
    (_a_new_logger, "logging", "_releaseLock", 1),
    (_a_first_level_check, "logging", "Logger.isEnabledFor", ("try:", 2)),
    (_a_level_change, "logging", "Manager._clear_cache", 2),
    (_a_cookie_header, "cookiejar", "CookieJar.add_cookie_header", "try:"),
    (_a_temporary_name, "tempfile", "_get_candidate_names", "try:"),
    (_a_kept_statement, "sqlalchemy", "LRUCache._manage_size", "try:"),
    (_a_wait_for_futures, "futures", "_AcquireFutures.__enter__", RETURN),
    (_a_wait_for_futures, "futures", "_AcquireFutures.__exit__", 1),
]
if os.name == "posix":  # elsewhere a process is polled without a lock
    _TAKEN.append((_a_poll, "subprocess", "Popen._internal_poll", "try:"))


@pytest.mark.parametrize(("made", "file", "function", "place"), _TAKEN)
def test_a_deadline_that_passes_as_a_lock_is_taken_or_given_back_leaves_it_free(
    made, file: str, function: str, place: Place, monkeypatch
):
    work, lock = made(monkeypatch)
    parked = Parked(file, function, place)
    seen = end_while(work, parked, monkeypatch, lambda: {"held": _left_held(lock)})
    assert parked.at is not None, "the work never reached the line"
    assert not seen["held"], f"the lock was left held at {parked.at}"
    assert type(seen["error"]) is TimeoutError and "ran on" not in seen
    # The work was let finish, and the raise came as it returned, before the caller's next step.
    assert "finished" not in seen
    assert parked.visits[1:4] == [request_deadline._RAISE_SOON_S] * 3


def _condition(lock: Any) -> tuple[Any, Any]:
    return threading.Condition(lock), lock


def _of_httpcore(module: str, name: str) -> tuple[Any, Any]:
    held = getattr(importlib.import_module(f"{module}._synchronization"), name)()
    return held, held._lock


_ENTERED = {
    "condition-rlock": ("threading", lambda: _condition(threading.RLock())),
    "condition-lock": ("threading", lambda: _condition(threading.Lock())),
    "httpcore-pool": ("_synchronization", lambda: _of_httpcore("httpcore", "ThreadLock")),
    "httpcore-connection": ("_synchronization", lambda: _of_httpcore("httpcore", "Lock")),
    "httpcore2-pool": ("_synchronization", lambda: _of_httpcore("httpcore2", "ThreadLock")),
}


@pytest.mark.parametrize("place", ["__enter__", "__exit__"])
@pytest.mark.parametrize("which", _ENTERED)
def test_a_lock_entered_by_with_is_entered_and_left_by_no_python_code(which, place, monkeypatch):
    """There is no line for the thread to be stopped on: the block's own lock is what ``with``
    takes and gives back."""
    file, make = _ENTERED[which]
    entered, lock = make()

    def work() -> None:
        with entered:
            assert lock.locked() if hasattr(lock, "locked") else lock._is_owned()

    function = f"{type(entered).__name__}.{place}"
    parked = Parked(file, function, RETURN if place == "__enter__" else 1)
    seen = end_while(work, parked, monkeypatch, lambda: {"held": _left_held(lock)})
    assert not seen["held"], f"the lock was left held at {parked.at}"
    assert parked.at is None, parked.at
    assert type(seen["error"]) is TimeoutError


@pytest.mark.parametrize("lock", [threading.RLock, threading.Lock])
@pytest.mark.parametrize(
    "place",
    ["gotit = False", "self._acquire_restore(saved_state)", "if not gotit:"],
    ids=["lock-given-up", "lock-not-back", "lock-back"],
)
def test_a_deadline_that_passes_as_a_wait_begins_or_ends_finds_the_lock_held(
    place, lock, monkeypatch
):
    """The block around a wait gives the lock back as it ends, so a wait never ends without it:
    the block gave back a lock it did not have, another thread's when one had taken it. Nor does
    the waiter stay behind, where it would take the next wake meant for another."""
    condition = threading.Condition(lock())

    def work() -> None:
        with condition:
            condition.wait(0.01)

    parked = Parked("threading", "Condition.wait", place)
    left = lambda: {"held": _left_held(condition._lock), "waiting": len(condition._waiters)}  # noqa: E731
    seen = end_while(work, parked, monkeypatch, left)
    assert parked.at is not None, "the wait never reached the line"
    assert type(seen["error"]) is TimeoutError and isinstance(
        seen["error"].__cause__, DeadlinePassed
    )
    assert not seen["held"] and seen["waiting"] == 0


def test_a_request_that_only_waits_is_ended_though_no_raise_finds_it_outside_a_wait():
    """The watchdog raises only while the thread is in no protected section. One that spends its
    time in them is ended by the section it is in, as that returns."""
    condition = threading.Condition()
    ended: list[BaseException] = []

    def request() -> None:
        shield = request_deadline.shielded()
        shield.raise_now = lambda: None  # no raise of the watchdog's reaches this thread
        try:
            with request_deadline.within(0.05):
                until = time.monotonic() + 20
                while time.monotonic() < until:
                    with condition:
                        condition.wait(0.01)
        except TimeoutError as exc:
            ended.append(exc)

    thread = threading.Thread(target=request)
    thread.start()
    thread.join(60)
    assert len(ended) == 1


def test_a_log_line_inside_a_release_section_does_not_end_the_section():
    shield = request_deadline.shielded()
    log = _new_logger()
    log.propagate = False
    log.addHandler(logging.StreamHandler(io.StringIO()))
    steps = []
    with pytest.raises(TimeoutError):
        with request_deadline.within(300.0) as dl:
            with shield.lock:
                shield.settle()
                dl._restart_clock(0.0)
                until = time.monotonic() + 30
                while dl._raise_due == math.inf and time.monotonic() < until:
                    time.sleep(0.001)
                assert dl._raise_due <= time.monotonic()
                log.warning("giving the connection back")
                steps.append("given back")
            time.sleep(0.5)
            log.warning("after the section")
            steps.append("ran on")
    assert steps == ["given back"]


def test_code_that_handles_the_raise_is_not_cut_at_its_own_next_log_line(monkeypatch):
    """The raise comes again only a period later: what it interrupted has that long to release
    and report, through sections that raise as they return.

    The period is stretched past the test, so the first raise must reach the loop. The cyclic
    collector is off for it: a collection runs the weakref callbacks of earlier tests' garbage on
    this thread, and a raise landing in one is discarded, to come again only that period later
    (CI run 50053648912)."""
    monkeypatch.setattr(request_deadline, "_RAISE_AGAIN_S", 300.0)
    log = _new_logger()
    steps = []
    gc.collect()
    gc.disable()
    try:
        with pytest.raises(TimeoutError):
            with request_deadline.within(0.01):
                try:
                    until = time.monotonic() + 30
                    while time.monotonic() < until:
                        log.warning("work")
                except DeadlinePassed:
                    for step in ("failed", "released", "reported"):
                        log.warning(step)
                        time.sleep(0.02)  # the watchdog, too, looks again meanwhile
                        steps.append(step)
                    raise
    finally:
        gc.enable()
    assert steps == ["failed", "released", "reported"]


def test_a_log_line_after_the_request_is_answered_raises_nothing():
    """A transport stops an expired request's deadline to write the timeout as its answer, and logs
    what the request failed with, still inside the scope."""
    shield = request_deadline.shielded()
    with request_deadline.within(300.0) as dl:
        with shield.lock:
            shield.settle()
            dl._restart_clock(0.0)
            until = time.monotonic() + 30
            while dl._raise_due == math.inf and time.monotonic() < until:
                time.sleep(0.001)
            assert dl._raise_due <= time.monotonic()
            dl.stop()
        _new_logger().warning("failed after its deadline passed")


def test_every_listed_lock_is_there_and_closed():
    """Each name is one of this Python's or this library version's own, and was replaced whenever
    its module was loaded, before this process bound a deadline or since."""
    for module, paths in request_deadline._WHOLE.items():
        loaded = importlib.import_module(module)
        for path in paths:
            assert hasattr(operator.attrgetter(path)(loaded), "__wrapped__"), (module, path)
    for module, paths in request_deadline._ENTERED.items():
        loaded = importlib.import_module(module)
        for path in paths:
            for name in ("__enter__", "__exit__"):
                assert isinstance(vars(getattr(loaded, path))[name], property), (module, path)


#: Functions of ``logging`` that take one of its locks and are no request's: they set logging up or
#: take it down, at a process's start and end or as a module is imported (an import is shielded).
#: ``acquire`` and ``_acquireLock`` are the taking itself, inside the functions that call them.
_SETS_LOGGING_UP = {
    "_acquireLock",
    "Handler.acquire",
    "addLevelName",
    "_register_at_fork_reinit_lock",
    "_removeHandlerRef",
    "_addHandlerRef",
    "Handler.set_name",
    "Handler.close",
    "StreamHandler.setStream",
    "FileHandler.close",
    "basicConfig",
    "shutdown",
    "StreamHandler.flush",  # called by ``emit``, inside ``Handler.handle``
}


def test_every_function_of_logging_that_takes_its_lock_is_accounted_for():
    takes: set[str] = set()

    def look(node: ast.AST, path: tuple[str, ...]) -> None:
        if isinstance(node, ast.FunctionDef | ast.ClassDef):
            path = (*path, node.name)
        if isinstance(node, ast.Call):
            called = node.func
            name = called.attr if isinstance(called, ast.Attribute) else getattr(called, "id", "")
            if name in ("acquire", "_acquireLock"):
                takes.add(".".join(path))
        for child in ast.iter_child_nodes(node):
            look(child, path)

    look(ast.parse(Path(logging.__file__).read_text()), ())
    covered = {*request_deadline._WHOLE["logging"], "Logger.isEnabledFor"}
    assert takes == covered | _SETS_LOGGING_UP


#: A worker whose request is ended as it writes a log line, its thread stopped with the handler's
#: lock just taken. The main thread then writes one, as any later request does.
_WORKER = """
import logging, sys, threading, time
from provisa.core import request_deadline

logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
parked, ended = threading.Event(), threading.Event()
begun, visits = [], []
real = request_deadline.Deadline._at_expiry

def visit(dl):
    again = real(dl)
    visits.append(again)
    return again

request_deadline.Deadline._at_expiry = visit

def on_call(frame, event, arg):
    if parked.is_set() or frame.f_code.co_qualname != "Handler.acquire":
        return None
    def on_line(frame, event, arg):
        if event == "return" and not parked.is_set():
            parked.set()
            while len(visits) < 3:
                time.sleep(0.001)
        return on_line
    return on_line

def request():
    try:
        with request_deadline.within(300.0) as dl:
            begun.append(dl)
            sys.settrace(on_call)
            logging.info("a line of the request")
            sys.settrace(None)
            while True:
                pass
    except TimeoutError:
        pass
    ended.set()
    time.sleep(3600)  # the thread lives on, as a request thread does

threading.Thread(target=request, daemon=True).start()
assert parked.wait(30)
begun[0]._restart_clock(0.0)  # its time is up now
assert ended.wait(30)
logging.info("a later line")
"""


def test_a_worker_still_logs_after_a_request_ended_as_it_logged():
    worker = subprocess.Popen(
        [sys.executable, "-c", _WORKER],
        cwd=Path(__file__).resolve().parents[2],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        out, err = worker.communicate(timeout=60)
    except subprocess.TimeoutExpired:
        worker.kill()
        out, err = worker.communicate()
        pytest.fail(f"the worker hung on its next log line\n{out}{err}")
    assert worker.returncode == 0, err
    assert out.splitlines() == ["a line of the request", "a later line"]


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
