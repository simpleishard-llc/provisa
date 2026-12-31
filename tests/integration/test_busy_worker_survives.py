# Copyright (c) 2026 SimpleIsHard LLC
# Canary: fe7faabe-8086-4810-8050-3b5e2df5ef26
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a worker that is busy keeps its connections, and one that is stuck is replaced, at
the limit the product ships (REQ-1900).

uvicorn's supervisor kills a worker that does not answer its ping in time. The launch waits as
``docker-compose.app.yml`` says to (tests/shipped_launch.py)."""

# Requirements: REQ-1900

from __future__ import annotations

import json
import os
import select
import signal
import socket
import time
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from tests.integration import worker_boot_harness
from tests.integration.worker_boot_harness import WorkerBoot
from tests.shipped_launch import worker_healthcheck_s

pytestmark = [pytest.mark.integration]

#: Longer than uvicorn's own limit of 5 s: what a full garbage collection of a large graph takes.
_BUSY_S = 12
#: Bolt's preamble and four versions; the server answers with the four bytes of the one it picks.
_BOLT_HELLO = bytes.fromhex("6060b017" + "00000405" + "00000404" + "00000004" + "00000003")


@contextmanager
def _launched() -> Iterator[WorkerBoot]:
    boot = WorkerBoot(
        2,
        pg_host=os.environ.get("PG_HOST", "localhost"),
        pg_port=int(os.environ.get("PG_PORT", "5432")),
        app="tests.busy_worker_main:app",
    )
    boot.create_database()
    try:
        boot.start()
        boot.wait_all_ready()
        yield boot
    finally:
        boot.cleanup()


@pytest.fixture(scope="module")
def server():
    with _launched() as boot:
        yield boot


def _bolt_clients(boot: WorkerBoot) -> list[socket.socket]:
    """Connections spread over both workers: each accepts on a socket of its own (REQ-1900)."""
    clients = []
    for _ in range(24):
        client = socket.create_connection(("127.0.0.1", boot.ports["bolt"]), timeout=30)
        client.sendall(_BOLT_HELLO)
        assert len(client.recv(4)) == 4
        clients.append(client)
    return clients


def _lost(clients: list[socket.socket]) -> int:
    """How many the server closed: nothing was asked on any, so one that is readable has ended."""
    return len(select.select(clients, [], [], 0)[0])


def _hold(boot: WorkerBoot) -> int:
    """One worker held for ``_BUSY_S``; the worker that answers for it."""
    url = f"http://127.0.0.1:{boot.ports['http']}/test/hold?seconds={_BUSY_S}"
    with urllib.request.urlopen(url, timeout=60) as answer:
        return json.loads(answer.read())["pid"]


def test_a_busy_worker_keeps_its_connections(server):
    workers = set(server.worker_pids())
    clients = _bolt_clients(server)
    try:
        assert _hold(server) in workers
        time.sleep(2)  # the supervisor asks each worker again
        assert _lost(clients) == 0
    finally:
        for client in clients:
            client.close()
    assert set(server.worker_pids()) == workers
    assert "died" not in server.log_text()


def test_uvicorns_own_limit_kills_the_same_worker(monkeypatch):
    """What the shipped limit is for: at 5 s its request fails and its other clients are cut off."""
    monkeypatch.setattr(worker_boot_harness, "WORKER_HEALTHCHECK_S", 5)
    with _launched() as boot:
        before = boot.log_text().count("] died")
        clients = _bolt_clients(boot)
        try:
            with pytest.raises(OSError):
                _hold(boot)
            time.sleep(2)
            assert 0 < _lost(clients) < len(clients)
        finally:
            for client in clients:
                client.close()
        assert boot.log_text().count("] died") == before + 1


def test_a_stuck_worker_is_replaced(server):
    workers = set(server.worker_pids())
    stuck = min(workers)
    os.kill(stuck, signal.SIGSTOP)  # answers nothing, and does not end
    limit = worker_healthcheck_s()
    began = time.monotonic()
    while f"Child process [{stuck}] died" not in server.log_text():
        assert time.monotonic() - began < limit + 30, "a stuck worker was left in place"
        time.sleep(1)
    assert time.monotonic() - began > limit - 10
    while len(server.ready_pids() - {stuck}) < 2:
        assert time.monotonic() - began < limit + 180, server.log_text()[-3000:]
        time.sleep(1)
    assert workers - {stuck} < set(server.worker_pids())
