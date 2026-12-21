# Copyright (c) 2026 Kenneth Stott
# Canary: dfb06e7d-e994-4b19-b5a1-675033ac5a80
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The front end of every built image, Node or Python (REQ-2098, REQ-2100).

    <python> front.py <port> <state directory> <spill directory> <names file> <worker argv ...>

It serves the image's one port, 7443, over TLS, and runs the code's worker beside it: the
language's host program (Python's host.py, Node's host.mjs), started once with a connected socket
in place of the ``{fd}`` of its argv (``fd:N``), serving every code source's protocol
(provisa/codesource/worker.py). Each Provisa process keeps a connection of its own; their calls
share the one worker, each call's id mapped to one of the worker's own.

PAIRING. On its first start the front prints a one-time pairing code: its certificate's SHA-256
fingerprint and a secret. Until it is paired it takes one message on a connection, ``{op: "pair",
secret, certificate}``: with the code's secret, it keeps the certificate as the one Provisa
presents, answers ``{op: "paired"}`` and from then requires that certificate of every connection.
Provisa, given the code, checks the front's certificate against the fingerprint before it sends
anything. Another secret is refused, and the front stays unpaired.

HELLO. Each connection is told the worker's hello, with the code's name tables (REQ-2100,
provisa/codesource/names.py) from the names file baked into the image.

RESIDUAL. A ``call`` that carries a ``residual`` -- a read of one table, DIRECT from Provisa --
is answered with the statement applied to the function's rows (provisa/codehost/residual.py): its
``sql`` in its ``dialect``, parsed once as it enters, over the rows as its ``table``, each parameter's ``_nf_`` column holding
the value of the one-row Arrow table ``arguments``. The rows stream into DuckDB as the worker
sends them, and the answer streams out a batch at a time.

CONNECTIONS. The front starts the worker with :data:`CONNECTIONS` connections, and each call
leases one for its whole run, on a thread of its own (REQ-2100): a call's frames wait for its
Provisa connection to take them, so one slow reader holds back no other call.

LIFECYCLE (REQ-2221). Provisa gives a connection's ``setup`` -- the host's setup values -- and the
front runs the code's @on-start with them once in its life (:class:`Lifecycle`), telling every hello
whether that is still needed; ``health`` calls @health, and a SIGTERM runs @on-stop. A front that
starts again has no values: Provisa gives them when it next dials.

Its imports beside the standard library are cryptography's, DuckDB's, sqlglot's and Arrow's, in the
image beside this program; the code's own environment is the code's.
"""

# Requirements: REQ-2098, REQ-2100, REQ-2221, REQ-2225, REQ-2267
from __future__ import annotations

import base64
import datetime
import hashlib
import itertools
import json
import os
import queue
import secrets
import signal
import socket
import socketserver
import ssl
import struct
import subprocess  # nosec B404 - argv-list invocation of the image's own worker
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

_HEAD = struct.Struct(">I")
_ID = struct.Struct(">Q")
_JSON, _ARROW = b"J", b"A"
KEY = "host.key"
CERTIFICATE = "host.crt"
#: The certificate of the Provisa the front is paired to.
TRUSTED = "provisa.crt"
#: The pairing secret, kept until the front is paired.
SECRET = "pairing.secret"
#: A PostgreSQL client's request for TLS, before its startup message (pgwire, REQ-2100).
SSL_REQUEST = _HEAD.pack(8) + struct.pack(">I", 80877103)
#: The address the front listens on: its container's port, on every interface.
ALL_INTERFACES = ""


# -- frames -------------------------------------------------------------------------------------


def frame(message: dict) -> bytes:
    body = _JSON + json.dumps(message, separators=(",", ":")).encode()
    return _HEAD.pack(len(body)) + body


def rows_frame(call_id: int, ipc: bytes) -> bytes:
    body = _ARROW + _ID.pack(call_id) + ipc
    return _HEAD.pack(len(body)) + body


def _read_exact(conn: Any, size: int) -> bytes | None:  # a socket or a TLS socket
    chunks, left = [], size
    while left:
        chunk = conn.recv(min(left, 1 << 20))
        if not chunk:
            return None
        chunks.append(chunk)
        left -= len(chunk)
    return b"".join(chunks)


def read_body(conn: Any) -> bytes | None:
    """The next frame's body (its kind byte first), or None when the connection has closed."""
    head = _read_exact(conn, _HEAD.size)
    if head is None:
        return None
    return _read_exact(conn, _HEAD.unpack(head)[0])


