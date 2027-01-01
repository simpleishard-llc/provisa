# Copyright (c) 2026 Kenneth Stott
# Canary: 928a2077-86da-44df-8dd2-9a4f7ddaeb94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The worker a code source's calls run in, whatever its language (REQ-1984, REQ-1993).

One long-running process per code source per Provisa process, keyed by the source and the content
hash of its installed code (:class:`WorkerPool`). The process runs the language's host program
(Node's ``provisa/node/host.mjs``, Python's ``host.py``), which imports the code and serves calls
over :data:`CONNECTIONS` Unix domain socket pairs Provisa makes and the host inherits already
connected (REQ-2323: no socket file anywhere). A socket, not the process's output, so nothing the code prints reaches
the protocol; what it prints to stderr is kept (the last lines) to name a crash.

A CONNECTION PER CONCURRENT CALL. Each call leases one of the worker's connections for its whole
run, and a call that finds every one leased waits for one (REQ-2100).

CREDIT. A call's host sends at most :data:`_QUEUED` rows frames (the call's ``window``) ahead of
the call's thread: each frame the thread takes gives one back (``credit``). So the function is
pulled at most a window of frames, and the one it is building, ahead of its reader, whatever the
sockets between them buffer, and a slow reader holds back its own function and no other call.

A frame is a 4-byte big-endian length, then that many bytes: a kind byte and its body. ``J`` is
a control message, UTF-8 JSON. ``A`` is rows: the call's id (8 bytes, big-endian) and an Arrow IPC
stream of them, built against the schema the call gave (:mod:`provisa.codesource.arrow_rows`).
Arrow is the only form rows take (REQ-2098). In a JSON message a timestamp travels as
``{"$date": iso}``, an integer outside JSON's exact range as ``{"$bigint": digits}``, a decimal as
``{"$decimal": digits}``, a calendar date with no time as ``{"$day": iso}``. An argument the read
does not give is ``{"$absent": true}`` (:data:`ABSENT`), and ``names`` are the parameters' names in
the order ``args`` gives them, for a host whose language passes arguments by name.

    Provisa -> host  {op: "call", id, export, kind: "table"|"command"|"stream"|"columns", args, names,
                      schema,  -- the rows' Arrow schema, base64 IPC; null for a single value
                      traceparent,  -- the request's trace (W3C), or null (REQ-2106)
                      window,  -- how many rows frames the host may send before a credit
                      takes, context}  -- a @table or @stream function's: what it takes, its
                                          inputs (made of args) and its read context, in order
                     {op: "credit", id, n}  -- the call's thread took n of its rows frames
                     {op: "call", id, export, kind: "table", calls: [{args, names}, ...], schema,
                      traceparent}  -- REQ-2099: a table called once per argument set, in
                                       order, in the host, its rows sent under the one call id
                     {op: "cancel", id}      {op: "ping", id}
                     {op: "call", id, export: "preflight", kind: "preflight", source, ctx, inputs,
                      whole, traceparent}  -- REQ-2133: a view's or a table's preflight check, its
                                              text, its ctx's fields and its inputs' names
                     rows (an Arrow frame)   {op: "drained", id, input}  -- a preflight's pull
                                                                           answered
    host -> Provisa  {op: "hello", protocol, code_hash, exports}
                     {op: "pull", id, input}  -- a preflight asks for the next batch of an input
                     rows (an Arrow frame)   {op: "value", id, value}
                     {op: "end", id, cpu_ms}  {op: "error", id, message, stack}  {op: "pong", id}
                     {op: "warning", id, code, params, message}  -- REQ-2267: before the end,
                                       a warning the call's answer carries (statement_warnings)
    Provisa -> host  {op: "refused", message}, in place of any call, before the socket closes

REQ-2106: every call is a stage of its request (otel_compat.stage, REQ-1910) -- its function,
kind, argument count (never a value), rows, batches, duration, the worker's CPU (the host's
``cpu_ms``), local or remote, and the code's hash -- and the request's traceparent goes with it,
so the code's own tracing joins the request's trace. While a call runs, Provisa's services
(provisa/codesource/services.py) answer the worker's requests naming it (``X-Provisa-Call``) in
the request's scope: their stages report to the same request.

The hello names the protocol the host speaks (:data:`PROTOCOL`) and the content hash of the code
it runs (``PROVISA_CODE_HASH`` in its environment: the worker gives it, an image built for a
remote host carries it). A host that speaks another protocol, or runs other code than the source
registered, is refused by name (REQ-2098).

A PREFLIGHT (REQ-2133) is the one call whose rows go to the host. The check reads an input only
as it iterates it: each ``pull`` is answered with one Arrow frame of that input's rows (the call's
id and an IPC stream, as rows travel the other way) or ``drained`` when it has ended. Its answer
is a ``value``: the verdict (``decision``, ``reason``) or what the check raised (``raised``,
``message``), and the warnings its ``ctx`` took. Python's host serves it; a host with no
preflight answers the call with an error.

A call blocks its request's thread, as every driver call does (REQ-1882), and is cancelled through
the request's deadline (:func:`provisa.core.request_deadline.cancel_on_deadline`): the host is
told to stop the call, and the waiting thread is released at once. A crash fails every call in
flight, naming the source and the export; the next call starts a new process.

