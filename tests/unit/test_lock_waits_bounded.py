# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0c6a3e-2b74-4c1f-9a86-71e0f4d2b9c5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006: every lock the control plane's layout takes is waited for and held within a bound.

Each test is one of the calls that lay out a schema: the metadata reconcile, the registry's
tables, the stamp triggers' install, and a store schema's create on each of its two connections.
Its holder is stuck in a statement that another session will not let finish; the holder must give
its lock up, so the next server takes it. And a waiter whose holder keeps the lock must be refused,
naming the holder. The locks are a real PostgreSQL's."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import psycopg2
import pytest
import sqlalchemy as sa

from provisa.core import config_stamp, database, schema_admin, schema_org
from provisa.core.db import add_missing_columns, schema_lock_key
from provisa.core.schema_create import (
    create_schema_on_cursor,
    create_schema_sync,
    schema_create_lock_key,
)

pytestmark = pytest.mark.unit

_ORG = "org_default"
_STORE = "org_default_stuck_mv_cache"


@dataclass(frozen=True)
class _Call:
    """One call that takes a lock: ``run`` it on a control plane, the lock's ``key``, what another
    session does (``blocks``, left uncommitted) to keep the call's own statement from finishing,
    what it needs beforehand (``before``), and what a holder that gave its lock up ends with."""

    run: Callable[[Any], None]
    key: int
    blocks: str
    ends_with: type[Exception]
    before: str | None = None


def _reconcile(plane) -> None:
    with plane.engine().begin() as conn:
        add_missing_columns(conn, schema_org.metadata.sorted_tables, _ORG)


def _registry(plane) -> None:
    asyncio.run(schema_admin.init_registry_schema(plane.platform, "default"))


def _install(plane) -> None:
    with plane.engine().begin() as conn:
        config_stamp.install(
            conn, config_stamp.TENANT_TABLES, _ORG, advanced=config_stamp.TENANT_ADVANCED
        )


def _create_on_cursor(plane) -> None:
    con = psycopg2.connect(plane.pg.dsn(plane.name))
    con.autocommit = True
    try:
        create_schema_on_cursor(con.cursor(), _STORE)
    finally:
        con.close()


def _create_in_transaction(plane) -> None:
    with plane.engine().begin() as conn:
        create_schema_sync(conn, _STORE)


def _create_on_another_driver(plane) -> None:
    """As the engine cache creates it: on an engine create_engine_from_url did not build."""
    engine = database.sync_engine_from_url(plane.pg.dsn(plane.name))
    try:
        with engine.begin() as conn:
            create_schema_sync(conn, _STORE)
    finally:
        engine.dispose()


_CANCELLED = sa.exc.OperationalError
_CALLS = {
    "the metadata reconcile": _Call(
        _reconcile,
        schema_lock_key(_ORG),
        f"LOCK TABLE {_ORG}.domains IN ACCESS SHARE MODE",
        _CANCELLED,
        before=f"ALTER TABLE {_ORG}.domains DROP COLUMN description",
    ),
    "the registry's tables": _Call(
        _registry,
        schema_admin._REGISTRY_DDL_LOCK_KEY,
        "LOCK TABLE public.config_stamp IN ACCESS EXCLUSIVE MODE",
        _CANCELLED,
    ),
    "the stamp triggers": _Call(
        _install,
        config_stamp._install_lock_key(_ORG),
        f"LOCK TABLE {_ORG}.config_stamp IN ACCESS EXCLUSIVE MODE",
        _CANCELLED,
    ),
    "a store schema on a cursor": _Call(
        _create_on_cursor,
        schema_create_lock_key(_STORE),
        f"CREATE SCHEMA {_STORE}",
        database.AdvisoryLockHoldExpired,
    ),
    "a store schema in a transaction": _Call(
        _create_in_transaction,
        schema_create_lock_key(_STORE),
        f"CREATE SCHEMA {_STORE}",
        _CANCELLED,
    ),
    "a store schema on another driver": _Call(
        _create_on_another_driver,
        schema_create_lock_key(_STORE),
        f"CREATE SCHEMA {_STORE}",
        _CANCELLED,
    ),
}


@pytest.fixture(params=_CALLS.values(), ids=list(_CALLS))
def call(request, control_plane) -> _Call:
    if request.param.before is not None:
        with control_plane.engine().begin() as conn:
            conn.execute(sa.text(request.param.before))
    return request.param


