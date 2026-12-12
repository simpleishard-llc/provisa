# Copyright (c) 2026 Kenneth Stott
# Canary: 7bbb98d2-61b0-4416-a3df-c79d4335dc93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006: the control plane's machine goes silent while a server holds one of its advisory locks,
and every other server can still start.

cloud.provisa.dev, 2026-12-12: a server took the trigger-install lock at 04:09:31 UTC, the machine
with the control-plane database was suspended at 04:10:42 and resumed at 10:51, and the holder's
session still held the lock: its work under the lock waited on a connection that would never
answer. Here the PostgreSQL is a container of the test's own. Its network taken down is what a
suspended machine is to its peers (a paused container's kernel still answers their keepalives);
paused, it is a server that accepts packets and does nothing."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
import subprocess
import threading
import time
import uuid
from collections.abc import Iterator

import pytest
import sqlalchemy as sa

from provisa.core import boot_lock, database
from provisa.core.database import (
    Database,
    control_plane_lock_connection,
    create_engine_from_url,
    take_pg_session_lock,
)

pytestmark = [pytest.mark.integration]

_IMAGE = "postgres:17.11"
_NET_IMAGE = "redis:7-alpine"  # only for its busybox `ip`, run in the server's network
_KEY = 0x7E57_2006_1212


def _docker(*args: str) -> str:
    return subprocess.run(
        ["docker", *args], check=True, capture_output=True, text=True
    ).stdout.strip()


class _Machine:
    """The control plane's machine, reached at its own address: a port published on the host would
    be answered by the host's proxy whatever happens to the container."""

    def __init__(self, name: str) -> None:
        self.name = name
        address = _docker(
            "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", name
        )
        self.url = f"postgresql+psycopg://postgres:p@{address}:5432/postgres"

    def network(self, state: str) -> None:
        _docker(
            *("run", "--rm", "--network", f"container:{self.name}", "--cap-add", "NET_ADMIN"),
            *("--entrypoint", "ip", _NET_IMAGE, "link", "set", "eth0", state),
        )

    def pause(self) -> None:
        _docker("pause", self.name)

    def unpause(self) -> None:
        _docker("unpause", self.name)


@pytest.fixture
def machine() -> Iterator[_Machine]:
    name = f"provisa-suspend-{uuid.uuid4().hex[:8]}"
    _docker("pull", "-q", _NET_IMAGE)
    _docker(
        *("run", "-d", "--name", name, "-e", "POSTGRES_PASSWORD=p", _IMAGE),
        *("-c", "log_connections=on", "-c", "log_disconnections=on"),
        *("-c", "log_line_prefix=%m [%p] "),
    )
    try:
        found = _Machine(name)
        deadline = time.monotonic() + 120
        while True:
            engine = create_engine_from_url(found.url)
            try:
                with engine.connect():
                    break
            except sa.exc.OperationalError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)
            finally:
                engine.dispose()
        yield found
    finally:
        # Shown with a failure: what the server saw of its sessions ending.
        logs = subprocess.run(["docker", "logs", name], capture_output=True, text=True)
        print(logs.stdout + logs.stderr)
        subprocess.run(["docker", "rm", "-f", "-v", name], check=False, capture_output=True)


class _Server(threading.Thread):
    """A server at work under a lock: ``failed`` is what its work ended with."""

    def __init__(self, work) -> None:
        super().__init__(daemon=True)
        self._work = work
        self.failed: BaseException | None = None

    def run(self) -> None:
        try:
            self._work()
        except BaseException as exc:
            self.failed = exc


def _working_under_the_lock(url: str, at_work: threading.Event) -> None:
    """Take the lock as a boot step does and run a statement the server never finishes."""
    engine = create_engine_from_url(url)

    async def _work() -> None:
        async with Database(engine, "stuck").acquire() as conn:
            async with conn.advisory_lock(_KEY):
                at_work.set()
                await conn.execute("SELECT pg_sleep(600)")

    try:
        asyncio.run(_work())
    finally:
        engine.dispose()


def test_a_lock_is_free_again_after_its_databases_machine_went_silent(machine, monkeypatch):
    # The product's minute, in seconds.
    for name, value in (("IDLE_S", 2), ("INTERVAL_S", 1), ("PROBES", 3), ("UNACKED_MS", 5_000)):
        monkeypatch.setattr(database, f"_TCP_{name}", value, raising=False)
    at_work = threading.Event()
    stuck = _Server(lambda: _working_under_the_lock(machine.url, at_work))
    stuck.start()
    assert at_work.wait(30)
    time.sleep(1)  # its statement is on the server
    capture = subprocess.Popen(
        ["sudo", "timeout", "40", "tcpdump", "-ttttnni", "docker0", "tcp port 5432 or arp or icmp"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    machine.network("down")
    try:
        stuck.join(45)
        assert not stuck.is_alive(), "the holder still waits on a connection that is dead"
        assert isinstance(stuck.failed, sa.exc.OperationalError)
    finally:
        print("up at", time.time())
        machine.network("up")
        print("is up at", time.time())
    for _ in range(12):
        try:
            with control_plane_lock_connection(machine.url):
                print("connected", time.time())
        except sa.exc.OperationalError as exc:
            print("refused", time.time(), str(exc.orig)[:160])
        time.sleep(0.5)
    print(_docker("exec", machine.name, "cat", "/proc/net/tcp", "/proc/net/route"))
    print(capture.communicate()[0])
    raise AssertionError("diagnosis")


def test_a_boot_stuck_on_a_paused_database_lets_the_next_server_start(machine, monkeypatch):
    monkeypatch.setattr(boot_lock, "BOOT_LOCK_HOLD_S", 5.0, raising=False)
    monkeypatch.setattr(boot_lock, "BOOT_LOCK_WAIT_S", 30.0)
    at_work = threading.Event()

    def _boot() -> None:
        engine = create_engine_from_url(machine.url)
        with boot_lock.control_plane_boot_lock(machine.url), engine.connect() as conn:
            at_work.set()
            conn.execute(sa.text("SELECT pg_sleep(600)"))

    stuck = _Server(_boot)
    stuck.start()
    assert at_work.wait(30)
    time.sleep(1)
    machine.pause()
    time.sleep(15)
    machine.unpause()
    with boot_lock.control_plane_boot_lock(machine.url):
        pass


def test_a_step_stuck_on_a_paused_database_ends_and_frees_its_lock(machine):
    at_work = threading.Event()
    engine = create_engine_from_url(machine.url)

    async def _work() -> None:
        async with Database(engine, "stuck").acquire() as conn:
            async with conn.advisory_lock(_KEY, hold_s=5.0):
                at_work.set()
                await conn.execute("SELECT pg_sleep(600)")

    stuck = _Server(lambda: asyncio.run(_work()))
    stuck.start()
    assert at_work.wait(30)
    time.sleep(1)
    machine.pause()
    try:
        stuck.join(45)
        assert not stuck.is_alive(), "the holder still waits on a database that does nothing"
        assert isinstance(stuck.failed, database.AdvisoryLockHoldExpired)
    finally:
        machine.unpause()
    with control_plane_lock_connection(machine.url) as next_server:
        take_pg_session_lock(next_server, _KEY, 20.0)
    engine.dispose()
