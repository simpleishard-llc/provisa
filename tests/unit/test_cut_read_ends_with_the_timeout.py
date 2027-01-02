# Copyright (c) 2026 Kenneth Stott
# Canary: 07feba44-44cc-4e8d-a234-757c83b7c742
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Control-plane work its deadline cuts ends with the timeout, never with an error of the driver's
from giving the connection back (REQ-1905): the connection is in the middle of something, so it is
asked for nothing more. It is closed, and the next acquire answers on another.

Live on PostgreSQL. The deadline is made to pass at one exact round trip of the driver's, so no
test here goes by the clock: either once the server has answered it (a transaction the driver
opened itself is then open, and SQLAlchemy knows of none), or with it sent and not answered (the
driver refuses every other command meanwhile)."""

# Requirements: REQ-1905, REQ-828

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Any

import psycopg
import pytest
import sqlalchemy as sa

from provisa.core import request_deadline
from provisa.core.database import Connection, Database

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

ANSWERED, SENT = "answered", "sent"
ITEMS = sa.table("items", sa.column("id"), sa.column("name"))
_SQL = "SELECT name FROM items"


@pytest.fixture
def db(control_plane) -> Database:
    """A handle of one org, over a pool of one connection: what is given back is lent next."""
    with control_plane.engine().begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA cut")
        conn.exec_driver_sql("CREATE TABLE cut.items (id integer PRIMARY KEY, name text)")
        conn.exec_driver_sql("INSERT INTO cut.items VALUES (1, 'kept')")
    engine = control_plane.engine(pool_size=1, max_overflow=0)
    return Database(engine, name="cut", search_path="cut")


def _session(conn: Connection) -> int:
    driver: Any = conn.sa_connection.connection.driver_connection
    return driver.info.backend_pid


def _deadline_passes_at(monkeypatch: pytest.MonkeyPatch, trip: int, when: str) -> list[str]:
    """From now on the current deadline passes at the driver's ``trip``-th round trip, ``when``
    it is. Returns a list that says so once it has."""
    real = psycopg.Connection.wait
    trips, passed = [], []

    def wait(self, gen, *args, **kwargs):  # noqa: ANN001, ANN202
        trips.append(gen)
        if len(trips) != trip:
            return real(self, gen, *args, **kwargs)
        if when == ANSWERED:
            real(self, gen, *args, **kwargs)
        else:
            next(gen)
        deadline = request_deadline.current()
        assert deadline is not None
        passed.append(when)
        deadline._restart_clock(0.0)
        for _ in range(3000):  # until the watchdog raises here
            time.sleep(0.01)
        raise AssertionError("the deadline did not end the work")

    monkeypatch.setattr(psycopg.Connection, "wait", wait)
    return passed


async def _fetch(conn: Connection) -> None:
    await conn.fetch(_SQL)


async def _in_transaction(conn: Connection) -> None:
    async with conn.transaction():
        await conn.fetch(_SQL)


async def _in_savepoint(conn: Connection) -> None:
    async with conn.transaction():
        async with conn.transaction():
            await conn.fetch(_SQL)


async def _alone(conn: Connection) -> None:
    # Its first round trip is the driver's switch to autocommit, which sends nothing.
    await conn.read_alone(sa.select(ITEMS.c.name))


async def _script(conn: Connection) -> None:
    await conn.execute_script("SELECT 1; SELECT 2")


async def _copy(conn: Connection) -> None:
    async with conn.transaction():
        await conn.fetch(_SQL)
        await conn.bulk_copy(ITEMS, [{"id": 2, "name": "new"}])


async def _upsert(conn: Connection) -> None:
    async with conn.transaction():
        await conn.upsert(ITEMS, {"id": 2, "name": "new"}, index_elements=["id"])


@pytest.mark.parametrize(
    ("work", "trip", "when"),
    [
        pytest.param(_fetch, 1, ANSWERED, id="as its BEGIN is answered"),
        pytest.param(_fetch, 1, SENT, id="as its BEGIN is sent"),
        pytest.param(_fetch, 2, ANSWERED, id="as its statement is answered"),
        pytest.param(_fetch, 2, SENT, id="in its statement"),
        pytest.param(_in_transaction, 1, ANSWERED, id="as a transaction's BEGIN is answered"),
        pytest.param(_in_transaction, 2, SENT, id="in a transaction's statement"),
        pytest.param(_in_transaction, 3, SENT, id="in a transaction's COMMIT"),
        pytest.param(_in_savepoint, 2, SENT, id="in a SAVEPOINT"),
        pytest.param(_in_savepoint, 3, SENT, id="in a savepoint's statement"),
        pytest.param(_alone, 2, SENT, id="in the search path of a read alone"),
        pytest.param(_alone, 3, SENT, id="in a read alone"),
        pytest.param(_script, 2, SENT, id="in a script"),
        pytest.param(_copy, 3, SENT, id="in a transaction's COPY"),
        pytest.param(_upsert, 4, SENT, id="in an upsert's INSERT"),
    ],
)
async def test_work_cut_by_its_deadline_ends_with_the_timeout_and_its_connection_is_closed(
    db: Database,
    work: Callable[[Connection], Awaitable[None]],
    trip: int,
    when: str,
):
    # The connection has run for this org before: nothing but the work makes a round trip.
    async with db.acquire() as conn:
        assert await conn.fetchval(_SQL) == "kept"
        cut = _session(conn)

    with pytest.MonkeyPatch.context() as patched:
        with pytest.raises(TimeoutError) as ended:
            with request_deadline.within(60):
                async with db.acquire() as conn:
                    assert _session(conn) == cut
                    passed = _deadline_passes_at(patched, trip, when)
                    await work(conn)
    assert passed == [when]
    assert str(ended.value) == "request exceeded its 60s budget"

    async with db.acquire() as conn:
        assert _session(conn) != cut
        assert [r["name"] for r in await conn.fetch(_SQL)] == ["kept"]


async def test_an_error_that_is_no_deadline_keeps_the_connection(db: Database):
    async with db.acquire() as conn:
        kept = _session(conn)
    with pytest.raises(sa.exc.ProgrammingError, match="no_such_table"):
        with request_deadline.within(60):
            async with db.acquire() as conn:
                await conn.fetch("SELECT * FROM no_such_table")
    async with db.acquire() as conn:
        assert _session(conn) == kept
        assert await conn.fetchval(_SQL) == "kept"
