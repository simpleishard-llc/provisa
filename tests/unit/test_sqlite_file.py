# Copyright (c) 2026 Kenneth Stott
# Canary: 4cc4e52f-bf1b-4311-9c22-b8a625b67049
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2444: a SQLite source's file as the compiled adapter reads it, held off while this process
writes the file: the adapter's SQLite sees none of the locks Python's takes."""

# Requirements: REQ-2444, REQ-1997

from __future__ import annotations

import sqlite3
import threading

import pytest

from provisa.api import kept_reads
from provisa.core import request_deadline
from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver
from provisa.federation import file_locks
from tests.bound_statements import authored


@pytest.fixture
def path(tmp_path) -> str:
    file = tmp_path / "pets.sqlite"
    conn = sqlite3.connect(file)
    conn.executescript("CREATE TABLE pets (id INTEGER); INSERT INTO pets VALUES (1);")
    conn.close()
    return str(file)


@pytest.fixture
async def driver(path):
    opened = SQLAlchemyDriver("sqlite")
    await opened.connect("", 0, path, "", "")
    yield opened
    await opened.close()


_READ = "SELECT id FROM pets WHERE id = $1"


def test_a_statement_is_checked_on_the_adapters_own_connection(driver):
    file = kept_reads.opened_file(driver, _READ, [1])
    assert file.counts() == (0, 1)
    assert kept_reads.opened_file(driver, _READ, ["1"]) is file


@pytest.mark.parametrize(
    ("sql", "values", "why"),
    [
        ("SELECT regexp('a', 'a')", [], "no such function: regexp"),
        (_READ, [2**63], "past 64 bits"),
        (_READ, [[1]], "of the type list"),
    ],
)
def test_what_the_adapters_sqlite_does_not_take_is_pythons(driver, sql, values, why):
    with pytest.raises(kept_reads.Pythons, match=why):
        kept_reads.opened_file(driver, sql, values)


async def test_a_write_finds_no_connection_of_the_adapters_open(driver, path):
    file = kept_reads.opened_file(driver, _READ, [1])
    with driver._transaction(writes=True) as conn:
        assert file.away and file_locks.being_written(path)
        assert file.counts() == (0, 0)
        assert file.check(_READ, 1) is None
        conn.exec_driver_sql("INSERT INTO pets VALUES (2)")
    assert (file.away, file_locks.being_written(path)) == (False, False)
    assert file.check(_READ, 1) == 1
    assert (await driver.execute(authored("SELECT count(*) FROM pets"))).rows == [(2,)]


async def test_a_file_first_opened_while_it_is_written_is_not_read(driver, path):
    with file_locks.paused(path):
        with pytest.raises(kept_reads.Pythons, match="being written"):
            kept_reads.opened_file(driver, _READ, [1])
    assert kept_reads.opened_file(driver, _READ, [1]).check(_READ, 1) == 1


async def test_a_file_in_wal_mode_is_pythons(tmp_path):
    file = tmp_path / "wal.sqlite"
    conn = sqlite3.connect(file)
    conn.executescript("PRAGMA journal_mode = wal; CREATE TABLE pets (id INTEGER);")
    conn.close()
    driver = SQLAlchemyDriver("sqlite")
    await driver.connect("", 0, str(file), "", "")
    try:
        with pytest.raises(kept_reads.Pythons, match="WAL"):
            kept_reads.opened_file(driver, _READ, [1])
    finally:
        await driver.close()


async def test_a_closed_source_reads_its_file_no_more(path):
    driver = SQLAlchemyDriver("sqlite")
    await driver.connect("", 0, path, "", "")
    file = kept_reads.opened_file(driver, _READ, [1])
    await driver.close()
    assert file.away and file.counts() == (0, 0)
    assert not kept_reads.read_from_file(driver)
    assert file_locks._holders[file_locks.key(path)] == {}


async def test_a_database_in_memory_is_pythons():
    driver = SQLAlchemyDriver("sqlite")
    await driver.connect("", 0, ":memory:", "", "")
    try:
        assert not kept_reads.read_from_file(driver)
    finally:
        await driver.close()


def test_writes_of_one_file_each_pause_its_holders(driver, path):
    """Two at once: the file is read again only once both have ended."""
    file = kept_reads.opened_file(driver, _READ, [1])
    with file_locks.paused(path):
        with file_locks.paused(path):
            assert file.away
        assert file.away and file_locks.being_written(path)
    assert not file.away and not file_locks.being_written(path)


def test_a_writes_wait_for_a_reader_ends_with_its_deadline(path, monkeypatch):
    """A holder that never lets go holds the write no longer than its request may take."""
    from provisa.executor.drivers import sqlite_file

    opened = sqlite_file.SQLiteFile(path)

    class _Held:
        """The file with a read that does not end."""

        def __init__(self) -> None:
            self.calls: list[str] = []

        def pause(self) -> None:
            self.calls.append("pause")

        def resume(self) -> None:
            self.calls.append("resume")

        def let_go(self, wait_s: float) -> bool:
            threading.Event().wait(0.01)
            return False

        def close(self) -> None:
            opened_file.close()

    opened_file = opened.file
    held = _Held()
    monkeypatch.setattr(opened, "file", held)
    try:
        with pytest.raises(TimeoutError), request_deadline.within(0.2):
            with file_locks.paused(path):
                raise AssertionError("the write began beside a read")
        assert held.calls == ["pause", "resume"]
        assert not file_locks.being_written(path)
    finally:
        opened.close()