A pool that lets a worker go (its source edited, deleted or pinned; the idle sweep) retires it
(:meth:`Worker.retire`): the calls it is serving finish on it, and a call made on it afterwards, by a
caller handed it before, runs on the worker that replaced it. Only a shutdown stops a worker under
its calls.
"""

# Requirements: REQ-1984, REQ-1993, REQ-1882, REQ-2104, REQ-2267
from __future__ import annotations

import collections
import contextlib
import functools
import inspect
import itertools
import json
import os
import queue
import socket
import struct
import subprocess  # nosec B404 - argv-list invocation only, never shell=True
import threading
import time
from collections.abc import Callable, Generator, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from provisa.core import request_deadline
from provisa.audit.context import Reader, bound_reader
from provisa.core.request_context import current_acting_role
from provisa.otel_compat import CarriedScope, carried_scope, current_traceparent, get_tracer, stage

if TYPE_CHECKING:
    from provisa.codesource.services import ServiceGrant

#: The protocol the hosts speak; a host built for another one is refused by name (REQ-2098).
PROTOCOL = 5

#: REQ-2100: how many connections a worker has, each serving one call at a time.
CONNECTIONS = 8
#: The variable Node's and Bun's thread pools take their size from. A host on its inherited
#: descriptors holds a pool thread per read and per write while it waits, so its pool has two per
#: connection beside the runtime's own four. Bun sizes its pool once, as it starts, and otherwise from the
#: cores it has: with fewer threads than connections, a call on a connection no thread is reading
#: is never heard. So the host's environment says it, from the start.
THREADPOOL_ENV = "UV_THREADPOOL_SIZE"
_THREADPOOL = 4 + 2 * CONNECTIONS
#: How many of a call's frames its connection holds for the call's thread before it stops reading.
_QUEUED = 4
#: How often a reader waiting on a full queue looks whether its lane is being shut.
_DELIVER_POLL_S = 0.1


def duckdb_bounds() -> dict[str, int]:
    """REQ-2100: the operator's bounds on a code source's DuckDB -- its memory, threads and spill
    cap -- as a code host is given them, with pairing and with every call."""
    from provisa.core import settings_registry

    return {
        "memory_mb": int(settings_registry.value("codesource.duckdb_memory_mb")),
        "threads": int(settings_registry.value("codesource.duckdb_threads")),
        "spill_cap_mb": int(settings_registry.value("codesource.duckdb_spill_cap_mb")),
    }


#: The variable a host reads the content hash of its code from, which its hello names.
CODE_HASH_ENV = "PROVISA_CODE_HASH"
#: REQ-2267: the variable a host reads its generated items' handlers from (manifest.py).
DISCOVERED_ENV = "PROVISA_DISCOVERED"

#: How long a started host has to connect and say hello.
START_TIMEOUT_S = 30.0

#: REQ-2098: a remote host that failed is dialled again after this, doubling to the most.
_REMOTE_BACKOFF_S = 1.0
_REMOTE_BACKOFF_MAX_S = 60.0

#: How many of the host's last stderr lines a crash names.
STDERR_LINES = 40

_tracer = get_tracer(__name__)

#: REQ-2106: the call a worker's services request names, by its worker's services token and the
#: call's id: the request's tracing scope, which the services' stages report into.
_scopes: dict[tuple[str, int], CarriedScope] = {}
#: REQ-2133: the role the request a call serves acts as, beside its scope: the dq service answers
#: what the meta domain shows that role.
_roles: dict[tuple[str, int], str | None] = {}
#: REQ-2133: what a preflight call checks and the products of its view, beside its scope: the
#: services answer the call's requests for that view, under its worker's one grant.
_preflights: dict[tuple[str, int], tuple[str, tuple[str, ...]]] = {}
#: REQ-203: who that request reads as, beside its role: the person, or the system reader of work no
#: person asked for.
_readers: dict[tuple[str, int], Reader | None] = {}
_scopes_lock = threading.Lock()


def call_scope(token: str, call_id: int) -> CarriedScope | None:
    """The tracing scope of the call ``call_id`` of the worker holding ``token``, while it runs."""
    with _scopes_lock:
        return _scopes.get((token, call_id))


def call_role(token: str, call_id: int) -> str | None:
    """The role the request served by call ``call_id`` of the worker holding ``token`` acts as,
    while the call runs; None when it names none or is not running."""
    with _scopes_lock:
        return _roles.get((token, call_id))


def call_reader(token: str, call_id: int) -> Reader | None:
    """Who the request served by call ``call_id`` of the worker holding ``token`` reads as, while
    the call runs; None when it names nobody or is not running."""
    with _scopes_lock:
        return _readers.get((token, call_id))


def call_preflight(token: str, call_id: int) -> tuple[str, tuple[str, ...]] | None:
    """What the preflight call ``call_id`` of the worker holding ``token`` checks (its subject) and
    its view's products, while it runs; None for any other call."""
    with _scopes_lock:
        return _preflights.get((token, call_id))


_HEAD = struct.Struct(">I")
_ID = struct.Struct(">Q")
JSON_FRAME = b"J"
ARROW_FRAME = b"A"
_EXACT = 2**53 - 1


#: REQ-2226: how a local host's calls read their table arguments.
TableReads = Literal["pgwire", "flight"]


@dataclass(frozen=True)
class HostCommand:
    """How a language starts its host for one source. ``argv`` is given the socket's address,
    which the host reads as its first argument: ``fd:N,M,...``, its connections, already connected
    and inherited as those descriptors. REQ-2323: no socket file is written anywhere, on any
    platform (the Linux sandbox refuses the host any new socket but TCP, and a socket path in an
    org's folder is past macOS's 104-byte limit). The process gets exactly ``env``, in ``cwd``, and with
    ``services`` the address of Provisa's services to code, under a token issued as the process
    starts and revoked when it stops (REQ-2104)."""

    argv: Callable[[str], Sequence[str]]
    env: dict[str, str]
    cwd: Path
    services: "ServiceGrant | None" = None
    #: REQ-2267: each item the code's @discover generated, by name, with the handler serving it
    #: (manifest.discovered_handlers); empty for code with no @discover.
    discovered: dict[str, str] = field(default_factory=dict)
    #: REQ-2226: how its calls' table arguments reach it -- over the call's minted Flight listener
    #: (Python, whose host carries pyarrow's Flight client) or the minted-token pgwire listener --
    #: and so which ports its sandbox opens (provisa/codesource/sandbox.py). pgwire, the default,
    #: is what a host given no sandbox's word reads over: REQ-2226 keeps TypeScript on it.
    table_reads: TableReads = "pgwire"
    #: REQ-2267: what the host reads on its standard input before it says it is ready; None: nothing.
    stdin: str | None = None
    #: REQ-2486: a built-in whose reads Provisa's query compiler writes (a Trino source's): given a
    #: table's name and its read context, the read context the host is given. None: as it is.
    reads: Callable[[str, dict | None], dict] | None = None

    def argv_for(self, address: str) -> list[str]:
        return list(self.argv(address))


class WorkerFailed(Exception):
    """The worker could not serve the call: it did not start, or it ended while serving it."""

    def __init__(self, source_id: str, message: str, *, export: str | None = None) -> None:
        where = f"source {source_id!r}" + (f", export {export!r}" if export else "")
        super().__init__(f"{where}: {message}")
        self.source_id = source_id
        self.export = export


class OnStartFailed(WorkerFailed):
    """REQ-2221: the host's @on-start function failed, or could not be given its setup values."""


class CodeFailed(Exception):
    """The source's own code raised: its message and stack, named by the source and export."""

    def __init__(self, source_id: str, export: str, message: str, stack: str) -> None:
        super().__init__(f"source {source_id!r}, export {export!r}: {message}")
        self.source_id = source_id
        self.export = export
        self.said = message
        self.stack = stack


# -- values on the wire -----------------------------------------------------------------------------


class _Absent:
    """An argument the read does not give: the function's own default applies."""

    def __repr__(self) -> str:
        return "ABSENT"


#: An optional parameter the read gives no value for: sent as absent, so the function's own
#: default applies (JavaScript's ``undefined``; Python's keyword left out), never as null.
ABSENT = _Absent()


