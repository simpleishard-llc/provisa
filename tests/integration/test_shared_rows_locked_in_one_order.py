# Copyright (c) 2026 Kenneth Stott
# Canary: 3f0c7a52-9d41-4b6e-8a17-c5e2d90b46f3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Two sessions that write the same control-plane rows in one transaction each, having met them in
opposite orders, both finish on a real PostgreSQL.

Each used to lock the rows in the order it met them, so one held the row the other wanted next:
PostgreSQL ended one of the two with ``deadlock detected``, and for the numbers of a graph's nodes
that was the error of a plain read (REQ-394).

The meeting is made certain, not likely: a third session holds the row ``m`` between ``a`` and
``z`` until both writers wait, directly or behind each other, and then lets it go."""

# Requirements: REQ-394, REQ-464, REQ-1903, REQ-2229, REQ-2263

from __future__ import annotations

import asyncio
import os
import threading
import time
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from provisa.api.admin.openlineage_router import store_run_event
from provisa.core import schema_org
from provisa.core.database import Database, create_engine_from_url
from provisa.core.repositories.openlineage_facets import write_dataset_facets
from provisa.discovery.catalog_cache import CachedTable, write_cache, write_columns
from provisa.gql.assembler import registered_numbers
from provisa.grpc.field_numbering import (
    FIELD_NUMBERS_SCHEMA_SQL,
    FieldNumberAllocator,
    persist_field_numbers,
)
from provisa.lineage.reported import ReportedDataset, RunEvent

pytestmark = [pytest.mark.integration]

_URL = (
    f"postgresql+psycopg://{os.environ.get('PG_USER', 'provisa')}"
    f":{os.environ.get('PG_PASSWORD', 'provisa')}"
    f"@{os.environ.get('PG_HOST', 'localhost')}:{os.environ.get('PG_PORT', '5432')}"
    f"/{os.environ.get('PG_DATABASE', 'provisa')}"
)
_SCHEMA = "shared_rows_one_order"
_TABLES = [
    schema_org.node_ids,
    schema_org.rel_ids,
    schema_org.source_catalog_cache,
    schema_org.openlineage_run_datasets,
    schema_org.openlineage_dataset_facets,
]
_AT = datetime(2026, 12, 30, tzinfo=UTC)
# More of them than a registration reads in one statement, so ``a`` and ``z`` are read in
# different ones, each writer's first in its own first.
_FILL = [f"f{i:03}" for i in range(499)]

#: Writes the rows of the names given, in the order given; the word is what it writes in each.
Writer = Callable[[Database, list[str], str], Awaitable[object]]


async def _nodes(db: Database, names: list[str], word: str) -> dict[str, int]:
    found = {n: ("Pet", {} if n in _FILL else {word: word}) for n in names}
    return (await registered_numbers(found, {}, db))[0]


async def _rels(db: Database, names: list[str], word: str) -> dict[str, int]:
    found = {n: ("OWNS", {} if n in _FILL else {word: word}) for n in names}
    return (await registered_numbers({}, found, db))[1]


async def _field_numbers(db: Database, names: list[str], word: str) -> None:
    del word
    allocator = FieldNumberAllocator([])
    allocator.numbers_for("1", "wire", names)
    async with db.acquire() as conn:
        await persist_field_numbers(conn, allocator)


async def _catalog_tables(db: Database, names: list[str], word: str) -> None:
    await write_cache(db, "src", "public", [CachedTable("public", n, [], word) for n in names])


async def _catalog_columns(db: Database, names: list[str], word: str) -> None:
    await write_columns(db, "src", "public", {n: [word] for n in names})


async def _facets(db: Database, names: list[str], word: str) -> None:
    rows = [
        {"dataset_namespace": "ns", "dataset_name": n, "facet": "schema", "payload": {"of": word}}
        for n in names
    ]
    async with db.acquire() as conn:
        await write_dataset_facets(conn, rows, run_id=word, event_time=_AT)


async def _run_datasets(db: Database, names: list[str], word: str) -> None:
    del word
    inputs = tuple(ReportedDataset("ns", n, {}) for n in names)
    async with db.acquire() as conn:
        await store_run_event(conn, RunEvent("jobs", "job", "run", _AT, inputs, (), ()))


@pytest.fixture
def engine():
    eng = create_engine_from_url(_URL)
    try:
        with eng.begin() as conn:
            conn.execute(sa.text(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE"))
            conn.execute(sa.text(f"CREATE SCHEMA {_SCHEMA}"))
            conn.execute(sa.text(f"SET LOCAL search_path TO {_SCHEMA}"))
            schema_org.metadata.create_all(conn, tables=_TABLES, checkfirst=False)
            conn.execute(sa.text(FIELD_NUMBERS_SCHEMA_SQL))
        yield eng
        with eng.begin() as conn:
            conn.execute(sa.text(f"DROP SCHEMA {_SCHEMA} CASCADE"))
    finally:
        eng.dispose()


def _waiting_behind(engine: sa.Engine, holder: int) -> int:
    """How many sessions wait for ``holder``, directly or behind another that does."""
    with engine.connect() as conn:
        return conn.execute(
            sa.text(
                "WITH RECURSIVE behind(pid) AS (SELECT CAST(:holder AS int) UNION"
                " SELECT a.pid FROM pg_stat_activity a, behind b"
                " WHERE b.pid = ANY(pg_blocking_pids(a.pid)))"
                " SELECT count(*) - 1 FROM behind"
            ),
            {"holder": holder},
        ).scalar_one()


def _until_waiting(engine: sa.Engine, holder: int, writers: int) -> None:
    until = time.monotonic() + 30
    while _waiting_behind(engine, holder) < writers:
        assert time.monotonic() < until, f"{writers} writers never waited for the held row"
        time.sleep(0.02)


@contextmanager
def _holding(engine: sa.Engine, statement: str):
    """A session that ran ``statement`` and has not ended its transaction: its backend pid. What it
    did is undone when it ends."""
    with engine.connect() as conn:
        conn.execute(sa.text(f"SET LOCAL search_path TO {_SCHEMA}"))
        assert conn.execute(sa.text(statement)).rowcount == 1
        yield conn.execute(sa.text("SELECT pg_backend_pid()")).scalar_one()
        conn.rollback()


def _both_at_once(
    engine: sa.Engine, write: Writer, orders: tuple[list[str], list[str]], hold: str
) -> list[object]:
    """What each of two sessions got from writing its order of the rows, both under way at once."""
    db = Database(engine, "test", search_path=_SCHEMA)
    got: list[object] = [None, None]

    def _session(n: int) -> None:
        try:
            got[n] = asyncio.run(_write(n))
        except Exception as exc:  # what a session was refused with is what the test reads
            got[n] = exc

    async def _write(n: int) -> object:
        return await write(db, orders[n], ("one", "two")[n])

    sessions = [threading.Thread(target=_session, args=(n,)) for n in (0, 1)]
    with _holding(engine, hold) as holder:
        for started, session in enumerate(sessions, start=1):
            session.start()
            _until_waiting(engine, holder, started)
    for session in sessions:
        session.join(60)
        assert not session.is_alive()
    return got


def _refused(got: list[object]) -> list[str]:
    return [str(g) for g in got if isinstance(g, Exception)]


@pytest.mark.parametrize(
    ("write", "table", "kind"),
    [(_nodes, "node_ids", "label"), (_rels, "rel_ids", "rel_type")],
    ids=["nodes", "relationships"],
)
def test_two_first_registrations_in_opposite_order_both_finish(engine, write, table, kind):
    hold = f"INSERT INTO {table} (composite_id, {kind}) VALUES ('m', 'held')"
    got = _both_at_once(engine, write, (["a", "m", "z"], ["z", "m", "a"]), hold)
    assert _refused(got) == []
    assert got[0] == got[1]  # one number each, whichever session registered it
    assert set(got[0]) == {"a", "m", "z"}


@pytest.mark.parametrize(
    ("write", "table"),
    [(_nodes, "node_ids"), (_rels, "rel_ids")],
    ids=["nodes", "relationships"],
)
def test_two_registrations_changing_the_same_rows_both_finish(engine, write, table):
    orders = (["a", *_FILL, "m", "z"], ["z", *_FILL, "m", "a"])
    seeded = asyncio.run(write(Database(engine, "test", search_path=_SCHEMA), orders[0], "seed"))
    hold = f"SELECT 1 FROM {table} WHERE composite_id = 'm' FOR UPDATE"
    got = _both_at_once(engine, write, orders, hold)
    assert _refused(got) == []
    assert got[0] == got[1] == seeded


@pytest.mark.parametrize(
    ("write", "table", "name"),
    [
        (_field_numbers, "grpc_field_numbers", "field_name"),
        (_catalog_tables, "source_catalog_cache", "table_name"),
        (_catalog_columns, "source_catalog_cache", "table_name"),
        (_facets, "openlineage_dataset_facets", "dataset_name"),
        (_run_datasets, "openlineage_run_datasets", "dataset_name"),
    ],
    ids=["field-numbers", "catalog-tables", "catalog-columns", "facets", "run-datasets"],
)
def test_two_sessions_writing_the_same_rows_in_opposite_order_both_finish(
    engine, write, table, name
):
    seed = _catalog_tables if write is _catalog_columns else write
    asyncio.run(seed(Database(engine, "test", search_path=_SCHEMA), ["a", "m", "z"], "seed"))
    hold = f"SELECT 1 FROM {table} WHERE {name} = 'm' FOR UPDATE"
    got = _both_at_once(engine, write, (["a", "m", "z"], ["z", "m", "a"]), hold)
    assert _refused(got) == []
