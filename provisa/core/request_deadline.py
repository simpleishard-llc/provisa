# Copyright (c) 2026 Kenneth Stott
# Canary: 7c2e9a41-5b3f-4d8e-a6c0-1f9b4e2d7a53
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Per-request deadlines that hold even while blocking work owns the request thread.

Every request runs on its own thread, and its driver calls block that thread (REQ-1882). An
asyncio timer cannot fire while the thread is inside a blocking call, so a request's budget is a
:class:`Deadline`, watched by ONE watchdog thread for the whole process (:class:`_Watchdog`): at
expiry it invokes the cancel callback of whatever blocking statement the request is running
(``psycopg`` ``conn.cancel()``, ``oracledb`` ``conn.cancel()``, ``pyodbc`` ``cursor.cancel()``,
...). Drivers wrap each blocking call in :func:`cancel_on_deadline`; the cancelled call raises in
its own thread and the request fails with ``TimeoutError``. :func:`remaining` gives drivers that
take a timeout argument (httpx) the budget left.

ONE DEADLINE PER REQUEST (REQ-1905). A transport binds it where its request begins and ends —
:func:`request` for a request that is one block, :func:`open_request` for one that is several
protocol messages long — so the wait for a slot, governance, execution, the fetch, shaping,
encoding and the send all draw on the same budget, the transport's own request timeout
(``provisa.core.limits.request_timeout_for``). Its expiry is :class:`RequestTimedOut`, naming the
transport and the setting. A tighter budget inside it (a role's ``max_query_time_ms``) is
:func:`within`.

WHAT ENDS A REQUEST AT EXPIRY. Two things the request's own thread cannot do for itself, both
done by the watchdog. A blocking driver call is cancelled through its driver, and again while it
runs on, since a server drops a cancel that reaches it before the statement does. Inline work —
rows being shaped, a response being encoded — is ended by RAISING THE TIMEOUT IN THE REQUEST'S
OWN THREAD (``PyThreadState_SetAsyncExc``; one request, one thread, REQ-1882), again every
:data:`_RAISE_AGAIN_S` until the request's deadline scope has ended, because a raise that lands
where exceptions are discarded (a weakref callback, a broad ``except``) ends nothing. The raise
lands at the thread's next bytecode; a single long C call ends when it returns.

A WAITING COROUTINE IS ENDED THROUGH ITS LOOP. While no task of the loop a request's thread drives
is at work, the thread is inside the loop itself. A raise there ends no wait: it leaves the loop
past the request's own scope, or is swallowed with the callback that was to wake the request. So
the task that waits (:class:`_Wait`) is cancelled instead, by its own loop, and the scope it leaves
by raises the deadline's error in place of the cancellation, as ``asyncio.timeout`` does.

A RELEASE SECTION IS NOT INTERRUPTED. Code that gives a resource back (a pooled connection, a
lock slot, a stream's cursor) runs inside the thread's shield (:func:`shielded`): the watchdog
raises only while it holds that same lock, so it raises nothing into a thread that is inside
one, and a raise set a moment earlier is dropped on the way in (it comes again once the section
is over). The scope's own exit is such a section. A connection whose statement was interrupted
this way is not reused (:func:`interrupted`).

AN IMPORT IS NOT INTERRUPTED EITHER (#409). Python's import machinery holds the process-wide import
lock, and a lock per module, in Python code that a raise can cut between taking a lock and the
``try`` that gives it back; the lock then stays held and every later import in the process waits
on it. Each entry to that machinery that takes a lock runs inside the thread's shield
(:func:`_shield_imports`), so a request that expires while it imports ends as soon as the import
has finished.

OTHER LOCKS THREADS SHARE. ``with lock:`` on a ``threading.Lock`` or ``RLock`` needs nothing: both
are C objects, the interpreter delivers no raise between taking one and the block, and the block's
end gives it back. A lock that Python code takes has the import lock's gap. Those of Python and of
the libraries a request's thread shares with other threads are closed here, for every caller:

- the functions of :data:`_WHOLE` (logging, waiting on a condition, cookies, ...) each run whole
  inside the thread's shield, and raise a deadline that passed meanwhile as they return;
- the classes of :data:`_ENTERED` (``threading.Condition``, and so ``queue.Queue``, ``Event`` and
  ``Future``) are a lock entered by ``with``, whose block is their caller's: they hand the ``with``
  their lock's own C methods, so entering one is entering the lock.

What neither reaches is a section written as ``acquire()`` then ``try`` by its caller, or a count
a block takes and gives back (a ``Semaphore``'s permit, a readers count): its own code runs each
end of it inside :func:`shielded`, which :func:`holding` does for a block, and waits for its turn
at one with :func:`wait_turn` (``tests/unit/test_own_gates_shielded.py`` refuses one that does not).

The deterministic checks remain: a blocking call that returns after expiry raises on its way out
(:meth:`Deadline._registered`), a stream checks between batches
(``provisa.executor.result.StreamingQueryResult``), and a transport checks before it answers
(:func:`check`, :meth:`Deadline.check`) — a request whose deadline has passed is answered with
the timeout and nothing else."""

# Requirements: REQ-1882, REQ-1905

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import ctypes
import functools
import heapq
import importlib._bootstrap
import importlib.util
import logging
import math
import operator
import os
import signal
import sys
import threading
import time
import traceback
import weakref
from collections.abc import AsyncGenerator, Callable, Coroutine, Generator
from types import FrameType, ModuleType, TracebackType
from typing import Any

import anyio

log = logging.getLogger(__name__)


class RequestTimedOut(TimeoutError):
    """A statement outran its request timeout (REQ-1905). Carries what the message names — the
    transport, the timeout in seconds and the setting it comes from — so an HTTP surface can
    report them as the params of ``data.query_timeout``."""

    def __init__(self, transport: str, timeout_s: float, setting: str) -> None:
        super().__init__(
            f"{transport} request exceeded its {timeout_s:g}s request timeout ({setting})"
        )
        self.transport = transport
        self.timeout_s = timeout_s
        self.setting = setting


class DeadlinePassed(TimeoutError):
    """What the watchdog raises in a request's own thread once its deadline has passed. Raised by
    class (the interpreter builds it with no arguments), so it carries no detail: whoever ends
    the request's deadline scope reports the deadline's own error (:meth:`Deadline.expired_error`)
    in its place. Its text is that error's all the same, for what reads it before the scope ends:
    it is built in the thread it is raised in, which is inside the scope of the deadline that
    passed."""

    def __init__(self) -> None:
        passed = [dl for dl in shielded().inside if dl.fired and not dl._stopped]  # noqa: SLF001
        super().__init__(
            str(min(passed, key=lambda dl: dl.expires).expired_error())
            if passed
            else "the request's deadline passed"
        )


def interrupted(exc: BaseException) -> bool:
    """Whether ``exc`` is, or was caused by, the watchdog's raise into the thread — work cut at
    an arbitrary point, as opposed to a statement its driver cancelled. A connection that was
    mid-statement then is in an unknown protocol state and must not go back into a pool."""
    seen = 0
    cause: BaseException | None = exc
    while cause is not None and seen < 8:
        if isinstance(cause, DeadlinePassed):
            return True
        cause = cause.__cause__ or cause.__context__
        seen += 1
    return False


# The attribute that marks the error a statement ended with when a cancel was sent for it.
_CANCEL_SENT = "provisa_cancel_sent"


def cancel_sent(exc: BaseException) -> bool:
    """Whether ``exc`` is, or was caused by, the end of a statement a cancel was sent for
    (:meth:`Deadline._registered`). A cancel names the connection, not the statement: one that
    reaches the server after the statement ended can stop what runs next on that connection, and
    PostgreSQL's signal, Oracle's break and a ``KILL QUERY`` each act on the server after the
    driver's call returns."""
    seen = 0
    cause: BaseException | None = exc
    while cause is not None and seen < 8:
        if getattr(cause, _CANCEL_SENT, False) is True:
            return True
        cause = cause.__cause__ or cause.__context__
        seen += 1
    return False


def spoiled(exc: BaseException | None) -> bool:
    """Whether a connection whose work ended with ``exc`` must be closed rather than given back to
    its pool: the watchdog's raise cut it (:func:`interrupted`), or a cancel was sent for a
    statement on it (:func:`cancel_sent`). Every pool asks this where it takes a connection back,
    so no cancel can reach another borrower's statement."""
    return exc is not None and (interrupted(exc) or cancel_sent(exc))


def let_go(exc: BaseException) -> None:
    """Release what the frames a raise cut through were still holding, now.

    The raise can land in the doorstep of a context manager — after its generator has taken a
    connection and before the ``with`` body owns it, or before its exit has resumed the
    generator. Nothing leaks: the abandoned generator's ``finally`` runs when it is finalized.
    But the exception's traceback keeps those frames alive, and an exception thrown through any
    generator-based context manager is part of a reference cycle, so "when it is finalized" is
    the cyclic collector's next run. Clearing the finished frames of the traceback (frames still
    executing are left alone) finalizes such a generator at once, on the request's own thread,
    at the point the request's scope ends. A no-op unless ``exc`` came from the watchdog's raise."""
    if not interrupted(exc):
        return
    seen = 0
    link: BaseException | None = exc
    while link is not None and seen < 8:
        traceback.clear_frames(link.__traceback__)
        link = link.__cause__ or link.__context__
        seen += 1


# The watchdog raises again this often until the request's deadline scope has ended.
_RAISE_AGAIN_S = 0.25
# ... and tries again this soon when the thread was inside a release section.
_RAISE_SOON_S = 0.002
# Between the expiry (statement cancelled) and the first raise: with a statement in flight, the
# time its driver's cancel is given to end it; without one, enough for a wait that was bounded
# by this same deadline to report its own timeout.
_CANCEL_GRACE_S = 0.25
# A statement that still runs after that is cancelled again, each time after twice as long, up to:
_CANCEL_AGAIN_MOST_S = 5.0
_EXPIRY_GRACE_S = 0.05
# How long a statement's scope, as it ends, waits for a cancel sent for it to return. Each cancel
# bounds its own work (a side connection's connect timeout); past this the connection is closed
# by its pool all the same (``spoiled``), so the wait only keeps the close after the cancel.
_CANCEL_SETTLE_S = 10.0

_set_async_exc = ctypes.pythonapi.PyThreadState_SetAsyncExc

#: Every loop that has a task at work at this moment, and that task: asyncio's own record, which
#: ``asyncio.current_task`` reads. uvloop's tasks are asyncio's and are in it too.
_at_work: dict[asyncio.AbstractEventLoop, asyncio.Task[Any]] = getattr(
    asyncio.tasks, "_current_tasks"
)


class _Wait:
    """Where a request's coroutines wait: the task a deadline's scope was entered in, or the one a
    loop is run for inside the scope (:func:`run_until_complete`). Cancelled, by its own loop, when
    the deadline passes while it waits."""

    __slots__ = ("_asked", "_before", "ended_by", "loop", "task")

    def __init__(self, loop: asyncio.AbstractEventLoop, task: asyncio.Task[Any]) -> None:
        self.loop = loop
        self.task = task
        # The first deadline that cancelled the task, how many times it was cancelled here, and how
        # many cancellations others had asked of it before.
        self.ended_by: Deadline | None = None
        self._asked = 0
        self._before = task.cancelling()

    @classmethod
    def here(cls) -> _Wait | None:
        """The task the caller runs in; None outside a loop."""
        loop = asyncio._get_running_loop()
        task = None if loop is None else asyncio.current_task(loop)
        return None if loop is None or task is None else cls(loop, task)

    def end(self, dl: Deadline, shield: _ThreadShield) -> None:
        """End the wait because ``dl`` passed. A callback of the loop, asked for by the watchdog:
        the thread may since have left the scope, or be waiting in a section that is not
        interrupted (:func:`to_its_end`)."""
        if shield.lock._is_owned():  # type: ignore[attr-defined]
            return
        if not dl.fired or dl._stopped or shield.wait_of(dl) is not self:  # noqa: SLF001
            return
        if self.task.cancel():
            self._asked += 1
            if self.ended_by is None:
                self.ended_by = dl

    def withdraw(self) -> bool:
        """Take back the cancellations made here. Whether they were the task's only new ones: its
        ``CancelledError`` then stands for the deadline, and otherwise is someone else's too."""
        asked, self._asked = self._asked, 0
        for _ in range(asked):
            self.task.uncancel()
        return asked > 0 and self.task.cancelling() <= self._before


class _ThreadShield:
    """One thread's shield: the lock the watchdog must hold to raise in this thread, and the two
    calls on the thread's id. ``lock`` and ``settle`` are C callables on purpose — entering
    ``with shield.lock:`` and calling ``shield.settle()`` execute no Python frame, so there is no
    point between the end of the work and the start of the release at which a raise can land."""

    __slots__ = ("inside", "lock", "raise_now", "run", "settle")

    def __init__(self) -> None:
        tid = ctypes.c_ulong(threading.get_ident())
        self.lock = threading.RLock()
        # The deadlines this thread is inside the scope of.
        self.inside: set[Deadline] = set()
        # The run of a loop this thread is in (``run_until_complete``).
        self.run: _Wait | None = None
        # Drops a raise that was set but not yet delivered (NULL clears it).
        self.settle = functools.partial(_set_async_exc, tid, None)
        self.raise_now = functools.partial(_set_async_exc, tid, ctypes.py_object(DeadlinePassed))

    def quiesce(self) -> None:
        """This thread has finished a request: it is inside no deadline's scope. Called inside
        the shield (``with shield.lock: shield.settle(); shield.quiesce()``) by whatever hands
        the thread its requests, as the first thing after one ends.

        A scope ends itself; this is for the one case it cannot. A raise that lands in the very
        door of a scope's exit (the context manager's own first bytecode) skips that exit, and
        the watchdog would go on raising into this thread — into its next request — until the
        abandoned scope was collected."""
        while self.inside:
            dl = self.inside.pop()
            dl._working = None  # noqa: SLF001
            dl._depth = 0  # noqa: SLF001
            dl._waits.clear()  # noqa: SLF001
        self.run = None

    def wait_of(self, dl: Deadline) -> _Wait | None:
        """Where the work of ``dl`` in this thread waits, when it does; None when no loop runs it."""
        return dl._waits[-1] if dl._waits else self.run  # noqa: SLF001

    def end_work(self, dl: Deadline) -> None:
        """End what this thread does under ``dl``, which has passed. Called by the watchdog, holding
        the lock: no scope and no run of a loop begins or ends meanwhile."""
        wait = self.wait_of(dl)
        if wait is None:
            self.raise_now()
        # The interpreter changes threads at a call's return, a loop's turn and a function's start:
        # there is none of them between this look and the raise, so the task is still at work.
        elif wait.loop in _at_work:
            self.raise_now()
        elif not wait.loop.is_closed():
            wait.loop.call_soon_threadsafe(wait.end, dl, self)

    def raise_if_due(self) -> None:
        """Raise what the watchdog could not while this thread was in a section it has just left.
        Nothing when the thread is still inside an outer section. The watchdog tries again by
        itself, but a thread that spends its time in such sections (waiting on a condition in a
        loop) would be inside one at every try."""
        if self.lock._is_owned():  # type: ignore[attr-defined]
            return
        now = time.monotonic()
        for dl in self.inside:
            # A stopped one has been answered: its thread is writing the timeout, or is done.
            if dl._raise_due <= now and dl.fired and not dl._stopped:  # noqa: SLF001
                wait = self.wait_of(dl)
                if wait is not None and wait.loop not in _at_work:
                    continue  # in the loop itself: the watchdog ends the wait
                # No sooner again than the watchdog would: the code this ends has that long to
                # release and report.
                dl._raise_due = now + _RAISE_AGAIN_S  # noqa: SLF001
                raise DeadlinePassed


_thread = threading.local()


def shielded() -> _ThreadShield:
    """The calling thread's shield, for a release section the watchdog must not interrupt::

        shield = request_deadline.shielded()      # where the resource is taken
        conn = pool.getconn()
        try:
            ...
        finally:
            with shield.lock:      # the watchdog raises only while holding this lock
                shield.settle()    # drop a raise set just before the lock was taken
                pool.putconn(conn)

    Take the shield BEFORE the work and enter it as the first statement of the ``finally``: both
    steps run without a Python frame, so nothing can land between the work and the release. The
    dropped raise is not lost — the watchdog raises again once the section is over. Outside a
    request the same code runs and shields against nothing."""
    shield = getattr(_thread, "shield", None)
    if shield is None:
        shield = _thread.shield = _ThreadShield()
    return shield


@contextlib.contextmanager
def holding[T](take: Callable[[], T], give_back: Callable[[], object]) -> Generator[T]:
    """Hold for the block what ``take`` takes and ``give_back`` returns: a lock, a slot, a share of a
    count. Each end is a section the request's deadline does not interrupt (:func:`shielded`), and
    nothing is between the taking and the block's ownership of it. Yields what ``take`` returned;
    a ``take`` that returned False took nothing, and nothing is given back.

    A ``take`` that waits bounds its wait by the deadline (:func:`remaining`, :func:`wait_turn`):
    nothing ends it from outside."""
    shield = shielded()
    held = False
    try:
        with shield.lock:
            shield.settle()
            taken = take()
            held = taken is not False
        yield taken
    finally:
        with shield.lock:
            shield.settle()
            if held:
                give_back()


def wait_turn(turn: threading.Condition) -> None:
    """One wait on ``turn`` (held by the caller, who asks again whether it may go on), for a wait
    inside the shield: it ends, raising the deadline's own error, once the current request's
    deadline has passed, and looks every :data:`_RAISE_AGAIN_S` whether that came early
    (:meth:`Deadline.expire`). Outside a request it waits until it is woken."""
    dl = _current.get()
    if dl is None:
        turn.wait()
        return
    dl.check()
    turn.wait(min(dl.remaining(), _RAISE_AGAIN_S))


def take_turn(
    turn: threading.Lock | threading.RLock | threading.Semaphore, wait: float | None
) -> bool:
    """Take ``turn`` within ``wait`` seconds (None: however long it takes), for a wait inside the
    shield: whether it was taken. The caller bounds ``wait`` by the deadline (:func:`remaining`) and
    words the refusal. A request ended early (:meth:`Deadline.expire`) is looked for every
    :data:`_RAISE_AGAIN_S` and ends the wait, raising the deadline's own error."""
    if turn.acquire(blocking=False):
        return True
    dl = _current.get()
    left = math.inf if wait is None else wait
    while dl is None or not dl.ended_early:
        if left <= 0:
            return False
        part = min(left, _RAISE_AGAIN_S)
        if turn.acquire(timeout=part):
            return True
        left -= part
    raise dl.expired_error()


def _in_shield[**P, R](work: Callable[P, R]) -> Callable[P, R]:
    """``work``, run inside the calling thread's shield, and the raise a deadline that passed
    meanwhile is due, once it has returned and the thread is inside no other section."""

    @functools.wraps(work)
    def run(*args: P.args, **kwargs: P.kwargs) -> R:
        shield = shielded()
        with shield.lock:
            shield.settle()
            result = work(*args, **kwargs)
        if shield.inside:
            shield.raise_if_due()
        return result

    return run


#: The functions of Python's import machinery that take an import lock: every import statement and
#: ``import_module``, the wait for a module another thread is importing, ``reload``, loading from a
#: spec, and ``find_spec``.
_LOCKING_IMPORTS = ("_find_and_load", "_lock_unlock_module", "_exec", "_load", "_find_spec")
_import_deadlock: type[RuntimeError] = getattr(importlib._bootstrap, "_DeadlockError")


def _import_in_shield[**P, R](work: Callable[P, R]) -> Callable[P, R]:
    """``work`` of the import machinery, run inside the importing thread's shield (#409).

    Two threads importing modules that import each other can end one of them in a deadlock error,
    whose traceback has the frames that wanted the other module's lock. They are cleared here: the
    lock's object would otherwise die with the error, wherever the importing code lets go of it,
    and the callback that then takes the import lock would run outside the shield."""
    loads = work.__name__ == "_find_and_load"

    @functools.wraps(work)
    def run(*args: P.args, **kwargs: P.kwargs) -> R:
        shield = shielded()
        with shield.lock:
            shield.settle()
            try:
                result = work(*args, **kwargs)
            except _import_deadlock as exc:
                traceback.clear_frames(exc.__traceback__)
                raise
            if loads and (name := str(args[0])) in _to_close:
                _to_close.discard(name)
                _close_gaps(sys.modules[name])
            return result

    return run


def _shield_imports() -> None:
    """Make each of :data:`_LOCKING_IMPORTS` run inside the importing thread's shield (#409).

    The whole call, not only the moments a lock changes hands: a module's lock is held while the
    module's body runs, and the callback that takes the import lock when a module's lock object
    dies runs at the call's end. The interpreter looks these up by name on each import that is not
    answered from ``sys.modules``; one that is costs nothing more."""
    for name in _LOCKING_IMPORTS:
        work = getattr(importlib._bootstrap, name)
        run = _import_in_shield(work)
        # The interpreter cuts the machinery's frames from an import error's traceback, and
        # ``warnings`` skips them to find the importing line, both by this file name.
        run.__code__ = run.__code__.replace(co_filename=work.__code__.co_filename)
        setattr(importlib._bootstrap, name, run)
        if name == "_find_spec":
            setattr(importlib.util, name, run)  # bound there by name when it was imported


#: The functions, by module, that take a lock threads share as ``acquire()`` then ``try``, and that
#: a request's thread calls. ``Condition.wait`` gives its lock up and takes it back around the wait.
_WHOLE: dict[str, tuple[str, ...]] = {
    "threading": ("Condition.wait",),
    "logging": (
        "Handler.handle",
        "Manager.getLogger",
        "Manager._clear_cache",
        "Logger.addHandler",
        "Logger.removeHandler",
        "Logger.getChildren",
    ),
    "concurrent.futures": ("wait",),
    "http.cookiejar": (
        "CookieJar.add_cookie_header",
        "CookieJar.set_cookie_if_ok",
        "CookieJar.set_cookie",
        "CookieJar.extract_cookies",
        "CookieJar.clear_session_cookies",
        "CookieJar.clear_expired_cookies",
    ),
    "tempfile": ("_get_candidate_names", "_gettempdir"),
    "sqlalchemy.util._collections": ("LRUCache._manage_size",),
}
if os.name == "posix":  # elsewhere a process is polled without a lock
    _WHOLE["subprocess"] = ("Popen._internal_poll",)

#: The classes, by module, that are a lock (their ``_lock``) entered by ``with``.
_ENTERED: dict[str, tuple[str, ...]] = {
    "threading": ("Condition",),
    "httpcore._synchronization": ("Lock", "ThreadLock"),
    "httpcore2._synchronization": ("Lock", "ThreadLock"),
}


def _close_gaps(module: ModuleType) -> None:
    """Close the gap of each lock ``module`` is listed for in :data:`_WHOLE` and
    :data:`_ENTERED`."""
    for path in _WHOLE.get(module.__name__, ()):
        owner_path, _, name = path.rpartition(".")
        owner = operator.attrgetter(owner_path)(module) if owner_path else module
        setattr(owner, name, _in_shield(getattr(owner, name)))
    for path in _ENTERED.get(module.__name__, ()):
        # A property read by C code: ``with`` gets the lock's own bound methods, and no Python
        # frame runs between the caller's block and the lock.
        for name in ("__enter__", "__exit__"):
            held = operator.attrgetter(f"_lock.{name}")
            setattr(getattr(module, path), name, property(held))


_ask_level = _in_shield(logging.Logger.isEnabledFor)


def _is_enabled_for(self: logging.Logger, level: int) -> bool:
    """``Logger.isEnabledFor``, inside the shield when it takes logging's lock: the first time a
    logger is asked about a level. Every later ask, on each log call, is answered as before."""
    if self.disabled:
        return False
    try:
        return self._cache[level]  # type: ignore[attr-defined]
    except KeyError:
        return _ask_level(self, level)


#: The listed modules not loaded yet: each has its gaps closed as it is (``_import_in_shield``), and
#: none is loaded for it.
_to_close = {name for name in (*_WHOLE, *_ENTERED) if name not in sys.modules}
for _name in {*_WHOLE, *_ENTERED} - _to_close:
    _close_gaps(sys.modules[_name])
logging.Logger.isEnabledFor = _is_enabled_for
_shield_imports()


class Deadline:
    """One request's budget: expires ``timeout`` seconds after construction, less the ``spent`` ones
    it had taken by then.

    ``transport`` and ``setting`` are what its expiry names (REQ-1905): the transport the request
    arrived on and the operator setting the timeout comes from. A deadline that names neither is
    a budget inside a request (:func:`within`), whose owner words its own error.

    ``ends_at_stop``: whether :func:`expire_all` ends it. False for work that is no request's and
    that the process finishes, or ends itself, as it stops."""

    def __init__(
        self,
        timeout: float,
        *,
        transport: str | None = None,
        setting: str | None = None,
        ends_at_stop: bool = True,
        spent: float = 0.0,
    ) -> None:
        self.timeout = timeout
        self.expires = time.monotonic() + timeout - spent
        self.transport = transport
        self.setting = setting
        # The deadline this one sits inside: a stopped clock stops both (``clock_stopped``).
        self.outer = _current.get()
        # The deadlines that sit inside this one, which end early with it (``expire``).
        self._inner: set[Deadline] = set()
        self._lock = threading.Lock()
        self._cancels: dict[int, Callable[[], None]] = {}
        self._next = 0
        # The statements of ``_cancels`` a cancel was sent for: when each is due another, should it
        # still run then, and how long after that the next one is.
        self._sent: dict[int, tuple[float, float]] = {}
        # The last cancel of each of ``_sent``, set once its call has returned: the
        # statement's scope does not end before (``_registered``).
        self._firing: dict[int, threading.Event] = {}
        self._stopped = False
        # Why the budget ended early, when it was not the clock (the process is stopping).
        self._ended: str | None = None
        # The shield of the thread working under this deadline, while it is inside the deadline's
        # scope (``_enter`` / ``_leave``), and how many scopes deep. The watchdog raises there.
        self._working: _ThreadShield | None = None
        self._depth = 0
        # The tasks those scopes were entered in, the innermost last.
        self._waits: list[_Wait] = []
        self._cancelled = False
        # When the next raise in the request's own thread is due: never, until ``_at_expiry`` comes
        # to its second step. It is the watchdog's or a section's the thread leaves, whichever is
        # first (``_ThreadShield.raise_if_due``).
        self._raise_due = math.inf
        # What follows this deadline's expiry and has to hear when it moves (``follows``).
        self._followers: list[Callable[[], None]] = []
        if self.outer is not None:
            with self.outer._lock:
                self.outer._inner.add(self)
                if self.outer._ended is not None:  # it was ended while this one was made
                    self._ended, self.expires = self.outer._ended, time.monotonic()
        if ends_at_stop:
            with _live_lock:
                _live.add(self)
        # Watched from creation: expiry is acted on whatever the request is doing at that moment.
        _watchdog.watch(self)

    @property
    def fired(self) -> bool:
        """Whether the budget has expired — by the clock, whether or not a watchdog was armed."""
        return time.monotonic() >= self.expires

    def remaining(self) -> float:
        return max(0.0, self.expires - time.monotonic())

    def _take_cancels(self) -> list[tuple[Callable[[], None], threading.Event]]:
        """The cancels due: of each statement in flight not cancelled yet, and of each that still
        runs after the time its last cancel was given to end it. A server drops a cancel that finds
        its session between statements (PostgreSQL, DuckDB, MySQL's ``KILL QUERY``), so one sent
        as the statement was about to begin ended nothing, and the statement would run on for as
        long as it takes. Another reaches no other statement: a connection a cancel was sent on is
        closed, never lent again (:func:`spoiled`), and the statement's scope does not end before
        the cancel's call has returned.

        Called with the lock held, as the budget is found to have ended: a statement begun after
        the clock restarts (``_restart_clock``) is not among them. Each comes with what is set once
        its call has returned."""
        now = time.monotonic()
        due: list[tuple[Callable[[], None], threading.Event]] = []
        for key, cancel in self._cancels.items():
            at, wait = self._sent.get(key, (now, _CANCEL_GRACE_S))
            if at > now or (key in self._firing and not self._firing[key].is_set()):
                continue
            self._sent[key] = (now + wait, min(2 * wait, _CANCEL_AGAIN_MOST_S))
            done = self._firing[key] = threading.Event()
            due.append((cancel, done))
        return due

    @staticmethod
    def _fire(cancels: list[tuple[Callable[[], None], threading.Event]]) -> None:
        for cancel, done in cancels:
            try:
                cancel()
            except Exception:
                # One statement's cancel failing must not stop the others being cancelled; the
                # failure is reported and that statement ends at its own driver's limit.
                log.exception("request deadline: cancelling an in-flight statement failed")
            finally:
                done.set()

    def _at_expiry(self) -> float | None:
        """What the watchdog does when the budget runs out, in order. Each step ends work the
        request's own thread cannot end by itself. Runs on the watchdog thread; a request that
        has already ended is left alone. Returns the seconds after which to do it again, or
        None when there is nothing left to do."""
        with self._lock:
            if self._stopped or not self.fired:
                return None  # ended, or its clock was stopped: a later entry watches the new time
            first = not self._cancelled
            self._cancelled = True
            in_statement = bool(self._cancels)
            cancels = self._take_cancels()
        # 1. The blocking statement in flight, through its driver's cancel — and then time for
        # that to end the request the clean way: the driver raises its own error, the connection
        # is closed by its pool rather than lent again (``spoiled``), and whatever was waiting on
        # exactly this deadline (a pool, a queue, a slot) reports its own timeout. The raise below
        # is for what none of that reaches.
        if first:
            self._fire(cancels)
            return _CANCEL_GRACE_S if in_statement else _EXPIRY_GRACE_S
        # ... and again while the statement runs on: the cancel before may have been dropped.
        self._fire(cancels)
        # 2. Inline work, by raising the timeout in the request's own thread, and a coroutine's
        # wait, by cancelling its task.
        shield = self._working
        if shield is None:
            # No thread is inside the scope; one that enters later is seen then.
            return _RAISE_AGAIN_S if in_statement else None
        now = time.monotonic()
        if self._raise_due == math.inf:
            self._raise_due = now
        elif self._raise_due > now:
            return self._raise_due - now  # a section raised it meanwhile
        if not shield.lock.acquire(blocking=False):
            # It is inside a release section: raise as soon as it is out, not a period later.
            return _RAISE_SOON_S
        try:
            if self._working is shield and not self._stopped:
                shield.end_work(self)
                self._raise_due = now + _RAISE_AGAIN_S
        finally:
            shield.lock.release()
        return _RAISE_AGAIN_S

    def _enter(self, shield: _ThreadShield) -> None:
        """The calling thread starts working inside this deadline's scope."""
        with self._lock:
            if self._working is None:
                self._working, self._depth = shield, 1
                shield.inside.add(self)
            elif self._working is shield:
                self._depth += 1
            else:
                return  # another thread's scope (work fanned out under the same deadline)
            already_passed = self.fired and not self._stopped
        if already_passed:
            _watchdog.watch(self, at=time.monotonic())

    def _leave(self, shield: _ThreadShield) -> None:
        """The calling thread leaves this deadline's scope. Called with ``shield.lock`` held and
        ``shield.settle()`` done, so no raise is pending and none can be set."""
        if self._working is shield:
            self._depth -= 1
            if self._depth == 0:
                self._working = None
                shield.inside.discard(self)

    def _stop_clock(self, at_most: float) -> float | None:
        """Stop charging this budget for up to ``at_most`` seconds. Returns what was left of it,
        for :meth:`_restart_clock`; None when it has already ended and there is nothing to stop."""
        with self._lock:
            if self._stopped or self.fired:
                return None
            left = self.expires - time.monotonic()
            self.expires += at_most
            followers = list(self._followers)
        _watchdog.watch(self)
        for follower in followers:
            follower()
        return left

    def _restart_clock(self, left: float) -> None:
        """Charge this budget again, with ``left`` seconds of it to go. A request ended meanwhile
        (:meth:`expire`) stays ended. One whose stopped clock ran out meanwhile carries on: its
        next expiry or early end cancels the statement then in flight, as the first would have."""
        with self._lock:
            if self._stopped or self._ended is not None:
                return
            self.expires = time.monotonic() + left
            self._cancelled = False
            self._raise_due = math.inf
            followers = list(self._followers)
        _watchdog.watch(self)
        for follower in followers:
            follower()

    def stop(self) -> None:
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
        if self.outer is not None:
            with self.outer._lock:
                self.outer._inner.discard(self)
        _watchdog.forget()

    def expired_error(self) -> TimeoutError:
        if self._ended is not None:
            return TimeoutError(f"request cancelled: {self._ended}")
        if self.transport is not None and self.setting is not None:
            return RequestTimedOut(self.transport, self.timeout, self.setting)
        return TimeoutError(f"request exceeded its {self.timeout:g}s budget")

    def spent(self) -> TimeoutError:
        """End this budget by its clock: the request's time went to a wait it bounded
        (``sync_pool.Wait``), or to a read made before Python was given the request (REQ-2404).
        The error it ends with."""
        with self._lock:
            self.expires = min(self.expires, time.monotonic())
        return self.expired_error()

    def left(self) -> TimeoutError:
        """End the request this budget is part of because its client left during a read made
        before Python was given the request (REQ-2404), as :class:`ClientWatch` ends it when it
        hears of that itself. The error it ends with."""
        request = self
        while request.outer is not None:
            request = request.outer
        request.expire(CLIENT_DISCONNECTED)
        return request.expired_error()

    def check(self) -> None:
        """Raise the expiry error if the budget has passed. For the points where a request can
        be ended between two pieces of its own work: a stream between batches, a transport
        before it answers."""
        if self.fired:
            raise self.expired_error()

    @property
    def ended_early(self) -> bool:
        """Whether the budget was ended by :meth:`expire` rather than by the clock."""
        return self._ended is not None

    @property
    def client_left(self) -> bool:
        """Whether the budget was ended because the client disconnected (:class:`ClientWatch`):
        nobody is waiting for the answer, so the request ends without reporting a failure."""
        return self._ended == CLIENT_DISCONNECTED

    def expire(self, reason: str) -> bool:
        """End this budget NOW for ``reason``: the statement in flight is cancelled through its
        driver and every later statement of the request is refused with ``reason``. A tighter
        budget inside this one (:func:`within`, a role's ``max_query_time_ms``) ends with it: the
        statement in flight is registered there. A budget that has just cancelled its statement, by
        its clock or by an earlier call, does not cancel it again: that cancel has its grace to
        end it (:meth:`_take_cancels`). False when the request already finished."""
        with self._lock:
            if self._stopped:
                return False
            self._ended = reason
            self.expires = time.monotonic()
            self._cancelled = True
            in_statement = bool(self._cancels)
            cancels = self._take_cancels()
            inner = list(self._inner)
        self._fire(cancels)
        for tighter in inner:
            in_statement = in_statement or bool(tighter._cancels)
            tighter.expire(reason)
        # ... and the request's own thread is raised in, by the watchdog, after the same grace an
        # expiry gives (_at_expiry): a statement in flight ends through its driver's cancel and
        # the request answers it the clean way. Raised at once, the raise landed while that
        # answer was being written, and the client read half a message (pgspec Cancel).
        grace = _CANCEL_GRACE_S if in_statement else _EXPIRY_GRACE_S
        _watchdog.watch(self, at=self.expires + grace)
        return True

    @contextlib.contextmanager
    def _registered(self, cancel: Callable[[], None]) -> Generator[None]:
        """The enclosed statement cancellable through ``cancel``. A statement a cancel was sent
        for ends only once that cancel has returned, and ends with the error :func:`cancel_sent`
        names, whether or not the cancel reached it: its pool closes the connection rather than
        lending it again (:func:`spoiled`), so the cancel cannot stop another borrower's
        statement."""
        with self._lock:
            if self.fired:
                raise self.expired_error()
            key = self._next
            self._next += 1
            self._cancels[key] = cancel
        try:
            yield
        except BaseException as exc:
            sent = self._unregister(key)
            if sent and isinstance(exc, Exception):
                raise self._cancel_sent_error() from exc
            if isinstance(exc, Exception) and self.fired:
                raise self.expired_error() from exc
            raise
        if self._unregister(key):
            raise self._cancel_sent_error()
        # A call that came back after the budget passed — a driver whose cancel arrived too
        # late to interrupt it, or work a cancel does not reach (rows already received being
        # converted) — ends the request here rather than handing it more to do.
        self.check()

    def _unregister(self, key: int) -> bool:
        """The statement ``key`` names has ended: no cancel is sent for it from now on. Whether
        one was, once that cancel's call has returned."""
        with self._lock:
            self._cancels.pop(key, None)
            sent = key in self._sent
            self._sent.pop(key, None)
            firing = self._firing.pop(key, None)
        if firing is not None and not firing.wait(_CANCEL_SETTLE_S):
            log.warning(
                "request deadline: a statement's cancel had not returned after %gs; its "
                "connection is closed rather than pooled",
                _CANCEL_SETTLE_S,
            )
        return sent

    def _cancel_sent_error(self) -> TimeoutError:
        """The error a statement a cancel was sent for ends with (:func:`cancel_sent`)."""
        error = self.expired_error()
        vars(error)[_CANCEL_SENT] = True
        return error


class _Watchdog:
    """The one thread that watches every live deadline of this process.

    A second thread by necessity (REQ-1882): a request thread inside a blocking driver call
    cannot time itself out. It runs none of any request's work — at a deadline's expiry it only
    carries out that deadline's :meth:`Deadline._at_expiry`. One thread and a heap, rather than a
    timer thread per request: watching a deadline is a heap push, and a request that makes no
    blocking call costs no thread."""

    # Ended deadlines are dropped from the heap in bulk once this many are waiting to be.
    _COMPACT_AT = 256

    def __init__(self) -> None:
        self._wake = threading.Condition()
        self._heap: list[tuple[float, int, Deadline]] = []
        self._seq = 0
        self._ended = 0
        self._thread: threading.Thread | None = None

    def watch(self, dl: Deadline, *, at: float | None = None) -> None:
        with self._wake:
            self._seq += 1
            heapq.heappush(self._heap, (dl.expires if at is None else at, self._seq, dl))
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run, name="provisa-deadline-watchdog", daemon=True
                )
                self._thread.start()
            elif self._heap[0][2] is dl and threading.current_thread() is not self._thread:
                self._wake.notify()  # it is now the next to expire

    def forget(self) -> None:
        """A watched deadline has ended. Its entry stays until it reaches the top of the heap or
        ended entries are half of it — then they are all dropped, so a long timeout does not
        keep every request it ever timed in memory until that timeout passes."""
        with self._wake:
            self._ended += 1
            if self._ended >= self._COMPACT_AT and self._ended * 2 >= len(self._heap):
                self._heap = [entry for entry in self._heap if not entry[2]._stopped]  # noqa: SLF001
                heapq.heapify(self._heap)
                self._ended = 0

    def watched(self) -> int:
        """Entries in the heap (ended ones not yet dropped included)."""
        with self._wake:
            return len(self._heap)

    def _next_expired(self) -> Deadline:
        with self._wake:
            while True:
                while self._heap and self._heap[0][2]._stopped:  # noqa: SLF001
                    heapq.heappop(self._heap)
                    self._ended = max(0, self._ended - 1)
                if not self._heap:
                    self._wake.wait()
                    continue
                wait = self._heap[0][0] - time.monotonic()
                if wait <= 0:
                    return heapq.heappop(self._heap)[2]
                self._wake.wait(wait)

    def _run(self) -> None:
        while True:
            dl = self._next_expired()
            try:
                again = dl._at_expiry()  # noqa: SLF001 - module-private collaborator
            except Exception:
                # One request's expiry failing must not stop every other request being watched.
                log.exception("request deadline: acting on an expired deadline failed")
                continue
            if again is not None:
                self.watch(dl, at=time.monotonic() + again)


_watchdog = _Watchdog()


# Every deadline still in use, so a stopping process can end the requests that hold them. Weak:
# a deadline is dropped with its request.
_live: weakref.WeakSet[Deadline] = weakref.WeakSet()
_live_lock = threading.Lock()

_SHUTTING_DOWN = "the server is shutting down"
CLIENT_DISCONNECTED = "the client disconnected"


class ClientWatch:
    """The client of one HTTP request, as that request's deadline hears of it leaving.

    The code that sees the client's ``http.disconnect`` (the request-thread middleware, on the
    accepting loop) and the code that binds the request's deadline (the transport middleware, on
    the request's own thread) meet here. When the client leaves while the request runs, the
    deadline is ended for :data:`CLIENT_DISCONNECTED` (:meth:`Deadline.expire`): the statement
    in flight is cancelled through its driver's registered cancel, exactly as at expiry, once.
    A client that left before the deadline was bound ends it as soon as it is. A request that
    has answered is not ended: the deadline has stopped by then, and ``expire`` does nothing."""

    __slots__ = ("_deadline", "_gone", "_lock")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._deadline: Deadline | None = None
        self._gone = False

    def watch(self, dl: Deadline) -> None:
        """``dl`` is the request's deadline."""
        with self._lock:
            self._deadline = dl
            gone = self._gone
        if gone:
            dl.expire(CLIENT_DISCONNECTED)

    def gone(self) -> bool:
        """The client has disconnected. True when this ended a running request's deadline; once
        only, whatever else reports the same disconnect."""
        with self._lock:
            if self._gone:
                return False
            self._gone = True
            dl = self._deadline
        return dl is not None and dl.expire(CLIENT_DISCONNECTED)


#: What ends the statements of requests no deadline here is of.
_elsewhere: list[Callable[[], None]] = []


def expires_elsewhere(expire: Callable[[], None]) -> None:
    """``expire`` ends the statements in flight of the requests answered without Python
    (REQ-2404), and is called whenever every request is (:func:`expire_all`)."""
    with _live_lock:
        _elsewhere.append(expire)


def expire_all(reason: str) -> int:
    """Expire every live request deadline (see :meth:`Deadline.expire`). Returns how many requests
    were ended."""
    with _live_lock:
        deadlines = list(_live)
        elsewhere = list(_elsewhere)
    for expire in elsewhere:
        expire()
    return sum(1 for dl in deadlines if dl.expire(reason))


@contextlib.contextmanager
def expire_on_stop_signals(begin: Callable[[], object] | None = None) -> Generator[None]:
    """While the block runs, SIGTERM and SIGINT first expire every live request deadline and then
    run the handler that was installed before (the server's own shutdown).

    ``begin`` is called before the deadlines are expired, for what cannot wait for the server's own
    shutdown: that waits for every open connection, and one may stay open until the process is killed
    (a subscription has no deadline). It must not wait on a store.

    Every request runs on its own thread and blocks it in driver calls (REQ-1882). The server's
    shutdown waits for in-flight requests, and a request thread inside a long run of statements
    has no way to learn the process is stopping — so without this a worker ignores the signal
    until the request ends on its own. Signal handlers can be installed only from the main
    thread; entered anywhere else (an in-process test client's lifespan) this installs nothing.

    The expiry is not run in the handler (#237). A handler runs on the main thread between two of
    its statements, so a second signal (SIGINT then SIGTERM) can arrive while the first handler
    is inside the expiry, holding a lock -- the live-deadline lock, a deadline's own, the
    watchdog's -- that the second then waits on, on the thread that holds it. The handler only
    writes the signal's number to a pipe, which takes no lock; a thread of its own reads it and
    expires the deadlines."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous: dict[int, object] = {}
    told, tell = os.pipe()

    def _expire_when_told() -> None:
        # A zero byte is the block's end; any other is a signal's number.
        while (signum := os.read(told, 1)[0]) != 0:
            if begin is not None:
                try:
                    begin()
                except Exception:  # the requests are ended all the same
                    log.exception("stop signal %s: what the stop begins with failed", signum)
            ended = expire_all(_SHUTTING_DOWN)
            if ended:
                log.warning("stop signal %s: ended %d in-flight request(s)", signum, ended)

    expirer = threading.Thread(target=_expire_when_told, name="stop-signal-expiry", daemon=True)
    expirer.start()

    def _chain(sig: int) -> Callable[[int, FrameType | None], None]:
        before = signal.getsignal(sig)
        previous[sig] = before

        def _handler(signum: int, frame: FrameType | None) -> None:
            os.write(tell, bytes([signum]))
            if callable(before):
                before(signum, frame)

        return _handler

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, _chain(sig))
    try:
        yield
    finally:
        for sig, before in previous.items():
            signal.signal(sig, before)  # type: ignore[arg-type]
        os.write(tell, b"\0")
        expirer.join()
        os.close(tell)
        os.close(told)


_current: contextvars.ContextVar[Deadline | None] = contextvars.ContextVar(
    "provisa_request_deadline", default=None
)


def current() -> Deadline | None:
    return _current.get()


def bind(dl: Deadline) -> None:
    """Bind ``dl`` in the current context (used to seed a caller-supplied task context)."""
    _current.set(dl)


def unbind() -> None:
    """Leave the request's deadline behind in this context: for work a request STARTED that is
    not the request's own and must outlive it (a replica build, ``federation.replica_builds``).
    Background work is started in a copy of its caller's context, deadline included; without
    this its control-plane and store calls are cancelled when that request's deadline passes."""
    _current.set(None)


def _enter_scope(dl: Deadline, shield: _ThreadShield, wait: _Wait | None = None) -> None:
    """Put the calling thread inside ``dl``'s scope, inside the shield: no raise is set while the
    scope is half entered. The deadline may already have passed — a loaded machine can hold the
    thread between creating the deadline and getting here for longer than the budget — and then
    the watchdog raises as soon as the shield is let go. ``wait``: the task it is entered in."""
    with shield.lock:
        shield.settle()
        dl._enter(shield)  # noqa: SLF001
        # Not where another thread works under the deadline: that one's wait is what it ends.
        if wait is not None and dl._working is shield:  # noqa: SLF001
            dl._waits.append(wait)  # noqa: SLF001


class _Scope:
    """A thread's stay inside a deadline's scope, as a ``with`` block (REQ-1905).

    A class rather than a generator, for where a raise can land. A generator-based context
    manager is suspended at its ``yield`` while ``contextlib`` hands its value to the ``with``:
    a raise landing there — the door between entering the scope and the block — is outside every
    ``try`` the generator has and outside the block. It escapes as a bare :class:`DeadlinePassed`
    and leaves the thread inside the scope, raised into until the abandoned generator is
    collected. Here the scope is entered by the last call of ``__enter__``, inside its ``try``;
    from there to the block the interpreter executes no point at which a raise is delivered, and
    the block's own exception handling begins as ``__enter__`` returns.

    ``every_failure``: whatever the work fails with once the deadline has passed is reported as the
    timeout (a request's own deadline); otherwise only the watchdog's raise, and its cancelling of
    the wait of the task the scope was entered in, are. ``stops``: the deadline ends with the block
    (its owner does not outlive it)."""

    __slots__ = ("_dl", "_every_failure", "_outer", "_shield", "_stops", "_wait")

    def __init__(self, dl: Deadline, *, every_failure: bool, stops: bool) -> None:
        self._dl = dl
        self._every_failure = every_failure
        self._stops = stops
        self._shield = shielded()
        self._outer: Deadline | None = None
        self._wait: _Wait | None = None

    def __enter__(self) -> Deadline:
        self._outer = _current.get()
        self._wait = _Wait.here()
        try:
            _current.set(self._dl)
            _enter_scope(self._dl, self._shield, self._wait)
        except BaseException as exc:
            self._end(exc)
            raise
        return self._dl

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool:
        self._end(exc)
        return False

    def _end(self, exc: BaseException | None) -> None:
        """Leave the scope; raise the deadline's own error in place of ``exc`` when it is what
        ``exc`` stands for."""
        dl, shield, wait = self._dl, self._shield, self._wait
        try:
            wait_ended = wait is not None and wait.withdraw()
            if isinstance(exc, asyncio.CancelledError) and wait_ended:
                raise dl.expired_error() from exc
            if isinstance(exc, Exception):
                let_go(exc)
                if self._reports_timeout(exc):
                    raise dl.expired_error() from exc
        finally:
            with shield.lock:
                shield.settle()
                if wait in dl._waits:  # noqa: SLF001
                    dl._waits.remove(wait)  # noqa: SLF001
                dl._leave(shield)  # noqa: SLF001
            _current.set(self._outer)
            if self._stops:
                dl.stop()

    def _reports_timeout(self, exc: Exception) -> bool:
        if isinstance(exc, DeadlinePassed):
            return True
        dl = self._dl
        return (
            self._every_failure
            and dl.fired
            and not dl.ended_early
            and not isinstance(exc, RequestTimedOut)
        )


def bound(dl: Deadline) -> contextlib.AbstractContextManager[Deadline]:
    """Bind ``dl`` for the enclosed work and unbind it after, WITHOUT stopping it: for a deadline
    whose owner outlives the block (a Flight stream pulled batch by batch, REQ-1905)."""
    return _Scope(dl, every_failure=False, stops=False)


def hold(dl: Deadline) -> _ThreadShield:
    """Bind ``dl`` in the calling thread's context and put the thread inside its scope, for a
    request that is several protocol messages long and has no block to wrap (pgwire). Returns the
    thread's shield; the holder ends the scope with :func:`release` inside it::

        with shield.lock:
            shield.settle()
            request_deadline.release(dl, shield)
    """
    shield = shielded()
    _current.set(dl)
    _enter_scope(dl, shield)
    return shield


def release(dl: Deadline, shield: _ThreadShield) -> None:
    """End a scope begun with :func:`hold` (called inside the shield, see there)."""
    dl._leave(shield)  # noqa: SLF001
    _current.set(None)
    dl.stop()


def run_until_complete[T](loop: asyncio.AbstractEventLoop, task: asyncio.Task[T]) -> T:
    """``loop.run_until_complete(task)`` for the loop a request's thread drives, inside a scope the
    thread may have entered before it: that deadline passing while ``task`` waits cancels it, and
    the run ends with the deadline's own error."""
    shield = shielded()
    run, before = _Wait(loop, task), shield.run
    try:
        with shield.lock:
            shield.settle()
            shield.run = run
        return loop.run_until_complete(task)
    except asyncio.CancelledError as exc:
        if run.withdraw() and run.ended_by is not None:
            raise run.ended_by.expired_error() from exc
        raise
    finally:
        with shield.lock:
            shield.settle()
            shield.run = before


def remaining() -> float | None:
    """Seconds left in the current request's budget, or ``None`` outside a request."""
    dl = _current.get()
    return None if dl is None else dl.remaining()


def check() -> None:
    """Raise if the current request's deadline has passed (:meth:`Deadline.check`). Outside a
    request there is no deadline and nothing to raise."""
    dl = _current.get()
    if dl is not None:
        dl.check()


def open_request(transport: str, *, spent: float = 0.0) -> Deadline:
    """THE deadline of a request arriving on ``transport`` (REQ-1905): that transport's own
    request timeout, its expiry naming the transport and the setting. Not bound: for a request
    that is several protocol messages long, whose handler binds it around each message
    (:func:`bound`) and stops it when the request ends. A request that is one block uses
    :func:`request`. ``spent``: how long ago it arrived, when it was begun without Python
    (REQ-2404)."""
    from provisa.core import process_mode
    from provisa.core.limits import request_timeout_for, request_timeout_setting

    # REQ-1916: a coordinator serves no data requests; every transport's request starts here.
    process_mode.refuse_data_request(transport)
    return Deadline(
        request_timeout_for(transport),
        transport=transport,
        setting=request_timeout_setting(transport),
        spent=spent,
    )


def request(transport: str) -> contextlib.AbstractContextManager[Deadline]:
    """Bind the deadline of a request arriving on ``transport`` for the whole of it (REQ-1905).

    Whatever the request then fails with, once its deadline has passed the failure it reports is
    the timeout: the enclosed work ends in :class:`RequestTimedOut`. A deadline the caller has
    already bound that is at least as tight is kept."""
    from provisa.core.limits import request_timeout_for

    outer = _current.get()
    if outer is not None and outer.remaining() <= request_timeout_for(transport):
        return contextlib.nullcontext(outer)
    return _Scope(open_request(transport), every_failure=True, stops=True)


def no_later(timeout: float, *, transport: str, setting: str) -> Deadline:
    """A deadline of ``timeout`` seconds, named by ``transport`` and ``setting``, that ends no
    later than the one bound now: work a request does in parts of their own keeps what is left of
    the request's time, never a fresh budget (REQ-2478). Where the bound deadline ends first, the
    new one ends with it and names the timeout it is part of. Not bound."""
    outer = _current.get()
    if outer is None or outer.remaining() >= timeout:
        return Deadline(timeout, transport=transport, setting=setting)
    dl = Deadline(outer.remaining(), transport=outer.transport, setting=outer.setting)
    dl.timeout = outer.timeout  # what its expiry names: the timeout whose rest it is
    return dl


def within(
    timeout: float, *, ends_at_stop: bool = True
) -> contextlib.AbstractContextManager[Deadline]:
    """Bind a deadline of ``timeout`` seconds for the enclosed work (the tighter of this and any
    enclosing deadline wins). ``ends_at_stop``: as :class:`Deadline` says."""
    outer = _current.get()
    if outer is not None and outer.remaining() <= timeout:
        return contextlib.nullcontext(outer)
    return _Scope(Deadline(timeout, ends_at_stop=ends_at_stop), every_failure=False, stops=True)


@contextlib.contextmanager
def clock_stopped(at_most: float) -> Generator[None]:
    """The enclosed wait is not charged to the current request, for up to ``at_most`` seconds: a
    wait with a limit of its own, which stands in for the request's timeout (the read of a table
    with a read wait, ``query_residency``). The deadlines the current one sits inside stop with
    it. What was left of each is left of it afterwards. ``at_most`` of 0: no such limit, and the
    wait is charged as any other."""
    if at_most <= 0:
        yield
        return
    stopped: list[tuple[Deadline, float]] = []
    dl = _current.get()
    while dl is not None:
        left = dl._stop_clock(at_most)  # noqa: SLF001
        if left is not None:
            stopped.append((dl, left))
        dl = dl.outer
    try:
        yield
    finally:
        for held, left in stopped:
            held._restart_clock(left)  # noqa: SLF001


async def to_its_end[T](work: Coroutine[Any, Any, T], *, uncharged: float = 0.0) -> T:
    """Run ``work`` until it is done, whatever becomes of the request it is part of: for a change
    and what must follow it, which stopped half-way would leave connections made of what was
    there before. The request's deadline, its client's leaving and a cancelled wait end none of it:
    it runs under no deadline, in one section of its thread that no raise interrupts
    (:func:`shielded`), and they are told once it is done. ``uncharged``: how long of it is a wait
    with a limit of its own (:func:`clock_stopped`)."""
    context = contextvars.copy_context()
    context.run(unbind)
    given_up: asyncio.CancelledError | None = None
    shield = shielded()
    with clock_stopped(uncharged), shield.lock:
        shield.settle()
        task = asyncio.get_running_loop().create_task(work, context=context)
        while not task.done():
            try:
                # anyio (Starlette, MCP) cancels the waits of a cancelled scope again at every
                # turn of the loop, for as long as one is open: this one is out of its reach, and
                # the scope is told at the caller's next wait.
                with anyio.CancelScope(shield=True):
                    await asyncio.wait({task})
            except asyncio.CancelledError as left:
                given_up = left
    if given_up is None:
        return task.result()
    if not task.cancelled() and (failed := task.exception()) is not None:
        log.error("work whose caller had given up failed", exc_info=failed)
    raise given_up


@contextlib.asynccontextmanager
async def timing_out(dl: Deadline) -> AsyncGenerator[asyncio.Timeout]:
    """``asyncio.timeout`` at ``dl``'s expiry, moving when its clock stops and starts
    (:func:`clock_stopped`): the coroutine timer of a request whose deadline is ``dl``. A timer set
    once would cut off a wait that deadline has stopped its clock for. Yields the timer, whose
    ``expired()`` tells its own ``TimeoutError`` from one raised inside it."""
    loop = asyncio.get_running_loop()
    timer = asyncio.timeout_at(loop.time() + dl.remaining())
    entered = True

    def move() -> None:
        if entered and not timer.expired():
            timer.reschedule(loop.time() + dl.remaining())

    def moved() -> None:
        loop.call_soon_threadsafe(move)

    with dl._lock:  # noqa: SLF001
        dl._followers.append(moved)  # noqa: SLF001
    try:
        async with timer:
            # A wait the watchdog ends as well, or first (the deadline was ended early), is not
            # another's cancellation to the timer.
            with bound(dl):
                yield timer
    finally:
        entered = False
        with dl._lock:  # noqa: SLF001
            dl._followers.remove(moved)  # noqa: SLF001


@contextlib.contextmanager
def cancel_on_deadline(cancel: Callable[[], None]) -> Generator[None]:
    """Run the enclosed blocking call so the current deadline can cancel it via ``cancel``.

    Outside a request (no deadline bound) the call runs unbounded by a request budget, as
    startup/background work does."""
    dl = _current.get()
    if dl is None:
        yield
        return
    with dl._registered(cancel):  # noqa: SLF001 - module-private collaborator
        yield


@contextlib.contextmanager
def submitted[T](submit: Callable[[], T], stop: Callable[[T], object]) -> Generator[T]:
    """Run the enclosed wait on a statement that can be stopped only by the name its service gives
    it: ``submit`` sends the statement and returns the name (a query id, a job), ``stop`` cancels
    the statement of that name.

    A deadline that passes while the statement is being sent has no name to cancel yet, so the
    statement is cancelled as soon as it has one. The sending is a section the watchdog's raise
    does not cut (:func:`shielded`): cut, the name would be lost and the statement would run on.
    ``submit`` therefore bounds its own wait. Outside a request nothing cancels it."""
    guard = threading.Lock()
    named: list[T] = []
    asked = False

    def cancel() -> None:
        nonlocal asked
        with guard:
            asked = True
            names = list(named)
        for name in names:
            stop(name)

    shield = shielded()
    with cancel_on_deadline(cancel):
        with shield.lock:
            shield.settle()
            name = submit()
            with guard:
                named.append(name)
                late = asked
            if late:
                stop(name)
        if late:
            check()  # the request ended while it was sent: nothing waits on it
        yield name
