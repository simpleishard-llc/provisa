# Copyright (c) 2026 Kenneth Stott
# Canary: 9a1f4c7e-35d2-4b80-a6cf-1e7d08b2c463
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The compiled listener changes nothing a client or the application can see (REQ-2404).

Each test runs against uvicorn's own listener ("python") and against the compiled one in front of
it ("compiled"), with real sockets; the byte-for-byte ones compare the two answers."""

# Requirements: REQ-2404, REQ-1900

from __future__ import annotations

import asyncio
import datetime
import hashlib
import ipaddress
import json
import os
import re
import signal
import socket
import ssl
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest
import uvicorn
import uvloop

from provisa.api import http_listener
from provisa.api.http_listener import WorkerHttpListener
from tests.launched_server import launch_server
from tests.python_listener import listener_env
from provisa.core.port_lease import lease_port
from tests.open_descriptors import in_its_own_process, open_not_files

MODES = ("python", "compiled")
REPO = Path(__file__).resolve().parents[2]


class _App:
    """An ASGI application that answers with what it was given."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.disconnected = threading.Event()
        self.started = threading.Event()
        self.sent = 0

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "websocket":
            await self._websocket(receive, send)
            return
        await getattr(self, "_" + scope["path"].strip("/").split("/")[0])(scope, receive, send)

    async def _echo(self, scope, receive, send) -> None:
        body, more = b"", True
        while more:
            message = await receive()
            body += message.get("body", b"")
            more = message.get("more_body", False)
        seen = {k: scope[k] for k in ("method", "path", "http_version", "scheme", "client")}
        seen["server"] = scope["server"]
        seen["query"] = scope["query_string"].decode()
        seen["headers"] = [[k.decode(), v.decode("latin1")] for k, v in scope["headers"]]
        seen["body"] = [len(body), hashlib.sha256(body).hexdigest()]
        await _answer(send, json.dumps(seen).encode(), b"application/json")

    async def _big(self, scope, receive, send) -> None:
        self.started.set()
        chunk = bytes(range(256)) * 256
        chunks = int(scope["query_string"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        for _ in range(chunks):
            await send({"type": "http.response.body", "body": chunk, "more_body": True})
            self.sent += len(chunk)
        await send({"type": "http.response.body", "body": b""})

    async def _events(self, scope, receive, send) -> None:
        headers = [(b"content-type", b"text/event-stream")]
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        await send({"type": "http.response.body", "body": b"data: 1\n\n", "more_body": True})
        while not self.release.is_set():
            await asyncio.sleep(0.01)
        await send({"type": "http.response.body", "body": b"data: 2\n\n"})

    async def _long(self, scope, receive, send) -> None:
        """A query that runs until the client leaves."""
        self.started.set()
        while (await receive())["type"] != "http.disconnect":
            pass
        self.disconnected.set()

    async def _slow(self, scope, receive, send) -> None:
        self.started.set()
        await asyncio.sleep(0.5)
        await _answer(send, b"slow")

    async def _deaf(self, scope, receive, send) -> None:
        """Never reads the body until it is released."""
        self.started.set()
        while not self.release.is_set():
            await asyncio.sleep(0.01)
        await self._echo(scope, receive, send)

    async def _raises(self, scope, receive, send) -> None:
        raise RuntimeError("the application failed")

    async def _websocket(self, receive, send) -> None:
        await receive()
        await send({"type": "websocket.accept"})
        while (message := await receive())["type"] == "websocket.receive":
            kind = "text" if message.get("text") is not None else "bytes"
            await send({"type": "websocket.send", kind: message[kind]})


async def _answer(send, body: bytes, kind: bytes = b"text/plain") -> None:
    headers = [(b"content-length", str(len(body)).encode()), (b"content-type", kind)]
    await send({"type": "http.response.start", "status": 200, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class _Served:
    """``WorkerHttpListener`` on an event loop of the product's kind, on a thread."""

    def __init__(self, mode: str, monkeypatch, around=lambda app: app, **env: str) -> None:
        monkeypatch.setattr(http_listener, "compiled_listener_on", lambda: mode == "compiled")
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        self.app = _App()
        self._around = around
        self.port = lease_port()
        self.loop = uvloop.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._thread.start()
        self.listener = self.call(self._start())
        assert self.fronted == (mode == "compiled")

    async def _start(self) -> WorkerHttpListener:
        listener = WorkerHttpListener(self._around(self.app), "127.0.0.1", self.port)
        listener.start()
        while not listener._server.started:
            await asyncio.sleep(0.01)
            assert listener._task is not None and not listener._task.done()
        await asyncio.sleep(0)
        return listener

    @property
    def server(self) -> uvicorn.Server:
        return self.listener._server

    @property
    def fronted(self) -> bool:
        return [type(s).__name__ for s in self.server.servers] == ["CompiledFront"]

    def call(self, coro, timeout: float = 30.0):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def connect(self) -> socket.socket:
        return socket.create_connection(("127.0.0.1", self.port), timeout=20)

    def stop(self) -> None:
        if self._thread.is_alive():
            self.app.release.set()
            self.call(self.listener.stop())
            self.loop.call_soon_threadsafe(self.loop.stop)
            self._thread.join(timeout=10)
        self.loop.close()  # its epoll, eventfd, io_uring rings and pipes


@pytest.fixture
def serve(monkeypatch):
    started: list[_Served] = []

    def _serve(mode: str, around=lambda app: app, **env: str) -> _Served:
        started.append(_Served(mode, monkeypatch, around, **env))
        return started[-1]

    yield _serve
    for served in started:
        served.stop()


def _left_open(mode: str, monkeypatch, count: int) -> set[tuple[int, int, int]]:
    """What ``count`` servers started and stopped leave open, their loops still held: what a stop
    leaves open, not what the collector would close."""
    before = open_not_files()
    stopped = [_Served(mode, monkeypatch) for _ in range(count)]
    loops = [served.loop for served in stopped]
    for served in stopped:
        served.stop()
    del stopped
    left = open_not_files() - before
    del loops
    return left


def _stopped_servers_leave_none_open(mode: str) -> None:
    with pytest.MonkeyPatch.context() as patched:
        _Served(mode, patched).stop()  # what one start opens once per process
        four, one = _left_open(mode, patched, 4), _left_open(mode, patched, 1)
    assert len(four) <= len(one) <= 1, f"four left {four}, one left {one}"


@pytest.mark.parametrize("mode", MODES)
def test_a_stopped_server_leaves_no_descriptor_open(mode):
    """A test process starts hundreds of these servers; one that left its loop's descriptors
    open took the process past select()'s 1,024 (the Compiled Build lane, 2026-12-23). The
    compiled listener's latest start keeps one descriptor until the next start, so what counts
    is that four leave no more open than one."""
    in_its_own_process(_stopped_servers_leave_none_open, mode)


def _read_all(sock: socket.socket, into: bytearray | None = None) -> bytes:
    got = bytearray() if into is None else into
    try:
        while data := sock.recv(1 << 20):
            got += data
    except ConnectionResetError:
        pass  # what was sent before it was read; the two modes are compared on that
    return bytes(got)


def _until(sock: socket.socket, end: bytes) -> bytes:
    got = b""
    while end not in got:
        data = sock.recv(65536)
        assert data, got
        got += data
    return got


def _eventually(true, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if true():
            return True
        time.sleep(0.01)
    return False


# ── the same bytes ────────────────────────────────────────────────────────────

_HOST = b"Host: example.test\r\n"
_LAST = b"GET /echo/last HTTP/1.1\r\n" + _HOST + b"Connection: close\r\n\r\n"
_BODY = bytes(range(256)) * 12_000


class _AfterTheAnswer(bytes):
    """A part of a conversation sent only once the server has answered the request before it."""


#: What a client sends on one connection, each part after a pause, until the server closes it.
CONVERSATIONS: dict[str, list[bytes]] = {
    "keep-alive": [b"GET /echo/1?a=b%20c HTTP/1.1\r\n" + _HOST + b"X-Case: MiXed\r\n\r\n", _LAST],
    "pipelined": [
        b"".join(b"GET /echo/%d HTTP/1.1\r\n" % i + _HOST + b"\r\n" for i in range(40)) + _LAST
    ],
    "pipelined slow first": [b"GET /slow HTTP/1.1\r\n" + _HOST + b"\r\n" + _LAST],
    "a request in pieces": [b"GET /ec", b"ho/x HTT", b"P/1.1\r\nHost: a\r", b"\n\r\n", _LAST],
    "head": [b"HEAD /echo HTTP/1.1\r\n" + _HOST + b"\r\n" + _LAST],
    "http/1.0": [b"GET /echo HTTP/1.0\r\n\r\n"],
    "post": [
        b"POST /echo HTTP/1.1\r\n" + _HOST + b"Content-Length: 5\r\n\r\nhel",
        b"lo" + _LAST,
    ],
    "large body": [
        b"POST /echo HTTP/1.1\r\n" + _HOST + b"Content-Length: %d\r\n\r\n" % len(_BODY) + _BODY,
        _LAST,
    ],
    "chunked body": [
        b"POST /echo HTTP/1.1\r\n" + _HOST + b"Transfer-Encoding: chunked\r\n\r\n",
        b"5\r\nhello\r\n",
        b"%x\r\n" % len(_BODY) + _BODY + b"\r\n0\r\n\r\n" + _LAST,
    ],
    "large answer": [b"GET /big?64 HTTP/1.1\r\n" + _HOST + b"\r\n" + _LAST],
    "an error of the application": [b"GET /raises HTTP/1.1\r\n" + _HOST + b"\r\n"],
    "malformed": [b"NONSENSE\r\n\r\n"],
    # The second is sent once the first is answered, however long the application takes. Sent while
    # the first is still running, uvicorn on its own socket answers only the second's error, and
    # the compiled listener, which hands uvicorn one request at a time, answers the first as well.
    "malformed second": [
        b"GET /slow HTTP/1.1\r\n" + _HOST + b"\r\n",
        _AfterTheAnswer(b"\x00\x01\x02\r\n\r\n"),
    ],
    "two lengths": [
        b"POST /echo HTTP/1.1\r\n" + _HOST + b"Content-Length: 1\r\nContent-Length: 2\r\n\r\nab"
    ],
    "large header": [
        b"GET /echo HTTP/1.1\r\n" + _HOST + b"X-Big: " + b"a" * 300_000 + b"\r\n\r\n" + _LAST
    ],
    "many headers": [
        b"GET /echo HTTP/1.1\r\n"
        + b"".join(b"X-%d: %d\r\n" % (i, i) for i in range(500))
        + b"\r\n"
        + _LAST
    ],
    "http/2 preface": [b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"],
    "http/2 upgrade": [
        b"GET /echo HTTP/1.1\r\n"
        + _HOST
        + b"Connection: Upgrade, HTTP2-Settings\r\nUpgrade: h2c\r\n"
        + b"HTTP2-Settings: AAMAAABkAAQAAP__\r\n\r\n",
        _LAST,
    ],
    "tls to a plain port": [b"\x16\x03\x01\x00\x05\x01\x00\x00\x01\x00"],
}


def _answered(got: bytes) -> bool:
    """Whether ``got`` holds a whole answer: its head and as much body as the head says."""
    head, blank, body = got.partition(b"\r\n\r\n")
    length = re.search(rb"\r\ncontent-length: (\d+)\r\n", head + b"\r\n", re.IGNORECASE)
    return bool(blank) and length is not None and len(body) >= int(length[1])


def _converse(served: _Served, parts: list[bytes]) -> bytes:
    with served.connect() as sock:
        so_far = bytearray()
        got: list[bytes] = []
        reader = threading.Thread(target=lambda: got.append(_read_all(sock, so_far)))
        reader.start()
        for i, part in enumerate(parts):
            if isinstance(part, _AfterTheAnswer):
                assert _eventually(lambda: _answered(bytes(so_far)), 20), bytes(so_far)
            elif i:
                time.sleep(0.05)
            sock.sendall(part)
        reader.join(timeout=20)
        assert got, "the server kept the connection open"
        port = str(sock.getsockname()[1]).encode()
    answer = re.sub(rb"date: [^\r]+", b"date: D", got[0])
    # The client's own port and the server's are the only other things that differ by run.
    for number, name in ((port, b"CLIENT"), (str(served.port).encode(), b"SERVER")):
        answer = answer.replace(b'"127.0.0.1", ' + number, b'"127.0.0.1", ' + name)
    return re.sub(rb"content-length: \d+", b"content-length: N", answer)


@pytest.mark.parametrize("name", CONVERSATIONS)
def test_a_client_is_answered_with_the_same_bytes(serve, name):
    # The keep-alive timeout ends a conversation the server leaves open ("http/2 upgrade").
    python, compiled = (
        _converse(serve(mode, PROVISA_HTTP_KEEP_ALIVE="2"), CONVERSATIONS[name]) for mode in MODES
    )
    assert compiled == python
    if name != "tls to a plain port":
        assert python.startswith(b"HTTP/1.1 ")
    if name == "malformed second":
        assert python.startswith(b"HTTP/1.1 200 OK") and python.endswith(b"request received.")


@pytest.mark.parametrize("mode", MODES)
def test_expect_100_continue_is_answered_before_the_body_is_sent(serve, mode):
    served = serve(mode)
    with served.connect() as sock:
        sock.sendall(
            b"POST /echo HTTP/1.1\r\n"
            + _HOST
            + b"Expect: 100-continue\r\nContent-Length: 4\r\nConnection: close\r\n\r\n"
        )
        assert _until(sock, b"\r\n\r\n") == b"HTTP/1.1 100 Continue\r\n\r\n"
        sock.sendall(b"body")
        assert b'"body": [4,' in _read_all(sock)


@pytest.mark.parametrize("mode", MODES)
def test_the_application_sees_the_clients_own_address(serve, mode):
    served = serve(mode)
    with served.connect() as sock:
        sock.sendall(_LAST)
        seen = json.loads(_read_all(sock).partition(b"\r\n\r\n")[2])
        assert seen["client"] == ["127.0.0.1", sock.getsockname()[1]]
        assert seen["server"] == ["127.0.0.1", served.port]
        assert seen["scheme"] == "http"


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "trusted, seen", [("127.0.0.1", "203.0.113.9"), ("192.0.2.1", "127.0.0.1")]
)
def test_a_proxys_word_on_the_client_is_taken_only_from_a_trusted_proxy(serve, mode, trusted, seen):
    served = serve(mode, FORWARDED_ALLOW_IPS=trusted)
    with served.connect() as sock:
        sock.sendall(_LAST.replace(b"\r\n\r\n", b"\r\nX-Forwarded-For: 203.0.113.9\r\n\r\n"))
        told = json.loads(_read_all(sock).partition(b"\r\n\r\n")[2])
    assert told["client"][0] == seen


@pytest.mark.parametrize("mode", MODES)
def test_the_rate_limiter_and_the_security_record_are_given_the_clients_own_address(
    serve, mode, monkeypatch
):
    """The role's request rate (REQ-369) is counted per org and role, whatever the address; the
    record of a refused role (REQ-2076) names the peer. Both read the request's own client."""
    from types import SimpleNamespace

    from starlette.requests import Request

    import provisa.api.app as app_module
    from provisa.api.middleware.rate_limit_middleware import RateLimitMiddleware
    from provisa.auth.middleware import _client_of

    class TwoPerRole:
        def __init__(self) -> None:
            self.counted: list[str] = []

        def allow(self, key, limit, window_s):
            self.counted.append(key)
            return len(self.counted) <= limit, 1.0

    limiter = TwoPerRole()
    roles = {"analyst": {"rate_limit": {"requests_per_second": 2}}}
    monkeypatch.setattr(app_module, "state", SimpleNamespace(request_rates=limiter, roles=roles))
    limited: list[tuple[str, int]] = []
    recorded: list[str | None] = []

    class Limited(RateLimitMiddleware):
        async def _process(self, scope):
            limited.append(tuple(scope["client"]))
            return await super()._process(scope)

    def around(app):
        inner = Limited(app)

        async def signed_in(scope, receive, send):
            scope["state"] = {"role": "analyst", "active_org_id": "acme"}
            recorded.append(_client_of(Request(scope)))
            await inner(scope, receive, send)

        return signed_in

    served = serve(mode, around)
    statuses, addresses = [], []
    for _ in range(3):
        with served.connect() as sock:
            sock.sendall(_LAST.replace(b"\r\n\r\n", b"\r\nUser-Agent: probe/1\r\n\r\n"))
            statuses.append(int(_read_all(sock).split(b" ")[1]))
            addresses.append(sock.getsockname())
    assert statuses == [200, 200, 429]
    assert limiter.counted == ["rl:req:acme:analyst"] * 3
    assert limited == addresses
    assert recorded == ["127.0.0.1 probe/1"] * 3


# ── streams ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("mode", MODES)
def test_an_event_reaches_the_client_when_it_is_written(serve, mode):
    served = serve(mode)
    with served.connect() as sock:
        sock.sendall(b"GET /events HTTP/1.1\r\n" + _HOST + b"Connection: close\r\n\r\n")
        assert _until(sock, b"data: 1\n\n\r\n").endswith(b"9\r\ndata: 1\n\n\r\n")
        served.app.release.set()  # the second event is written only now
        assert _read_all(sock) == b"9\r\ndata: 2\n\n\r\n0\r\n\r\n"


@pytest.mark.parametrize("mode", MODES)
def test_a_websocket(serve, mode):
    from websockets.sync.client import connect

    served = serve(mode)
    with connect(f"ws://127.0.0.1:{served.port}/ws", max_size=None) as ws:
        ws.send("hello")
        assert ws.recv(timeout=10) == "hello"
        ws.send(_BODY)
        assert ws.recv(timeout=10) == _BODY


# ── clients that leave, stop or wait ──────────────────────────────────────────


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("how", ["close", "half-close", "reset"])
def test_a_client_that_leaves_in_mid_answer_is_seen_at_once(serve, mode, how):
    served = serve(mode)
    with served.connect() as sock:
        sock.sendall(b"GET /long HTTP/1.1\r\n" + _HOST + b"\r\n")
        assert served.app.started.wait(10)
        assert not served.app.disconnected.wait(0.1)
        if how == "half-close":
            sock.shutdown(socket.SHUT_WR)
        else:
            if how == "reset":
                linger = b"\x01\x00\x00\x00\x00\x00\x00\x00"
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
            sock.close()
        assert served.app.disconnected.wait(2)
    assert _eventually(lambda: not served.server.server_state.connections)


@pytest.mark.parametrize("mode", MODES)
def test_a_slow_reader_holds_the_answer_back_and_then_gets_all_of_it(serve, mode):
    served = serve(mode)
    chunks = 1600  # 100 MiB
    with served.connect() as sock:
        sock.sendall(b"GET /big?%d HTTP/1.0\r\n\r\n" % chunks)
        assert served.app.started.wait(10)
        time.sleep(1.0)
        held = served.app.sent
        time.sleep(0.3)
        assert served.app.sent == held < 16 << 20, "the answer is not held in memory"
        got = 0
        while data := sock.recv(1 << 20):
            got += len(data)
    assert got > chunks * 65536


@pytest.mark.parametrize("mode", MODES)
def test_a_body_nobody_reads_holds_the_client_back(serve, mode):
    served = serve(mode)
    size = 64 << 20
    with served.connect() as sock:
        sock.sendall(
            b"POST /deaf HTTP/1.1\r\n" + _HOST + b"Connection: close\r\n"
            b"Content-Length: %d\r\n\r\n" % size
        )
        assert served.app.started.wait(10)
        sock.settimeout(0.5)
        sent, part = 0, bytes(1 << 20)
        with pytest.raises(TimeoutError):
            while sent < size:
                sent += sock.send(part)
        assert sent < 16 << 20
        sock.settimeout(30)
        served.app.release.set()
        while sent < size:
            sent += sock.send(part[: size - sent])
        assert b'"body": [%d,' % size in _read_all(sock)


@pytest.mark.parametrize("mode", MODES)
def test_an_idle_kept_connection_is_closed_after_the_keep_alive_timeout(serve, mode):
    served = serve(mode, PROVISA_HTTP_KEEP_ALIVE="1")
    with served.connect() as sock:
        sock.sendall(b"GET /echo HTTP/1.1\r\n" + _HOST + b"\r\n")
        asked = time.monotonic()
        assert _read_all(sock).startswith(b"HTTP/1.1 200")
        assert 0.8 < time.monotonic() - asked < 4


def test_a_connection_that_sends_nothing_costs_python_nothing(serve):
    served = serve("compiled")
    with served.connect() as silent, served.connect() as speaks:
        speaks.sendall(b"GET /echo HTTP/1.1\r\n" + _HOST + b"\r\n")
        _until(speaks, b"}")
        assert len(served.server.server_state.connections) == 1
        silent.sendall(_LAST)
        assert _read_all(silent).startswith(b"HTTP/1.1 200")


# ── TLS ───────────────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def certificate(tmp_path_factory) -> dict[str, str]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    where = tmp_path_factory.mktemp("tls")
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "provisa-test")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False
        )
        .sign(key, hashes.SHA256())
    )
    (where / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (where / "key.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return {
        "PROVISA_HTTP_CERT": str(where / "cert.pem"),
        "PROVISA_HTTP_KEY": str(where / "key.pem"),
    }


def _client_tls(certificate: dict[str, str]) -> ssl.SSLContext:
    context = ssl.create_default_context(cafile=certificate["PROVISA_HTTP_CERT"])
    context.set_alpn_protocols(["h2", "http/1.1"])
    return context


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("version", ["TLSv1_2", "TLSv1_3"])
def test_tls_with_the_servers_certificate(serve, certificate, mode, version):
    served = serve(mode, **certificate)
    context = _client_tls(certificate)
    context.minimum_version = context.maximum_version = ssl.TLSVersion[version]
    # Python's default reads a connection cut without TLS's goodbye as its end.
    with context.wrap_socket(
        served.connect(), server_hostname="127.0.0.1", suppress_ragged_eofs=False
    ) as sock:
        assert sock.version() == version.replace("_", ".")
        assert sock.selected_alpn_protocol() is None  # HTTP/1.1 is what is served
        sock.sendall(
            b"POST /echo HTTP/1.1\r\n" + _HOST + b"Content-Length: %d\r\n\r\n" % len(_BODY) + _BODY
        )
        seen = json.loads(_until(sock, b"]}").partition(b"\r\n\r\n")[2])
        assert seen["scheme"] == "https"
        assert seen["client"] == ["127.0.0.1", sock.getsockname()[1]]
        assert seen["body"] == [len(_BODY), hashlib.sha256(_BODY).hexdigest()]
        sock.sendall(b"GET /big?64 HTTP/1.0\r\n\r\n")
        answer = _read_all(sock)  # ends with the server's close_notify, or this raises
        assert len(answer) > 64 * 65536


@pytest.mark.parametrize("mode", MODES)
def test_tls_below_the_servers_minimum_is_refused(serve, certificate, mode):
    served = serve(mode, **certificate)
    assert served.server.config.ssl.minimum_version == ssl.TLSVersion.TLSv1_2
    context = _client_tls(certificate)
    context.set_ciphers("DEFAULT@SECLEVEL=0")
    with pytest.warns(DeprecationWarning):
        context.minimum_version = ssl.TLSVersion.TLSv1
        context.maximum_version = ssl.TLSVersion.TLSv1_1
    with pytest.raises((ssl.SSLError, ConnectionResetError)):
        context.wrap_socket(served.connect(), server_hostname="127.0.0.1")
    with served.connect() as plain:  # and so is a client that speaks none
        plain.sendall(_LAST)
        assert b"HTTP/1.1" not in _read_all(plain)


@pytest.mark.parametrize("mode", MODES)
def test_a_tls_session_is_resumed(serve, certificate, mode):
    served = serve(mode, **certificate)
    context = _client_tls(certificate)
    with context.wrap_socket(served.connect(), server_hostname="127.0.0.1") as sock:
        sock.sendall(_LAST)
        _read_all(sock)
        session = sock.session
    again = context.wrap_socket(served.connect(), server_hostname="127.0.0.1", session=session)
    with again:
        assert again.session_reused


@pytest.mark.parametrize("mode", MODES)
def test_a_tls_client_that_leaves_in_mid_answer_is_seen_at_once(serve, certificate, mode):
    served = serve(mode, **certificate)
    context = _client_tls(certificate)
    sock = context.wrap_socket(served.connect(), server_hostname="127.0.0.1")
    sock.sendall(b"GET /long HTTP/1.1\r\n" + _HOST + b"\r\n")
    assert served.app.started.wait(10)
    sock.close()  # without TLS's goodbye
    assert served.app.disconnected.wait(2)


def test_a_server_that_takes_only_tls_1_3_refuses_1_2(certificate):
    from provisa._encoders.listener import Listener

    listening = socket.create_server(("127.0.0.1", 0))
    address = listening.getsockname()
    listener = Listener(
        [listening.detach()],
        certificate=certificate["PROVISA_HTTP_CERT"],
        key=certificate["PROVISA_HTTP_KEY"],
        only_tls_1_3=True,
        keep_alive_s=5,
    )
    try:
        for version, taken in (("TLSv1_2", False), ("TLSv1_3", True)):
            context = _client_tls(certificate)
            context.minimum_version = context.maximum_version = ssl.TLSVersion[version]
            sock = socket.create_connection(address, timeout=10)
            if taken:
                context.wrap_socket(sock, server_hostname="127.0.0.1").close()
            else:
                with pytest.raises(ssl.SSLError):
                    context.wrap_socket(sock, server_hostname="127.0.0.1")
    finally:
        listener.stop()


def test_a_certificate_that_cannot_be_read_stops_the_start(tmp_path):
    from provisa._encoders.listener import Listener

    (tmp_path / "none.pem").write_text("no certificate here\n")
    listening = socket.create_server(("127.0.0.1", 0))
    with pytest.raises(OSError, match=r"none\.pem"):
        Listener(
            [listening.detach()],
            keep_alive_s=5,
            certificate=tmp_path / "none.pem",
            key=tmp_path / "none.pem",
        )


def test_a_tls_setting_it_does_not_serve_stops_the_start_by_name(certificate):
    from provisa.api.compiled_listener import put_in_front

    config = uvicorn.Config(
        _App(),
        ssl_certfile=certificate["PROVISA_HTTP_CERT"],
        ssl_keyfile=certificate["PROVISA_HTTP_KEY"],
        ssl_ciphers="ECDHE+AESGCM",
        ssl_cert_reqs=ssl.CERT_REQUIRED,
        log_config=None,
    )
    config.load()
    with pytest.raises(RuntimeError, match="ssl_ciphers, ssl_cert_reqs"):
        asyncio.run(put_in_front(uvicorn.Server(config)))


# ── stopping ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("mode", MODES)
def test_a_stop_finishes_what_is_in_flight_and_closes_the_rest(serve, mode):
    served = serve(mode)
    silent, idle, busy = served.connect(), served.connect(), served.connect()
    with silent, idle, busy:
        idle.sendall(b"GET /echo HTTP/1.1\r\n" + _HOST + b"\r\n")
        _until(idle, b"}")
        busy.sendall(b"GET /slow HTTP/1.1\r\n" + _HOST + b"\r\n")
        assert served.app.started.wait(10)
        stopping = threading.Thread(target=served.stop)
        stopping.start()
        assert _read_all(silent) == _read_all(idle) == b""
        assert _read_all(busy).endswith(b"\r\n\r\nslow")  # and closed, though kept alive
        stopping.join(timeout=10)
        assert not stopping.is_alive()
    with pytest.raises(OSError):
        served.connect()


def _slow_client(port: int) -> socket.socket:
    sock = socket.socket()
    sock.settimeout(20)
    # Before it connects: a window once offered is not taken back.
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    sock.connect(("127.0.0.1", port))
    return sock


def test_a_stop_waits_until_a_client_has_been_sent_its_answer(serve, monkeypatch):
    """Python has written the last byte to the pair long before this client has read it."""
    reuseport_socket = http_listener.reuseport_socket

    def small_windows(host: str, port: int) -> socket.socket:
        listening = reuseport_socket(host, port)
        listening.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 16384)  # its connections' too
        return listening

    # What the kernel takes for a client that reads nothing, which differs by platform. The answer
    # is past that by what the listener and the pair hold, so Python is done and the client is not.
    port = lease_port()
    with small_windows("127.0.0.1", port) as listening:
        listening.listen()
        with _slow_client(port), listening.accept()[0] as accepted:
            accepted.settimeout(0.5)
            taken = 0
            with pytest.raises(TimeoutError):
                while True:
                    taken += accepted.send(bytes(65536))
    chunks = taken // 65536 + 2

    monkeypatch.setattr(http_listener, "reuseport_socket", small_windows)
    served = serve("compiled")
    with _slow_client(served.port) as sock:
        sock.sendall(b"GET /big?%d HTTP/1.1\r\n" % chunks + _HOST + b"\r\n")
        assert served.app.started.wait(10)
        stopping = threading.Thread(target=served.stop)
        stopping.start()
        assert _eventually(lambda: not served.server.server_state.connections)
        time.sleep(0.5)
        assert stopping.is_alive(), "the stop did not wait for the client"
        assert len(_read_all(sock)) > chunks * 65536
        stopping.join(timeout=10)
        assert not stopping.is_alive()


def test_a_listener_that_ends_by_itself_ends_the_worker(serve, caplog):
    served = serve("compiled")
    front = served.server.servers[0]
    front._listener.stop()  # the thread ends, and nobody asked the server to stop
    assert _eventually(lambda: served.server.should_exit)
    assert "ended by itself" in caplog.text


# ── a server process, as a launcher starts it ─────────────────────────────────

_MODULE = """
import asyncio, os, sys
import uvloop
uvloop.install()
from provisa.api.http_listener import serve_behind_compiled_listener
from tests.python_listener import as_launched

class App:
    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            while (message := await receive())["type"] != "lifespan.shutdown":
                await send({"type": "lifespan.startup.complete"})
            print("lifespan ended", flush=True)
            await send({"type": "lifespan.shutdown.complete"})
            return
        if scope["path"] == "/slow":
            print("slow started", flush=True)
            await asyncio.sleep(1)
        # Loaded only where it is put in front of the server.
        body = repr(("provisa.api.compiled_listener" in sys.modules, os.getpid())).encode()
        head = [(b"content-length", str(len(body)).encode())]
        await send({"type": "http.response.start", "status": 200, "headers": head})
        await send({"type": "http.response.body", "body": body})

app = App()
as_launched()
serve_behind_compiled_listener(app)
"""


class _Process:
    def __init__(self, mode: str, port: int, folder: Path, *args: str) -> None:
        (folder / "served.py").write_text(textwrap.dedent(_MODULE))
        self.port = port
        self._log = folder / f"{mode}-{time.monotonic_ns()}.log"
        self.process = launch_server(
            [sys.executable, "-m", "uvicorn", "served:app", f"--port={port}", *args],
            cwd=folder,
            env={
                **os.environ,
                "PYTHONPATH": str(REPO),
                **listener_env(mode),
            },
            stdout=self._log.open("w"),
            stderr=subprocess.STDOUT,
        )

    @property
    def log(self) -> str:
        return self._log.read_text()

    def ask(self, path: str = "/") -> tuple[bool, int]:
        with socket.create_connection(("127.0.0.1", self.port), timeout=20) as sock:
            sock.sendall(f"GET {path} HTTP/1.1\r\nHost: a\r\nConnection: close\r\n\r\n".encode())
            answer = _read_all(sock)
        assert answer.startswith(b"HTTP/1.1 200"), answer
        on, pid = answer.partition(b"\r\n\r\n")[2].decode().strip("()").split(", ")
        return on == "True", int(pid)

    def up(self) -> _Process:
        def answers() -> bool:
            assert self.process.poll() is None, self.log
            try:
                return bool(self.ask())
            except ConnectionError:
                return False

        assert _eventually(answers, 60), self.log
        return self


@pytest.fixture
def launch(tmp_path):
    started: list[_Process] = []

    def _launch(mode: str, port: int, *args: str) -> _Process:
        started.append(_Process(mode, port, tmp_path, *args))
        return started[-1].up()

    yield _launch
    for one in started:
        if one.process.poll() is None:
            one.process.terminate()
            one.process.wait(timeout=30)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("workers", ["1", "2"])
def test_sigterm_finishes_the_request_in_flight_and_a_restart_takes_the_port(launch, mode, workers):
    """The launcher's one shared socket, with one worker and with several."""
    port = lease_port()
    server = launch(mode, port, "--workers", workers)
    assert server.ask()[0] == (mode == "compiled")
    answers: list[tuple[bool, int]] = []
    in_flight = threading.Thread(target=lambda: answers.append(server.ask("/slow")))
    in_flight.start()
    assert _eventually(lambda: "slow started" in server.log)
    server.process.send_signal(signal.SIGTERM)
    in_flight.join(timeout=20)
    assert answers, server.log
    server.process.wait(timeout=30)
    assert server.log.count("lifespan ended") == int(workers)
    assert "Traceback" not in server.log
    launch(mode, port, "--workers", workers)


# ── which servers have it ─────────────────────────────────────────────────────


@pytest.fixture
def startup(monkeypatch):
    """uvicorn's class as it was, whatever this process had in front before."""
    monkeypatch.setattr(uvicorn.Server, "startup", http_listener._uvicorn_startup)


def test_every_server_of_the_application_has_it(startup):
    """Nothing turns it on: it is the product's listener."""
    http_listener.serve_behind_compiled_listener(_App())
    assert uvicorn.Server.startup is http_listener._startup


async def _fronts(app) -> list[str]:
    """What stands at the public sockets of a server of ``app``."""
    config = uvicorn.Config(app, port=0, lifespan="off", log_config=None)
    server = uvicorn.Server(config)
    config.load()
    server.lifespan = config.lifespan_class(config)
    await server.startup()
    names = [type(s).__name__ for s in server.servers]
    await server.shutdown()
    assert names
    return names


def test_windows_keeps_the_python_server(startup, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    app = _App()
    http_listener.serve_behind_compiled_listener(app)
    assert "CompiledFront" not in asyncio.run(_fronts(app))


def test_only_the_applications_own_servers_get_it(startup):
    """The MCP server and the UI's run on uvicorn in the same process."""
    ours, other = _App(), _App()
    http_listener.serve_behind_compiled_listener(ours)
    assert asyncio.run(_fronts(ours)) == ["CompiledFront"]
    assert "CompiledFront" not in asyncio.run(_fronts(other))


def test_the_open_file_limit_bounds_as_many_clients_as_before(monkeypatch):
    from provisa.api import compiled_listener

    asked: list[tuple[int, int]] = []
    monkeypatch.setattr(sys, "platform", "linux")
    for had, gets in (((1024, 65536), 3072), ((1024, 2048), 2048), ((65536, 65536), 65536)):
        monkeypatch.setattr(compiled_listener.resource, "getrlimit", lambda _what, had=had: had)
        monkeypatch.setattr(
            compiled_listener.resource, "setrlimit", lambda _what, limits: asked.append(limits)
        )
        compiled_listener._allow_descriptors.__wrapped__()
        assert asked.pop() == (gets, had[1])
