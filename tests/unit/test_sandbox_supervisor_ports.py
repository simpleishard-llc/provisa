# Copyright (c) 2026 Kenneth Stott
# Canary: 7c2e9d14-5a3b-4f86-b0e1-9d4a6c8f2b37
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The sandbox supervisor's child ports (REQ-2006, amended 2026-11-30): a child is never given a
port another process still listens on -- a child being stopped, or anything else on the machine --
so no child fails at its bind."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
import http.client
import os
import socket
import sys
import time
from pathlib import Path

import httpx
import pytest

from provisa.core.sandbox_pg_budget import CHILD_POOL_FLOOR, child_connections
from provisa.sandbox_supervisor import Supervisor, SupervisorError

#: A child: answers /live on its port; given SLOW_STOP, it takes that many seconds to exit on
#: SIGTERM, listening all the while, as a child finishing its requests does.
_CHILD = """
import os, signal, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = str(os.getpid()).encode()
        self.send_response(200)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _stop(*_):
    def later():
        time.sleep(float(os.environ.get("SLOW_STOP", "0")))
        os._exit(0)

    threading.Thread(target=later).start()


signal.signal(signal.SIGTERM, _stop)
ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
"""

SANDBOX_A, SANDBOX_B = "sbx0123456789ab", "sbxba9876543210"


def _ports(count: int) -> range:
    from provisa.core.port_lease import lease_run

    first = lease_run(count)
    return range(first, first + count)


async def _probe(port: int) -> bool:
    try:
        async with httpx.AsyncClient(timeout=1.0) as client:
            return (await client.get(f"http://127.0.0.1:{port}/live")).status_code == 200
    except httpx.HTTPError:
        return False


#: How long a test waits for a ready child's answer: the supervisor's ready limit in these tests.
_ANSWER_LIMIT_S = 20.0


async def _live(port: int) -> int:
    """The status a ready child answers ``/live`` with: one request, its error raised. Not
    ``_probe``, whose one second is made for the supervisor's repeated readiness probe and runs
    out while a loaded worker's event loop stalls (run 52768577105). A child that serves one
    connection at a time never answers while a silent one is open, however long this waits."""
    async with httpx.AsyncClient(timeout=_ANSWER_LIMIT_S) as client:
        return (await client.get(f"http://127.0.0.1:{port}/live")).status_code


def _supervisor(tmp_path: Path, ports: range, *, slow_stop_s: float = 0.0) -> Supervisor:
    script = tmp_path / "child.py"
    script.write_text(_CHILD)
    return Supervisor(
        lambda _org, port: [sys.executable, str(script), str(port)],
        ports,
        _probe,
        admit=lambda _org: None,
        max_children=len(ports),
        telemetry_root=tmp_path / "telemetry",
        pg_connections=len(ports) * child_connections(CHILD_POOL_FLOOR),
        starts_at_once=len(ports),
        ready_timeout_s=_ANSWER_LIMIT_S,
        env={**os.environ, "SLOW_STOP": str(slow_stop_s)},
    )


_PID_TIMEOUT_S = 2.0


def _read_pid(port: int) -> int:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=_PID_TIMEOUT_S)
    try:
        connection.request("GET", "/")
        return int(connection.getresponse().read())
    finally:
        connection.close()


async def _pid(port: int) -> int:
    """The pid the child on ``port`` answers with, read on a thread: its connect waits on the
    socket, not on the event loop's timer, so a stall of the loop cannot time it out."""
    return await asyncio.to_thread(_read_pid, port)


async def test_reading_a_childs_pid_survives_a_stalled_event_loop(tmp_path):
    """A loaded worker's loop can stall past a client timeout (a long garbage collection, another
    test's thread holding the GIL). An asyncio connect then times out on its own timer even though
    the kernel completed the handshake meanwhile (a CI shard's ConnectTimeout on a child that had
    just answered /live), so reading a child's pid must not depend on the loop's timing."""
    supervisor = _supervisor(tmp_path, _ports(1))
    try:
        child = await supervisor.ensure(SANDBOX_A)
        asyncio.get_running_loop().call_later(0.0, time.sleep, _PID_TIMEOUT_S + 0.5)
        assert await _pid(child.port) == child.pid
    finally:
        await supervisor.stop_all()


async def test_a_child_answers_while_another_connection_sends_nothing(tmp_path):
    """A probe that gave up after its handshake leaves a connection that sends no request: the
    fake child still answers the next one, as a real child (uvicorn) does."""
    supervisor = _supervisor(tmp_path, _ports(1))
    try:
        child = await supervisor.ensure(SANDBOX_A)
        with socket.create_connection(("127.0.0.1", child.port)):
            assert await _live(child.port) == 200
    finally:
        await supervisor.stop_all()


async def test_a_port_still_held_by_a_child_being_stopped_is_not_given_to_another(tmp_path):
    supervisor = _supervisor(tmp_path, _ports(3), slow_stop_s=3.0)
    try:
        first = await supervisor.ensure(SANDBOX_A)
        stopping = asyncio.create_task(supervisor.stop(SANDBOX_A))
        for _ in range(100):  # the stop has taken it off the routes; its process still listens
            if SANDBOX_A not in supervisor.routes():
                break
            await asyncio.sleep(0.01)
        assert SANDBOX_A not in supervisor.routes()
        assert first.process is not None and first.process.returncode is None
        second = await supervisor.ensure(SANDBOX_B)
        assert second.port != first.port
        assert await _pid(second.port) == second.pid
        assert await stopping
        # Once the stopped child has exited its port is free again, and given out.
        assert await supervisor.stop(SANDBOX_B)
        assert (await supervisor.ensure(SANDBOX_A)).port == first.port
    finally:
        await supervisor.stop_all()


async def test_a_port_another_process_listens_on_is_skipped(tmp_path):
    ports = _ports(3)
    with socket.socket() as foreign:
        foreign.bind(("127.0.0.1", ports[0]))
        foreign.listen()
        supervisor = _supervisor(tmp_path, ports)
        try:
            child = await supervisor.ensure(SANDBOX_A)
            assert child.port == ports[1]
            assert await _pid(child.port) == child.pid
        finally:
            await supervisor.stop_all()


async def test_with_every_free_port_held_elsewhere_an_open_is_refused_by_name(tmp_path):
    ports = _ports(1)
    with socket.socket() as foreign:
        foreign.bind(("127.0.0.1", ports[0]))
        foreign.listen()
        supervisor = _supervisor(tmp_path, ports)
        try:
            with pytest.raises(SupervisorError) as refused:
                await supervisor.ensure(SANDBOX_A)
            assert (refused.value.status, refused.value.code) == (503, "sandbox.no_free_port")
            assert SANDBOX_A not in supervisor.routes()
        finally:
            await supervisor.stop_all()
