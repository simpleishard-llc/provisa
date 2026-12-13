# Copyright (c) 2026 Kenneth Stott
# Canary: 3e7b1f5c-92d4-4a68-8c0e-b5d2a6f41e97
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A request ended while it imports leaves the import locks released (REQ-1905, #409).

Python's import machinery takes the process-wide import lock and a lock per module in Python
code, as ``acquire()`` then ``try:``. A raise landing between the two left the lock held for good
and every later import in the process waiting on it. Each test stops the request's thread on the
one line where that happens, with the real machinery running, until the watchdog has acted; none
relies on repeating a race."""

# Requirements: REQ-1882, REQ-1905

from __future__ import annotations

import _imp
import gc
import importlib
import importlib._bootstrap as bootstrap
import importlib.util
import itertools
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from provisa.core import request_deadline
from tests.parked_request import Parked, end_while


@pytest.fixture(scope="module", autouse=True)
def _no_collector() -> Iterator[None]:
    """The cyclic collector runs in none of these tests, so what one leaves in a reference cycle
    (a request's error and the frames it was raised through) is there for the next, every time."""
    gc.disable()
    yield
    gc.enable()


def _parked(qualname: str, nth: int) -> Parked:
    """Holds the thread on the ``nth`` line it executes in the import machinery's ``qualname``."""
    return Parked("importlib", qualname, nth)


def _import_lock_left_held() -> bool:
    """Whether the calling thread still owns the process-wide import lock (given back here)."""
    try:
        _imp.release_lock()
    except RuntimeError:  # "not holding the import lock"
        return False
    return True


def _module_lock_left_held(lock) -> bool:
    if lock.owner != threading.get_ident():
        return False
    lock.release()
    return True


def _ended_while(work: Callable[[str], object], name: str, parked: Parked, monkeypatch) -> dict:
    """Run ``work(name)`` as a request whose deadline passes while it is parked."""
    # A thread waiting for the module keeps its lock object, as this does. Not for the case that
    # is about that object dying.
    waited_on = None
    if parked.qualname.startswith("_ModuleLock"):
        waited_on = getattr(bootstrap, "_get_module_lock")(name)

    def left() -> dict:
        return {
            "import lock": _import_lock_left_held(),
            "module lock": waited_on is not None and _module_lock_left_held(waited_on),
        }

    return end_while(lambda: work(name), parked, monkeypatch, left)


def _import(name: str) -> object:
    return __import__(name)


def _reload(name: str) -> object:
    return importlib.reload(sys.modules[name])


_probes = itertools.count()


@pytest.fixture
def module(tmp_path, monkeypatch) -> Iterator[str]:
    # A name no test has imported before. The machinery finds a module's lock by name while the
    # lock object lives, and an earlier test's can outlive it (``_no_collector``): an import of
    # the same name would take that lock, and no lock would die at the import's end.
    name = f"deadline_import_lock_probe_{next(_probes)}"
    (tmp_path / f"{name}.py").write_text("VALUE = 1\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    yield name
    sys.modules.pop(name, None)


_AFTER_ACQUIRE = [
    # (function, line): the second line is the ``try:`` that follows ``_imp.acquire_lock()``.
    ("_get_module_lock", 2),
    ("_get_module_lock.<locals>.cb", 2),  # where #409's worker was: a module's lock dying
]
_BEFORE_RELEASE = [("_ImportLockContext.__exit__", 1), ("_ModuleLockManager.__exit__", 1)]


@pytest.mark.parametrize(("where", "line"), _AFTER_ACQUIRE + _BEFORE_RELEASE)
@pytest.mark.parametrize("work", [_import, importlib.import_module], ids=["statement", "function"])
def test_a_deadline_that_passes_inside_an_import_leaves_no_import_lock_held(
    work, where, line, module, monkeypatch
):
    parked = _parked(where, line)
    seen = _ended_while(work, module, parked, monkeypatch)
    assert parked.at is not None, "the import never reached the line"
    assert not seen["import lock"], f"the import lock was left held at {parked.at}"
    assert not seen["module lock"], f"the module's lock was left held at {parked.at}"
    # The import was let finish, and the raise came as soon as it had: the request did not run on.
    assert seen.get("finished") and sys.modules[module].VALUE == 1
    assert "ran on" not in seen and isinstance(seen["error"], TimeoutError)
    # While the thread was inside, the watchdog kept asking to come back at once.
    assert parked.visits[1:4] == [request_deadline._RAISE_SOON_S] * 3


@pytest.mark.parametrize(
    ("work", "where"),
    [
        (importlib.util.find_spec, "_ImportLockContext.__exit__"),
        (_reload, "_ImportLockContext.__exit__"),
        (_reload, "_ModuleLockManager.__exit__"),
    ],
    ids=["find_spec", "reload-find", "reload-exec"],
)
def test_looking_for_a_module_and_reloading_one_leave_no_import_lock_held(
    work, where, module, monkeypatch
):
    if work is _reload:
        importlib.import_module(module)
    parked = _parked(where, 1)
    seen = _ended_while(work, module, parked, monkeypatch)
    assert parked.at is not None, "the work never reached the line"
    assert not seen["import lock"] and not seen["module lock"], parked.at
    assert seen.get("finished") and isinstance(seen["error"], TimeoutError)


def test_an_import_deadlock_error_keeps_no_module_lock_alive(tmp_path, monkeypatch):
    """Two threads import modules that import each other: Python ends one of them in an error whose
    traceback held the other module's lock, so that lock's object died, and its callback took the
    import lock, wherever the importing code let the error go: outside the import."""
    one, other = "deadline_import_circle_a", "deadline_import_circle_b"
    body = """
import importlib, threading
meet = threading.circle.pop({name!r}, None)
if meet is not None:
    meet.wait(30)
importlib.import_module({wants!r})
"""
    for name, wants in ((one, other), (other, one)):
        (tmp_path / f"{name}.py").write_text(body.format(name=name, wants=wants))
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    meet = threading.Barrier(2)
    monkeypatch.setattr(threading, "circle", {one: meet, other: meet}, raising=False)
    caught: list[RuntimeError] = []

    def run(name: str) -> None:
        try:
            importlib.import_module(name)
        except RuntimeError as exc:
            caught.append(exc)

    threads = [threading.Thread(target=run, args=(name,)) for name in (one, other)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    try:
        assert [type(exc).__name__ for exc in caught] == ["_DeadlockError"]
        parked = _parked("_get_module_lock.<locals>.cb", 2)
        seen = end_while(
            caught.clear, parked, monkeypatch, lambda: {"import lock": _import_lock_left_held()}
        )
        assert not seen["import lock"], f"the import lock was left held at {parked.at}"
        assert parked.at is None, "the error took a module's lock with it"
    finally:
        for name in (one, other):
            sys.modules.pop(name, None)


def test_a_failing_import_names_only_the_importing_code(module, tmp_path):
    """The machinery's own frames are cut from an import error's traceback; the shield adds none."""
    (tmp_path / f"{module}.py").write_text("raise ValueError('body')\n")
    for name, error in ((module, ValueError), ("no_such_module_409", ModuleNotFoundError)):
        with pytest.raises(error) as raised:
            __import__(name)
        files = [Path(str(entry.path)).name for entry in raised.traceback]
        expected = [Path(__file__).name] + ([f"{module}.py"] if error is ValueError else [])
        assert files == expected


#: A worker whose request is ended while it imports, stopped on the line #409's worker was on.
#: The main thread then imports a module nobody has imported yet, as a later request does
#: ("deadline") and as the server's shutdown does after a stop signal ("stop").
_WORKER = """
import os, signal, sys, threading, time
from provisa.core import request_deadline

how = sys.argv[1]
parked, ended = threading.Event(), threading.Event()
begun = []
real = request_deadline.Deadline._at_expiry
visits = []

def visit(dl):
    again = real(dl)
    visits.append(again)
    return again

request_deadline.Deadline._at_expiry = visit

def on_call(frame, event, arg):
    if parked.is_set() or frame.f_code.co_qualname != "_get_module_lock.<locals>.cb":
        return None
    lines = []
    def on_line(frame, event, arg):
        lines.append(frame.f_lineno)
        if len(lines) == 2 and not parked.is_set():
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
            import colorsys
            sys.settrace(None)
            while True:
                pass
    except TimeoutError as exc:
        print("request:", exc, flush=True)
    ended.set()
    time.sleep(3600)  # the thread lives on, as a request thread does

stopped = threading.Event()
signal.signal(signal.SIGTERM, lambda s, f: stopped.set())
with request_deadline.expire_on_stop_signals():
    threading.Thread(target=request, daemon=True).start()
    assert parked.wait(30)
    if how == "stop":
        os.kill(os.getpid(), signal.SIGTERM)
        assert stopped.wait(30)
    else:
        begun[0]._restart_clock(0.0)  # its time is up now, on that line
    assert ended.wait(30)
    import later_module_409 as later
print("imported:", later.VALUE, flush=True)
"""


@pytest.mark.parametrize(
    ("how", "reported"),
    [("deadline", "exceeded its 300s budget"), ("stop", "the server is shutting down")],
)
def test_a_worker_still_imports_after_a_request_ended_inside_an_import(how, reported, tmp_path):
    (tmp_path / "later_module_409.py").write_text("VALUE = 409\n")
    root = Path(__file__).resolve().parents[2]
    worker = subprocess.Popen(
        [sys.executable, "-c", f"import sys; sys.path.append({str(tmp_path)!r})\n{_WORKER}", how],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        out, err = worker.communicate(timeout=60)
    except subprocess.TimeoutExpired:
        worker.kill()
        out, err = worker.communicate()
        pytest.fail(f"the worker hung on its next import\n{out}{err}")
    assert worker.returncode == 0, err
    assert reported in out
    assert "imported: 409" in out


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
