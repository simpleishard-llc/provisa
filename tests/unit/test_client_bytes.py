# Copyright (c) 2027 Kenneth Stott
# Canary: 81d6f2a9-4c37-4e0b-9f58-b60c3e7a1d24
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An HTTP answer's bytes are those its client's socket took, never more (REQ-1174), on the compiled
listener and on uvicorn alone.

The client is a real socket that reads a little and resets its connection. What the server's socket
took of the answer is then no more than the two sockets' buffers hold, and no less than it read."""

# Requirements: REQ-1174

from __future__ import annotations

import asyncio
import socket
import ssl
import threading
import time

import pytest

from provisa.audit.context import audit_identity_scope
from provisa.core.egress import AnswerMiddleware
from tests.unit.test_compiled_http_listener import (  # noqa: F401  (fixtures)
    MODES,
    _client_tls,
    _read_all,
    _until,
    certificate,
    serve,
)
from tests.unit.test_usage_delivery import _record, rows  # noqa: F401  (rows: a fixture)

_RESET = b"\x01\x00\x00\x00\x00\x00\x00\x00"  # SO_LINGER on, 0 s


class _Answers:
    """Answers ``/<bytes a message>/<messages>/<declared or chunked>``, a record held for it."""

    def __init__(self, rows) -> None:  # noqa: F811
        self._rows = rows

    async def __call__(self, scope, receive, send) -> None:
        size, count, how = scope["path"].strip("/").split("/")
        with audit_identity_scope("ann", "http", scope["state"]["answer"]):
            self._rows.enqueue(_record("ann"))
        length = [(b"content-length", b"%d" % (int(size) * int(count)))]
        headers = length if how == "declared" else []
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        for at in range(1, int(count) + 1):
            body = b"x" * int(size)
            await send({"type": "http.response.body", "body": body, "more_body": at < int(count)})


@pytest.fixture
def answers(serve, rows):  # noqa: F811
    def start(mode, **env):
        return serve(mode, around=lambda _app: AnswerMiddleware(_Answers(rows)), **env)

    return start


def _small_client(port: int) -> socket.socket:
    """One whose own buffer takes little of what it does not read."""
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    sock.settimeout(20)
    sock.connect(("127.0.0.1", port))
    return sock


def _written(rows) -> list[int]:  # noqa: F811
    until = time.monotonic() + 10
    while not rows.written and time.monotonic() < until:
        time.sleep(0.02)
    return [row["bytes_sent"] for row in rows.written]


def _ask(path: str, *more: bytes) -> bytes:
    return b"\r\n".join([b"GET %s HTTP/1.1" % path.encode(), b"Host: x", *more, b"", b""])


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("how", ["declared", "chunked"])
@pytest.mark.parametrize(("size", "count"), [(20_000_000, 1), (500_000, 40)])
def test_a_client_that_leaves_is_not_counted_what_it_was_not_sent(
    answers,
    rows,  # noqa: F811
    mode,
    how,
    size,
    count,
):
    served = answers(mode)
    with _small_client(served.port) as sock:
        sock.sendall(_ask(f"/{size}/{count}/{how}"))
        got = len(sock.recv(3000))
        time.sleep(0.5)  # every buffer on the way is full
        assert not rows.written, "recorded before its client had it"
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, _RESET)
    (recorded,) = _written(rows)
    # A server's send buffer grows to 4 MB or so; the answer is 20 MB.
    assert got - 200 <= recorded < 10_000_000


@pytest.mark.parametrize("mode", MODES)
def test_an_answer_the_servers_own_buffers_hold_is_not_counted_whole(
    answers,
    rows,  # noqa: F811
    mode,
    monkeypatch,
):
    """300 kB, all of it the server's to send within a moment, and the client's socket full."""
    served = answers(mode)
    with _small_client(served.port) as sock:
        # The buffers between the two take the first answers; the last finds them full.
        taken = 0
        asked = _ask("/300000/1/declared")
        for at in range(1, 41):
            sock.sendall(asked)
            time.sleep(0.05)
            if len(rows.written) < at:
                break
            taken += 300_000
        else:
            pytest.fail("40 answers nobody reads were all taken")
        time.sleep(0.5)
        assert sum(row["bytes_sent"] for row in rows.written) == taken
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, _RESET)
    until = time.monotonic() + 10
    while len(rows.written) < at and time.monotonic() < until:
        time.sleep(0.02)
    assert rows.written[-1]["bytes_sent"] < 300_000


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("how", ["declared", "chunked"])
def test_a_slow_client_that_takes_it_all_is_counted_all(answers, rows, mode, how):  # noqa: F811
    served = answers(mode)
    with _small_client(served.port) as sock:
        sock.sendall(_ask(f"/500000/30/{how}", b"Connection: close"))
        _until(sock, b"\r\n\r\n")
        time.sleep(1.5)
        assert not rows.written
        _read_all(sock)
    assert _written(rows) == [15_000_000]