# -- identity and pairing -----------------------------------------------------------------------


def fingerprint(der: bytes) -> str:
    """A certificate's SHA-256 fingerprint, as a pairing code carries it."""
    return hashlib.sha256(der).hexdigest()


def pairing_code(certificate_der: bytes, secret: str) -> str:
    """The code Provisa is given to pair with the front: its fingerprint and the secret."""
    return f"{fingerprint(certificate_der)}.{secret}"


def make_identity(state: Path) -> None:
    """The front's key and self-signed certificate, made once."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "provisa remote host")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .sign(key, hashes.SHA256())
    )
    (state / KEY).write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    (state / KEY).chmod(0o600)
    (state / CERTIFICATE).write_bytes(certificate.public_bytes(serialization.Encoding.PEM))


class Identity:
    """The front's identity, its TLS context and its pairing."""

    def __init__(self, state: Path) -> None:
        self.state = state
        if not (state / KEY).is_file():
            make_identity(state)
        if not (state / TRUSTED).is_file() and not (state / SECRET).is_file():
            (state / SECRET).write_text(secrets.token_urlsafe(18))
            (state / SECRET).chmod(0o600)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_3
        self.context.load_cert_chain(state / CERTIFICATE, state / KEY)
        self._lock = threading.Lock()
        if self.paired:
            self.context.verify_mode = ssl.CERT_OPTIONAL
            self.context.load_verify_locations(state / TRUSTED)
        else:
            # Before pairing there is no certificate to check against, and an unpaired front
            # takes nothing but a pair message.
            self.context.verify_mode = ssl.CERT_NONE

    @property
    def paired(self) -> bool:
        return (self.state / TRUSTED).is_file()

    def code(self) -> str | None:
        """The pairing code, while the front is not paired."""
        if self.paired:
            return None
        der = ssl.PEM_cert_to_DER_cert((self.state / CERTIFICATE).read_text())
        return pairing_code(der, (self.state / SECRET).read_text())

    def pair(
        self,
        conn: ssl.SSLSocket,
        bounds: Bounds,
        manifest: dict | None = None,
    ) -> None:
        """Take one pair message on ``conn``: with the pairing secret, keep its certificate and
        the bounds of the host's DuckDB it carries, and answer with the image's ``manifest``
        (REQ-2221), which is what a connector known only by its image is read by."""
        body = read_body(conn)
        message = json.loads(body[1:]) if body and body[:1] == _JSON else {}
        with self._lock:
            if self.paired:
                conn.sendall(frame({"op": "refused", "message": "this host is paired already"}))
                return
            held = (self.state / SECRET).read_text()
            if message.get("op") != "pair" or not secrets.compare_digest(
                str(message.get("secret", "")), held
            ):
                conn.sendall(frame({"op": "refused", "message": "not this host's pairing code"}))
                return
            if not isinstance(message.get("duckdb"), dict):
                conn.sendall(
                    frame(
                        {
                            "op": "refused",
                            "message": "the pairing gave no bounds for this host's DuckDB",
                        }
                    )
                )
                return
            certificate = str(message["certificate"])
            ssl.PEM_cert_to_DER_cert(certificate)  # a certificate, or refused here
            (self.state / TRUSTED).write_text(certificate)
            (self.state / SECRET).unlink()
            self.context.load_verify_locations(self.state / TRUSTED)
            self.context.verify_mode = ssl.CERT_OPTIONAL
        bounds.apply(message["duckdb"])
        conn.sendall(frame({"op": "paired", "manifest": manifest}))
        sys.stderr.write("paired with Provisa\n")


