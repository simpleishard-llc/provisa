# Copyright (c) 2026 Kenneth Stott
# Canary: 9d2e47c1-5a8b-4f06-b3e9-71c0f4a8d25b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A dev-mode code source's pgwire sidecar, launched and managed by Provisa (REQ-2267 part 3).

A built source's host serves its tables over PostgreSQL itself (provisa/codehost/pgfront.py). A
dev-mode source's code runs in this process's worker pool, so its PostgreSQL face is a process of
its own, provisa/codehost/sidecar.py, launched like the other pgwire replicas
(provisa/federation/pgwire_replica.py): a stable port per source and environment, from a :class:`PortAllocator`,
a health check, and a stop that returns once the port is free.

THE BRIDGE. The sidecar's worker is this process. It is started with :data:`CONNECTIONS`
connections this process keeps the other ends of, and on each this process speaks the host's side
of the code-source protocol (provisa/codesource/worker.py): it says hello, and each ``call`` the
sidecar makes is run on the source's worker from the pool (``Prepared.worker``), its rows sent back
as the worker gives them, no more than the call's ``window`` ahead of the sidecar's credits. A
``cancel`` closes the call, which cancels it in the worker. So a read through the sidecar is the
same call, on the same worker, as every other read of the source.

LIFECYCLE. :func:`ensure_sidecar` starts a source's sidecar once (again after it has ended, or when
the source's code, or what the code reads with, has changed) and returns where it listens;
:func:`stop_sidecar` stops it, which ``source.forget`` does when the source is edited, switched to
built, or deleted -- that environment's alone: the source of the same id in another environment
(REQ-1529) or another org is another source, its sidecar left to its readers;
:func:`stop_environment` stops a retired environment's;
:func:`stop_all_sidecars` stops every one at shutdown. A built source has no sidecar: its host is
its PostgreSQL face.