class _Server(threading.Thread):
    """Another server making the call; how it ended, or None while it runs or if it succeeded."""

    def __init__(self, call: _Call, plane) -> None:
        super().__init__(daemon=True)
        self._call, self._plane = call, plane
        self.ended: BaseException | None = None
        self.start()

    def run(self) -> None:
        try:
            self._call.run(self._plane)
        except BaseException as exc:  # asserted on by the test
            self.ended = exc


def _wait_until_held(url: str, key: int) -> None:
    with database.control_plane_lock_connection(url) as conn:
        for _ in range(200):
            if database.pg_lock_holders(conn, key):
                return
            conn.execute(sa.text("SELECT pg_sleep(0.05)"))
    raise AssertionError("the call never took its lock")


def test_a_holder_that_never_finishes_gives_the_lock_up(call, control_plane, monkeypatch):
    monkeypatch.setattr(database, "CONTROL_PLANE_LOCK_HOLD_S", 1.0)
    blocker = control_plane.engine()
    with blocker.connect() as blocking:
        held = blocking.begin()
        blocking.execute(sa.text(call.blocks))
        stuck = _Server(call, control_plane)
        try:
            _wait_until_held(control_plane.url, call.key)
            with database.control_plane_lock_connection(control_plane.url) as waiter:
                database.take_pg_session_lock(waiter, call.key, 10.0)  # refused if never given up
            stuck.join(10)
            assert not stuck.is_alive()
            assert isinstance(stuck.ended, call.ends_with), stuck.ended
        finally:
            held.rollback()
    call.run(control_plane)  # the next server does the whole of it


def test_a_waiter_is_refused_past_the_bound_naming_the_holder(call, control_plane, monkeypatch):
    monkeypatch.setattr(database, "CONTROL_PLANE_LOCK_WAIT_S", 0.5)
    with database.control_plane_lock_connection(control_plane.url) as holder:
        database.take_pg_session_lock(holder, call.key, 5.0)
        pid = holder.execute(sa.text("SELECT pg_backend_pid()")).scalar()
        waiting = _Server(call, control_plane)
        waiting.join(10)
        assert not waiting.is_alive(), "it waits without a bound"
        assert isinstance(waiting.ended, database.AdvisoryLockTimeout), waiting.ended
        assert waiting.ended.key == call.key
        assert f"pid {pid} " in str(waiting.ended)
    call.run(control_plane)  # the lock is free: the call goes through


def test_a_holder_that_keeps_finishing_statements_keeps_its_lock(control_plane, monkeypatch):
    monkeypatch.setattr(database, "CONTROL_PLANE_LOCK_HOLD_S", 1.0)
    key = schema_create_lock_key(_STORE)
    with control_plane.engine().begin() as conn:
        create_schema_sync(conn, _STORE)
        for _ in range(6):
            conn.execute(sa.text("SELECT pg_sleep(0.3)"))
        with database.control_plane_lock_connection(control_plane.url) as other:
            with pytest.raises(database.AdvisoryLockTimeout):
                database.take_pg_session_lock(other, key, 0.2)
    with control_plane.engine().connect() as conn:  # the bound was that transaction's alone
        assert conn.execute(sa.text("SHOW statement_timeout")).scalar() == "0"


@pytest.mark.parametrize("name", ['a "quoted" one', "100%s", "back\\slash'; DROP TABLE x; --"])
def test_a_store_schema_is_created_under_the_name_it_was_given(control_plane, name):
    con = psycopg2.connect(control_plane.pg.dsn(control_plane.name))
    con.autocommit = True
    try:
        cur = con.cursor()
        create_schema_on_cursor(cur, name)
        cur.execute("SELECT count(*) FROM pg_namespace WHERE nspname = %s", (name,))
        assert cur.fetchone() == (1,)
    finally:
        con.close()


def test_a_store_schema_that_is_there_needs_no_lock(control_plane):
    _create_on_cursor(control_plane)
    with database.control_plane_lock_connection(control_plane.url) as holder:
        database.take_pg_session_lock(holder, schema_create_lock_key(_STORE), 5.0)
        again = _Server(_CALLS["a store schema on a cursor"], control_plane)
        again.join(10)
        assert not again.is_alive(), "it waits for a lock it does not need"
        assert again.ended is None, again.ended
