# Copyright (c) 2026 Kenneth Stott
# Canary: cd582a31-2c31-4352-a2c2-2065b420d1f8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Two processes ensuring one foreign table converge on it (REQ-1915).

A table's foreign table is imported where a live attach or a replica build first needs it, by
whichever process gets there (``PgFederationRuntime._ensure_foreign_table``). Two servers sharing
an engine both found it absent and both imported it; the second failed ``type "orders" already
exists`` and its build waited out its retry. The check and the import are one step across
processes: the second waits for the first, then finds the table there."""

# Requirements: REQ-1915

from __future__ import annotations

import threading
import uuid
from types import SimpleNamespace

import psycopg2
import pytest

from provisa.federation.attach_connection import connection_mark
from provisa.federation.file_locks import ReadersWriterGate
from provisa.federation.pg_runtime import PgFederationRuntime
from tests.embedded_pg import PASSWORD, ROLE

pytestmark = pytest.mark.unit


@pytest.fixture
def engine_and_source(embedded_postgres_fdw):
    suffix = uuid.uuid4().hex[:8]
    source_db, engine_db = f"src_{suffix}", f"eng_{suffix}"
    admin = psycopg2.connect(embedded_postgres_fdw.dsn())
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(f'CREATE DATABASE "{source_db}"')
        cur.execute(f'CREATE DATABASE "{engine_db}"')
    src = psycopg2.connect(embedded_postgres_fdw.dsn(source_db))
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE TABLE public.orders (id integer)")
    src.close()
    details = {
        "server_ddl_for_copy": [
            "CREATE EXTENSION IF NOT EXISTS postgres_fdw",
            f'CREATE SERVER IF NOT EXISTS "src" FOREIGN DATA WRAPPER postgres_fdw '
            f"OPTIONS (host '127.0.0.1', port '{embedded_postgres_fdw.port}', dbname '{source_db}')",
            f'CREATE USER MAPPING IF NOT EXISTS FOR CURRENT_USER SERVER "src" '
            f"OPTIONS (user '{ROLE}', password '{PASSWORD}')",
            'CREATE SCHEMA IF NOT EXISTS "fdw_src"',
        ],
        "local_schema": "fdw_src",
        "remote_schema": "public",
        "server": "src",
    }
    # The engine's server and schema exist before the race, as after a source is attached once.
    eng = psycopg2.connect(embedded_postgres_fdw.dsn(engine_db))
    eng.autocommit = True
    with eng.cursor() as cur:
        for ddl in details["server_ddl_for_copy"]:
            cur.execute(ddl)
    eng.close()
    yield embedded_postgres_fdw.dsn(engine_db), details
    with admin.cursor() as cur:
        cur.execute(f'DROP DATABASE "{engine_db}" WITH (FORCE)')
        cur.execute(f'DROP DATABASE "{source_db}" WITH (FORCE)')
    admin.close()


class _PausesAfterItsCheck:
    """A cursor that, once it has asked whether the foreign table exists, waits until the other
    process has asked too (or a moment has passed): both find it absent unless one waits for the
    other's import."""

    def __init__(self, cur, both_checked: threading.Barrier) -> None:
        self._cur = cur
        self._both_checked = both_checked

    def execute(self, sql, params=None):
        self._cur.execute(sql, params)
        if "to_regclass" in sql:
            try:
                self._both_checked.wait(timeout=2)
            except threading.BrokenBarrierError:
                pass  # the other is waiting for this one's import: go on alone

    def __getattr__(self, name):
        return getattr(self._cur, name)