def encode(value: Any) -> Any:
    """``value`` as the wire carries it."""
    if value is ABSENT:
        return {"$absent": True}
    if isinstance(value, bool) or value is None or isinstance(value, (str, float)):
        return value
    if isinstance(value, int):
        return value if -_EXACT <= value <= _EXACT else {"$bigint": str(value)}
    if isinstance(value, Decimal):
        return {"$decimal": str(value)}
    if isinstance(value, datetime):
        return {"$date": value.isoformat()}
    if isinstance(value, date):
        return {"$day": value.isoformat()}
    if isinstance(value, dict):
        return {str(k): encode(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [encode(v) for v in value]
    raise TypeError(f"{type(value).__name__} has no form on the code-source wire")


def decode(value: Any) -> Any:
    """A wire value as Python's: a timestamp as an aware ``datetime``, a big integer as ``int``, a
    decimal as ``Decimal``."""
    if isinstance(value, list):
        return [decode(v) for v in value]
    if isinstance(value, dict):
        if len(value) == 1:
            if "$date" in value:
                return datetime.fromisoformat(value["$date"].replace("Z", "+00:00"))
            if "$day" in value:
                return date.fromisoformat(value["$day"])
            if "$bigint" in value:
                return int(value["$bigint"])
            if "$decimal" in value:
                return Decimal(value["$decimal"])
        return {k: decode(v) for k, v in value.items()}
    return value


def _frame(message: dict) -> bytes:
    body = JSON_FRAME + json.dumps(message, separators=(",", ":")).encode()
    return _HEAD.pack(len(body)) + body


def _read_exact(conn: socket.socket, size: int) -> bytes | None:
    chunks, left = [], size
    while left:
        chunk = conn.recv(min(left, 1 << 20))
        if not chunk:
            return None
        chunks.append(chunk)
        left -= len(chunk)
    return b"".join(chunks)


def _read_frame(conn: socket.socket) -> dict | None:
    """The next message: a control message as sent, rows as ``{op: "rows", id, arrow}``."""
    head = _read_exact(conn, _HEAD.size)
    if head is None:
        return None
    body = _read_exact(conn, _HEAD.unpack(head)[0])
    if body is None:
        return None
    kind, rest = body[:1], body[1:]
    if kind == ARROW_FRAME:
        return {"op": "rows", "id": _ID.unpack(rest[: _ID.size])[0], "arrow": rest[_ID.size :]}
    if kind != JSON_FRAME:
        raise ValueError(f"a frame of unknown kind {kind!r}")
    return json.loads(rest)


def refusal(hello: dict, content_hash: str) -> str | None:
    """Why a host's hello is refused, or None: another protocol, or other code than the source
    registered (REQ-2098)."""
    spoken = hello.get("protocol")
    if spoken != PROTOCOL:
        return (
            f"its host speaks protocol {spoken}, and this Provisa speaks {PROTOCOL}: "
            "run a host built for this Provisa version"
        )
    held = hello.get("code_hash")
    if held != content_hash:
        return f"its host runs code {held}, not the {content_hash} the source registered"
    return None


# -- one worker -------------------------------------------------------------------------------------


class _Cancelled:
    """Put on a call's queue when its deadline cancels it: the waiting thread is released."""

    def __init__(self, call_id: int) -> None:
        self.call_id = call_id


class _Ended:
    """Put on every call's queue when the worker ends."""

    def __init__(self, message: str) -> None:
        self.message = message


class _Lane:
    """One of a worker's connections, leased by one call at a time. What the host sends under the
    call's id waits in ``waiting`` for the call's thread, at most :data:`_QUEUED` frames; anything
    else (a call that has closed, still sending) is dropped."""

    def __init__(self, conn: socket.socket) -> None:
        self.conn = conn
        self.waiting: queue.Queue = queue.Queue(maxsize=_QUEUED)
        self._send_lock = threading.Lock()
        self._lock = threading.Lock()
        self._call_id: int | None = None
        #: Set once the lane's reader has left its socket (Worker._read): only then is it closed.
        self.read_done = threading.Event()
        #: Set once the lane is being shut: its reader takes no more of what the host sends.
        self._shutting = threading.Event()

    def send(self, message: dict) -> None:
        with self._send_lock:
            self.conn.sendall(_frame(message))

    def send_rows(self, call_id: int, ipc: bytes) -> None:
        """One Arrow frame of the call's rows, to the host (a preflight's input, REQ-2133)."""
        body = ARROW_FRAME + _ID.pack(call_id) + ipc
        with self._send_lock:
            self.conn.sendall(_HEAD.pack(len(body)) + body)

    def deliver(self, message: dict) -> None:
        """A frame the host sent: to the leasing call's thread, waiting while its queue is full."""
        with self._lock:
            current = self._call_id
        if current is None or message.get("id") != current:
            return
        while not self._shutting.is_set():
            try:
                self.waiting.put(message, timeout=_DELIVER_POLL_S)
                return
            except queue.Full:
                continue  # the call's thread has not taken its rows yet

    def force(self, item: _Cancelled | _Ended) -> None:
        """``item`` put on the queue whatever it holds: what a cancel or an end puts, which the
        call's thread takes next; the rows it displaces are not wanted any more."""
        while True:
            try:
                self.waiting.put_nowait(item)
                return
            except queue.Full:
                try:
                    self.waiting.get_nowait()
                except queue.Empty:
                    pass  # the call's thread took one meanwhile: there is room now

    def lease(self, call_id: int | None) -> None:
        """The lane's call from now (None: no call), what an earlier one left in its queue gone."""
        with self._lock:
            self._call_id = call_id
        while True:
            try:
                self.waiting.get_nowait()
            except queue.Empty:
                return

    def shut(self) -> None:
        """Shut the socket, which wakes the reader, and close it once the reader has left it. A
        closed socket's number is the next one opened: a reader still in its recv would read that
        connection's bytes (a TLS handshake fails with a bad record MAC). A reader waiting on a
        full queue gives up its frame, the lane taking no more."""
        self._shutting.set()
        try:
            self.conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # already closed by the host's exit: nothing left to shut
        self.read_done.wait()
        self.conn.close()


def _on_live_worker[**P, R](call: Callable[P, R]) -> Callable[P, R]:
    """A :class:`Worker`'s call, held from its start to its end on a worker the pool still keeps:
    the one it is made on, or the one that replaced it (:meth:`Worker.held`)."""
    # A method's own signature is kept for its callers; its first argument is the worker.
    made: Any = call
    if inspect.isgeneratorfunction(call):

        @functools.wraps(call)
        def streamed(self: Worker, *args: Any, **kwargs: Any) -> Any:
            with self.held() as worker:
                yield from made(worker, *args, **kwargs)

        wrapped: Any = streamed
    else:

        @functools.wraps(call)
        def answered(self: Worker, *args: Any, **kwargs: Any) -> Any:
            with self.held() as worker:
                return made(worker, *args, **kwargs)

        wrapped = answered
    return wrapped


class Worker:
    """One running host process and its socket."""

    def __init__(self, source_id: str, content_hash: str, command: HostCommand) -> None:
        self.source_id = source_id
        self.content_hash = content_hash
        self._command = command
        self._ids = itertools.count(1)
        #: Its connections, and those no call holds.
        self._lanes: list[_Lane] = []
        self._idle: list[_Lane] = []
        self._leases = threading.Condition()
        self._stderr: collections.deque[str] = collections.deque(maxlen=STDERR_LINES)
        self._ended: str | None = None
        self._process: subprocess.Popen | None = None
        self._stderr_thread: threading.Thread | None = None
        self._services_token: str | None = None
        self.exports: list[str] = []
        #: When a call last ended, or the pool last handed the worker out (:meth:`idle_since`).
        self._last_used = time.monotonic()
        #: The calls held on it (:meth:`held`), and whether the pool has let it go; under _leases.
        self._held = 0
        self._retired = False
        #: The worker the pool has in its place once it is retired, started when there is none:
        #: set by the pool. A worker no pool keeps is never retired.
        self.successor: Callable[[], Worker] | None = None

    # -- lifecycle ------------------------------------------------------------------------------

    def start(self, timeout: float = START_TIMEOUT_S) -> None:
        """Start the host and wait for its hello on each of its connections;
        :class:`WorkerFailed` when one does not come."""
        pairs = [socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM) for _ in range(CONNECTIONS)]
        children = [child.fileno() for _, child in pairs]
        conns = [mine for mine, _ in pairs]
        try:
            self._spawn(f"fd:{','.join(map(str, children))}", tuple(children))
        except BaseException:
            # A host that never started is a worker no pool holds: its grant is revoked and its
            # connections closed here, or nothing ever would.
            for conn in conns:
                conn.close()
            self.stop()
            raise
        finally:
            for _, child in pairs:
                child.close()
        hello: dict = {}
        for conn in conns:
            hello = self._hello(conn, timeout, conns)
        self._attach(conns, hello, f"code-worker-{self.source_id}")

    def _hello(self, conn: socket.socket, timeout: float, conns: list[socket.socket]) -> dict:
        """The host's hello on ``conn``, checked; the worker stopped, and ``conns`` closed, when it
        does not come or is refused."""

        def close() -> None:
            for each in conns:
                each.close()

        conn.settimeout(timeout)
        try:
            hello = _read_frame(conn)
        except TimeoutError:
            close()
            self.stop()
            raise WorkerFailed(
                self.source_id,
                f"its host did not say it was ready within {timeout:g}s{self._said()}",
            ) from None
        if hello is None or hello.get("op") != "hello":
            close()
            self.stop()
            raise WorkerFailed(self.source_id, f"its host ended before it was ready{self._said()}")
        refused = refusal(hello, self.content_hash)
        if refused is not None:
            try:
                conn.sendall(_frame({"op": "refused", "message": refused}))
            except OSError:
                pass  # the host has gone already: the refusal is still raised by name below
            close()
            self.stop()
            raise WorkerFailed(self.source_id, refused)
        conn.settimeout(None)
        return hello

    def _attach(self, conns: list[socket.socket], hello: dict, name: str) -> None:
        """The worker's connections, each read on a thread of its own, every one idle."""
        self._lanes = [_Lane(conn) for conn in conns]
        with self._leases:
            self._idle = list(self._lanes)
        self.exports = list(hello.get("exports") or [])
        for i, lane in enumerate(self._lanes):
            threading.Thread(
                target=self._read, args=(lane,), name=f"{name}-{i}", daemon=True
            ).start()

    def _spawn(self, address: str, pass_fds: tuple[int, ...]) -> None:
        env = {
            **self._command.env,
            CODE_HASH_ENV: self.content_hash,
            DISCOVERED_ENV: json.dumps(self._command.discovered),
        }
        env[THREADPOOL_ENV] = str(_THREADPOOL)
        if self._command.services is not None:
            from provisa.codesource import services

            self._services_token = services.issue(self._command.services)
            env[services.SERVICES_ENV] = services.address(self._services_token)
        self._process = subprocess.Popen(  # nosec B603 - the pinned runtime and Provisa's host
            self._command.argv_for(address),
            cwd=self._command.cwd,
            env=env,
            stdin=subprocess.DEVNULL if self._command.stdin is None else subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            pass_fds=pass_fds,
        )
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr, name=f"code-worker-stderr-{self.source_id}", daemon=True
        )
        self._stderr_thread.start()
        if self._command.stdin is not None:
            assert self._process.stdin is not None  # opened above as a pipe
            # A host that ended before it read all of it gives no hello, which start() refuses by
            # name with what the host said.
            with contextlib.suppress(BrokenPipeError), self._process.stdin as given:
                given.write(self._command.stdin)

    def alive(self) -> bool:
        return self._ended is None and self._process is not None and self._process.poll() is None

    def kill(self) -> None:
        """End the host process at once, waiting for nothing: its reader then ends the worker,
        and :meth:`stop` (the pool's, at the next call) cleans up after it."""
        if self._process is not None and self._process.poll() is None:
            self._process.kill()

    def touch(self) -> None:
        """The worker is in use from now: the pool has handed it to a caller."""
        self._last_used = time.monotonic()

    def idle_since(self) -> float | None:
        """When the worker was last used (``time.monotonic``), or None while a call is held on it
        or a connection is leased: a worker serving a call, or answering a ping, is not idle."""
        with self._leases:
            if self._held or len(self._idle) < len(self._lanes):
                return None
        return self._last_used

    @contextlib.contextmanager
    def held(self) -> Iterator[Worker]:
        """The worker a call runs on, not stopped until the call leaves it: this one, or, once the
        pool has retired it, the one that replaced it."""
        worker = self
        while True:
            # REQ-1905: a worker counted as held and never let go would never be stopped.
            with request_deadline.holding(worker._hold, worker._release) as held:
                if held:
                    yield worker
                    return
            assert worker.successor is not None  # the pool retires only a worker it keeps
            worker = worker.successor()

    def _hold(self) -> bool:
        with self._leases:
            if self._retired:
                return False
            self._held += 1
            return True

    def _release(self) -> None:
        with self._leases:
            self._held -= 1
            last = self._retired and not self._held
        if last:
            # On a thread of its own: a stop waits for the host to exit, which the call's answer
            # does not, and for the connections' readers, one of which may be releasing this (a
            # call left unfinished is closed wherever it is collected).
            threading.Thread(
                target=self.stop, name=f"code-worker-stop-{self.source_id}", daemon=True
            ).start()

    def retire(self) -> None:
        """The pool keeps the worker no more: stopped now when no call is held on it, else as the
        last one leaves. No later call runs on it (:meth:`held`)."""
        with self._leases:
            self._retired = True
            unused = not self._held
        if unused:
            self.stop()

    def stop(self) -> None:
        """End the host: its sockets are closed (the host exits when one closes), then the
        process."""
        self._end("the worker was stopped")
        for lane in self._lanes:
            lane.shut()
        if self._process is not None and self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()

    def _drain_stderr(self) -> None:
        process = self._process
        assert process is not None and process.stderr is not None
        for line in process.stderr:
            self._stderr.append(line.rstrip("\n"))

    def _said(self) -> str:
        if self._process is not None and self._process.poll() is not None:
            if self._stderr_thread is not None:
                self._stderr_thread.join(timeout=2)  # what it wrote before it exited
            tail = "\n".join(self._stderr)
            return f" (exit {self._process.returncode})" + (f":\n{tail}" if tail else "")
        return ""

    def _end(self, message: str) -> None:
        if self._services_token is not None:
            from provisa.codesource import services

            services.revoke(self._services_token)  # an ended worker's token reads nothing
        with self._leases:
            if self._ended is None:
                self._ended = message
            ended = self._ended
            self._leases.notify_all()  # a call waiting for a connection fails, naming the end
        for lane in self._lanes:
            lane.force(_Ended(ended))

    def _read(self, lane: _Lane) -> None:
        try:
            while (message := _read_frame(lane.conn)) is not None:
                lane.deliver(message)
        except OSError:
            pass  # the socket closed under the read: the worker has ended, said below
        finally:
            lane.read_done.set()
        if self._process is not None:
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass  # still running with its socket closed: stop() ends it
        self._end(f"its host ended{self._said()}")

    # -- calls ----------------------------------------------------------------------------------

    def _send(self, lane: _Lane, message: dict) -> None:
        if self._ended is not None:
            raise WorkerFailed(self.source_id, self._ended)
        lane.send(message)

    def _lease(self, timeout: float | None = None) -> _Lane | None:
        """A connection no call holds, waited for while every one is leased: until the request's
        deadline, or ``timeout`` (None when it passes)."""
        woken = threading.Event()

        def wake() -> None:
            woken.set()
            with self._leases:
                self._leases.notify_all()

        with request_deadline.cancel_on_deadline(wake):
            with self._leases:
                ready = self._leases.wait_for(
                    lambda: self._idle or self._ended is not None or woken.is_set(), timeout
                )
                if self._ended is not None:
                    raise WorkerFailed(self.source_id, self._ended)
                if not ready:
                    return None
                lane = None if woken.is_set() else self._idle.pop()
        if lane is None:
            # The deadline's own error is raised on the way out of cancel_on_deadline; this is
            # reached only when it did not fire (a cancel with no budget passed).
            raise WorkerFailed(self.source_id, "the call was cancelled")
        return lane

    def _open(self) -> tuple[_Lane, int]:
        if not self._lanes:
            raise WorkerFailed(self.source_id, self._ended or "the worker is not started")
        lane = self._lease()
        assert lane is not None  # no timeout: a connection, or a refusal raised
        call_id = next(self._ids)
        lane.lease(call_id)
        return lane, call_id

    def _close(self, lane: _Lane, call_id: int) -> None:
        lane.lease(None)
        with self._leases:
            self._last_used = time.monotonic()
            self._idle.append(lane)
            self._leases.notify()
        if self._services_token is not None:
            with _scopes_lock:
                _scopes.pop((self._services_token, call_id), None)
                _roles.pop((self._services_token, call_id), None)
                _readers.pop((self._services_token, call_id), None)
                _preflights.pop((self._services_token, call_id), None)

    def _cancel(self, lane: _Lane, call_id: int) -> None:
        """Tell the host to stop the call, and release the thread waiting for it. Called from the
        deadline's watchdog thread."""
        lane.force(_Cancelled(call_id))
        try:
            self._send(lane, {"op": "cancel", "id": call_id})
        except (OSError, WorkerFailed):
            pass  # the worker has ended: there is no call left to stop

    def _next(self, lane: _Lane, call_id: int, export: str) -> dict:
        with request_deadline.cancel_on_deadline(lambda: self._cancel(lane, call_id)):
            while True:
                message = lane.waiting.get()
                # What an earlier call on the connection left behind is not this call's.
                if isinstance(message, _Cancelled) and message.call_id != call_id:
                    continue
                if isinstance(message, dict) and message.get("id") != call_id:
                    continue
                if isinstance(message, dict) and message["op"] == "warning":
                    # REQ-2267: the call's answer carries it, as a built-in source's does.
                    _carry_warning(self.source_id, export, message)
                    continue
                break
        if isinstance(message, _Cancelled):
            # The deadline's own error is raised on the way out of cancel_on_deadline; this is
            # reached only when it did not fire (a cancel with no budget passed).
            raise WorkerFailed(self.source_id, "the call was cancelled", export=export)
        if isinstance(message, _Ended):
            raise WorkerFailed(self.source_id, message.message, export=export)
        if message["op"] == "error":
            raise CodeFailed(self.source_id, export, message["message"], message.get("stack", ""))
        if message["op"] == "rows":
            # Taken: the host may send one more of the call's frames.
            try:
                self._send(lane, {"op": "credit", "id": call_id, "n": 1})
            except (OSError, WorkerFailed):
                pass  # the worker has ended: the call fails on its next message, naming it
        return message

    def rows(
        self,
        export: str,
        kind: str,
        args: Sequence[Any],
        names: Sequence[str] = (),
        *,
        schema: str,
        takes: Sequence[str] | None = None,
        context: dict | None = None,
    ) -> Iterator[list[dict]]:
        """A table's or a stream's rows, batch by batch, as the host sends them against
        ``schema`` (arrow_rows.schema_text). Closing the iterator before its end cancels the
        call in the host."""
        from contextlib import closing

        from provisa.codesource.arrow_rows import rows_of

        # Closed here, not by the collector: closing rows is what cancels the call in the host.
        with closing(
            self.batches(export, kind, args, names, schema=schema, takes=takes, context=context)
        ) as batches:
            for ipc in batches:
                yield rows_of(ipc)

    @_on_live_worker
    def batches(
        self,
        export: str,
        kind: str,
        args: Sequence[Any],
        names: Sequence[str] = (),
        *,
        schema: str,
        residual: dict | None = None,
        takes: Sequence[str] | None = None,
        context: dict | None = None,
    ) -> Generator[bytes, None, None]:
        """REQ-2100: :meth:`rows`, each batch as the Arrow IPC stream the host sent. With a
        ``residual`` (a remote host's front end, provisa/codehost/front.py), the batches are the
        statement's answer over the function's rows."""
        import pyarrow as pa

        if kind not in ("table", "stream"):
            raise ValueError(f"rows() serves a table or a stream, not a {kind}")
        with stage(_tracer, "codesource.call") as span:
            self._describe(span, export, kind, args)
            lane, call_id = self._open()
            finished = False
            rows = batches = 0
            try:
                frame = self._call_frame(
                    call_id, export, kind, args, names, schema, takes=takes, context=context
                )
                if residual is not None:
                    frame["residual"] = residual
                self._send(lane, frame)
                while True:
                    message = self._next(lane, call_id, export)
                    if message["op"] == "end":
                        finished = True
                        span.set_attribute("codesource.worker_cpu_ms", message.get("cpu_ms") or 0)
                        return
                    if message["op"] == "rows":
                        ipc = message["arrow"]
                        rows += pa.ipc.open_stream(pa.py_buffer(ipc)).read_all().num_rows
                        batches += 1
                        yield ipc
            finally:
                span.set_attribute("codesource.rows", rows)
                span.set_attribute("codesource.batches", batches)
                if not finished:
                    try:
                        self._send(lane, {"op": "cancel", "id": call_id})
                    except (OSError, WorkerFailed):
                        pass  # the worker has ended: there is no call left to stop
                self._close(lane, call_id)

    def rows_each(
        self,
        export: str,
        calls: Sequence[tuple[Sequence[Any], Sequence[str]]],
        **how: Any,  # batches_each's
    ) -> Iterator[list[dict]]:
        """:meth:`batches_each`, each batch as its rows."""
        from contextlib import closing

        from provisa.codesource.arrow_rows import rows_of

        # Closed here, not by the collector: closing the batches is what cancels the call.
        with closing(self.batches_each(export, calls, **how)) as batches:
            for ipc in batches:
                yield rows_of(ipc)

    @_on_live_worker
    def batches_each(
        self,
        export: str,
        calls: Sequence[tuple[Sequence[Any], Sequence[str]]],
        *,
        schema: str,
        keyed: bool = False,
        takes: Sequence[str] | None = None,
        context: dict | None = None,
        contexts: Sequence[dict] | None = None,
    ) -> Generator[bytes, None, None]:
        """A table's rows for each of ``calls`` (its arguments and their names), in order, from
        one call to the host (REQ-2099), each batch as the Arrow IPC stream the host sent: the host
        calls the function once per argument set in-process, so a join that feeds a table many
        argument sets pays one round trip, not one per set. Closing the iterator before its end
        cancels the call in the host."""
        import pyarrow as pa

        with stage(_tracer, "codesource.call") as span:
            self._describe(span, export, "table", calls[0][0] if calls else ())
            span.set_attribute("codesource.argument_sets", len(calls))
            lane, call_id = self._open()
            finished = False
            rows = batches = 0
            try:
                frame = self._call_frame(
                    call_id, export, "table", (), (), schema, takes=takes, context=context
                )
                del frame["args"], frame["names"]
                frame["calls"] = [
                    {"args": encode(list(args)), "names": list(names)} for args, names in calls
                ]
                if contexts is not None:
                    # REQ-2100: each call its own read context (a loader's batch of keys).
                    for call, given in zip(frame["calls"], contexts, strict=True):
                        call["context"] = encode(given)
                if keyed:
                    # REQ-2100: a loader call, answered with each key's rows, each with its $key.
                    frame["keyed"] = True
                self._send(lane, frame)
                while True:
                    message = self._next(lane, call_id, export)
                    if message["op"] == "end":
                        finished = True
                        span.set_attribute("codesource.worker_cpu_ms", message.get("cpu_ms") or 0)
                        return
                    if message["op"] == "rows":
                        ipc = message["arrow"]
                        rows += pa.ipc.open_stream(pa.py_buffer(ipc)).read_all().num_rows
                        batches += 1
                        yield ipc
            finally:
                span.set_attribute("codesource.rows", rows)
                span.set_attribute("codesource.batches", batches)
                if not finished:
                    try:
                        self._send(lane, {"op": "cancel", "id": call_id})
                    except (OSError, WorkerFailed):
                        pass  # the worker has ended: there is no call left to stop
                self._close(lane, call_id)

    @_on_live_worker
    def command(
        self,
        export: str,
        args: Sequence[Any],
        names: Sequence[str] = (),
        *,
        schema: str | None = None,
    ) -> Any:
        """A command's result: its single value, or -- given its rows' ``schema`` -- the rows it
        returned, as a list."""
        from provisa.codesource.arrow_rows import rows_of

        with stage(_tracer, "codesource.call") as span:
            self._describe(span, export, "command", args)
            lane, call_id = self._open()
            batches = 0
            try:
                self._send(lane, self._call_frame(call_id, export, "command", args, names, schema))
                collected: list[dict] = []
                value: Any = None
                while (message := self._next(lane, call_id, export))["op"] != "end":
                    if message["op"] == "value":
                        value = decode(message["value"])
                    elif message["op"] == "rows":
                        collected.extend(rows_of(message["arrow"]))
                        batches += 1
                        value = collected
                span.set_attribute("codesource.worker_cpu_ms", message.get("cpu_ms") or 0)
                span.set_attribute("codesource.rows", len(collected))
                span.set_attribute("codesource.batches", batches)
                return value
            finally:
                self._close(lane, call_id)

    @_on_live_worker
    def columns(
        self, export: str, columns: Sequence[list], names: Sequence[str], *, schema: str
    ) -> list[dict]:
        """REQ-2131: a ``@columns`` function's results for one batch: ``columns`` are its input
        columns, each a list of the batch's values in row order, and the results come back as
        rows of its output ``schema``, in order."""
        from provisa.codesource.arrow_rows import rows_of

        with stage(_tracer, "codesource.call") as span:
            self._describe(span, export, "columns", columns)
            lane, call_id = self._open()
            try:
                self._send(
                    lane,
                    self._call_frame(
                        call_id, export, "columns", [list(c) for c in columns], names, schema
                    ),
                )
                results: list[dict] = []
                while (message := self._next(lane, call_id, export))["op"] != "end":
                    if message["op"] == "rows":
                        results.extend(rows_of(message["arrow"]))
                span.set_attribute("codesource.worker_cpu_ms", message.get("cpu_ms") or 0)
                span.set_attribute("codesource.rows", len(results))
                return results
            finally:
                self._close(lane, call_id)

    @_on_live_worker
    def preflight(
        self,
        source: str,
        ctx: dict,
        inputs: dict[str, Iterator[bytes]],
        *,
        whole: Sequence[str] = (),
        subject: str,
        product_ids: Sequence[str] = (),
    ) -> dict:
        """REQ-2133: the answer of the preflight check ``source`` run in the host: its verdict or
        what it raised, and the warnings it took. ``ctx`` is the fields of the check's ctx.
        ``inputs`` gives each input's rows as Arrow IPC streams, drawn from only as the check
        pulls them; an input in ``whole`` is one the server holds whole. ``subject`` and
        ``product_ids`` are what the services answer the call's requests for."""
        export = "preflight"
        shield = request_deadline.shielded()  # taken before the work (see request_deadline)
        with stage(_tracer, "codesource.call") as span:
            self._describe(span, export, "preflight", ())
            lane, call_id = self._open()
            finished = False
            batches = 0
            try:
                frame = self._call_frame(call_id, export, "preflight", (), (), None)
                del frame["args"], frame["names"], frame["schema"]
                frame.update(source=source, ctx=encode(ctx), inputs=list(inputs), whole=list(whole))
                if self._services_token is not None:
                    with _scopes_lock:
                        _preflights[(self._services_token, call_id)] = (
                            subject,
                            tuple(product_ids),
                        )
                self._send(lane, frame)
                value: Any = None
                while (message := self._next(lane, call_id, export))["op"] != "end":
                    if message["op"] == "pull":
                        ipc = next(inputs[message["input"]], None)
                        if self._ended is not None:
                            raise WorkerFailed(self.source_id, self._ended, export=export)
                        if ipc is None:
                            lane.send({"op": "drained", "id": call_id, "input": message["input"]})
                        else:
                            lane.send_rows(call_id, ipc)
                            batches += 1
                    elif message["op"] == "value":
                        value = decode(message["value"])
                finished = True
                span.set_attribute("codesource.worker_cpu_ms", message.get("cpu_ms") or 0)
                return value
            except TimeoutError:
                # The request's deadline (an OSError too): raised as its own error, not as an end.
                raise
            except OSError as exc:
                # The socket closed under a send: the worker has ended, named as its reader says.
                raise WorkerFailed(
                    self.source_id, self._ended or f"its host ended ({exc})", export=export
                ) from exc
            finally:
                # The release, first and whole inside the shield: the deadline raises again every
                # _RAISE_AGAIN_S until its scope ends, and a raise that lands before the kill
                # leaves the check running.
                with shield.lock:
                    shield.settle()
                    if not finished:
                        # A check reaches a cancel only at its next read, and one in a loop that
                        # never reads runs on in the host's thread: the process is ended instead,
                        # and the next check starts another (WorkerPool.get). Calls it serves at
                        # once fail.
                        self.kill()
                        self._end("a preflight it ran was cancelled")
                    self._close(lane, call_id)
                    span.set_attribute("codesource.batches", batches)

    def _describe(self, span: Any, export: str, kind: str, args: Sequence[Any]) -> None:
        """What a call is, on its stage: never an argument's value."""
        span.set_attribute("codesource.source", self.source_id)
        span.set_attribute("codesource.function", export)
        span.set_attribute("codesource.kind", kind)
        span.set_attribute("codesource.arg_count", sum(1 for a in args if a is not ABSENT))
        span.set_attribute("codesource.host", self.where_kind)
        span.set_attribute("codesource.code_hash", self.content_hash)

    #: Where the worker runs: a local process, or a remote host (provisa/codesource/remote.py).
    where_kind = "local"

    def _call_frame(
        self,
        call_id: int,
        export: str,
        kind: str,
        args: Sequence[Any],
        names: Sequence[str],
        schema: str | None,
        *,
        takes: Sequence[str] | None = None,
        context: dict | None = None,
    ) -> dict:
        """The call's frame, with the request's trace; the call's scope held for the services
        requests that name it, until the call closes. ``takes`` (REQ-2100): what a @table or
        @stream function takes, its ``inputs`` (made of ``args``) and its read ``context``."""
        if self._services_token is not None:
            with _scopes_lock:
                _scopes[(self._services_token, call_id)] = carried_scope()
                _roles[(self._services_token, call_id)] = current_acting_role.get()
                _readers[(self._services_token, call_id)] = bound_reader()
        extra: dict = {}
        if takes is not None:
            extra = {"takes": list(takes), "context": encode(self._read_context(export, context))}
        return {
            "op": "call",
            "id": call_id,
            "export": export,
            "kind": kind,
            "args": encode(list(args)),
            "names": list(names),
            "schema": schema,
            "traceparent": current_traceparent(),
            "window": _QUEUED,
            **extra,
        }

    def _read_context(self, export: str, context: dict | None) -> dict | None:
        """The read context the host is given for a call of ``export``: the host command's
        ``reads`` of it where it has one (REQ-2486), else ``context`` as the call gives it."""
        if self._command.reads is None:
            return context
        return self._command.reads(export, context)

    def ping(self, timeout: float = 5.0) -> bool:
        """Whether the host answers on a connection, within ``timeout``."""
        answer = self._exchange({"op": "ping"}, timeout)
        return answer is not None and answer.get("op") == "pong"

    def _exchange(self, message: dict, timeout: float) -> dict | None:
        """``message`` sent on a connection held for it, and the one answer the host sends under
        its id; None when none comes within ``timeout`` or the worker has ended."""
        until = time.monotonic() + timeout
        try:
            lane = self._lease(timeout)
        except WorkerFailed:
            return None
        if lane is None:
            return None  # every connection busy the whole time: no answer in time
        call_id = next(self._ids)
        lane.lease(call_id)
        try:
            self._send(lane, {**message, "id": call_id})
            while (left := until - time.monotonic()) > 0:
                try:
                    answer = lane.waiting.get(timeout=left)
                except queue.Empty:
                    return None
                if isinstance(answer, _Ended):
                    return None
                if isinstance(answer, dict) and answer.get("id") == call_id:
                    return answer
            return None
        except (OSError, WorkerFailed):
            return None
        finally:
            self._close(lane, call_id)