THE ENGINES. Each federation engine attaches a dev-mode source's sidecar as a PostgreSQL catalog
(provisa/federation/codehost_connectors.py), which starts it through :func:`ensure_sidecar` --
registered there at import, since that module keeps out of this one's imports. An engine keeps
what it read of a catalog (its tables, their columns) while the catalog stands, so when a sidecar
stops for good -- its source forgotten (:func:`stop_sidecar`), or its code or the credential the
code reads with changed, which keeps its port (:func:`retire_changed`, the schema build's) --
each engine's catalog of it is dropped
through the listeners given to :func:`on_stop`, and the next attach reads the new code's catalog.
The catalogs go first, then the sidecar: an engine drops one once the statements reading it have
ended, so no statement loses its connection to a sidecar stopped under it.
A sidecar that ended on its own is started again by the next statement that reads its source
(:func:`ended` and :func:`restart_ended`, which each engine's backend asks before it runs one):
the same code on the same port, so the engines keep their catalogs. The listeners are never called from :func:`ensure_sidecar`, which an engine's
attach calls while it holds the engine's own locks.

BOUNDS. The operator's bounds on the sidecar's DuckDB (``codesource.duckdb_*``) are given with its
start, and the sidecar asks for them again before each statement it answers, as they are then
(:class:`_Bridge`), as Provisa gives a built host's with every call.

THE FETCH CACHE. An attached OpenAPI or remote GraphQL read's answer is kept for its table's
``cache_ttl``, keyed by the source, its code, its credential and the pushed request, and a call
within the TTL is answered
from it with no call to the code (REQ-2267, amended 2026-12-07; codesource/fetch_cache.py).
"""

# Requirements: REQ-2267, REQ-1529
from __future__ import annotations

import collections
import importlib.util
import json
import logging
import os
import socket
import subprocess  # nosec B404 - argv-list invocation of Provisa's own sidecar program
import sys
import threading
import time
import traceback
from collections.abc import Callable, Generator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from provisa.codehost import front
from provisa.codehost.sidecar import LISTENING
from provisa.codesource.fetch_cache import FetchCache
from provisa.codesource.names import name_tables
from provisa.codesource.worker import ABSENT, PROTOCOL, Worker, decode
from provisa.federation.pgwire_replica import (
    SERVER_READY_SECONDS,
    SERVER_STOP_SECONDS,
    PortPair,
    ServerExited,
    ServerLifecycleError,
    _port_is_free,
    _tcp_health,
    engine_visible_host,
    process_ports,
)

if TYPE_CHECKING:
    from provisa.codesource.source import Prepared

log = logging.getLogger(__name__)

#: The sidecar's program.
PROGRAM = Path(front.__file__).with_name("sidecar.py")
#: How many connections a sidecar has to its worker, each serving one call at a time.
CONNECTIONS = front.CONNECTIONS
#: How many of the sidecar's last stderr lines a failure names.
_STDERR_LINES = 40
#: How often a start looks whether its sidecar is listening.
_READY_POLL_S = 0.05


@dataclass(frozen=True)
class Endpoint:
    """Where a sidecar listens: ``host`` as this process reaches it, ``engine_host`` as an engine
    that is not on this host's loopback does (``pgwire_replica.engine_visible_host``)."""

    host: str
    port: int
    engine_host: str


class _Call:
    """One call the sidecar made: its credits and whether it was cancelled."""

    def __init__(self, window: int) -> None:
        self.credits = threading.Semaphore(window)
        self.cancelled = False


class _Bridge:
    """This process's side of one of the sidecar's connections: the host's side of the protocol,
    each call run on the source's worker."""

    def __init__(
        self,
        conn: socket.socket,
        worker: Callable[[], Worker],
        hello: dict,
        name: str,
        bounds: Callable[[], dict[str, int]],
        fetches: FetchCache,
    ) -> None:
        self._conn = conn
        self._worker = worker
        self._bounds = bounds
        self._fetches = fetches
        self._send_lock = threading.Lock()
        self._calls: dict[int, _Call] = {}
        self._lock = threading.Lock()
        self._send(front.frame(hello))
        threading.Thread(target=self._read, name=name, daemon=True).start()

    def _send(self, data: bytes) -> None:
        with self._send_lock:
            self._conn.sendall(data)

    def _read(self) -> None:
        while True:
            try:
                body = front.read_body(self._conn)
            except OSError:
                body = None
            if body is None:
                self._cancel_all()
                return
            try:
                self._answer(json.loads(body[1:]))
            except OSError:
                self._cancel_all()  # a reply it cannot be sent: the sidecar has gone
                return

    def _answer(self, message: dict) -> None:
        """Act on one message the sidecar sent."""
        op = message["op"]
        if op == "call":
            call = _Call(int(message["window"]))
            with self._lock:
                self._calls[message["id"]] = call
            threading.Thread(
                target=self._serve,
                args=(message, call),
                name="pgwire-sidecar-call",
                daemon=True,
            ).start()
        elif op == "credit":
            with self._lock:
                call = self._calls.get(message["id"])
            if call is not None:
                for _ in range(int(message["n"])):
                    call.credits.release()
        elif op == "cancel":
            self._cancel(message["id"])
        elif op == "bounds":
            self._give_bounds(message["id"])
        elif op == "ping":
            self._send(front.frame({"op": "pong", "id": message["id"]}))
        else:
            raise ValueError(f"the pgwire sidecar sent an unknown message {op!r}")

    def _give_bounds(self, call_id: int) -> None:
        """The operator's bounds on the sidecar's DuckDB as they are now, which it asks for
        before each statement (sidecar.py); the settings' failure is the statement's error."""
        try:
            bounds = self._bounds()
        except Exception as exc:  # noqa: BLE001 -- sent to the sidecar, whose statement fails
            self._failed(call_id, exc)
            return
        self._send(front.frame({"op": "end", "id": call_id, "bounds": bounds}))

    def _cancel(self, call_id: int) -> None:
        with self._lock:
            call = self._calls.get(call_id)
        if call is not None:
            call.cancelled = True
            call.credits.release()  # a call waiting for a credit wakes to find itself cancelled

    def _cancel_all(self) -> None:
        with self._lock:
            ids = list(self._calls)
        for call_id in ids:
            self._cancel(call_id)

    def _send_rows(self, call: _Call, call_id: int, ipc: bytes) -> bool:
        """Send one batch of the call's rows once the sidecar gives a credit; False when the
        call was cancelled meanwhile."""
        call.credits.acquire()
        if call.cancelled:
            return False
        self._send(front.rows_frame(call_id, ipc))
        return True

    def _serve(self, message: dict, call: _Call) -> None:
        call_id = message["id"]
        batches: Generator[bytes, None, None] | None = None
        try:
            # REQ-2267 (amended 2026-12-07): an attached built-in read's answer, kept for its
            # table's cache_ttl, is sent again without a call to the code (codesource.fetch_cache).
            kept = self._fetches.plan(message)
            held = self._fetches.get(kept) if kept is not None else None
            if held is not None:
                for ipc in held:
                    if not self._send_rows(call, call_id, ipc):
                        return
                self._send(front.frame({"op": "end", "id": call_id}))
                return
            answer: list[bytes] = []
            batches = self._worker().batches(
                message["export"],
                message["kind"],
                [_argument(a) for a in message["args"]],
                message["names"],
                schema=message["schema"],
                takes=message.get("takes"),
                context=decode(message["context"]) if "context" in message else None,
            )
            for ipc in batches:
                if not self._send_rows(call, call_id, ipc):
                    return
                answer.append(ipc)
            if not call.cancelled:
                if kept is not None:
                    self._fetches.put(kept, answer)  # before its end: the next read finds it
                self._send(front.frame({"op": "end", "id": call_id}))
        except Exception as exc:  # noqa: BLE001 -- the call's failure, sent to the sidecar's client
            if not call.cancelled:
                self._failed(call_id, exc)
        finally:
            if batches is not None:
                batches.close()  # a call left before its end is cancelled in the worker
            with self._lock:
                self._calls.pop(call_id, None)

    def _failed(self, call_id: int, exc: Exception) -> None:
        try:
            self._send(
                front.frame(
                    {
                        "op": "error",
                        "id": call_id,
                        "message": str(exc),
                        "stack": "".join(traceback.format_exception(exc)),
                    }
                )
            )
        except OSError:
            return  # the sidecar has gone: there is no one left to tell

    def close(self) -> None:
        # On Linux, close() while another thread is blocked on recv() does not
        # deliver EOF to the peer: the kernel keeps the socket alive for the
        # blocked syscall.  shutdown(SHUT_RDWR) tears down the connection
        # immediately regardless of blocking threads, so the sidecar sees EOF
        # and calls os._exit(3) as designed.
        try:
            self._conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # already closed or not connected
        self._conn.close()


def _argument(value: Any) -> Any:
    """A wire argument as the pool's worker takes it: an absent one as :data:`ABSENT`."""
    if value == {"$absent": True}:
        return ABSENT
    return decode(value)


class Sidecar:
    """One dev-mode source's sidecar: started, health-checked and stopped. ``worker`` gives the
    source's worker from the pool, at each call; ``names`` are its name tables."""

    def __init__(
        self,
        *,
        org_id: str,
        env: str,
        source_id: str,
        source_type: str,
        content_hash: str,
        reads_with: str,
        names: dict,
        worker: Callable[[], Worker],
        ports: PortPair,
        bounds: dict[str, int],
        spill_dir: Path,
    ) -> None:
        self.source_id = source_id
        self.content_hash = content_hash
        self.reads_with = reads_with
        self._fetches = FetchCache(org_id, env, source_id, source_type, content_hash, reads_with)
        self._names = names
        self._worker = worker
        self._ports = ports
        self._bounds = bounds
        self._spill_dir = spill_dir
        self._process: subprocess.Popen | None = None
        self._bridges: list[_Bridge] = []
        self._stderr: collections.deque[str] = collections.deque(maxlen=_STDERR_LINES)
        self._stderr_thread: threading.Thread | None = None
        self._listening = threading.Event()
        #: One stop at a time: the next start of the source's sidecar may end one being let go.
        self._stopping = threading.Lock()

    @property
    def ports(self) -> PortPair:
        return self._ports

    @property
    def endpoint(self) -> Endpoint:
        return Endpoint(
            self._ports.pgwire_host, self._ports.pgwire_port, engine_visible_host(self._ports)
        )

    def serves(self, prepared: Prepared) -> bool:
        """Whether it serves ``prepared``: its code, reading with what that code reads with now."""
        return (self.content_hash, self.reads_with) == (prepared.content_hash, prepared.reads_with)

    def command(self, connections: str) -> list[str]:
        return [
            sys.executable,
            str(PROGRAM),
            str(self._ports.pgwire_port),
            self._ports.pgwire_host,
            str(self._spill_dir),
            json.dumps(self._bounds),
            connections,
        ]

    def environment(self) -> dict[str, str]:
        """This process's environment with the roots of the provisa and buenavista it imports
        first on PYTHONPATH. The sidecar runs as a program, so its path is its own directory, then
        PYTHONPATH, then site-packages: on a node image whose site-packages buenavista was the
        previous release's, it imported that one while the app imported the pushed /app/buenavista,
        and failed on a module 518 deleted (cloud-dev, 2026-12-18). With these roots first it
        imports what the app imports, wherever the app runs from."""
        spec = importlib.util.find_spec("buenavista")
        if spec is None or spec.origin is None:
            raise ServerLifecycleError("this Provisa has no buenavista for its pgwire sidecar")
        roots = [str(Path(front.__file__).parents[2]), str(Path(spec.origin).parents[1])]
        given = os.environ.get("PYTHONPATH")
        return {**os.environ, "PYTHONPATH": os.pathsep.join([*roots, *([given] if given else [])])}

    def start(self, timeout: float = SERVER_READY_SECONDS) -> None:
        """Launch the sidecar and wait until it listens; :class:`ServerExited` naming what it
        said when it ends first, :class:`ServerLifecycleError` when it does not listen in time."""
        import socket

        if self._process is not None:
            raise ServerLifecycleError(
                f"the pgwire sidecar of {self.source_id!r} on port {self._ports.pgwire_port} "
                "is already running"
            )
        self._listening.clear()
        self._stderr.clear()
        pairs = [socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM) for _ in range(CONNECTIONS)]
        theirs = [t.fileno() for _, t in pairs]
        try:
            self._process = subprocess.Popen(  # noqa: S603  # nosec B603 - Provisa's own program
                self.command(f"fd:{','.join(map(str, theirs))}"),
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                pass_fds=tuple(theirs),
                env=self.environment(),
            )
        finally:
            for _, t in pairs:
                t.close()
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr, name=f"pgwire-sidecar-stderr-{self.source_id}", daemon=True
        )
        self._stderr_thread.start()
        self._bridges = []
        try:
            self._introduce([mine for mine, _ in pairs])
        except BrokenPipeError:
            # Run 49377761996: the sidecar ended before it was told its names or said hello to;
            # a write to it fails only because it has gone, so that is its exit, named by what it
            # said.
            for mine, _ in pairs[len(self._bridges) :]:
                mine.close()  # no bridge holds it: stop() closes the bridges' own
            self._exited_at_start()
        until = time.monotonic() + timeout
        # Listening is its own word that it bound its port: a connection to the port alone could
        # be answered by whatever else holds it.
        while not (self._listening.is_set() and self.health()):
            if self._process.poll() is not None:
                self._exited_at_start()
            if time.monotonic() >= until:
                self.stop()
                raise ServerLifecycleError(
                    f"the pgwire sidecar of {self.source_id!r} did not listen on port "
                    f"{self._ports.pgwire_port} within {timeout:g}s"
                )
            time.sleep(_READY_POLL_S)

    def _introduce(self, conns: list[socket.socket]) -> None:
        """Tell the started sidecar its names on its stdin, and say hello on each of its
        connections, each then read by its bridge."""
        assert self._process is not None and self._process.stdin is not None
        self._process.stdin.write(json.dumps(self._names))
        self._process.stdin.close()
        hello = {
            "op": "hello",
            "protocol": PROTOCOL,
            "code_hash": self.content_hash,
            "exports": sorted(self._names),
        }
        for i, mine in enumerate(conns):
            self._bridges.append(
                _Bridge(
                    mine,
                    self._worker,
                    hello,
                    f"pgwire-sidecar-{self.source_id}-{i}",
                    lambda: _bounds(),  # the operator's, read at each call
                    self._fetches,
                )
            )

    def _exited_at_start(self) -> NoReturn:
        """Raise :class:`ServerExited` for a sidecar whose connections closed during its start,
        once its process has exited; :class:`ServerLifecycleError` when it has not, as it then
        closed them without ending."""
        assert self._process is not None
        try:
            code = self._process.wait(timeout=SERVER_STOP_SECONDS)
        except subprocess.TimeoutExpired:
            self.stop()
            raise ServerLifecycleError(
                f"the pgwire sidecar of {self.source_id!r} closed its connections during its "
                f"start and was still running {SERVER_STOP_SECONDS}s later"
            ) from None
        said = self._said()
        self.stop()
        raise ServerExited(self.source_id, code, said)

    def alive(self) -> bool:
        process = self._process  # read once: another thread may be stopping it
        return process is not None and process.poll() is None

    def serving(self) -> bool:
        """Whether it runs and has said it listens: False too while it is being started again."""
        return self._listening.is_set() and self.alive()

    def restart(self) -> None:
        """Start it again, where it was, after it ended on its own."""
        process = self._process
        if process is not None:  # None: an earlier start of it again failed, and was reported
            log.warning(
                "the pgwire sidecar of %r ended on its own with code %s and is started again; "
                "it last said:\n%s",
                self.source_id,
                process.poll(),
                self._said(),
            )
        self.stop()
        self.start()

    def health(self) -> bool:
        """Whether the started sidecar is running and accepting connections."""
        if self._process is None:
            raise ServerLifecycleError("the pgwire sidecar was health-checked before its start")
        return self.alive() and _tcp_health(self._ports.pgwire_host, self._ports.pgwire_port)

    def stop(self) -> None:
        """End the sidecar and wait until its port is free (a no-op when it is not running)."""
        with self._stopping:
            self._stop()

    def _stop(self) -> None:
        process = self._process
        if process is None:
            return
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=SERVER_STOP_SECONDS)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=SERVER_STOP_SECONDS)
        for bridge in self._bridges:
            bridge.close()
        self._bridges = []
        self._process = None
        if not self._listening.is_set():
            return  # it never bound its port: whatever holds the port is not the sidecar
        deadline = time.monotonic() + SERVER_STOP_SECONDS
        while not _port_is_free(self._ports.pgwire_port):
            if time.monotonic() >= deadline:
                raise ServerLifecycleError(
                    f"the pgwire sidecar's port {self._ports.pgwire_port} is still bound "
                    f"{SERVER_STOP_SECONDS}s after it ended"
                )
            time.sleep(0.1)

    def _drain_stderr(self) -> None:
        process = self._process
        assert process is not None and process.stderr is not None
        for line in process.stderr:
            if line.startswith(LISTENING):
                self._listening.set()
            self._stderr.append(line.rstrip("\n"))

    def _said(self) -> str:
        if self._stderr_thread is not None:
            self._stderr_thread.join(timeout=2)  # what it wrote before it exited
        return "\n".join(self._stderr)