def test_two_processes_ensuring_one_foreign_table_both_converge_on_it(engine_and_source):
    dsn, details = engine_and_source
    both_checked = threading.Barrier(2)
    failures: list[BaseException] = []
    source = SimpleNamespace(id="src", catalog="src", table_name="orders", host="127.0.0.1")

    def _ensure() -> None:
        con = psycopg2.connect(dsn)
        con.autocommit = True
        try:
            with con.cursor() as cur:
                # Each thread stands for a process of its own.
                runtime = PgFederationRuntime.__new__(PgFederationRuntime)
                runtime._servers = {}
                runtime._attach_gate = ReadersWriterGate()  # as __init__ sets it
                runtime._ensure_foreign_table(
                    _PausesAfterItsCheck(cur, both_checked), details, source
                )
        except BaseException as exc:  # noqa: BLE001 -- the outcome is what this test reports
            failures.append(exc)
        finally:
            con.close()

    threads = [threading.Thread(target=_ensure) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert failures == []
    con = psycopg2.connect(dsn)
    try:
        with con.cursor() as cur:
            cur.execute('SELECT to_regclass(\'"fdw_src"."orders"\') IS NOT NULL')
            assert cur.fetchone()[0]
    finally:
        con.close()


def test_a_source_served_by_this_process_is_read_where_this_process_serves_it(engine_and_source):
    """REQ-1914: the foreign server an earlier process made names an address that is gone. It is
    pointed at this process's, and what was imported through it stays."""
    dsn, details = engine_and_source
    source = SimpleNamespace(
        id="src",
        catalog="src",
        table_name="orders",
        type=SimpleNamespace(value="files"),
        host="",
        port=0,
        base_url=None,
        database="",
        username="",
        password="",
        path="/data",
        federation_hints={},
        mapping={},
        download_from=None,
    )
    con = psycopg2.connect(dsn)
    con.autocommit = True
    try:
        with con.cursor() as cur:
            cur.execute(
                "SELECT split_part(o, '=', 2) FROM pg_foreign_server, unnest(srvoptions) o "
                "WHERE srvname = 'src' AND o LIKE 'port=%'"
            )
            port = cur.fetchone()[0]

            def attach(listening: str) -> int:
                """An attach by a process that has just started, serving the source there."""
                runtime = PgFederationRuntime.__new__(PgFederationRuntime)
                runtime._servers = {}
                runtime._attach_gate = ReadersWriterGate()  # as __init__ sets it
                at = {**details, "endpoint": f"127.0.0.1:{listening}"}
                runtime._ensure_foreign_table(cur, at, source)
                cur.execute("SELECT 'fdw_src.orders'::regclass::oid")
                return cur.fetchone()[0]

            imported = attach(port)
            assert attach("1") == imported  # nothing listens there
            with pytest.raises(psycopg2.OperationalError):
                cur.execute("SELECT count(*) FROM fdw_src.orders")
            assert attach(port) == imported
            cur.execute("SELECT count(*) FROM fdw_src.orders")
            assert cur.fetchone() == (0,)
    finally:
        con.close()


class _MovedMeanwhile:
    """A cursor that has another process move the source while this one waits for the server's
    lock."""

    def __init__(self, cur, move) -> None:
        self._cur, self._move = cur, move

    def execute(self, sql, params=None):
        if "pg_advisory_lock" in sql and params[0].startswith("provisa.foreign_server/"):
            self._move()
        self._cur.execute(sql, params)

    def __getattr__(self, name):
        return getattr(self._cur, name)


def test_a_server_another_process_moved_while_this_one_waited_is_left_to_it(engine_and_source):
    """REQ-1914: whether this worker's connection is the source's still is asked under the lock."""
    from contextlib import nullcontext

    from provisa.federation.attach_connection import Attaching, MovedOn, attaching

    dsn, details = engine_and_source
    before = SimpleNamespace(id="src", catalog="src", table_name="orders", host="before")
    after = SimpleNamespace(id="src", catalog="src", table_name="orders", host="after")
    moved: list[str] = []

    def _refuse(source_id: str) -> None:
        if source_id in moved:
            raise MovedOn(source_id)

    def _process() -> PgFederationRuntime:
        runtime = PgFederationRuntime.__new__(PgFederationRuntime)
        runtime._servers = {}
        runtime._attach_gate = ReadersWriterGate()  # as __init__ sets it
        return runtime

    con, other = psycopg2.connect(dsn), psycopg2.connect(dsn)
    con.autocommit = other.autocommit = True
    try:
        with con.cursor() as cur, other.cursor() as beside:

            def _move() -> None:
                _process()._ensure_server(beside, details, after, details["server_ddl_for_copy"])
                moved.append("src")

            with attaching(Attaching(_refuse, lambda _name: nullcontext())):
                with pytest.raises(MovedOn):
                    _process()._ensure_server(
                        _MovedMeanwhile(cur, _move),
                        details,
                        before,
                        details["server_ddl_for_copy"],
                    )
            _there, held = PgFederationRuntime._server_mark(cur, "src")
            assert held == connection_mark(after)
    finally:
        con.close()
        other.close()