# -- pulled on one thread -----------------------------------------------------------------------------


_PULLED_DONE = object()


def _carry_warning(source_id: str, export: str, message: dict) -> None:
    """REQ-2267: a warning a call's code took, carried by the statement it answers
    (core.statement_warnings.warn): its code, params and English text, as the host sent them."""
    from provisa.core.statement_warnings import ServerWarning, warn

    code, text, params = message["code"], message["message"], message["params"]
    if not (isinstance(code, str) and isinstance(text, str) and isinstance(params, dict)):
        raise CodeFailed(
            source_id, export, "a warning is a code and a message, each a text, and params", ""
        )
    warn(ServerWarning(code=code, message=text, params=params))


class PullStopped(Exception):
    """What the reader of a stopped :class:`Pulled` takes next: the call ended before its last
    batch."""

    def __init__(self) -> None:
        super().__init__("the call's batches were stopped before their end")


def _hand_over(handed: queue.Queue, item: Any, stop: threading.Event) -> None:  # noqa: ANN401
    """``item``, a pull's last, to its reader. Once the pull is stopped the reader may take no more
    (its scan was interrupted): ``item`` takes the place of what it has not taken, which is not
    wanted any more, rather than waiting for room."""
    while not stop.is_set():
        try:
            handed.put(item, timeout=0.1)
            return
        except queue.Full:
            continue
    while True:
        try:
            handed.put_nowait(item)
            return
        except queue.Full:
            try:
                handed.get_nowait()
            except queue.Empty:
                pass  # the reader took one meanwhile: there is room now


