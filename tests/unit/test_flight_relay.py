# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6d9b12-7a85-4c0e-9d41-b8e2c5a7f063
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every worker serves Arrow Flight on the ONE advertised port (REQ-1900).

pyarrow's Flight server cannot share a port between processes, so `--workers N` ran N servers on N
ports and the advertised one reached a single worker. Each worker now binds the advertised port
itself (SO_REUSEPORT) and relays the bytes to its own Flight server on a loopback port."""

# Requirements: REQ-1900

from __future__ import annotations

import datetime
import os
import signal
import socket
import threading
import time

import pyarrow as pa
import pyarrow.flight as fl
import pytest

from provisa.api.flight.relay import FlightRelay, serve_in_background
from provisa.core.port_lease import lease_port


class _Echo(fl.FlightServerBase):
    """Answers do_get with one row naming this server."""

    def __init__(self, name: str, location: str = "grpc://127.0.0.1:0", **kwargs) -> None:
        super().__init__(location, **kwargs)
        self._name = name

    def do_get(self, context, ticket):  # noqa: ARG002 - Flight override signature
        table = pa.table({"server": [self._name], "ticket": [ticket.ticket.decode()]})
        return fl.RecordBatchStream(table)


@pytest.fixture
def started():
    """Start servers/relays and stop every one of them afterwards."""
    opened: list = []

    def _start(thing):
        opened.append(thing)
        if isinstance(thing, fl.FlightServerBase):
            serve_in_background(thing)
        return thing

    yield _start
    for thing in reversed(opened):
        if isinstance(thing, FlightRelay):
            thing.close()
        else:
            thing.shutdown()


def _listeners(port: int) -> list[str]:
    """Every socket listening on ``port`` and the process holding it, as Linux says (``/proc``):
    under -n 4 a relay's port and its server's port have each been answered by a listener the
    test did not open. Elsewhere it says that it cannot be read."""
    import glob
    import os

    if not os.path.exists("/proc/net/tcp"):
        return [f"(listeners on {port} cannot be read on this platform)"]
    inodes: dict[str, str] = {}
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        with open(table) as fh:
            for line in fh.readlines()[1:]:
                fields = line.split()
                local, state, inode = fields[1], fields[3], fields[9]
                if state == "0A" and int(local.rsplit(":", 1)[1], 16) == port:
                    inodes[inode] = f"{table.rsplit('/', 1)[1]} {local}"
    found = []
    for fd in glob.glob("/proc/[0-9]*/fd/*"):
        try:
            target = os.readlink(fd)
        except OSError:
            continue  # gone, or not this user's
        inode = target[len("socket:[") : -1] if target.startswith("socket:[") else None
        if inode in inodes:
            pid = int(fd.split("/")[2])
            whose = "this process" if pid == os.getpid() else f"pid {pid}"
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as fh:
                    command = fh.read().replace(b"\0", b" ").decode(errors="replace")[:160]
            except OSError:
                command = "?"
            found.append(
                f"{inodes.pop(inode)} held by {whose} (fd {fd.rsplit('/', 1)[1]}): {command}"
            )
    found += [f"{where} held by no process this user can see" for where in inodes.values()]
    return found or [f"nothing listens on {port}"]


def _get(port: int, ticket: str = "t", *, upstream: int | None = None, **client_kwargs) -> dict:
    """``ticket`` read through ``port``. A failure names who listens on ``port`` and, given the
    relay's ``upstream``, on the server's port too."""
    scheme = "grpc+tls" if client_kwargs else "grpc"
    client = fl.connect(f"{scheme}://127.0.0.1:{port}", **client_kwargs)
    try:
        reader = client.do_get(fl.Ticket(ticket.encode()), fl.FlightCallOptions(timeout=20))
        return reader.read_all().to_pylist()[0]
    except fl.FlightError as exc:
        where = {f"relay port {port}": _listeners(port)}
        if upstream is not None:
            where[f"server port {upstream}"] = _listeners(upstream)
        raise AssertionError({"error": str(exc).splitlines()[0][:300], **where}) from exc
    finally:
        client.close()


def _server_listens(server) -> None:
    """The server's own listener answers a direct connection, before the relay is asked: under
    -n 4 a relay found this server's port refused, and only this says it was the server's."""
    try:
        socket.create_connection(("127.0.0.1", server.port), timeout=5).close()
    except OSError as exc:
        raise AssertionError(
            {
                "the Flight server's own listener refused a direct connection": str(exc),
                f"server port {server.port}": _listeners(server.port),
            }
        ) from exc


def test_a_call_on_the_advertised_port_reaches_the_workers_own_server(started):
    server = started(_Echo("w1"))
    port = lease_port()
    started(FlightRelay("127.0.0.1", port, server.port))
    assert _get(port, "hello") == {"server": "w1", "ticket": "hello"}


def test_a_large_stream_arrives_whole_through_the_relay(started):
    class _Big(fl.FlightServerBase):
        def do_get(self, context, ticket):  # noqa: ARG002 - Flight override signature
            return fl.RecordBatchStream(pa.table({"n": pa.array(range(3_000_000), pa.int64())}))

    server = started(_Big("grpc://127.0.0.1:0"))
    port = lease_port()
    started(FlightRelay("127.0.0.1", port, server.port))
    # Under -n 4 this server's own listener once refused the relay's connection moments after it
    # was bound, and the client saw only the relay's reset ("recvmsg: Connection reset"). Asked
    # directly first, so such a failure says where it is.
    _server_listens(server)
    client = fl.connect(f"grpc://127.0.0.1:{port}")
    try:
        table = client.do_get(fl.Ticket(b"x"), fl.FlightCallOptions(timeout=60)).read_all()
    finally:
        client.close()
    assert table.num_rows == 3_000_000
    assert table["n"][2_999_999].as_py() == 2_999_999


def test_a_server_served_in_the_background_is_not_stopped_by_a_signal_to_the_process(started):
    """pyarrow's serve() hands the server to Arrow's signal handling, which keeps ONE running
    server for the whole process: a SIGINT stops it, and a server whose serve() returns stops
    whichever server serve()d last -- under -n 4 the next test's, moments after it was bound (the
    relay found its port refused). A server run behind the relay is stopped only by shutdown()."""
    got: list[int] = []
    previous = signal.signal(signal.SIGINT, lambda signum, _frame: got.append(signum))
    try:
        server = started(_Echo("w1"))
        time.sleep(0.5)  # serve() takes over SIGINT when its thread starts serving
        os.kill(os.getpid(), signal.SIGINT)
        deadline = time.monotonic() + 5
        while not got and time.monotonic() < deadline:
            time.sleep(0.05)
        assert got == [signal.SIGINT]  # the process's own handler received it
        port = lease_port()
        started(FlightRelay("127.0.0.1", port, server.port))
        assert _get(port, "after", upstream=server.port) == {"server": "w1", "ticket": "after"}
    finally:
        signal.signal(signal.SIGINT, previous)


def test_two_workers_bind_the_same_advertised_port(started):
    port = lease_port()
    first, second = started(_Echo("w1")), started(_Echo("w2"))
    started(FlightRelay("127.0.0.1", port, first.port))
    started(FlightRelay("127.0.0.1", port, second.port))  # no "address already in use"
    served = {_get(port)["server"] for _ in range(20)}
    # Which listener the kernel hands a connection to is the kernel's choice (Linux spreads
    # them; darwin gives them all to one), but every call is answered by one of the two.
    assert served and served <= {"w1", "w2"}


def _self_signed() -> tuple[bytes, bytes]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    import ipaddress

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    return (
        cert.public_bytes(serialization.Encoding.PEM),
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )


def test_tls_is_terminated_by_the_flight_server_not_the_relay(started):
    cert, key = _self_signed()
    server = started(_Echo("tls", "grpc+tls://127.0.0.1:0", tls_certificates=[(cert, key)]))
    port = lease_port()
    started(FlightRelay("127.0.0.1", port, server.port))
    # The client verifies the SERVER's certificate through the relay: the relay holds no key.
    assert _get(port, "secure", tls_root_certs=cert) == {"server": "tls", "ticket": "secure"}


def test_closing_the_relay_stops_listening(started):
    server = started(_Echo("w1"))
    port = lease_port()
    relay = FlightRelay("127.0.0.1", port, server.port)
    assert _get(port)["server"] == "w1"
    relay.close()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=2).close()


def test_a_connection_whose_server_is_gone_is_closed_not_left_open():
    port, dead = lease_port(), lease_port()
    relay = FlightRelay("127.0.0.1", port, dead)  # nothing listens on `dead`
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as client:
            client.settimeout(5)
            assert client.recv(1) == b""  # closed by the relay
    finally:
        relay.close()


def test_closing_the_relay_ends_its_accept_thread_before_its_listener_is_closed(started):
    """A descriptor closed under a thread still blocked in accept() is reused by the next socket
    the process opens, and that accept then takes the new socket's connections: another server's
    clients were refused or reset. close() returns only once the accept thread has ended."""
    server = started(_Echo("w1"))
    port = lease_port()
    relay = FlightRelay("127.0.0.1", port, server.port)
    assert _get(port)["server"] == "w1"
    relay.close()
    assert not relay._acceptor.is_alive()  # noqa: SLF001 - the property under test
    assert relay._listener.fileno() == -1  # noqa: SLF001 - closed only after the thread ended


def test_a_relay_closes_while_another_listener_shares_its_port(started):
    """Every worker binds the advertised port (SO_REUSEPORT), and on Linux the kernel gives a new
    connection to any one of the port's listeners. close() used to wake its accept thread with a
    connection to the port; when that connection went to the other listener the thread stayed in
    accept() and close() never returned -- a worker's shutdown hung (the e2e lane: seven module
    teardowns, 15 minutes each). Closing does not depend on which listener a connection reaches."""
    server = started(_Echo("w1"))
    port = lease_port()
    other = started(FlightRelay("127.0.0.1", port, server.port))  # stays open throughout
    for _ in range(8):  # one in two of these hung on Linux when the wake-up went to `other`
        relay = FlightRelay("127.0.0.1", port, server.port)
        closing = threading.Thread(target=relay.close, daemon=True)
        closing.start()
        closing.join(timeout=10)
        assert not closing.is_alive(), "close() did not return while another listener held the port"
        assert not relay._acceptor.is_alive()  # noqa: SLF001 - the property under test
    _server_listens(server)
    assert _get(port, upstream=server.port)["server"] == "w1"  # the listener that stayed serves
    del other


def test_a_worker_with_many_open_descriptors_still_relays(started, every_low_descriptor_taken):
    """select() refuses descriptor numbers from 1024 up: a busy worker's relay raised ValueError
    on such a connection's first bytes and the client saw "Socket closed"."""
    server = started(_Echo("w1"))
    port = lease_port()
    started(FlightRelay("127.0.0.1", port, server.port))
    assert _get(port, "many", upstream=server.port) == {"server": "w1", "ticket": "many"}