@pytest.mark.parametrize("mode", MODES)
def test_each_answer_of_a_kept_connection_has_its_own_bytes(answers, rows, mode):  # noqa: F811
    served = answers(mode)
    with served.connect() as sock:
        for at, size in enumerate((10, 200_000, 7), 1):
            sock.sendall(_ask(f"/{size}/1/declared"))
            _until(sock, b"\r\n\r\n" + b"x" * size)
            until = time.monotonic() + 10
            while len(rows.written) < at and time.monotonic() < until:
                time.sleep(0.01)
            assert rows.written[-1]["bytes_sent"] == size
    assert len(rows.written) == 3


@pytest.mark.parametrize("mode", MODES)
def test_answers_asked_for_at_once_have_their_own_bytes(answers, rows, mode):  # noqa: F811
    """A chunked request and two behind it, written before the first is answered."""
    served = answers(mode)
    first = (
        b"POST /1000/3/chunked HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n"
    )
    with served.connect() as sock:
        sock.sendall(first + _ask("/50/1/declared") + _ask("/9/1/declared", b"Connection: close"))
        _read_all(sock)
    until = time.monotonic() + 10
    while len(rows.written) < 3 and time.monotonic() < until:
        time.sleep(0.01)
    assert [row["bytes_sent"] for row in rows.written] == [3000, 50, 9]


@pytest.mark.parametrize("mode", MODES)
def test_a_tls_answer_is_counted(answers, rows, certificate, mode):  # noqa: F811
    served = answers(mode, **certificate)
    with _client_tls(certificate).wrap_socket(
        served.connect(), server_hostname="127.0.0.1"
    ) as sock:
        sock.sendall(_ask("/100000/3/chunked", b"Connection: close"))
        try:
            while sock.recv(65536):
                pass
        except ssl.SSLEOFError:
            pass  # the end of the connection, which is all that is waited for
    assert _written(rows) == [300_000]


def test_a_tls_client_that_leaves_is_not_counted_what_it_was_not_sent(
    answers,
    rows,  # noqa: F811
    certificate,  # noqa: F811
):
    served = answers("compiled", **certificate)
    plain = _small_client(served.port)
    with _client_tls(certificate).wrap_socket(plain, server_hostname="127.0.0.1") as sock:
        sock.sendall(_ask("/20000000/1/declared"))
        sock.recv(3000)
        time.sleep(0.5)
        assert not rows.written
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, _RESET)
    (recorded,) = _written(rows)
    assert 0 < recorded < 10_000_000


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("parted", [False, True], ids=["of the same part", "of a part before"])
def test_a_record_made_after_its_frame_was_sent_does_not_wait_for_the_next(
    serve,  # noqa: F811
    rows,  # noqa: F811
    mode,
    parted,
):
    """A subscription's opening frame has no record; what is then read for no frame is recorded
    while the connection is quiet, not at its next frame or its end."""
    quiet = threading.Event()

    async def subscription(scope, receive, send) -> None:
        answer = scope["state"]["answer"]
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b": open\n\n", "more_body": True})
        if parted:
            answer.part()
        with audit_identity_scope("ann", "http", answer):
            rows.enqueue(_record("ann"))
        answer.part()
        while not quiet.is_set():
            await asyncio.sleep(0.01)
        await send({"type": "http.response.body", "body": b""})

    served = serve(mode, around=lambda _app: AnswerMiddleware(subscription))
    with served.connect() as sock:
        sock.sendall(_ask("/events"))
        _until(sock, b": open\n\n")
        try:
            until = time.monotonic() + 3
            while not rows.written and time.monotonic() < until:
                time.sleep(0.02)
            assert [row["bytes_sent"] for row in rows.written] == [0 if parted else 8]
        finally:
            quiet.set()