# -- the DuckDB's bounds --------------------------------------------------------------------------


class Bounds:
    """REQ-2100: the bounds of the host's DuckDB (residual.configure) -- its memory, threads and
    spill cap -- as Provisa gave them with pairing and with each call since, kept in the state
    directory, so a front that starts again (a container restarted) answers an engine with them
    before Provisa calls it. It spills into ``spill``, a volume of its own."""

    FILE = "duckdb.json"

    def __init__(self, state: Path, spill: str) -> None:
        self._held = state / self.FILE
        self._spill = spill
        self._lock = threading.Lock()
        self._given: dict | None = None
        if self._held.is_file():
            self.apply(json.loads(self._held.read_text()))

    def apply(self, given: dict) -> None:
        import importlib

        residual = importlib.import_module("residual")  # beside this program, in the image
        with self._lock:
            if given == self._given:
                return
            residual.configure(
                memory_mb=int(given["memory_mb"]),
                threads=int(given["threads"]),
                spill_cap_mb=int(given["spill_cap_mb"]),
                spill_dir=self._spill,
            )
            self._held.write_text(json.dumps(given))
            self._given = dict(given)


# -- the worker, shared ---------------------------------------------------------------------------


class Connection:
    """One Provisa connection's side of the worker: what it is sent, under its own call ids."""

    def __init__(self, conn: Any) -> None:
        self.conn = conn
        self._lock = threading.Lock()
        self.open = True

    def send(self, data: bytes) -> None:
        with self._lock:
            if not self.open:
                return
            try:
                self.conn.sendall(data)
            except OSError:
                self.open = False


#: How many connections the front has to the code's worker, each serving one call at a time
#: (provisa/codesource/worker.py CONNECTIONS).
CONNECTIONS = 8
#: The size of the worker's thread pool, in the variable Node and Bun take it from
#: (provisa/codesource/worker.py THREADPOOL_ENV). The worker's connections are inherited, so each
#: holds a pool thread per read and per write while it waits, beside the runtime's own four. Bun
#: sizes its pool once, as it starts: the worker's environment says it, from the start.
THREADPOOL_ENV = "UV_THREADPOOL_SIZE"
_THREADPOOL = 4 + 2 * CONNECTIONS
#: How many of a call's frames its connection holds before it stops reading the worker.
_QUEUED = 4


class _Cancelled:
    def __init__(self, call_id: int) -> None:
        self.call_id = call_id


class _Lane:
    """One of the front's connections to the worker, leased by one call at a time: what the worker
    sends under the call's id waits for the call's thread, at most :data:`_QUEUED` frames, so a
    Provisa reading one call slowly holds back that call's connection alone."""

    def __init__(self, conn: socket.socket) -> None:
        self.conn = conn
        self.waiting: queue.Queue = queue.Queue(maxsize=_QUEUED)
        self._send_lock = threading.Lock()
        self._lock = threading.Lock()
        self._call_id: int | None = None

    def send(self, message: dict) -> None:
        with self._send_lock:
            self.conn.sendall(frame(message))

    def deliver(self, message: dict) -> None:
        with self._lock:
            current = self._call_id
        if current is not None and message.get("id") == current:
            self.waiting.put(message)

    def force(self, item: _Cancelled) -> None:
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
        with self._lock:
            self._call_id = call_id
        while True:
            try:
                self.waiting.get_nowait()
            except queue.Empty:
                return


class _Running:
    """A Provisa call the front serves: cancelled before or while it runs. Its credit (REQ-2100):
    a call the front answers itself (a residual) sends Provisa its answer's frames as Provisa
    grants them; any other's credits go on to the worker, those that come before its call does
    held until it has."""

    def __init__(self, residual: bool, window: int) -> None:
        self.cancelled = False
        self.residual = residual
        self.credits = threading.Semaphore(window)
        self.pending = 0
        self.lane: _Lane | None = None
        self.own: int | None = None
        #: A residual's interrupt (residual.Interrupt), from when its statement is made: a cancel
        #: stops the statement too, not only the function's rows.
        self.interrupt: Callable[[], None] | None = None