# --- a host with no buffer space at this moment (ENOBUFS) ----------------------------------------


class _ShortOfBufferSpace:
    """A socket whose host refuses some sends for want of buffer space, and takes only part of
    what it is given when it does accept. It records each send's size and flags."""

    def __init__(self, refusals: list[int], takes: int) -> None:
        self.refusals = refusals  # the send calls (by number) refused with ENOBUFS
        self.takes = takes
        self.calls = 0
        self.sends: list[tuple[int, int]] = []
        self.received = bytearray()

    def send(self, data, flags: int = 0) -> int:
        import errno

        self.calls += 1
        self.sends.append((len(data), flags))
        if self.calls in self.refusals:
            raise OSError(errno.ENOBUFS, "No buffer space available")
        taken = bytes(data[: self.takes])
        self.received += taken
        return len(taken)


def test_a_host_short_of_buffer_space_is_waited_out_and_every_byte_arrives_once(monkeypatch):
    """Twelve large streams relayed at once on macOS exhausted the host's network buffers:
    ``send`` failed with ENOBUFS, the relay took that for the connection ending, dropped a
    healthy connection, and the client saw "Socket closed". It is waited out, and what was not
    yet sent is sent -- no byte twice, none skipped."""
    from provisa.api.flight import relay

    monkeypatch.setattr(relay, "_NO_BUFFER_SPACE_WAIT", 0.0)
    monkeypatch.setattr(relay, "_wait_writable", lambda _sock: None)
    payload = bytes(range(256)) * 40  # 10,240 bytes, every position distinguishable
    sink = _ShortOfBufferSpace(refusals=[1, 4, 5, 9], takes=1000)
    relay._send_all(sink, memoryview(payload))  # noqa: SLF001
    assert bytes(sink.received) == payload
    assert sink.calls == 11 + 4  # eleven partial sends, four refusals waited out