# -- the process's sidecars -------------------------------------------------------------------


#: Whose sidecar: (org, environment, source). Two environments of an org may hold a source of one id
#: at different addresses (REQ-1529), so each has a sidecar, and a port, of its own.
_Key = tuple[str, str, str]
_sidecars: dict[_Key, Sidecar] = {}
#: Those let go (:func:`_let_go`) and not yet stopped, each still bound to its source's port.
_ending: dict[_Key, Sidecar] = {}
_lock = threading.Lock()
_atexit_registered = False
#: What is told, with (org, source), that a source's sidecar stops for good, the environment it
#: served bound: each engine's catalog of it is dropped (:func:`on_stop`). By key, so a schema build that names its listener
#: again replaces it.
_listeners: dict[str, Callable[[str, str], None]] = {}


def _bounds() -> dict[str, int]:
    from provisa.codesource.worker import duckdb_bounds

    return duckdb_bounds()


def _key_of(org_id: str, source_id: str) -> _Key:
    """The key of ``org_id``'s source in the environment bound now, by which the app's state, and so
    the source's code and tables, are read too."""
    from provisa.core.request_context import active_env

    return (org_id, active_env(), source_id)


def _spill_dir(org_id: str, env: str, source_id: str) -> Path:
    from provisa.core.org_files import node_path

    return node_path("code-sidecar", env, source_id, org_id=org_id)