class _Failed(Exception):
    """The code's own failure, sent back to Provisa by its message and stack."""

    def __init__(self, message: dict) -> None:
        super().__init__(message.get("message", "the call failed"))
        self.message = message


class Worker:
    """The code's worker, started once with :data:`CONNECTIONS` connections, each call leasing one
    for its whole run on a thread of its own: a call's rows reach its Provisa connection as fast as
    it reads them, and no faster."""

    def __init__(self, argv: list[str], bounds: Bounds) -> None:
        self.bounds = bounds
        pairs = [socket.socketpair() for _ in range(CONNECTIONS)]
        theirs = [t.fileno() for _, t in pairs]
        argv = [a.replace("{fd}", f"fd:{','.join(map(str, theirs))}") for a in argv]
        env = {**os.environ, THREADPOOL_ENV: str(_THREADPOOL)}
        self.process = subprocess.Popen(argv, pass_fds=tuple(theirs), env=env)  # noqa: S603  # nosec B603
        for _, t in pairs:
            t.close()
        self._attach([mine for mine, _ in pairs])

    def _attach(self, conns: list[socket.socket]) -> None:
        """The worker's connections, each said hello on, read on a thread of its own. REQ-2267: a
        dev-mode source's pgwire sidecar (sidecar.py) attaches the connections Provisa gave it."""
        hello: dict = {}
        for mine in conns:
            body = read_body(mine)
            if body is None or body[:1] != _JSON:
                raise RuntimeError("the code's worker ended before it said hello")
            hello = json.loads(body[1:])
        self.hello = hello
        self._ids = itertools.count(1)
        self._lanes = [_Lane(mine) for mine in conns]
        self._idle = list(self._lanes)
        self._leases = threading.Condition()
        self._running: dict[tuple[int, int], _Running] = {}
        self._lock = threading.Lock()
        for i, lane in enumerate(self._lanes):
            threading.Thread(
                target=self._read, args=(lane,), name=f"worker-reader-{i}", daemon=True
            ).start()

    def _read(self, lane: _Lane) -> None:
        while True:
            try:
                body = read_body(lane.conn)
            except OSError:
                # On Linux, closing the peer socket can raise OSError rather than returning
                # empty bytes; treat it the same as EOF (the worker or its bridge has gone).
                body = None
            if body is None:
                sys.stderr.write("the code's worker ended\n")
                os._exit(3)  # the container's restart policy starts it again
            if body[:1] == _ARROW:
                own = _ID.unpack(body[1 : 1 + _ID.size])[0]
                lane.deliver({"op": "rows", "id": own, "arrow": body[1 + _ID.size :]})
            else:
                lane.deliver(json.loads(body[1:]))

    def _lease(self) -> tuple[_Lane, int]:
        with self._leases:
            self._leases.wait_for(lambda: self._idle)
            lane = self._idle.pop()
        own = next(self._ids)
        lane.lease(own)
        return lane, own

    def _release(self, lane: _Lane) -> None:
        lane.lease(None)
        with self._leases:
            self._idle.append(lane)
            self._leases.notify()

    @staticmethod
    def _frames(lane: _Lane, own: int, *, credit: bool = False) -> Iterator[dict]:
        """The call's messages up to its end, the last: a cancel ends them before it, the code's
        error raises :class:`_Failed`. ``credit``: the front is the call's reader, and gives the
        worker a credit for each rows frame it takes."""
        while True:
            message = lane.waiting.get()
            if isinstance(message, _Cancelled):
                if message.call_id == own:
                    return
                continue
            if message.get("id") != own:
                continue  # an earlier call on the connection, still sending
            if message["op"] == "error":
                raise _Failed(message)
            if credit and message["op"] == "rows":
                lane.send({"op": "credit", "id": own, "n": 1})
            yield message
            if message["op"] == "end":
                return

    def call(self, connection: Connection, message: dict) -> None:
        """A connection's call, served on a thread of its own."""
        running = _Running("residual" in message, int(message["window"]))
        with self._lock:
            self._running[(id(connection), message["id"])] = running
        threading.Thread(
            target=self._serve, args=(connection, message, running), daemon=True
        ).start()

    def _serve(self, connection: Connection, message: dict, running: _Running) -> None:
        call_id = message["id"]
        residual = message.pop("residual", None)
        # Every call from Provisa carries the operator's bounds as they are now.
        given = message.pop("duckdb", None)
        if given is not None:
            self.bounds.apply(given)
        lane, own = self._lease()
        try:
            if running.cancelled:
                return
            lane.send({**message, "id": own})
            with self._lock:
                running.lane, running.own = lane, own
                held, running.pending = running.pending, 0
            if running.cancelled:
                lane.send({"op": "cancel", "id": own})
                return
            if held and residual is None:
                lane.send({"op": "credit", "id": own, "n": held})
            if residual is not None:
                self._answer(connection, call_id, lane, own, residual, running)
                return
            for each in self._frames(lane, own):
                if each["op"] == "rows":
                    connection.send(rows_frame(call_id, each["arrow"]))
                else:
                    connection.send(frame({**each, "id": call_id}))
        except _Failed as failed:
            connection.send(frame({**failed.message, "id": call_id}))
        finally:
            with self._lock:
                self._running.pop((id(connection), call_id), None)
            self._release(lane)

    def settle_bounds(self) -> None:
        """Before a statement the front end answers itself (pgfront.py), the bounds of its DuckDB
        as Provisa gives them now. A host's come with every call Provisa makes (:meth:`_serve`),
        so it has none to ask for; a pgwire sidecar's worker asks Provisa (sidecar.py)."""

    def invoke(self, export: str, args: list, names: list[str]) -> Any:
        """REQ-2221: the code's function ``export`` called from the front itself (a lifecycle
        function) and its value; :class:`_Failed` when it raises."""
        lane, own = self._lease()
        try:
            lane.send(
                {
                    "op": "call",
                    "id": own,
                    "export": export,
                    "kind": "command",
                    "args": args,
                    "names": names,
                    "schema": None,
                    "traceparent": None,
                    "window": _QUEUED,
                }
            )
            value = None
            for each in self._frames(lane, own):
                if each["op"] == "value":
                    value = each["value"]
            return value
        finally:
            self._release(lane)

    def _answer(
        self,
        connection: Connection,
        call_id: int,
        lane: _Lane,
        own: int,
        residual: dict,
        running: _Running,
    ) -> None:
        """REQ-2100: the call's statement over its function's rows, streamed: the rows into
        DuckDB as the worker sends them, the answer to Provisa a batch at a time. A statement
        answered before the function's last row (a limit) stops the function."""
        import importlib

        import pyarrow as pa
        import sqlglot

        statement = importlib.import_module("residual")  # beside this program, in the image
        ended: list[dict] = []

        def ipcs() -> Iterator[bytes]:
            for each in self._frames(lane, own, credit=True):
                if each["op"] == "rows":
                    yield each["arrow"]
                elif each["op"] == "end":
                    ended.append(each)

        schema = _schema(residual["schema"])
        arguments = _table(base64.b64decode(residual["arguments"]))
        rows = pa.RecordBatchReader.from_batches(schema, statement.batches(ipcs()))
        interrupt = statement.Interrupt()
        with self._lock:
            running.interrupt = interrupt
            cancelled = running.cancelled
        if cancelled:
            interrupt()  # cancelled before the statement had its interrupt: it starts stopped
        try:
            # REQ-913: client-statement -- the statement enters the image as text in its dialect
            # (the frame's protocol); parsed once here, and residual reads the tree.
            tree = sqlglot.parse_one(residual["sql"], read=residual["dialect"])
            answered = statement.answer_reads(
                tree,
                {residual["table"]: statement.with_arguments(rows, arguments)},
                interrupt,
            )
            sent = False
            for batch in answered:
                # Each of the answer's frames as Provisa grants it (its credit).
                running.credits.acquire()
                if running.cancelled:
                    return
                connection.send(rows_frame(call_id, _ipc(batch)))
                sent = True
            if not sent:
                # An empty answer still names its columns: one empty batch of them.
                running.credits.acquire()
                empty = pa.RecordBatch.from_pylist([], schema=answered.schema)
                connection.send(rows_frame(call_id, _ipc(empty)))
        except _Failed:
            raise
        except Exception as exc:  # noqa: BLE001 -- the statement's failure, named to Provisa
            connection.send(frame({"op": "error", "id": call_id, "message": str(exc), "stack": ""}))
            return
        finally:
            if not ended:
                lane.send({"op": "cancel", "id": own})
        connection.send(frame({**(ended[0] if ended else {"op": "end"}), "id": call_id}))

    def read(
        self,
        export: str,
        args: list,
        names: list[str],
        schema: str,
        *,
        takes: list[str],
        context: dict,
    ) -> Iterator[bytes]:
        """REQ-2100: a table function's rows, each batch an Arrow IPC stream as the worker sends
        it, for a read the front end answers itself (pgfront.py). Closing it before its end stops
        the function."""
        lane, own = self._lease()
        ended = False
        try:
            lane.send(
                {
                    "op": "call",
                    "id": own,
                    "export": export,
                    "kind": "table",
                    "args": args,
                    "names": names,
                    "schema": schema,
                    "traceparent": None,
                    "window": _QUEUED,
                    "takes": takes,
                    "context": context,
                }
            )
            try:
                for each in self._frames(lane, own, credit=True):
                    if each["op"] == "rows":
                        yield each["arrow"]
                    elif each["op"] == "end":
                        ended = True
            except _Failed as failed:
                ended = True
                raise RuntimeError(f"{export}: {failed}") from None
        finally:
            if not ended:
                lane.send({"op": "cancel", "id": own})
            self._release(lane)

    def forward(self, connection: Connection, message: dict) -> None:
        """A connection's cancel, credit or ping, for the call it names."""
        if message["op"] == "ping":
            connection.send(frame({"op": "pong", "id": message["id"]}))
            return
        with self._lock:
            running = self._running.get((id(connection), message["id"]))
        if running is None:
            return
        if message["op"] == "credit":
            self._credit(running, int(message["n"]))
            return
        self._cancel(running)

    def _credit(self, running: _Running, n: int) -> None:
        """Provisa took ``n`` of the call's frames: an answer the front makes may send as many
        more; any other call's credit goes on to the worker, held until its call has."""
        if running.residual:
            for _ in range(n):
                running.credits.release()
            return
        with self._lock:
            lane, own = running.lane, running.own
            if lane is None or own is None:
                running.pending += n  # its call has not reached the worker yet
                return
        lane.send({"op": "credit", "id": own, "n": n})

    def _cancel(self, running: _Running) -> None:
        with self._lock:
            running.cancelled = True
            lane, own = running.lane, running.own
            interrupt = running.interrupt
        # A residual's statement still computing its answer stops (REQ-1905).
        if interrupt is not None:
            interrupt()
        # An answer waiting for Provisa's credit is let go: it stops at once.
        running.credits.release()
        if lane is not None and own is not None:
            lane.force(_Cancelled(own))
            lane.send({"op": "cancel", "id": own})

    def closed(self, connection: Connection) -> None:
        """A connection has ended: its calls still running are cancelled."""
        with self._lock:
            ended = [r for (c, _), r in self._running.items() if c == id(connection)]
        for running in ended:
            self._cancel(running)


