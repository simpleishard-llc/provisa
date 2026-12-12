# Copyright (c) 2026 Kenneth Stott
# Canary: 0027081e-948c-4304-a41b-e975f091cee1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006: a block that cannot finish gives its control-plane advisory lock up; one that is getting
on keeps it; and a server that finds every notify trigger installed takes no lock.

cloud.provisa.dev could not start on 2026-12-12: the demo server took the trigger-install lock and
its work under it hung when the control plane's machine was suspended. Its process stayed alive, so
PostgreSQL kept its lock session, and every other server's boot waited 300 s and failed, without
end. Here the locks are a real PostgreSQL's."""

# Requirements: REQ-2006, REQ-258

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from provisa.core import boot_lock, database
from provisa.core.database import Connection, control_plane_lock_connection, take_pg_session_lock
from provisa.subscriptions import pg_triggers

_KEY = 0x7E57_2006


def _taken_by_another(url: str, key: int = _KEY, wait_s: float = 10.0) -> None:
    """Another server takes the lock; refused past ``wait_s`` by AdvisoryLockTimeout."""
    with control_plane_lock_connection(url) as other:
        take_pg_session_lock(other, key, wait_s)


def test_a_block_stuck_in_a_statement_gives_its_lock_up_and_ends(control_plane):
    db = control_plane.platform
    blocker = control_plane.engine()
    with blocker.begin() as held:
        held.execute(sa.text("CREATE TABLE public.stuck (id int)"))
    with blocker.begin() as held:
        held.execute(sa.text("LOCK TABLE public.stuck IN ACCESS EXCLUSIVE MODE"))

        async def _work():
            async with db.acquire() as conn:
                async with conn.advisory_lock(_KEY, hold_s=1.0):
                    await conn.execute("DROP TABLE public.stuck")

        began = time.monotonic()
        with pytest.raises(database.AdvisoryLockHoldExpired) as gave_up:
            asyncio.run(_work())
        assert time.monotonic() - began < 10
        assert gave_up.value.key == _KEY
        _taken_by_another(control_plane.url)
        # Its statement ended with it: nothing of it runs beside the next holder.
        waiting = held.execute(
            sa.text(
                "SELECT count(*) FROM pg_stat_activity WHERE query LIKE 'DROP TABLE public.st%'"
                " AND state = 'active'"
            )
        ).scalar()
        assert waiting == 0

    async def _again():
        async with db.acquire() as conn:
            return await conn.fetchval("SELECT to_regclass('public.stuck')::text")

    assert asyncio.run(_again()) is not None  # the pool connects again; the table was not dropped


def test_a_block_that_keeps_finishing_statements_keeps_its_lock(control_plane):
    async def _work():
        async with control_plane.platform.acquire() as conn:
            async with conn.advisory_lock(_KEY, hold_s=1.0):
                for _ in range(8):
                    await conn.execute("SELECT pg_sleep(0.3)")
                with pytest.raises(database.AdvisoryLockTimeout):
                    _taken_by_another(control_plane.url, wait_s=0.2)

    asyncio.run(_work())
    _taken_by_another(control_plane.url)


def test_a_block_whose_work_is_elsewhere_is_bounded_whole(control_plane):
    async def _work():
        async with control_plane.platform.advisory_lock(_KEY, hold_s=0.5):
            await asyncio.sleep(1.5)
            _taken_by_another(control_plane.url)

    with pytest.raises(database.AdvisoryLockHoldExpired):
        asyncio.run(_work())


def test_a_boot_that_cannot_finish_gives_the_boot_lock_up_and_fails(control_plane, monkeypatch):
    monkeypatch.setattr(boot_lock, "BOOT_LOCK_HOLD_S", 0.5)
    monkeypatch.setattr(boot_lock, "BOOT_LOCK_WAIT_S", 10.0)
    failed: list[BaseException] = []

    def _boot():
        try:
            with boot_lock.control_plane_boot_lock(control_plane.url):
                while True:
                    time.sleep(0.05)
        except BaseException as exc:
            failed.append(exc)

    stuck = threading.Thread(target=_boot, daemon=True)
    stuck.start()
    stuck.join(15)
    assert not stuck.is_alive()
    assert isinstance(failed[0], database.AdvisoryLockHoldExpired)
    with boot_lock.control_plane_boot_lock(control_plane.url):
        pass  # the next server boots


def test_triggers_already_installed_need_no_lock(control_plane, monkeypatch):
    long_name = "a_registered_table_whose_name_is_long_enough_to_be_cut_short"
    names = ["orders", long_name]
    tables = [{"source_id": "cp", "schema_name": "public", "table_name": name} for name in names]
    locked: list[int] = []
    taken = Connection.advisory_lock

    def _counted(self, key, *args, **kwargs):
        locked.append(key)
        return taken(self, key, *args, **kwargs)

    monkeypatch.setattr(Connection, "advisory_lock", _counted)

    async def _ensure():
        async with control_plane.platform.acquire() as conn:
            return await pg_triggers.ensure_pg_notify_triggers(conn, tables, {"cp": "postgresql"})

    async def _run(sql):
        async with control_plane.platform.acquire() as conn:
            await conn.execute(sql)

    for name in names:
        asyncio.run(_run(f"CREATE TABLE public.{name} (id int)"))
    assert asyncio.run(_ensure()) == set(names)
    assert len(locked) == 1
    # A second server's boot, while the first (or a stuck one) still holds the install's lock.
    with control_plane_lock_connection(control_plane.url) as stuck:
        take_pg_session_lock(stuck, pg_triggers._TRIGGER_INSTALL_LOCK_KEY, 5.0)
        assert asyncio.run(_ensure()) == set(names)
    assert len(locked) == 1
    # A trigger that is off, gone, or an earlier release's is installed again.
    for undo in (
        "ALTER TABLE public.orders DISABLE TRIGGER provisa_sub_public_orders",
        "DROP TRIGGER provisa_sub_public_orders ON public.orders",
        "DO $do$ BEGIN EXECUTE (SELECT replace(pg_get_functiondef(p.oid), 'truncated', 'cut')"
        " FROM pg_proc p WHERE p.proname = 'provisa_notify_public_orders'); END $do$",
    ):
        before = len(locked)
        asyncio.run(_run(undo))
        assert asyncio.run(_ensure()) == set(names)
        assert len(locked) == before + 1
        assert asyncio.run(_ensure()) == set(names)
        assert len(locked) == before + 1


def test_the_bounds_leave_a_waiter_outlasting_a_stuck_holder():
    for hold_s, wait_s in (
        (database.CONTROL_PLANE_LOCK_HOLD_S, database.CONTROL_PLANE_LOCK_WAIT_S),
        (boot_lock.BOOT_LOCK_HOLD_S, boot_lock.BOOT_LOCK_WAIT_S),
    ):
        assert hold_s + database._GIVE_UP_CANCEL_S < wait_s


def test_the_listen_connection_notices_a_dead_server():
    asked: dict = {}
    engine = SimpleNamespace(
        url=sa.make_url("postgresql+psycopg://u:p@h/db"),
        dialect=SimpleNamespace(
            create_connect_args=lambda url: ([], {"host": url.host}),
            loaded_dbapi=SimpleNamespace(
                connect=lambda **kw: asked.update(kw) or SimpleNamespace(autocommit=False)
            ),
        ),
    )
    listener = database._PgListener(engine)
    try:
        listener._connect()
    finally:
        listener.close()
    assert asked["host"] == "h" and asked["keepalives"] == 1 and asked["tcp_user_timeout"] == 60_000
