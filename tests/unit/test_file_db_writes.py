# Copyright (c) 2026 Kenneth Stott
# Canary: d9a78763-c288-4bf2-887a-e5ca7bd68205
#
# This source code is licensed under the Business Source License 1.1
"""REQ-1997, the maintainer's ruling: "writes back to file databases in a multi-node env - just
error them out when they can't a lock on it." A DuckDB file is held read-only by everything in
a process; a write pauses those holders, opens it read-write for the statement and closes it,
and is refused, naming its source, when another process has the file open. A SQLite write does
not wait for another's lock. On an encrypted org folder whose mount is shared, where no lock
reaches the other nodes, a write is refused outright.

A result still being read keeps DuckDB's instance of the file open, and ``duckdb.connect`` of the
same file spins until it is gone, which nothing interrupts: a write waits for the results being
read, within its request's deadline (REQ-1905), and one that has ended keeps nothing open."""

from __future__ import annotations

import asyncio
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb
import pytest

import provisa.core.settings_catalog  # noqa: F401 -- declares the settings read here
from provisa.core import request_deadline, settings_registry
from provisa.executor.drivers import duckdb_driver
from provisa.executor.drivers.duckdb_driver import DuckDBDriver
from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver
from provisa.executor.pool import SourcePool
from provisa.federation import file_locks
from tests.bound_statements import authored