def test_each_send_is_one_bounded_non_blocking_call_made_once_there_is_room_for_it(monkeypatch):
    """On macOS a send that queues part of what it was given and then runs out of buffers
    reports ENOBUFS and not what it queued (XNU sendit: only EINTR, ERESTART and EWOULDBLOCK keep
    a partial count), so a sender that sends the rest again sends some bytes twice -- a relayed
    stream then stops being HTTP/2 at the client. A send XNU builds as one chain (at most
    sosendmaxchain, 64 KB) into room it already has is queued whole or not at all: the relay
    waits for that much room, then sends at most that much without blocking."""
    import socket as _socket

    from provisa.api.flight import relay

    events: list[str] = []
    monkeypatch.setattr(relay, "_wait_writable", lambda _sock: events.append("wait"))
    sink = _ShortOfBufferSpace(refusals=[], takes=1 << 30)
    original_send = sink.send

    def send(data, flags=0):
        events.append("send")
        return original_send(data, flags)

    sink.send = send  # type: ignore[method-assign]
    payload = bytes(range(256)) * 1000  # 256,000 bytes
    relay._send_all(sink, memoryview(payload))  # noqa: SLF001
    assert bytes(sink.received) == payload
    assert all(size <= relay._SEND_CHUNK == 65536 for size, _ in sink.sends), sink.sends  # noqa: SLF001
    assert all(flags & _socket.MSG_DONTWAIT for _, flags in sink.sends), sink.sends
    assert events == ["wait", "send"] * len(sink.sends), events


