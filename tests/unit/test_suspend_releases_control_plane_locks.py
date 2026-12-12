# Copyright (c) 2026 Kenneth Stott
# Canary: 6d0e2b71-9a4c-4f3e-b8d5-1c7a3e9f2b40
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006: a suspended VM never holds a control-plane lock that blocks another node.

On cloud-dev, 2026-11-29 18:24 UTC, the sandbox VM took the org-schemas lock
(``pg_advisory_lock(5787775703140483383)``, the registry view's rebuild) and suspended itself
seconds later; its frozen session kept the lock, and the coordinator's boot waited in
``refresh_org_registry_view`` for fifteen minutes until the session was terminated by hand.

The control plane is modelled here: sessions that open and close, session advisory locks keyed by
one bigint, the server's ``lock_timeout`` and the holders ``pg_locks`` names."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
import re
import socket
from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import OperationalError

from provisa.core import database
from provisa.core.database import AdvisoryLockTimeout, Capabilities, Connection
from provisa.core.org_registry_view import ORG_SCHEMAS_LOCK_KEY, refresh_org_registry_view


class _LockNotAvailable(Exception):
    sqlstate = "55P03"


class _Server:
    """Sessions by pid, the session advisory locks each holds, and each session's lock_timeout."""

    def __init__(self) -> None:
        self.next_pid = 100
        self.open: set[int] = set()
        self.locks: dict[int, int] = {}  # key -> holding pid
        self.timeouts: dict[int, int] = {}
        self.busy_rows: list[tuple] = []

    @contextmanager
    def session(self, engine):
        self.next_pid += 1
        pid = self.next_pid
        self.open.add(pid)
        try:
            yield _Session(self, pid)
        finally:
            # A session that ends ends its locks.
            self.open.discard(pid)
            for key in [k for k, holder in self.locks.items() if holder == pid]:
                del self.locks[key]

    def hold(self, key: int) -> int:
        """Another node's session takes ``key`` and keeps it (a frozen VM's)."""
        self.next_pid += 1
        self.open.add(self.next_pid)
        self.locks[key] = self.next_pid
        return self.next_pid


class _Result:
    def __init__(self, rows=(), scalar=None):
        self._rows = list(rows)
        self._scalar = scalar

    def fetchall(self):
        return self._rows

    def scalar(self):
        return self._scalar


class _Session:
    def __init__(self, server: _Server, pid: int) -> None:
        self.server = server
        self.pid = pid

    def execute(self, stmt, params=None):
        sql = str(stmt)
        server = self.server
        if m := re.fullmatch(r"SET lock_timeout = (\d+)", sql):
            server.timeouts[self.pid] = int(m.group(1))
            return _Result()
        if sql == "RESET lock_timeout":
            server.timeouts.pop(self.pid, None)
            return _Result()
        if m := re.fullmatch(r"SELECT pg_(try_)?advisory_lock\((-?\d+)\)", sql):
            key = int(m.group(2))
            holder = server.locks.get(key)
            if holder is None or holder == self.pid:
                server.locks[key] = self.pid
                return _Result(scalar=True)
            if m.group(1):
                return _Result(scalar=False)
            if not server.timeouts.get(self.pid):
                raise AssertionError(f"pg_advisory_lock({key}) would wait without a bound")
            raise OperationalError(sql, {}, _LockNotAvailable())
        if m := re.fullmatch(r"SELECT pg_advisory_unlock\((-?\d+)\)", sql):
            server.locks.pop(int(m.group(1)), None)
            return _Result(scalar=True)
        if "FROM pg_locks" in sql and "pg_stat_activity" in sql and params:
            holder = next(
                (
                    pid
                    for k, pid in server.locks.items()
                    if k & 0xFFFFFFFFFFFFFFFF == (params["hi"] << 32) | params["lo"]
                ),
                None,
            )
            rows = [] if holder is None else [(holder, "10.0.0.7", "provisa", "idle", "18:24")]
            return _Result(rows=rows)
        if "FROM pg_stat_activity" in sql:
            return _Result(rows=server.busy_rows)
        raise AssertionError(f"unexpected statement on a lock session: {sql}")


@pytest.fixture
def server(monkeypatch):
    srv = _Server()
    monkeypatch.setattr(database, "control_plane_lock_connection", srv.session)
    monkeypatch.setattr(database, "_socket_of", lambda sc: socket.socket())
    return srv


_ENGINE = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))