@contextmanager
def _held_elsewhere(code: str) -> Iterator[None]:
    other = subprocess.Popen(
        [sys.executable, "-c", code + "\nprint('held', flush=True)\nimport time; time.sleep(60)"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        assert other.stdout is not None
        assert other.stdout.readline().strip() == "held"
        yield
    finally:
        other.kill()
        other.wait()


@pytest.fixture
def duck(tmp_path):
    path = str(tmp_path / "shop.duckdb")
    con = duckdb.connect(path)
    con.execute("CREATE TABLE orders (id INTEGER); INSERT INTO orders VALUES (1)")
    con.close()
    return path


def _pool_with(source_id: str, driver) -> SourcePool:
    pool = SourcePool.__new__(SourcePool)
    pool._drivers = {source_id: driver}  # type: ignore[attr-defined]
    pool._made_at = {source_id: 0}  # type: ignore[attr-defined]
    return pool


@pytest.fixture
def not_shared(monkeypatch):
    """The org file mount is this node's own (``org_files.shared_mount`` off)."""
    real = settings_registry.value
    monkeypatch.setattr(
        settings_registry,
        "value",
        lambda key: False if key == "org_files.shared_mount" else real(key),
    )


async def test_on_one_node_a_write_to_a_duckdb_file_goes_through_and_reads_see_it(duck, not_shared):
    driver = DuckDBDriver()
    await driver.connect("", 0, duck, "", "")
    # The engine's attach of the same file, held read-only and let go while the write runs.
    engine = duckdb.connect()
    engine.execute(f"ATTACH '{duck}' AS shop (READ_ONLY)")

    @contextmanager
    def engine_paused():
        engine.execute("DETACH shop")
        try:
            yield
        finally:
            engine.execute(f"ATTACH '{duck}' AS shop (READ_ONLY)")

    token = file_locks.register(duck, engine_paused)
    try:
        await driver.execute(authored("INSERT INTO orders VALUES (2)"))
        assert (await driver.execute(authored("SELECT count(*) FROM orders"))).rows == [(2,)]
        assert engine.execute("SELECT count(*) FROM shop.orders").fetchone() == (2,)
        with pytest.raises(duckdb.Error, match="read-only"):
            engine.execute("INSERT INTO shop.orders VALUES (3)")
    finally:
        file_locks.unregister(duck, token)
        engine.close()
        await driver.close()


async def test_a_duckdb_write_while_another_process_has_the_file_is_refused_naming_the_source(
    duck, not_shared
):
    driver = DuckDBDriver()
    await driver.connect("", 0, duck, "", "")
    pool = _pool_with("shop", driver)
    try:
        holder = f"import duckdb\nc = duckdb.connect({duck!r}, read_only=True)"
        with _held_elsewhere(holder):
            # Reads share the file with the other process.
            assert (
                await pool.now("a test").execute("shop", authored("SELECT count(*) FROM orders"))
            ).rows == [(1,)]
            with pytest.raises(file_locks.FileLocked) as refused:
                await pool.now("a test").execute("shop", authored("INSERT INTO orders VALUES (2)"))
        assert refused.value.source_id == "shop"
        assert "source 'shop'" in str(refused.value) and "is locked" in str(refused.value)
        # The refused write left the driver reading, and the file unchanged.
        assert (
            await pool.now("a test").execute("shop", authored("SELECT count(*) FROM orders"))
        ).rows == [(1,)]
        await pool.now("a test").execute(
            "shop", authored("INSERT INTO orders VALUES (2)")
        )  # the holder gone, it goes
    finally:
        await driver.close()


async def test_a_sqlite_write_while_another_process_writes_is_refused_naming_the_source(
    tmp_path, not_shared
):
    path = str(tmp_path / "survey.sqlite")
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE answers (a INTEGER)")
    con.commit()
    con.close()
    driver = SQLAlchemyDriver("sqlite")
    await driver.connect("", 0, path, "", "")
    pool = _pool_with("survey", driver)
    try:
        holder = (
            f"import sqlite3\nc = sqlite3.connect({path!r})\n"
            "c.execute('BEGIN IMMEDIATE')\nc.execute('INSERT INTO answers VALUES (1)')"
        )
        with _held_elsewhere(holder):
            with pytest.raises(file_locks.FileLocked) as refused:
                await pool.now("a test").execute(
                    "survey", authored("INSERT INTO answers VALUES (2)")
                )
        assert refused.value.source_id == "survey"
        await pool.now("a test").execute("survey", authored("INSERT INTO answers VALUES (2)"))
        assert (
            await pool.now("a test").execute("survey", authored("SELECT a FROM answers"))
        ).rows == [(2,)]
    finally:
        await driver.close()


async def test_on_an_encrypted_shared_org_folder_a_write_is_refused_outright(tmp_path, monkeypatch):
    from provisa.core import org_files, org_folder_crypt

    monkeypatch.setenv("PROVISA_DATA_DIR", str(tmp_path / "data"))
    real = settings_registry.value
    monkeypatch.setattr(
        settings_registry,
        "value",
        lambda key: True if key == "org_files.shared_mount" else real(key),
    )
    folder = org_files.folder("acme")
    (folder / "files" / "shop").mkdir(parents=True)
    path = str(folder / "files" / "shop" / "shop.duckdb")
    con = duckdb.connect(path)
    con.execute("CREATE TABLE orders (id INTEGER)")
    con.close()
    driver = DuckDBDriver()
    await driver.connect("", 0, path, "", "")
    pool = _pool_with("shop", driver)
    try:
        # Not encrypted: the shared mount's own lock protects the write.
        await pool.now("a test").execute("shop", authored("INSERT INTO orders VALUES (1)"))
        monkeypatch.setattr(org_folder_crypt, "is_encrypted", lambda f: f == folder)
        with pytest.raises(file_locks.UnprotectedWrite) as refused:
            await pool.now("a test").execute("shop", authored("INSERT INTO orders VALUES (2)"))
        assert "source 'shop'" in str(refused.value) and "encrypted" in str(refused.value)
        # Reads go on.
        assert (
            await pool.now("a test").execute("shop", authored("SELECT count(*) FROM orders"))
        ).rows == [(1,)]
    finally:
        await driver.close()


_MANY = "SELECT range AS id FROM range(200000)"


@pytest.fixture
def many(tmp_path):
    """A file whose table no read is done with in its first batch, its last value no number."""
    path = str(tmp_path / "many.duckdb")
    con = duckdb.connect(path)
    con.execute(
        "CREATE TABLE orders AS SELECT id, CASE WHEN id = 199999 THEN 'x' ELSE '7' END AS note "
        f"FROM ({_MANY})"
    )
    con.close()
    return path


def _in_a_process(path: str, body: str) -> str:
    """What ``body`` says, run on a driver ``d`` of the file in a process of its own: a DuckDB open
    that spins cannot be ended from inside its process, only with it."""
    script = f"""
import asyncio
import gc

gc.disable()  # what a cycle keeps, it keeps
import provisa.core.settings_catalog
from provisa.core import request_deadline
from provisa.executor.drivers import duckdb_driver
from provisa.executor.drivers.duckdb_driver import DuckDBDriver
from tests.bound_statements import authored

READ = authored("SELECT id FROM orders")
WRITE = authored("UPDATE orders SET note = '1' WHERE id = 1")


async def main():
    d = DuckDBDriver()
    await d.connect("", 0, {path!r}, "", "")
{textwrap.indent(textwrap.dedent(body), "    ")}


asyncio.run(main())
"""
    done = subprocess.run(
        [sys.executable, "-W", "ignore", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def test_a_write_ends_with_its_deadline_while_a_result_is_still_being_read(many, not_shared):
    said = _in_a_process(
        many,
        """
        stream = await d.open_stream(READ)
        await stream.fetch_arrow()
        try:
            with request_deadline.within(1.0):
                await d.execute(WRITE)
        except TimeoutError as ended:
            print("ended:", ended)
        rows = 0
        while (batch := await stream.fetch_arrow()) is not None:
            rows += batch.num_rows
        print("read on:", rows > 0)
        print("written:", (await d.execute(WRITE)).rowcount)
        """,
    )
    assert said.splitlines() == [
        "ended: request exceeded its 1s budget",
        "read on: True",
        "written: 1",
    ]


@pytest.mark.parametrize(
    "read",
    ["SELECT id FROM orders", "SELECT id FROM orders WHERE CAST(note AS integer) IS NOT NULL"],
    ids=["closed early", "failed or closed early"],
)
def test_a_result_that_has_ended_keeps_no_write_out_whatever_still_names_it(many, not_shared, read):
    said = _in_a_process(
        many,
        f"""
        stream = await d.open_stream(authored({read!r}))
        cursor = stream._cursor
        failed = None
        try:
            await stream.fetch_arrow()
        except Exception as error:
            failed = error
        await stream.close()
        print("written:", (await d.execute(WRITE)).rowcount)
        """,
    )
    assert said == "written: 1"


def test_a_result_dropped_unread_keeps_no_write_out(many, not_shared):
    said = _in_a_process(
        many,
        """
        stream = await d.open_stream(READ)
        await stream.fetch_arrow()
        del stream
        print("written:", (await d.execute(WRITE)).rowcount)
        """,
    )
    assert said == "written: 1"


def test_the_file_opens_again_after_a_close_with_a_result_still_being_read(many, not_shared):
    """A source whose connection is changed is closed and opened again."""
    said = _in_a_process(
        many,
        """
        stream = await d.open_stream(READ)
        await stream.fetch_arrow()
        await d.close()
        d = DuckDBDriver()
        await d.connect("", 0, PATH, "", "")
        try:
            await stream.fetch_arrow()
        except RuntimeError as ended:
            print(type(ended).__name__)
        print("written:", (await d.execute(WRITE)).rowcount)
        """.replace("PATH", repr(many)),
    )
    assert said.splitlines() == ["SourceClosed", "written: 1"]


async def test_a_write_goes_through_once_the_results_being_read_have_ended(many, not_shared):
    driver = DuckDBDriver()
    await driver.connect("", 0, many, "", "")
    written: list[int | None] = []

    def write() -> None:
        with request_deadline.within(30):
            done = asyncio.run(
                driver.execute(authored("UPDATE orders SET note = '1' WHERE id = 1"))
            )
        written.append(done.rowcount)

    try:
        stream = await driver.open_stream(authored("SELECT id FROM orders"))
        await stream.fetch_arrow()
        writer = threading.Thread(target=write, daemon=True)
        writer.start()
        time.sleep(0.3)
        assert written == []
        while await stream.fetch_arrow() is not None:
            pass
        writer.join(timeout=30)
        assert written == [1]
        assert (await driver.execute(authored("SELECT note FROM orders WHERE id = 1"))).rows == [
            ("1",)
        ]
    finally:
        await driver.close()


async def test_a_write_waiting_for_another_write_of_the_file_ends_with_its_deadline(duck):
    began, done = threading.Event(), threading.Event()

    def first() -> None:
        with file_locks.exclusive(duck):
            began.set()
            done.wait(30)

    writer = threading.Thread(target=first, daemon=True)
    writer.start()
    assert began.wait(10)
    started = time.monotonic()
    try:
        with pytest.raises(TimeoutError), request_deadline.within(0.5):
            with file_locks.exclusive(duck):
                raise AssertionError("two writes hold the file at once")
        assert time.monotonic() - started < 10
    finally:
        done.set()
        writer.join(timeout=30)
    with file_locks.exclusive(duck):
        pass


async def test_a_driver_closed_ends_its_open_results_by_name(many, not_shared):
    driver = DuckDBDriver()
    await driver.connect("", 0, many, "", "")
    stream = await driver.open_stream(authored("SELECT id FROM orders"))
    await stream.fetch_arrow()
    await driver.close()
    with pytest.raises(duckdb_driver.SourceClosed, match="many.duckdb is closed"):
        await stream.fetch(10)
