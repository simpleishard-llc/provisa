# Copyright (c) 2026 Kenneth Stott
# Canary: a9cb459f-e338-41c5-8887-e316331c4a3a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""Reaching every worker process of a product (REQ-1900, REQ-2396).

Provisa's workers each listen on the public port, and the kernel gives a new connection to one of
them. A throughput step is warm only when every worker has answered the read before, and a cold
first request is a worker's, so connections are opened until each worker holds one: whose one is,
is read from the sockets (the process holding the other end). The other products are one process.
"""

from __future__ import annotations

import http.client
import json
import time
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import competitor_stack as cs
from loadgen import data_size

TIMEOUT_S = 600.0
MOST_CONNECTIONS = 4000
# A connection no worker has accepted in this long is reported as a stall.
STALL_S = 5.0


def times_for(rows: int) -> int:
    """How many times a worker answers a read of ``rows`` before it is timed."""
    return 20 if rows <= 1_000 else 3


def holder(port: int, client_port: int, pids: frozenset[int]) -> int | None:
    """The process of ``pids`` that holds the server's end of a connection, None while it has not
    accepted it."""
    import psutil

    for pid in pids:
        for c in psutil.Process(pid).net_connections(kind="tcp"):
            if c.raddr and c.laddr.port == port and c.raddr.port == client_port:
                return pid
    return None


def doing(pids: frozenset[int]) -> str:
    """What each of ``pids`` is doing: its state, threads and CPU seconds so far, and the
    connections waiting in each listening socket's queue (``ss``)."""
    import subprocess

    import psutil

    states = []
    for pid in sorted(pids):
        proc = psutil.Process(pid)
        cpu = proc.cpu_times()
        states.append(
            f"{pid} {proc.status()} {proc.num_threads()} threads {cpu.user + cpu.system:.1f} s"
        )
    queues = subprocess.run(["ss", "-ltnp"], capture_output=True, text=True, check=True).stdout
    return "; ".join(states) + "\n" + queues


def connections_by_worker(stack: cs.Stack, product: str) -> dict[int, http.client.HTTPConnection]:
    """One open connection to each worker of Provisa, by its pid; any other product's one
    process is given as 0."""
    at = urlsplit(stack.url(product))
    assert at.hostname is not None and at.port is not None

    def opened() -> http.client.HTTPConnection:
        conn = http.client.HTTPConnection(at.hostname, at.port, timeout=TIMEOUT_S)  # type: ignore[arg-type]
        conn.connect()
        return conn

    if product != "provisa":
        return {0: opened()}
    pids = frozenset(cs.cgroup_affinities(stack.cgroups["provisa"]))
    held: dict[int, http.client.HTTPConnection] = {}
    spare = []
    while len(held) < stack.workers:
        if len(held) + len(spare) >= MOST_CONNECTIONS:
            raise RuntimeError(f"{len(held)} of {stack.workers} workers took a connection")
        conn = opened()
        port = conn.sock.getsockname()[1]
        began = time.monotonic()
        told = False
        while (pid := holder(at.port, port, pids)) is None:
            waited = time.monotonic() - began
            if waited > TIMEOUT_S:
                raise RuntimeError(f"no worker accepted a connection in {TIMEOUT_S:.0f} s")
            if waited > STALL_S and not told:
                # A worker that accepts nothing for this long is stalled: what each was doing is
                # printed, and the wait goes on as a request's would.
                print(
                    f"{product}: no worker accepted a connection in {STALL_S:.0f} s; {doing(pids)}"
                )
                told = True
            time.sleep(0.002)
        if told:
            print(
                f"{product}: a worker accepted the connection after {time.monotonic() - began:.1f} s"
            )
        if pid in held:
            spare.append(conn)
        else:
            held[pid] = conn
    for conn in spare:
        conn.close()
    return held


def _ask(
    conn: http.client.HTTPConnection, path: str, body: bytes, headers: Mapping[str, str]
) -> tuple[float, int, bytes]:
    began = time.perf_counter()
    conn.request("POST", path, body, {"Content-Type": "application/json", **headers})
    answer = conn.getresponse()
    content = answer.read()
    return (time.perf_counter() - began) * 1000, answer.status, content


def warm(
    stack: cs.Stack,
    product: str,
    body: Mapping[str, Any],
    headers: Mapping[str, str],
    expect_bytes: int,
    times: int,
) -> list[list[float]]:
    """Every worker answers ``body`` ``times`` times: each worker's times in milliseconds, its
    first request first."""
    document, path = json.dumps(dict(body)).encode(), urlsplit(stack.url(product)).path
    out = []
    for conn in connections_by_worker(stack, product).values():
        took = []
        for _ in range(times):
            ms, status, answer = _ask(conn, path, document, headers)
            if status != 200 or data_size(answer) != expect_bytes:
                raise RuntimeError(
                    f"{product}: a warm-up answer of HTTP {status}, {data_size(answer)} bytes, the "
                    f"checked one was {expect_bytes}: {answer[:300]!r}"
                )
            took.append(ms)
        conn.close()
        out.append(took)
    return out