class _PooledConn:
    """A pooled control-plane connection on PostgreSQL: the real ``Connection.advisory_lock``, over
    the reads the registry rebuild makes."""

    advisory_lock = Connection.advisory_lock
    capabilities = Capabilities.for_dialect("postgresql")
    _mysql_get_lock = Connection._mysql_get_lock

    def __init__(self) -> None:
        self._sc = SimpleNamespace(
            engine=_ENGINE, connection=SimpleNamespace(dbapi_connection=None)
        )
        self.sa_connection = self._sc
        self.last_statement_at = 0.0
        self.statements: list[str] = []

    @asynccontextmanager
    async def transaction(self):
        """The rebuild's statements run in one transaction (REQ-1900); the fake has nothing to commit."""
        yield

    async def run_sync(self, fn):
        fn(self._sc)  # no org schema is present, so the reconcile has nothing to alter

    async def fetch(self, sql, *args):
        assert sql == "SELECT id FROM orgs"
        return []

    async def fetchval(self, sql, *args):
        if sql == "SELECT current_schema()":
            return "public"
        if sql == "SELECT to_regclass('public.orgs')":
            return "public.orgs"
        raise AssertionError(sql)

    async def execute(self, sql, *args):
        self.statements.append(sql)
        return ""


class _Handle:
    def __init__(self, search_path=None) -> None:
        self.search_path = search_path
        self.engine = SimpleNamespace(begin=self._begin)

    @contextmanager
    def _begin(self):
        yield None

    def acquire(self):
        conn = _PooledConn()

        class _Held:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *exc):
                return False

        return _Held()


def test_after_the_registry_rebuild_no_session_holds_its_lock(server):
    """The rebuild's lock is held on a session of its own, which ends with the rebuild: nothing
    pooled, idle or suspended later keeps it."""
    seen_inside: list[dict] = []

    async def _with_view(conn):
        seen_inside.append(dict(server.locks))

    asyncio.run(
        refresh_org_registry_view(
            model_db=_Handle("org_default"), admin_db=_Handle(), with_view=_with_view
        )
    )
    assert list(seen_inside[0]) == [ORG_SCHEMAS_LOCK_KEY]  # held while the view is made
    assert server.locks == {}
    assert server.open == set()


def test_a_lock_a_frozen_session_holds_is_refused_by_name_past_its_bound(server):
    """The coordinator's boot waited fifteen minutes on the sandbox VM's frozen session. Waiting
    for a control-plane lock is bounded, and past the bound the wait is refused, naming the holder
    the server lists."""
    holder = server.hold(ORG_SCHEMAS_LOCK_KEY)

    async def _rebuild():
        conn = _PooledConn()
        async with conn.advisory_lock(ORG_SCHEMAS_LOCK_KEY, wait_s=2.5):
            raise AssertionError("taken while another session holds it")

    with pytest.raises(AdvisoryLockTimeout) as refused:
        asyncio.run(_rebuild())
    assert refused.value.key == ORG_SCHEMAS_LOCK_KEY
    assert f"pid {holder} from 10.0.0.7" in str(refused.value)
    assert "2.5s" in str(refused.value)
    # The waiting session asked the server to bound it, and ended with the refusal.
    assert server.open == {holder}