def ensure_sidecar(prepared: Prepared, source_type: str) -> Endpoint:
    """The dev-mode source's sidecar (a ``source_type`` source) in the bound environment, started
    once -- again when it has ended or the source's code or credential has changed -- and listening;
    where it listens. A built source is refused: its host is its PostgreSQL face."""
    if prepared.remote is not None:
        raise ValueError(
            f"source {prepared.source_id!r} is built: its host serves PostgreSQL itself"
        )
    key = _key_of(prepared.org_id, prepared.source_id)
    with _lock:
        held = _sidecars.get(key)
        if held is not None and held.alive() and held.serves(prepared):
            return held.endpoint
        if held is not None:
            held.stop()
            del _sidecars[key]
        ending = _ending.pop(key, None)
        if ending is not None:
            ending.stop()  # its port is the new one's
        ports = process_ports().allocate(("code-sidecar", *key))
        sidecar = Sidecar(
            org_id=prepared.org_id,
            env=key[1],
            source_id=prepared.source_id,
            source_type=source_type,
            content_hash=prepared.content_hash,
            reads_with=prepared.reads_with,
            names=name_tables(prepared.manifest),
            worker=prepared.worker,
            ports=ports,
            bounds=_bounds(),
            spill_dir=_spill_dir(*key),
        )
        sidecar.start()
        _sidecars[key] = sidecar
        _reap_on_exit()
        return sidecar.endpoint


