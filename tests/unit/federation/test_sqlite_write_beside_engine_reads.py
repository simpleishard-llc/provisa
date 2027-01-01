# Copyright (c) 2026 Kenneth Stott
# Canary: a032b301-67a5-4f05-a7fa-4200acd40805
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A write to a local SQLite file stays written while the engine reads the file (REQ-1997).

DuckDB reads the file through a SQLite of its own, which sees none of the locks Python's takes in
the same process. It took a write's journal for one a crash had left, and rolled the write back: the
write answered one row changed, and the file held the old value."""

# Requirements: REQ-1997, REQ-1660
from __future__ import annotations

import asyncio
import sqlite3
import threading
from contextlib import closing

import pytest

from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver
from tests.bound_statements import authored, duck
from tests.unit.federation import test_attach_replaced_between_statements as replaced

pytestmark = pytest.mark.unit

runtime = replaced.runtime
shop = replaced.shop

_WRITES = 200
_READ = 'SELECT x FROM "shop"."main"."a"'


@pytest.fixture
def driver(shop):
    made = SQLAlchemyDriver("sqlite")
    asyncio.run(made.connect("", 0, shop[0].path, "", ""))
    yield made
    asyncio.run(made.close())


def _held(path: str) -> int:
    """What the file holds, read as another program does."""
    with closing(sqlite3.connect(path, timeout=30)) as con:
        [(x,)] = con.execute("SELECT max(x) FROM a").fetchall()
        return x


def test_no_write_is_undone_by_a_read_of_the_engines(runtime, shop, driver):
    replaced._attach(runtime, shop)
    done, failed = threading.Event(), []

    def read() -> None:
        while not done.is_set():
            try:
                runtime.run_sync(duck(_READ))
            except Exception as exc:  # allow-ble: whatever a read fails with is the finding
                failed.append(str(exc))

    reader = threading.Thread(target=read)
    reader.start()
    lost = []
    try:
        for n in range(1000, 1000 + _WRITES):
            written = asyncio.run(driver.execute(authored(f"UPDATE a SET x = {n}")))
            if written.rowcount != 100 or _held(shop[0].path) != n:
                lost.append(n)
    finally:
        done.set()
        reader.join(30)
    assert (lost, failed) == ([], [])


def test_a_read_begun_during_a_write_waits_for_it(runtime, shop, driver):
    replaced._attach(runtime, shop)
    read: list[int] = []
    reader = threading.Thread(
        target=lambda: read.extend(r[0] for r in runtime.run_sync(duck(_READ)).rows)
    )
    with driver._transaction(writes=True) as conn:
        conn.exec_driver_sql("UPDATE a SET x = 7")
        reader.start()
        reader.join(1)
        assert reader.is_alive()
        assert read == []
    reader.join(30)
    assert read == [7] * 100
