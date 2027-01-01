# Copyright (c) 2026 Kenneth Stott
# Canary: e1c94a37-5d08-4b62-8f7e-2a6b0d3c9f15
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Each worker serves HTTP on its own SO_REUSEPORT socket on the public port (REQ-1900).

uvicorn's workers share one accept socket and connections pile onto a few of them. A socket per
worker lets the kernel spread connections, as it already does for pgwire, gRPC, Bolt and MCP."""

# Requirements: REQ-1900, REQ-2404, REQ-2410

from __future__ import annotations

import asyncio
import http.client
import json
import os
import socket
import subprocess
import sys
import threading
import time

import pytest

from provisa.api import http_listener
from provisa.api.http_listener import WorkerHttpListener, configured_address
from provisa.core.port_lease import lease_port
from tests.open_descriptors import in_its_own_process, open_not_files


def _app(name: str, delay: float = 0.0):
    async def app(scope, receive, send):
        if scope["type"] != "http":
            return
        await asyncio.sleep(delay)
        body = json.dumps({"server": name, "client": scope["client"][0]}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-length", str(len(body)).encode())],
            }
        )
        await send({"type": "http.response.body", "body": body})

    return app


class _Worker:
    """A worker process's event loop, on a thread, with its HTTP listener started on it."""

    def __init__(self, name: str, port: int, delay: float = 0.0) -> None:
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._thread.start()
        self.listener = self._call(self._start(name, port, delay))

    async def _start(self, name, port, delay):
        listener = WorkerHttpListener(_app(name, delay), "127.0.0.1", port)
        listener.start()
        return listener

    def _call(self, coro, timeout: float = 30.0):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def stop(self) -> None:
        self._call(self.listener.stop())
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(timeout=10)
        self.loop.close()  # its epoll and self-pipe


def _get(port: int, headers: dict | None = None) -> dict:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("GET", "/", headers=headers or {})
        resp = conn.getresponse()
        assert resp.status == 200
        return json.loads(resp.read())
    finally:
        conn.close()


@pytest.fixture(autouse=True, params=["python", "compiled"])
def _listener(request, monkeypatch):
    """Every test here runs with uvicorn's own listener and with the compiled one (REQ-2404)."""
    if request.param == "python":
        monkeypatch.setattr(http_listener, "compiled_listener_on", lambda: False)
    return request.param


@pytest.fixture
def workers():
    started: list[_Worker] = []

    def _start(name: str, port: int, delay: float = 0.0) -> _Worker:
        w = _Worker(name, port, delay)
        started.append(w)
        return w

    yield _start
    for w in started:
        if w._thread.is_alive():
            w.stop()


def _left_open(count: int) -> set[tuple[int, int, int]]:
    """What ``count`` workers started and stopped leave open, their loops still held: what a stop
    leaves open, not what the collector would close."""
    before = open_not_files()
    stopped = [_Worker(f"w{n}", lease_port()) for n in range(count)]
    loops = [worker.loop for worker in stopped]
    for worker in stopped:
        worker.stop()
    del stopped
    left = open_not_files() - before
    del loops
    return left


def _stopped_workers_leave_none_open(listener: str) -> None:
    with pytest.MonkeyPatch.context() as patched:
        if listener == "python":
            patched.setattr(http_listener, "compiled_listener_on", lambda: False)
        _Worker("w", lease_port()).stop()  # what one start opens once per process
        four, one = _left_open(4), _left_open(1)
    assert len(four) <= len(one) <= 1, f"four left {four}, one left {one}"


def test_a_stopped_worker_leaves_no_descriptor_open(_listener):
    """A test process starts many of these workers; each one's loop left open counts toward
    select()'s 1,024 descriptors in every later test of the process. The compiled listener's
    latest start keeps one descriptor until the next start, so what counts is that four leave no
    more open than one."""
    in_its_own_process(_stopped_workers_leave_none_open, _listener)