def test_a_relayed_socket_is_writable_only_with_room_for_a_whole_send():
    """Where the kernel lets the low-water mark be set (macOS), a relayed connection's sockets
    report writable only once a whole bounded send fits, so the send is one chain."""
    import socket as _socket

    from provisa.api.flight import relay

    if not relay._SETS_SEND_LOW_WATER:  # noqa: SLF001
        assert relay._SEND_CHUNK == 65536  # noqa: SLF001
        return
    # a loopback TCP connection, as the relay's are (a Unix socketpair's buffer is far smaller)
    with _socket.create_server(("127.0.0.1", 0)) as listener:
        a = _socket.create_connection(listener.getsockname())
        b, _ = listener.accept()
    try:
        relay._bound_sends(a)  # noqa: SLF001
        assert a.getsockopt(_socket.SOL_SOCKET, _socket.SO_SNDLOWAT) == relay._SEND_CHUNK  # noqa: SLF001
        # _wait_writable keeps to the mark: once it waits, less than one whole send fits
        measured = threading.Event()

        def _fill() -> None:
            while True:
                relay._wait_writable(a)  # noqa: SLF001
                if measured.is_set():
                    return
                a.send(b"x" * 4096, _socket.MSG_DONTWAIT)

        filler = threading.Thread(target=_fill, daemon=True)
        filler.start()
        filler.join(timeout=1)
        assert filler.is_alive()  # the peer reads nothing, so the last wait has not returned
        so_nwrite = 0x1024  # XNU: bytes held in the send buffer
        held = a.getsockopt(_socket.SOL_SOCKET, so_nwrite)
        room = a.getsockopt(_socket.SOL_SOCKET, _socket.SO_SNDBUF) - held
        assert 4096 < room < relay._SEND_CHUNK  # noqa: SLF001
        measured.set()
        b.close()  # ends the wait
        filler.join(timeout=5)
        assert not filler.is_alive()
    finally:
        a.close()
        b.close()


