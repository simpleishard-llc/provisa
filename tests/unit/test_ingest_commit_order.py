# Copyright (c) 2026 Kenneth Stott
# Canary: 3c1f7a52-9e04-4b6d-8a21-d5f0e7b3c914
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A subscription to an ingest table gives every committed event once, in the order the posts
committed (REQ-335, REQ-336): a post that started first and commits last is not passed over by a
shorter one that committed between two polls. Against a PostgreSQL server of this session's own
and a real SQLite file, on the table ingest itself creates."""

# Requirements: REQ-335, REQ-336

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from typing import Any

import psycopg
import pytest
from sqlalchemy import create_engine

from provisa.ingest.ddl import generate_create_table
from provisa.ingest.provider import IngestPollingProvider
from provisa.ingest.router import _insert_rows
from tests.embedded_pg import DATABASE, PASSWORD, ROLE

_TABLE = "ingest_order"
_COLUMNS = [
    {"column_name": "ext_id", "data_type": "text"},
    {"column_name": "region", "data_type": "text"},
]


def _events(prefix: str, count: int) -> list[dict[str, Any]]:
    return [{"ext_id": f"{prefix}{n}", "region": f"r{n}"} for n in range(count)]


def _post(engine: Any, rows: list[dict[str, Any]]) -> None:
    asyncio.run(_insert_rows(engine, _TABLE, rows))


@pytest.fixture
def pg_engine(embedded_postgres):
    dsn = (
        f"host=127.0.0.1 port={embedded_postgres.port} dbname={DATABASE} "
        f"user={ROLE} password={PASSWORD}"
    )
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(f"DROP TABLE IF EXISTS {_TABLE}")  # type: ignore[call-overload]
        conn.execute(generate_create_table(_TABLE, _COLUMNS))  # type: ignore[call-overload]
    engine = create_engine(
        f"postgresql+psycopg://{ROLE}:{PASSWORD}@127.0.0.1:{embedded_postgres.port}/{DATABASE}"
    )
    yield engine, dsn
    engine.dispose()


@pytest.fixture(params=["postgresql", "sqlite"])
def any_engine(request, tmp_path):
    if request.param == "postgresql":
        engine, _ = request.getfixturevalue("pg_engine")
        yield engine
        return
    path = tmp_path / "ingest.sqlite"
    with sqlite3.connect(path) as conn:
        conn.execute(generate_create_table(_TABLE, _COLUMNS))
    engine = create_engine(f"sqlite:///{path}")
    yield engine
    engine.dispose()


class _Watcher:
    """A subscription's events, read on as they come, and the count of its polls."""

    def __init__(self, engine: Any) -> None:
        self.events: list[str] = []
        self.polls = 0
        provider = IngestPollingProvider(engine, poll_interval=0.02)
        real_poll = provider._poll

        async def _counted(*args: Any) -> list[dict]:
            rows = await real_poll(*args)
            self.polls += 1
            return rows

        provider._poll = _counted  # type: ignore[method-assign]
        self._gen = provider.watch(_TABLE)

    async def run(self) -> None:
        async for event in self._gen:
            self.events.append(event.row["ext_id"])

    async def next_poll(self) -> None:
        """Until a poll begun after this call has ended."""
        seen = self.polls
        while self.polls < seen + 2:
            await asyncio.sleep(0.01)


async def _until(done: Any, what: str, seconds: float = 20.0) -> None:
    deadline = time.monotonic() + seconds
    while not await asyncio.to_thread(done):
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        await asyncio.sleep(0.02)


def test_a_post_that_commits_after_a_shorter_one_is_still_given(pg_engine, monkeypatch):
    """The long post holds its transaction open past its first batch; a short post is sent; a
    poll runs; then the long post commits. Every event of both is given, once."""
    engine, dsn = pg_engine
    from provisa.core import database

    real_execute = database.deadline_execute
    long_open, release = threading.Event(), threading.Event()
    long_events, short_events = _events("long", 1500), _events("short", 3)

    def _held(conn: Any, stmt: Any, params: Any = None) -> Any:
        result = real_execute(conn, stmt, params)
        if threading.current_thread().name == "long-post" and "INSERT" in str(stmt):
            if not long_open.is_set():
                long_open.set()
                assert release.wait(30), "the long post was never released"
        return result

    monkeypatch.setattr(database, "deadline_execute", _held)

    def _short_is_waiting() -> bool:
        with psycopg.connect(dsn, autocommit=True) as conn:
            cur = conn.execute("SELECT count(*) FROM pg_locks WHERE NOT granted")
            row = cur.fetchone()
            assert row is not None
            return row[0] > 0

    async def _scenario() -> list[str]:
        watcher = _Watcher(engine)
        consumer = asyncio.ensure_future(watcher.run())
        await watcher.next_poll()  # the subscription has taken its mark
        long_post = threading.Thread(
            target=_post, args=(engine, long_events), name="long-post", daemon=True
        )
        long_post.start()
        await asyncio.to_thread(long_open.wait, 30)
        short_post = threading.Thread(
            target=_post, args=(engine, short_events), name="short-post", daemon=True
        )
        short_post.start()
        # The short post has committed, or waits for the long one to end.
        await _until(
            lambda: not short_post.is_alive() or _short_is_waiting(), "the short post to settle"
        )
        await watcher.next_poll()  # a poll between the two commits
        release.set()
        await asyncio.to_thread(long_post.join, 30)
        await asyncio.to_thread(short_post.join, 30)
        wanted = len(long_events) + len(short_events)
        deadline = time.monotonic() + 10
        while len(watcher.events) < wanted and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        await watcher.next_poll()  # nothing more is given after the last event
        consumer.cancel()
        return watcher.events

    given = asyncio.run(_scenario())
    wanted = [e["ext_id"] for e in long_events] + [e["ext_id"] for e in short_events]
    assert len(given) == len(set(given)), "an event was given twice"
    assert sorted(given) == sorted(wanted), (
        f"{len(set(wanted) - set(given))} committed events were never given"
    )
    assert given == wanted  # in the order the posts committed


def test_a_subscription_gives_every_event_of_a_post_longer_than_its_page(any_engine):
    """250 events of one post, more than a poll's page of 100: each is given once, in order."""

    async def _scenario() -> list[str]:
        watcher = _Watcher(any_engine)
        consumer = asyncio.ensure_future(watcher.run())
        await watcher.next_poll()
        await asyncio.to_thread(_post, any_engine, _events("e", 250))
        deadline = time.monotonic() + 10
        while len(watcher.events) < 250 and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        await watcher.next_poll()
        consumer.cancel()
        return watcher.events

    assert asyncio.run(_scenario()) == [e["ext_id"] for e in _events("e", 250)]


def test_events_saved_before_a_subscription_began_are_not_given(any_engine):
    _post(any_engine, _events("old", 5))

    async def _scenario() -> list[str]:
        watcher = _Watcher(any_engine)
        consumer = asyncio.ensure_future(watcher.run())
        await watcher.next_poll()
        await asyncio.to_thread(_post, any_engine, _events("new", 2))
        deadline = time.monotonic() + 10
        while len(watcher.events) < 2 and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        await watcher.next_poll()
        consumer.cancel()
        return watcher.events

    assert asyncio.run(_scenario()) == ["new0", "new1"]