def test_what_another_thread_opens_is_not_counted_as_the_workers(tmp_path, _listener):
    """The threads earlier tests leave in the process open descriptors of their own at any time
    (run 52329097817: a directory, open while four workers were started and stopped)."""
    opened: list[int] = []
    checked = threading.Event()

    def open_until_checked():
        while not checked.wait(0.001) and len(opened) < 200:
            opened.append(os.open(tmp_path, os.O_RDONLY))

    other = threading.Thread(target=open_until_checked)
    other.start()
    try:
        test_a_stopped_worker_leaves_no_descriptor_open(_listener)
    finally:
        checked.set()
        other.join()
        for descriptor in opened:
            os.close(descriptor)
    assert opened


def test_a_worker_serves_the_app_on_its_own_listener(workers):
    port = lease_port()
    workers("w1", port)
    assert _get(port)["server"] == "w1"


def test_two_workers_listen_on_the_same_public_port(workers):
    port = lease_port()
    workers("w1", port)
    workers("w2", port)  # no "address already in use"
    served = {_get(port)["server"] for _ in range(20)}
    # Which listener the kernel hands a connection to is the kernel's choice (Linux spreads
    # them; darwin gives them all to one), but every request is answered by one of the two.
    assert served and served <= {"w1", "w2"}


def test_proxy_headers_are_honoured_from_a_trusted_proxy(workers):
    port = lease_port()
    workers("w1", port)
    assert _get(port, {"X-Forwarded-For": "203.0.113.9"})["client"] == "203.0.113.9"


def test_stopping_lets_an_in_flight_request_finish_and_then_refuses_new_ones(workers):
    port = lease_port()
    worker = workers("w1", port, delay=0.5)
    answers: list[dict] = []
    in_flight = threading.Thread(target=lambda: answers.append(_get(port)))
    in_flight.start()
    time.sleep(0.15)  # the request is being served
    worker.stop()
    in_flight.join(timeout=10)
    assert answers and answers[0]["server"] == "w1"
    with pytest.raises(OSError):
        _get(port)


def test_the_launcher_names_the_public_address(monkeypatch):
    monkeypatch.delenv("PROVISA_HTTP_LISTEN", raising=False)
    assert configured_address() is None  # uvicorn's own socket is the public one
    monkeypatch.setenv("PROVISA_HTTP_LISTEN", "0.0.0.0:8001")
    assert configured_address() == ("0.0.0.0", 8001)


def test_the_listener_does_not_run_the_apps_lifespan_a_second_time():
    port = lease_port()
    listener = WorkerHttpListener(_app("w1"), "127.0.0.1", port)
    try:
        assert listener._server.config.lifespan == "off"
        assert listener._server.config.proxy_headers is True
    finally:
        listener._sock.close()


def test_the_module_needs_only_uvicorn():
    """It is loaded by path, without the application, to measure the connection spread in a
    Linux container (tests/integration/http_listener_spread_check.py)."""
    load = (
        "import importlib.util, sys\n"
        "sys.modules['provisa'] = None  # an import of it fails\n"
        "spec = importlib.util.spec_from_file_location('http_listener', sys.argv[1])\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(module)\n"
        "module.WorkerHttpListener(None, '127.0.0.1', 0)._sock.close()\n"
    )
    subprocess.run([sys.executable, "-c", load, http_listener.__file__], check=True)


def test_a_request_that_does_not_end_holds_a_stop_up_for_a_set_time_alone(workers, monkeypatch):
    monkeypatch.setattr(http_listener, "REQUESTS_END_S", 1)
    port = lease_port()
    worker = workers("w1", port, delay=60)
    with socket.create_connection(("127.0.0.1", port), timeout=10) as client:
        client.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
        time.sleep(0.3)  # the request is being served
        begun = time.monotonic()
        worker.stop()
        assert 0.9 <= time.monotonic() - begun < 5.0