def test_any_other_socket_error_still_ends_the_copy():
    import errno

    from provisa.api.flight import relay

    class _Reset:
        def send(self, data, flags=0) -> int:
            raise ConnectionResetError(errno.ECONNRESET, "Connection reset by peer")

    import unittest.mock

    with unittest.mock.patch.object(relay, "_wait_writable", lambda _sock: None):
        with pytest.raises(ConnectionResetError):
            relay._send_all(_Reset(), memoryview(b"abc"))  # noqa: SLF001


# What a stream the Flight server sent twice in part looks like, and why (gRPC, not the relay).
GRPC_ENOBUFS = (
    'a stream the relay RECEIVED that stops being HTTP/2 part way ("not a frame at byte N") '
    "holds bytes the Flight server sent twice: XNU's sendmsg reports ENOBUFS for a send that "
    "queued part of its bytes and does not say how many (bsd/kern/uipc_syscalls.c sendit), and "
    "gRPC's tcp_flush (src/core/lib/iomgr/tcp_posix.cc) then sends its whole batch again"
)


_H2_FRAMES = {0: "DATA", 1: "HEADERS", 2: "PRIORITY", 3: "RST_STREAM", 4: "SETTINGS", 5: "PUSH_PROMISE",
              6: "PING", 7: "GOAWAY", 8: "WINDOW_UPDATE", 9: "CONTINUATION"}  # fmt: skip


def _as_http2(raw: bytes) -> str:
    """What a server-to-client byte stream holds, read as HTTP/2 frames from its first byte:
    the frames by kind, the DATA bytes per stream, and the first place it stops being frames."""
    offset, kinds, data, notes = 0, {}, {}, []
    while offset + 9 <= len(raw):
        length, kind = int.from_bytes(raw[offset : offset + 3], "big"), raw[offset + 3]
        stream = int.from_bytes(raw[offset + 5 : offset + 9], "big") & 0x7FFFFFFF
        if kind not in _H2_FRAMES:
            notes.append(
                f"not a frame at byte {offset}: length={length} type={kind} stream={stream} "
                f"bytes={raw[offset : offset + 16].hex()}"
            )
            break
        name = _H2_FRAMES[kind]
        kinds[name] = kinds.get(name, 0) + 1
        if name == "DATA":
            data[stream] = data.get(stream, 0) + length
        elif name in ("RST_STREAM", "GOAWAY"):
            at = offset + 9 + (4 if name == "GOAWAY" else 0)
            notes.append(f"{name} error={int.from_bytes(raw[at : at + 4], 'big')} at byte {offset}")
        offset += 9 + length
    return f"{len(raw)} bytes; frames {kinds}; DATA bytes by stream {data}; {'; '.join(notes)}"


def _where(sock) -> tuple:
    """A socket's descriptor and both its ends, as the operating system says them now. Both ends:
    every relayed upstream socket has the one peer (the Flight server), so only its own end tells
    one upstream connection from another."""
    try:
        return (sock.fileno(), sock.getsockname(), sock.getpeername())
    except OSError as exc:
        return (sock.fileno(), f"{type(exc).__name__}: {exc}")


class _Watched:
    """A relayed socket as ``_copy`` reads it, saying before each read whether its descriptor or
    its peer is still the one the copy began with (the relay's own socket, read through)."""

    def __init__(self, sock, record: dict) -> None:
        self._sock = sock
        self._record = record

    def recv_into(self, buffer) -> int:
        now = _where(self._sock)
        if now != self._record["source"]:
            self._record["moved"].append({"after_bytes": self._record["bytes"], "now": now})
        return self._sock.recv_into(buffer)

    def shutdown(self, how) -> None:
        self._sock.shutdown(how)


