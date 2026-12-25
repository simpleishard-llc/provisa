# Copyright (c) 2026 Kenneth Stott
# Canary: 5e1c9a72-3b64-4f0d-8c27-a9d06e4b71f3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Two writers of the model never wait on each other (REQ-1914).

First-run setup answered 500 on a PostgreSQL deadlock: its cluster pass, storing one table's
clusters, waited for a stamp that another writer held, which waited for what the pass held. The
other writer's statement was not logged; one that takes ``model`` and then ``build``, as the check
of the sources' column types did, crosses the pass that way. A writer holding its table's row while it waited for
the stamp crossed a transaction that held the stamp and came to write that row in the same way.

Every write of a model table takes the model's stamp before anything else, so of two writers the
second waits holding nothing the first still needs. Each test runs one writer in a transaction on
one connection, starts the other on a second, and has the first go on once the second waits."""

# Requirements: REQ-1914, REQ-510, REQ-2307

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
import sqlalchemy as sa

from provisa.core import schema_org
from provisa.core.database import Connection, Database
from provisa.core.models import Column, Table
from provisa.core.object_version import StaleVersion
from provisa.core.repositories import table as table_repo

_WAIT_S = 30.0
_TABLES = schema_org.registered_tables
Write = Callable[[Connection], Awaitable[Any]]


@pytest.fixture
def model(control_plane) -> tuple[Database, dict[str, int]]:
    """An org's model with two tables registered, and their ids by name."""
    db = control_plane.org()
    with db.engine.begin() as conn:
        conn.execute(sa.insert(schema_org.sources).values(id="shop", type="postgresql"))
        conn.execute(sa.insert(schema_org.domains).values(id="sales"))

    async def _register() -> None:
        async with db.acquire() as conn:
            for name in ("orders", "customers"):
                await table_repo.upsert(conn, _table(name))

    asyncio.run(_register())
    with db.engine.begin() as conn:
        ids = {
            row.table_name: row.id
            for row in conn.execute(
                sa.select(_TABLES.c.table_name, _TABLES.c.id).where(_TABLES.c.source_id == "shop")
            )
        }
        # As on a served deployment: the model's stamp was the last one written alone, so a scan
        # comes to ``build`` first.
        conn.execute(sa.text("UPDATE config_stamp SET stamp = stamp + 1 WHERE kind = 'model'"))
    return db, ids


def _table(name: str) -> Table:
    return Table(
        source_id="shop",
        domain_id="sales",
        schema_name="public",
        table_name=name,
        columns=[Column(name="id", visible_to=["analyst"], data_type="integer")],
    )


class _Second:
    """The second writer, on a thread and a connection of its own."""

    def __init__(self, db: Database, write: Write) -> None:
        self.error: BaseException | None = None
        self._pid: int | None = None
        self._db, self._write = db, write
        self._thread = threading.Thread(target=self._run, name="second-writer")
        self._thread.start()

    def _run(self) -> None:
        async def _go() -> None:
            async with self._db.acquire() as conn:
                self._pid = await conn.fetchval("SELECT pg_backend_pid()")
                await self._write(conn)

        try:
            asyncio.run(_go())
        except BaseException as exc:  # handed to the test's thread
            self.error = exc

    def until_it_waits(self) -> None:
        deadline = time.monotonic() + _WAIT_S
        with self._db.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as monitor:
            while time.monotonic() < deadline:
                assert self._thread.is_alive(), f"it never waited: {self.error!r}"
                waits = monitor.execute(
                    sa.text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"),
                    {"pid": self._pid},
                ).scalar()
                if waits == "Lock":
                    return
                time.sleep(0.01)
        raise AssertionError("the second writer never waited on the first")

    def finish(self) -> None:
        self._thread.join(_WAIT_S)
        assert not self._thread.is_alive(), "the second writer never finished"


def _cross(db: Database, begins: list[Any], second: Write, goes_on: list[Any]) -> _Second:
    """The first writer runs ``begins`` in a transaction; once ``second`` waits, ``goes_on``."""
    with db.engine.connect() as first:
        for statement in begins:
            first.execute(statement)
        other = _Second(db, second)
        try:
            other.until_it_waits()
            for statement in goes_on:
                first.execute(statement)
            first.commit()
        finally:
            first.rollback()
            other.finish()
    return other


def _describe(table_id: int) -> sa.Update:
    return sa.update(_TABLES).where(_TABLES.c.id == table_id).values(description="first")


def _clusters_of(ids: dict[str, int]) -> Write:
    async def _write(conn: Connection) -> None:
        await table_repo.set_clusters(conn, {table_id: (1, 2, 3) for table_id in ids.values()})

    return _write


def _stored_clusters(db: Database) -> set[tuple[Any, ...]]:
    with db.engine.connect() as conn:
        rows = conn.execute(
            sa.select(_TABLES.c.l1_cluster, _TABLES.c.l2_cluster, _TABLES.c.l3_cluster).where(
                _TABLES.c.source_id == "shop"
            )
        )
        return {tuple(row) for row in rows}


def test_the_cluster_pass_and_a_writer_holding_the_models_stamp(model) -> None:
    """A writer that takes the model's stamp, as the check of the column types does, then writes
    what the build reads."""
    db, ids = model
    hold = (
        sa.select(schema_org.config_stamp.c.stamp)
        .where(schema_org.config_stamp.c.kind == "model")
        .with_for_update()
    )
    column = sa.update(schema_org.table_columns).values(description="first")
    other = _cross(db, [hold], _clusters_of(ids), [column])
    assert other.error is None
    assert _stored_clusters(db) == {(1, 2, 3)}


@pytest.mark.parametrize("name", ["orders", "customers"])
def test_the_cluster_pass_and_a_save_of_several_tables(model, name: str) -> None:
    """A transaction that wrote one table and comes to the one the pass is storing."""
    db, ids = model
    source = sa.update(schema_org.sources).values(description="first")
    only = {name: ids[name]}
    other = _cross(db, [source], _clusters_of(only), [_describe(ids[name])])
    assert other.error is None
    assert (1, 2, 3) in _stored_clusters(db)


def test_one_table_saved_beside_a_save_of_several(model) -> None:
    """The order is every writer's, not the cluster pass's own."""
    db, ids = model

    async def _save(conn: Connection) -> None:
        await table_repo.update_values(conn, ids["customers"], {"cache_ttl": 60})

    other = _cross(db, [_describe(ids["orders"])], _save, [_describe(ids["customers"])])
    assert other.error is None


def test_an_edit_checked_against_its_read_version_beside_a_save_of_several(model) -> None:
    """The edit holds its table's row before it writes: it waits first, then finds the change."""
    db, ids = model

    async def _edit(conn: Connection) -> None:
        async with conn.transaction():
            read_at = await conn.fetchval("SELECT max(version) FROM object_versions")
            await table_repo.require_read_version(
                conn, _table("customers"), read_at, grants_sent=True
            )
            await table_repo.update_values(conn, ids["customers"], {"cache_ttl": 60})

    with db.engine.connect() as first:
        first.execute(_describe(ids["orders"]))
        other = _Second(db, _edit)
        try:
            other.until_it_waits()
            first.execute(_describe(ids["customers"]))
            first.commit()
        finally:
            first.rollback()
            other.finish()
    assert isinstance(other.error, StaleVersion), other.error