class Pulled(Iterator[Any]):
    """A call's batches as :func:`pulled` hands them over. :meth:`stop`, from any thread, ends the
    pull: its thread closes the call's batches, which cancels the call in its host, and hands over
    no more."""

    def __init__(self, context: Any, items: Iterator[Any], depth: int) -> None:
        self._stop = threading.Event()
        self._each = _pull_in(context, items, depth, self._stop)

    def __iter__(self) -> Pulled:
        return self

    def __next__(self) -> Any:  # noqa: ANN401 -- one of the call's batches
        return next(self._each)

    def stop(self) -> None:
        """End the pull. A thread is iterating the batches (a reader's scan), so they are not
        closed here but by the pulling thread, as it takes its next one."""
        self._stop.set()


def pulled(items: Iterator[Any], depth: int = _QUEUED) -> Pulled:
    """``items`` -- a call's batches -- pulled on one thread of their own, in the caller's context,
    and handed over through a queue of ``depth``: for a reader that takes them on threads of its own
    (DuckDB's scan of a RecordBatchReader), so the call's stage is entered and left on one thread,
    in the request it belongs to. Stopping it (:meth:`Pulled.stop`), or dropping it, ends the call
    (its generator is closed)."""
    import contextvars

    # Here, not in the generator: its body starts at the first pull, on the reader's thread, which
    # is in no request.
    return Pulled(contextvars.copy_context(), items, depth)