def test_many_large_streams_at_once_each_arrive_whole_through_the_relay(started, monkeypatch):
    """Twelve 24 MB streams relayed at once, twice over. Each must arrive whole -- every row, in
    order -- and the relay must have carried the same number of bytes towards each client.

    On macOS, with the whole machine under load, relayed streams have failed at the client
    ("frame of size N overflows local window of M", "Deadline Exceeded") and the relay has
    received a stream that stops being HTTP/2 part way: bytes the Flight server sent twice. XNU
    reports ENOBUFS for a send that queued part of its bytes and drops the count, and gRPC's
    tcp_flush then sends its whole batch again (see GRPC_ENOBUFS below). The relay's own sends
    are built so it cannot do the same (_send_all); the Flight server's are gRPC's. When a stream
    fails this test says what the relay carried to each client, read as HTTP/2 frames, so the
    failure names the place, and whether a relayed socket's descriptor or peer changed while it
    was read."""
    import zlib

    import pyarrow.compute as pc

    from provisa.api.flight import relay

    rows = 3_000_000
    # One record per copy: what the relay carried in that direction of that connection.
    copies: list[dict] = []
    copies_lock = threading.Lock()
    this_copy = threading.local()
    real_copy, real_send_all = relay._copy, relay._send_all  # noqa: SLF001

    def _copy(source, sink) -> None:
        this_copy.record = {
            "bytes": 0,
            "packer": zlib.compressobj(1),
            "packed": [],
            "source": _where(source),
            "sink": _where(sink),
            "moved": [],
        }
        with copies_lock:
            copies.append(this_copy.record)
        real_copy(_Watched(source, this_copy.record), sink)

    def _send_all(sink, data) -> None:
        record = this_copy.record
        now = _where(sink)
        if now != record["sink"]:
            record["moved"].append({"sink_after_bytes": record["bytes"], "now": now})
        real_send_all(sink, data)
        record["bytes"] += len(data)
        record["packed"].append(record["packer"].compress(data))  # sequential integers: small

    monkeypatch.setattr(relay, "_copy", _copy)
    monkeypatch.setattr(relay, "_send_all", _send_all)

    class _Big(fl.FlightServerBase):
        def do_get(self, context, ticket):  # noqa: ARG002 - Flight override signature
            return fl.RecordBatchStream(pa.table({"n": pa.array(range(rows), pa.int64())}))

    server = started(_Big("grpc://127.0.0.1:0"))
    port = lease_port()
    started(FlightRelay("127.0.0.1", port, server.port))
    failures: list[str] = []

    def _read() -> None:
        client = fl.connect(f"grpc://127.0.0.1:{port}")
        try:
            table = client.do_get(fl.Ticket(b"x"), fl.FlightCallOptions(timeout=120)).read_all()
            column = table["n"]
            if table.num_rows != rows or pc.sum(column).as_py() != rows * (rows - 1) // 2:
                failures.append(f"a stream arrived changed: {table.num_rows} rows")
            elif column[0].as_py() != 0 or column[rows - 1].as_py() != rows - 1:
                failures.append("a stream arrived out of order")
        except Exception as exc:  # noqa: BLE001 - every failure is reported, by its text
            failures.append(str(exc).splitlines()[0][:200])
        finally:
            client.close()

    for _ in range(2):
        readers = [threading.Thread(target=_read) for _ in range(12)]
        for reader in readers:
            reader.start()
        for reader in readers:
            reader.join()

    # Towards the client each connection carries one whole stream: the same bytes, give or take
    # HTTP/2's own framing. (The other direction of each connection is a few kilobytes.)
    towards_clients = sorted(
        (c for c in copies if c["bytes"] > 1_000_000), key=lambda c: c["bytes"]
    )
    carried = [c["bytes"] for c in towards_clients]
    whole = carried[len(carried) // 2] if carried else 0
    odd = [
        _as_http2(zlib.decompress(b"".join(c["packed"]) + c["packer"].flush()))
        for c in towards_clients
        if abs(c["bytes"] - whole) > 8192
    ]
    # Whether a socket's descriptor or peer changed while it was read: a descriptor closed under
    # the relay and reused by another connection would splice that connection's bytes in.
    moved = [
        {"source": c["source"], "sink": c["sink"], "moved": c["moved"][:5]}
        for c in copies
        if c["moved"]
    ]
    assert failures == [], {
        "a known cause, on macOS": GRPC_ENOBUFS,
        "failures": failures,
        "carried": carried,
        "streams that differ": odd,
        "sockets whose descriptor or peer changed mid-stream": moved,
    }
    assert len(carried) == 24 and odd == [], {
        "a known cause, on macOS": GRPC_ENOBUFS,
        "carried": carried,
        "streams that differ": odd,
    }