def ended(org_id: str) -> frozenset[str]:
    """The sources of ``org_id``'s bound environment whose sidecar ended on its own and does not
    serve again yet. One stopped for good is not among them. Takes no lock: a statement asks this
    before it runs, and another source's sidecar may be starting under :data:`_lock`."""
    from provisa.core.request_context import active_env

    asked = (org_id, active_env())
    return frozenset(
        source_id
        for (org, env, source_id), held in list(_sidecars.items())
        if (org, env) == asked and not held.serving()
    )


def restart_ended(org_id: str, source_id: str) -> None:
    """Start the source's sidecar again when it ended on its own, and return once it listens: the
    same code on the same port, so each engine's catalog of it stands. Nothing is done for one
    that another statement has started meanwhile, or that was stopped for good. Raises what its
    start does."""
    with _lock:
        held = _sidecars.get(_key_of(org_id, source_id))
        if held is not None and not held.serving():
            held.restart()


def on_stop(key: str, listener: Callable[[str, str], None]) -> None:
    """``listener(org_id, source_id)`` is called as a source's sidecar stops for good: its
    source forgotten, or its code changed (:func:`retire_changed`), with the environment it served
    bound. ``key`` names the listener: a second one under it replaces the first."""
    with _lock:
        _listeners[key] = listener