#: REQ-2221: the kinds of a connector's lifecycle functions in its manifest (provisa/codesource/
#: manifest.py).
ON_START, ON_STOP, HEALTH = "on-start", "on-stop", "health"
#: How long @on-stop has before the front exits: inside `docker stop`'s default ten seconds.
_STOP_WAIT_S = 8.0


class Lifecycle:
    """REQ-2221: the code's lifecycle functions, run by the front. @on-start runs at most once in
    this process's life, when Provisa gives the setup values, and its outcome answers every later
    ask, so several Provisa processes dialling at once run it once."""

    def __init__(self, worker: Worker, manifest: dict | None) -> None:
        self._worker = worker
        # Provisa is the judge of a manifest it cannot read (remote_sources._manifest_of): the
        # front only looks for what it has to run.
        found = {e.get("kind"): e for e in (manifest or {}).get("exports", [])}
        self._on_start = found.get(ON_START)
        self._on_stop = found.get(ON_STOP)
        self._health = found.get(HEALTH)
        self._lock = threading.Lock()
        self._ran = False
        self._failed: str | None = None
        self._checking = threading.Lock()

    @property
    def setup_needed(self) -> bool:
        """Whether Provisa should give the setup values: @on-start has not run, or failed (a dial
        is then told the failure, and the function is not run again)."""
        return self._on_start is not None and (not self._ran or self._failed is not None)

    def setup(self, values: dict[str, Any]) -> str | None:
        """Run @on-start with ``values`` if it has not run; why it failed, or None."""
        with self._lock:
            if self._ran or self._on_start is None:
                return self._failed
            self._ran = True
            doing = self._on_start["name"]
            try:
                named = [p["name"] for p in self._on_start["parameters"]]
                self._worker.invoke(doing, [values] if named else [], named)
            except _Failed as failed:
                self._failed = f"{doing}: {failed}"
            return self._failed

    def health(self) -> dict[str, Any]:
        """The status @health returns, ``{"failed": why}`` when it raises or @on-start failed, and
        a None status when the code has no @health. One runs at a time: a hung function holds one
        of the worker's connections, not all of them."""
        if self._failed is not None:
            return {"failed": self._failed}
        if self._health is None:
            return {"status": None}
        if not self._checking.acquire(blocking=False):
            return {"failed": f"{self._health['name']}: the last @health call has not returned"}
        try:
            value = self._worker.invoke(self._health["name"], [], [])
        except _Failed as failed:
            return {"failed": f"{self._health['name']}: {failed}"}
        finally:
            self._checking.release()
        return {"status": None if value is None else str(value)}

    def stop(self) -> None:
        """Run @on-stop, waiting at most :data:`_STOP_WAIT_S`."""
        if self._on_stop is None:
            return
        name = self._on_stop["name"]

        def run() -> None:
            try:
                self._worker.invoke(name, [], [])
            except _Failed as failed:
                sys.stderr.write(f"@on-stop {name} failed: {failed}\n")

        thread = threading.Thread(target=run, name="lifecycle-stop", daemon=True)
        thread.start()
        thread.join(_STOP_WAIT_S)