def _pull_in(
    context: Any, items: Iterator[Any], depth: int, stop: threading.Event
) -> Iterator[Any]:  # a contextvars.Context
    handed: queue.Queue = queue.Queue(maxsize=depth)

    def pull() -> None:
        try:
            for item in items:
                while not stop.is_set():
                    try:
                        handed.put(item, timeout=0.1)
                        break
                    except queue.Full:
                        continue
                if stop.is_set():
                    break
        except BaseException as exc:  # noqa: BLE001 -- the call's failure, raised to its reader
            _hand_over(handed, exc, stop)
            return
        finally:
            close = getattr(items, "close", None)
            if close is not None:
                close()
        # A stopped pull ends its reader in an error, never as if the call's batches were all.
        _hand_over(handed, PullStopped() if stop.is_set() else _PULLED_DONE, stop)

    threading.Thread(target=context.run, args=(pull,), name="code-call-pull", daemon=True).start()
    try:
        while (item := handed.get()) is not _PULLED_DONE:
            if isinstance(item, BaseException):
                raise item
            yield item
    finally:
        stop.set()


# -- the pool ---------------------------------------------------------------------------------------


#: The setting a worker's idle limit is read from, at each sweep.
IDLE_SETTING = "codesource.worker_idle_timeout"
#: How often the pool looks for workers idle past the limit.
_REAP_EVERY_S = 30.0