def _let_go(key: _Key, other_than: Prepared | None) -> bool:
    """Stop the sidecar under ``key`` for good, unless it serves ``other_than``
    (:meth:`Sidecar.serves`); whether one was stopped. The engines' catalogs of it go first
    (:func:`_stopped`), so it ends with no statement reading through it."""
    with _lock:
        held = _sidecars.get(key)
        if held is None or (other_than is not None and held.serves(other_than)):
            return False
        del _sidecars[key]
        _ending[key] = held
    try:
        _stopped([key])
    finally:
        with _lock:
            if _ending.get(key) is held:
                del _ending[key]
        held.stop()
    return True


def _stopped(keys: list[_Key]) -> None:
    """Tell every listener each (org, source) whose sidecar stops for good, its environment bound.
    Outside :data:`_lock`: a listener drops an engine's catalog, which takes the engine's own
    locks."""
    from provisa.core.request_context import serving

    with _lock:
        listeners = list(_listeners.values())
    for org_id, env, source_id in keys:
        with serving(org_id, env):
            for listener in listeners:
                listener(org_id, source_id)


def retire_changed(prepared: Prepared) -> bool:
    """Stop the source's sidecar when it serves other code than ``prepared``'s, or reads with
    another credential, and tell the listeners (the engines' catalogs of it go): the schema build,
    before it names the new code to
    the engines. Whether one was stopped. The next :func:`ensure_sidecar` starts the new code's on
    the same port."""
    return _let_go(_key_of(prepared.org_id, prepared.source_id), prepared)