def _ipc(batch: Any) -> bytes:  # a pyarrow RecordBatch
    import pyarrow as pa

    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, batch.schema) as stream:
        stream.write_batch(batch)
    return sink.getvalue().to_pybytes()


def _table(ipc: bytes) -> Any:
    import pyarrow as pa

    return pa.ipc.open_stream(pa.py_buffer(ipc)).read_all()


def _schema(text: str) -> Any:  # a pyarrow Schema
    import pyarrow as pa

    return pa.ipc.open_stream(pa.py_buffer(base64.b64decode(text))).schema


# -- the listener ---------------------------------------------------------------------------------


class Front(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        port: int,
        identity: Identity,
        worker: Worker,
        names: dict,
        manifest: dict | None = None,
        *,
        bounds: Bounds,
    ) -> None:
        self.identity = identity
        self.worker = worker
        self.names = names
        self.manifest = manifest
        self.bounds = bounds
        self.lifecycle = Lifecycle(worker, manifest)
        super().__init__((ALL_INTERFACES, port), _Handler)


class _Handler(socketserver.BaseRequestHandler):
    @property
    def front(self) -> Front:
        assert isinstance(self.server, Front)
        return self.server

    def handle(self) -> None:
        raw: socket.socket = self.request
        try:
            first = raw.recv(len(SSL_REQUEST), socket.MSG_PEEK)
            if first == SSL_REQUEST:
                raw.recv(len(SSL_REQUEST))
                raw.sendall(b"S")
                conn = self.front.identity.context.wrap_socket(raw, server_side=True)
                self._pgwire(conn)
                return
            conn = self.front.identity.context.wrap_socket(raw, server_side=True)
            if not self.front.identity.paired:
                self.front.identity.pair(conn, self.front.bounds, self.front.manifest)
                return
            if not conn.getpeercert():
                return  # no certificate, or not the paired Provisa's: the TLS check refused it
            self._serve(conn)
        except (ConnectionError, ssl.SSLError, OSError):
            pass  # the connection ended: Provisa redials

    def _serve(self, conn: ssl.SSLSocket) -> None:
        worker = self.front.worker
        connection = Connection(conn)
        lifecycle = self.front.lifecycle
        connection.send(
            frame(
                {
                    **worker.hello,
                    "names": self.front.names,
                    "setup_needed": lifecycle.setup_needed,
                }
            )
        )
        try:
            while (body := read_body(conn)) is not None:
                message = json.loads(body[1:])
                op = message.get("op")
                if op == "call":
                    worker.call(connection, message)
                elif op in ("cancel", "credit", "ping"):
                    worker.forward(connection, message)
                elif op in ("setup", "health"):  # REQ-2221: each may take long: off this reader
                    threading.Thread(
                        target=self._lifecycle, args=(connection, message), daemon=True
                    ).start()
                elif op == "refused":
                    sys.stderr.write(f"provisa refused this host: {message.get('message')}\n")
                    return
        finally:
            connection.open = False
            worker.closed(connection)

    def _lifecycle(self, connection: Connection, message: dict) -> None:
        """REQ-2221: answer Provisa's ``setup`` or ``health`` under its id."""
        lifecycle = self.front.lifecycle
        if message["op"] == "setup":
            failed = lifecycle.setup(message["values"])
            connection.send(frame({"op": "setup_done", "id": message["id"], "failed": failed}))
            return
        connection.send(frame({"op": "health", "id": message["id"], **lifecycle.health()}))

    def _pgwire(self, conn: ssl.SSLSocket) -> None:
        if not self.front.identity.paired or not conn.getpeercert():
            return  # only the paired Provisa, by its certificate, is served
        import importlib

        # beside this program, in the image (REQ-2100)
        importlib.import_module("pgfront").serve(conn, self.front.worker, self.front.names)