def idle_limit() -> float:
    """How long a worker may go unused before the pool ends it (:data:`IDLE_SETTING`)."""
    from provisa.core import settings_registry

    return float(settings_registry.value(IDLE_SETTING))


#: What a worker is kept under: its org, source, content hash, slot, and what its code reads with
#: (``services.reads_with``; empty for a remote host, whose code reads with what it was given).
_WorkerKey = tuple[str | None, str, str, int, str]


class WorkerPool:
    """The process's workers, as many per ``(source, content hash)`` as the source runs (REQ-2131:
    each its ``slot``), each started on first use. A worker whose process has ended is dropped and
    the next call starts another. A worker of any kind -- a code source's, a preflight's, a remote
    host's connection -- unused for :func:`idle_limit` is ended (:meth:`reap_idle`), every
    :data:`_REAP_EVERY_S` while the pool holds one; the next call starts another."""

    def __init__(self) -> None:
        self._workers: dict[_WorkerKey, Worker] = {}
        #: REQ-2098: a remote host's failed dials: (count, next try, why).
        self._failures: dict[_WorkerKey, tuple[int, float, str]] = {}
        #: Workers let go whose calls may still be running: a shutdown stops them too.
        self._retiring: list[Worker] = []
        self._lock = threading.Lock()
        self._reaper: threading.Thread | None = None

    def _held(self, key: _WorkerKey, worker: Worker) -> Worker:
        """``worker`` kept under ``key`` and handed out, the reaper running. Under the lock."""
        self._workers[key] = worker
        worker.touch()
        if self._reaper is None:
            self._reaper = threading.Thread(
                target=self._reap_loop, name="code-worker-reaper", daemon=True
            )
            self._reaper.start()
        return worker

    def _reap_loop(self) -> None:
        """End idle workers each sweep, until the pool holds none."""
        while True:
            time.sleep(_REAP_EVERY_S)
            self.reap_idle(idle_limit())
            with self._lock:
                if not self._workers:
                    self._reaper = None
                    return

    def reap_idle(self, limit_s: float, now: float | None = None) -> int:
        """End every worker unused for ``limit_s`` seconds; how many were ended."""
        at = time.monotonic() if now is None else now
        with self._lock:
            idle = []
            for key, worker in self._workers.items():
                since = worker.idle_since()
                if since is not None and at - since >= limit_s:
                    idle.append(key)
            workers = [self._let_go(k) for k in idle]
        for worker in workers:
            worker.retire()
        return len(workers)

    def _let_go(self, key: _WorkerKey) -> Worker:
        """The worker under ``key``, kept no more: the caller retires it. Under the lock."""
        worker = self._workers.pop(key)
        self._retiring = [w for w in self._retiring if w.alive()] + [worker]
        return worker

    def get(
        self,
        source_id: str,
        content_hash: str,
        command: Callable[[], HostCommand],
        *,
        org: str | None = None,
        slot: int = 0,
        reads_with: str = "",
    ) -> Worker:
        """``org``: the org the worker serves; one org's worker never serves another's calls,
        since it holds that org's services grant (REQ-2104). ``slot``: which of the source's
        workers (REQ-2131). ``reads_with``: what ``command``'s services grant gives its code to
        read with (``services.reads_with``): a worker started before the source's credential
        changed never serves a call made after."""
        key = (org, source_id, content_hash, slot, reads_with)
        with self._lock:
            worker = self._workers.get(key)
            if worker is not None and worker.alive():
                return self._held(key, worker)
            if worker is not None:
                worker.stop()
            worker = Worker(source_id, content_hash, command())
            worker.successor = lambda: self.get(
                source_id, content_hash, command, org=org, slot=slot, reads_with=reads_with
            )
            worker.start()
            return self._held(key, worker)

    def remote(
        self,
        source_id: str,
        content_hash: str,
        org: str,
        make: Callable[[], "Worker"],
        *,
        slot: int = 0,
    ) -> "Worker":
        """REQ-2098: a built source's worker, its remote host dialled on first use and again
        after it stops answering -- with backoff: a host that failed is not dialled again until
        its wait (1 s, doubling to a minute) has passed, and a call meanwhile fails naming it.
        ``slot``: which of the source's workers, each its own connection (REQ-2131)."""
        key = (org, source_id, content_hash, slot, "")
        with self._lock:
            worker = self._workers.get(key)
            if worker is not None and worker.alive():
                return self._held(key, worker)
            if worker is not None:
                worker.stop()
                self._workers.pop(key, None)
            failed = self._failures.get(key)
            if failed is not None and time.monotonic() < failed[1]:
                raise WorkerFailed(
                    source_id,
                    f"{failed[2]} (next try in {failed[1] - time.monotonic():.0f}s)",
                )
            worker = make()
            worker.successor = lambda: self.remote(source_id, content_hash, org, make, slot=slot)
            try:
                worker.start()
            except WorkerFailed as exc:
                count = 1 if failed is None else failed[0] + 1
                wait = min(_REMOTE_BACKOFF_MAX_S, _REMOTE_BACKOFF_S * 2 ** (count - 1))
                self._failures[key] = (count, time.monotonic() + wait, str(exc))
                raise
            self._failures.pop(key, None)
            return self._held(key, worker)

    def remote_status(self, org: str, source_id: str) -> dict:
        """What this process's pool holds for a built source: a live connection, or the last
        failure and its next try."""
        with self._lock:
            live = [
                k
                for k, w in self._workers.items()
                if k[0] == org and k[1] == source_id and w.alive()
            ]
            failures = [
                (k, f) for k, f in self._failures.items() if k[0] == org and k[1] == source_id
            ]
        if live:
            return {"connected": True}
        if failures:
            (_key, (count, at, message)) = failures[-1]
            return {
                "connected": False,
                "error": message,
                "failures": count,
                "next_try_s": max(0.0, at - time.monotonic()),
            }
        return {"connected": False}

    def stop_source(self, source_id: str) -> None:
        """Let every worker of ``source_id`` go: its source was edited or deleted. Each stops now,
        or once the calls it is serving have ended (:meth:`Worker.retire`)."""
        with self._lock:
            ending = [k for k in self._workers if k[1] == source_id]
            for key in [k for k in self._failures if k[1] == source_id]:
                del self._failures[key]
            workers = [self._let_go(k) for k in ending]
        for worker in workers:
            worker.retire()

    def stop_all(self) -> None:
        """Stop every worker at once, whatever it is serving: the process is shutting down."""
        with self._lock:
            workers = [*self._workers.values(), *self._retiring]
            self._workers.clear()
            self._retiring = []
        for worker in workers:
            worker.stop()


#: The process's one pool.
pool = WorkerPool()


def private_environment(**extra: str) -> dict[str, str]:
    """The environment a host gets: PATH only, plus what the language adds. No credential of the
    Provisa process reaches the code."""
    return {"PATH": os.environ.get("PATH", ""), **extra}