def test_the_registry_rebuild_waits_no_longer_than_the_stated_bound(server, monkeypatch):
    """Every control-plane advisory lock is waited for at most CONTROL_PLANE_LOCK_WAIT_S unless the
    caller states its own bound, and the bound reaches the server as lock_timeout."""
    server.hold(ORG_SCHEMAS_LOCK_KEY)
    asked: list[int] = []
    real = _Session.execute

    def _spy(self, stmt, params=None):
        if m := re.fullmatch(r"SET lock_timeout = (\d+)", str(stmt)):
            asked.append(int(m.group(1)))
        return real(self, stmt, params)

    monkeypatch.setattr(_Session, "execute", _spy)
    with pytest.raises(AdvisoryLockTimeout) as refused:
        asyncio.run(refresh_org_registry_view(model_db=_Handle("org_default"), admin_db=_Handle()))
    assert asked == [int(database.CONTROL_PLANE_LOCK_WAIT_S * 1000)]
    assert refused.value.wait_s == database.CONTROL_PLANE_LOCK_WAIT_S


def test_a_polled_lock_is_refused_by_name_past_its_bound(server):
    """Database.advisory_lock asks without waiting and asks again; it too stops at its bound."""
    holder = server.hold(42)
    db = database.Database.__new__(database.Database)
    db._engine = _ENGINE
    db.capabilities = Capabilities.for_dialect("postgresql")

    async def _job():
        async with db.advisory_lock(42, wait_s=0.0):
            raise AssertionError("taken while another session holds it")

    with pytest.raises(AdvisoryLockTimeout) as refused:
        asyncio.run(_job())
    assert f"pid {holder}" in str(refused.value)


# --------------------------------------------------------------------------------------------- #
# The VM that suspends itself first lets the server see its sessions end.
# --------------------------------------------------------------------------------------------- #


class _Engine:
    def __init__(self, events: list[str], name: str) -> None:
        self.dialect = SimpleNamespace(name="postgresql")
        self._events = events
        self._name = name

    def dispose(self) -> None:
        self._events.append(f"dispose {self._name}")


def _idle_vm(monkeypatch, server, events):
    from datetime import UTC, datetime, timedelta

    from provisa import sandbox_wake
    from provisa.api import app_startup, demo_sandbox, demo_templates

    async def _suspend(instance):
        events.append(f"suspend {instance}")

    admin, tenant = _Engine(events, "admin"), _Engine(events, "tenant")
    monkeypatch.setattr(app_startup, "control_plane_engines", lambda: [admin, tenant])
    monkeypatch.setattr(sandbox_wake, "SANDBOX_INSTANCE", "sandbox-vm")
    monkeypatch.setattr(sandbox_wake, "suspend", _suspend)
    monkeypatch.setattr(demo_templates, "building_ahead", lambda: False)
    monkeypatch.setenv("PROVISA_SANDBOX_IDLE_STOP_SECONDS", "1800")

    async def _none_open():
        return False

    async def _long_ago(since):
        return datetime.now(UTC) - timedelta(hours=3)

    monkeypatch.setattr(demo_sandbox, "any_open", _none_open)
    monkeypatch.setattr(demo_sandbox, "vm_last_active", _long_ago)
    return datetime.now(UTC) - timedelta(hours=5)


def test_an_idle_vm_drops_its_control_plane_pools_before_it_suspends(monkeypatch, server):
    from provisa.scheduler import jobs

    events: list[str] = []
    since = _idle_vm(monkeypatch, server, events)
    asyncio.run(jobs.stop_idle_sandbox_vm(since=since))
    assert events == ["dispose admin", "dispose tenant", "suspend sandbox-vm"]
    assert server.open == set()  # the session that asked the server ended too


def test_a_vm_with_control_plane_work_under_way_does_not_suspend(monkeypatch, server):
    """The 18:24 suspend froze a session in the middle of the registry rebuild. A session of this
    VM's in a statement, a transaction, or holding a block's lock means work is under way: the VM
    is not idle, and nothing is dropped or suspended."""
    from provisa.scheduler import jobs

    events: list[str] = []
    since = _idle_vm(monkeypatch, server, events)
    server.busy_rows = [(4242, "idle", "provisa-sandbox-tier")]
    asyncio.run(jobs.stop_idle_sandbox_vm(since=since))
    assert events == []