def main(argv: list[str]) -> int:
    port, state, spill, names_file, *worker_argv = argv
    os.dup2(2, 1)  # what is printed goes to the container's log, never to a connection
    Path(state).mkdir(parents=True, exist_ok=True)
    Path(spill).mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    # The image's own libraries for the front end, apart from the code's (image_build.py); run
    # beside Provisa's source, the interpreter's.
    lib = os.environ.get("PROVISA_FRONT_LIB")
    if lib:
        sys.path.insert(1, lib)
    identity = Identity(Path(state))
    names = json.loads(Path(names_file).read_text())
    # REQ-2221: the image's manifest, handed over on pairing; an image built earlier has none.
    manifest_file = os.environ.get("PROVISA_MANIFEST_FILE")
    manifest = json.loads(Path(manifest_file).read_text()) if manifest_file else None
    bounds = Bounds(Path(state), spill)
    worker = Worker(worker_argv, bounds)
    pairing = identity.code()
    if pairing is not None:
        sys.stderr.write(f"pairing code: {pairing}\n")
    server = Front(
        int(port),
        identity,
        worker,
        names,
        manifest,
        bounds=bounds,
    )

    def shut_down() -> None:
        server.lifecycle.stop()  # REQ-2221: @on-stop, the host shutting down
        os._exit(0)

    def stop(_signum: int, _frame: Any) -> None:
        threading.Thread(target=shut_down, name="front-shutdown", daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    sys.stderr.write(f"remote host listening on {server.server_address[1]}\n")
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