def stop_sidecar(org_id: str, source_id: str) -> None:
    """Stop the sidecar of ``org_id``'s source ``source_id`` in the bound environment: it was edited
    or deleted there. The listeners are told when one is stopped."""
    _let_go(_key_of(org_id, source_id), None)


def stop_environment(org_id: str, env: str) -> None:
    """Stop every sidecar of ``org_id``'s environment ``env``: it is retired. An engine that
    cannot be reached to drop its catalog of one is logged by name, and the others are stopped."""
    with _lock:
        keys = [key for key in _sidecars if key[:2] == (org_id, env)]
    for key in keys:
        try:
            _let_go(key, None)
        except Exception:  # noqa: BLE001 -- REQ-1542: the environment's schemas are dropped by now,
            # so its retirement goes on to its end, whatever an engine answers: half retired, it
            # would keep a registry row over no schemas. No statement reads what the engine kept,
            # and one of an environment made again by this name attaches anew.
            log.exception(
                "org %r, environment %r: the engine's catalog of code source %r was not dropped",
                *key,
            )


def stop_all_sidecars() -> None:
    """Stop every sidecar this process started (shutdown)."""
    with _lock:
        ending = [*_sidecars.values(), *_ending.values()]
        _sidecars.clear()
        _ending.clear()
    for sidecar in ending:
        sidecar.stop()


def _reap_on_exit() -> None:
    """This interpreter's exit stops its sidecars, however it exits short of a kill; a killed one's
    sidecars end when their connections close (sidecar.py). Under :data:`_lock`."""
    global _atexit_registered
    if _atexit_registered:
        return
    import atexit

    atexit.register(stop_all_sidecars)
    _atexit_registered = True


def _engine_endpoint(prepared: Prepared, source_type: str) -> tuple[str, int]:
    """The (host, port) an engine's catalog dials for the source's sidecar (codehost_connectors)."""
    endpoint = ensure_sidecar(prepared, source_type)
    return endpoint.engine_host, endpoint.port


def _register_engine_endpoint() -> None:
    from provisa.federation import codehost_connectors

    codehost_connectors.register_sidecar(_engine_endpoint, ended, restart_ended)


_register_engine_endpoint()


__all__ = [
    "Endpoint",
    "Sidecar",
    "ended",
    "ensure_sidecar",
    "on_stop",
    "restart_ended",
    "retire_changed",
    "stop_all_sidecars",
    "stop_environment",
    "stop_sidecar",
]
