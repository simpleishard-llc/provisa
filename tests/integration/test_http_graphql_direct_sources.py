# Copyright (c) 2026 Kenneth Stott
# Canary: 05d3888d-8b79-4a0e-a05a-278f625267e8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: a GraphQL read of a MySQL, SQL Server or Oracle source is kept for the compiled
HTTP adapter, its statement run by the source's own Python driver, and answered and recorded as
Python answers and records it.

A server of its own (its control plane on a PostgreSQL of the test's own) reads a table of each
source on the test stack, one heavy service per test. Each request is sent both ways, as in
tests/unit/test_http_graphql_adapter.py: one with a ``baggage`` header is always Python's."""

# Requirements: REQ-2404

from __future__ import annotations

import json
import time
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, NamedTuple

import psycopg
import pytest

from tests import source_login
from tests.embedded_pg import PASSWORD, ROLE
from tests.integration.worker_boot_harness import WorkerBoot, _config, kept_reads_settled
from tests.unit.test_http_graphql_adapter import _PYTHONS, Records, _ask, _kept, _state

pytestmark = [pytest.mark.integration]


class Source(NamedTuple):
    """One kind of source: its config, the schema and table the model names, and how the test
    seeds and changes it (``run`` takes statements in the source's own SQL)."""

    config: dict[str, Any]
    schema: str
    table: str
    seed: list[str]
    drop: str
    run: Callable[[list[str]], None]


def _mariadb() -> Source:
    import pymysql

    port = int(os.environ["MARIADB_PORT"])

    def run(statements: list[str]) -> None:
        conn = pymysql.connect(
            host="localhost",
            port=port,
            user="root",
            password="provisa",
            database="provisa",
            autocommit=True,
        )
        try:
            with conn.cursor() as cur:
                for statement in statements:
                    cur.execute(statement)
        finally:
            conn.close()

    drop = "DROP TABLE IF EXISTS kept_parcels"
    return Source(
        {
            "type": "mariadb",
            "host": "localhost",
            "port": port,
            "database": "provisa",
            "username": "root",
            "password": "provisa",
        },
        "provisa",
        "kept_parcels",
        [
            drop,
            "CREATE TABLE kept_parcels (id INT PRIMARY KEY, label VARCHAR(40), "
            "weight DECIMAL(10,2), ratio DOUBLE, sent DATETIME(3), seen DATE)",
            "INSERT INTO kept_parcels VALUES "
            "(1, 'Ün\"it\\\\', 17.70, 1.72, '2024-01-01 01:17:43.500', '2024-01-01'), "
            "(2, NULL, NULL, NULL, NULL, NULL), "
            "(3, '', -0.50, 1e-7, '1999-12-31 23:59:59.000', '1999-12-31')",
        ],
        drop,
        run,
    )


def _sqlserver() -> Source:
    import pyodbc

    port = int(os.environ["SQLSERVER_PORT"])

    def run(statements: list[str]) -> None:
        conn = pyodbc.connect(
            "DRIVER={ODBC Driver 18 for SQL Server};"
            f"SERVER=localhost,{port};DATABASE=master;UID=sa;PWD=Provisa_2026!;"
            "TrustServerCertificate=yes",
            autocommit=True,
        )
        try:
            cur = conn.cursor()
            for statement in statements:
                cur.execute(statement)
        finally:
            conn.close()

    drop = "DROP TABLE IF EXISTS kept_parcels"
    return Source(
        {
            "type": "sqlserver",
            "host": "localhost",
            "port": port,
            "database": "master",
            "username": "sa",
            "password": "Provisa_2026!",
        },
        "dbo",
        "kept_parcels",
        [
            drop,
            "CREATE TABLE kept_parcels (id INT PRIMARY KEY, label NVARCHAR(40), "
            "weight DECIMAL(10,2), ratio FLOAT, sent DATETIME2(3), seen DATE)",
            "INSERT INTO kept_parcels VALUES "
            "(1, N'Ün\"it\\', 17.70, 1.72, '2024-01-01 01:17:43.500', '2024-01-01'), "
            "(2, NULL, NULL, NULL, NULL, NULL), "
            "(3, N'', -0.50, 1e-7, '1999-12-31 23:59:59.000', '1999-12-31')",
        ],
        drop,
        run,
    )


def _oracle() -> Source:
    import oracledb  # pyright: ignore[reportMissingImports]

    port = int(os.environ["ORACLE_PORT"])

    def run(statements: list[str]) -> None:
        dsn = oracledb.makedsn("localhost", port, service_name="FREEPDB1")
        conn = oracledb.connect(user="system", password="provisa", dsn=dsn)
        conn.autocommit = True
        try:
            cur = conn.cursor()
            for statement in statements:
                cur.execute(statement)
        finally:
            conn.close()

    drop = (
        "BEGIN EXECUTE IMMEDIATE 'DROP TABLE \"kept_parcels\"'; EXCEPTION WHEN OTHERS THEN "
        "IF SQLCODE != -942 THEN RAISE; END IF; END;"
    )
    insert = 'INSERT INTO "kept_parcels" VALUES '
    return Source(
        {
            "type": "oracle",
            "host": "localhost",
            "port": port,
            "database": "FREEPDB1",
            "username": "system",
            "password": "provisa",
        },
        "SYSTEM",
        # Created with quoted names, in the case the model names them: Provisa quotes every
        # Oracle identifier (REQ-1730).
        "kept_parcels",
        [
            drop,
            'CREATE TABLE "kept_parcels" ("id" NUMBER(10) PRIMARY KEY, "label" VARCHAR2(40), '
            '"weight" NUMBER(10,2), "ratio" BINARY_DOUBLE, "sent" TIMESTAMP(3), "seen" DATE)',
            insert + "(1, 'Ün\"it\\', 17.70, 1.72, "
            "TIMESTAMP '2024-01-01 01:17:43.500', DATE '2024-01-01')",
            insert + "(2, NULL, NULL, NULL, NULL, NULL)",
            # Oracle stores an empty text as NULL.
            insert
            + "(3, NULL, -0.50, 1e-7, TIMESTAMP '1999-12-31 23:59:59.000', DATE '1999-12-31')",
        ],
        drop,
        run,
    )


_SOURCES: dict[str, tuple[Callable[[], Source], Any]] = {
    "mysql": (_mariadb, pytest.mark.requires_mariadb),
    "sqlserver": (_sqlserver, pytest.mark.requires_sqlserver),
    "oracle": (_oracle, pytest.mark.requires_oracle),
}

#: The table's columns as the model types them.
_COLUMNS = {
    "id": "integer",
    "label": "varchar",
    "weight": "decimal(10,2)",
    "ratio": "double",
    "sent": "timestamp",
    "seen": "date",
}


@pytest.fixture(scope="module")
def postgres() -> Iterator[Any]:
    """A PostgreSQL of the test's own for the control plane, with the login sources sign in
    as."""
    from tests.embedded_pg import start_local_postgres

    pg = start_local_postgres()
    try:
        with psycopg.connect(pg.dsn(), autocommit=True) as conn:
            for statement in source_login.create_statements("provisa"):
                conn.execute(statement)
        yield pg
    finally:
        pg.stop()


@contextmanager
def _launched(
    postgres: Any, source: Source, database: str, roles: tuple[dict[str, Any], ...] = ()
) -> Iterator[WorkerBoot]:
    """``roles``: more roles, each seeing every column, beside the test's own."""
    config = _config("127.0.0.1", postgres.port, database)
    far = {**source.config, "id": "far", "gql_naming_convention": "hasura-default"}
    seen = ["org_admin", "analyst", "restricted", *(role["id"] for role in roles)]
    parcels = {
        "source_id": "far",
        "domain_id": "sales",
        "schema": source.schema,
        "table": source.table,
        "alias": "parcels",
        "columns": [
            {
                "name": name,
                "data_type": data_type,
                "visible_to": seen,
                "is_primary_key": name == "id",
                **(
                    {
                        "masks": [
                            {"to": ["org_admin", "analyst"], "mask": None},
                            {"mask": {"type": "constant", "value": "***"}},
                        ]
                    }
                    if name == "label"
                    else {}
                ),
            }
            for name, data_type in _COLUMNS.items()
        ],
    }
    boot = WorkerBoot(
        1,
        pg_host="127.0.0.1",
        pg_port=postgres.port,
        pg_user=ROLE,
        pg_password=PASSWORD,
        app="tests.kept_reads_main:app",
        database=database,
        extra_config={
            "sources": [*config["sources"], far],
            "tables": [*config["tables"], parcels],
            "roles": [
                {
                    "id": "restricted",
                    "description": "Test role.",
                    "capabilities": ["query_development"],
                    "domain_access": ["*"],
                },
                *roles,
            ],
            "rls_rules": [
                {
                    "description": "Test rule.",
                    "table_id": "parcels",
                    "role_id": "restricted",
                    "filter": "id < 3",
                }
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    source.run(source.seed)
    boot.create_database()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        kept_reads_settled(boot)
        yield boot
    finally:
        print(boot.log_text()[-6000:])
        boot.cleanup()
        boot.drop_database()
        source.run([source.drop])


_READS: dict[str, tuple[str, dict[str, Any] | None]] = {
    "rows": (
        "{ parcels(order_by: {id: asc}) { id label weight ratio sent seen } }",
        None,
    ),
    "limited by a variable": (
        "query($n: Int!) { parcels(order_by: {id: asc}, limit: $n) { id label } }",
        {"n": 2},
    ),
    "a bound number": (
        "query($id: Int!) { parcels(where: {id: {_eq: $id}}) { id weight } }",
        {"id": 1},
    ),
    "one row by its key": (
        "query($id: Int!) { parcels_by_pk(id: $id) { id label sent } }",
        {"id": 1},
    ),
    "no row by its key": ("{ parcels_by_pk(id: 99) { id } }", None),
    "an aggregate": ("{ parcels_aggregate { aggregate { count max { id } } } }", None),
}


def _each_source() -> list[Any]:
    return [pytest.param(name, marks=mark, id=name) for name, (_, mark) in _SOURCES.items()]


@pytest.mark.parametrize("kind", _each_source())
def test_a_read_of_the_source_is_kept_and_answered_as_python_answers_it(postgres, kind):
    source = _SOURCES[kind][0]()
    with _launched(postgres, source, f"provisa_kept_{kind}") as server:
        records = Records(server)
        for role in ("analyst", "restricted"):
            for name, (query, variables) in _READS.items():
                pythons = _ask(server, query, variables, role=role, **_PYTHONS)
                assert pythons.status == 200, (name, role, pythons)
                assert "errors" not in json.loads(pythons.body), (name, role, pythons)
                _kept(server, query, variables, role=role)
                records.settled()

                served = _state(server)["served"]
                assert _ask(server, query, variables, role=role) == pythons, (name, role)
                assert _state(server)["served"] == served + 1, (name, role)
                kept = records.take(2)
                _ask(server, query, variables, role=role, **_PYTHONS)
                assert kept == records.take(2), (name, role)

        # The restricted role reads less: the rows its rule leaves, its label masked.
        rows = json.loads(_ask(server, _READS["rows"][0], role="restricted").body)
        assert [r["id"] for r in rows["data"]["parcels"]] == [1, 2]
        assert {r["label"] for r in rows["data"]["parcels"]} == {"***"}

        # A statement the source refuses: the adapter hands the request to Python, which
        # answers with the driver's own error (a 500 naming it), as for a request that was never
        # kept.
        query, variables = _READS["rows"]
        _kept(server, query, variables)
        source.run([source.drop])
        pythons = _ask(server, query, variables, **_PYTHONS)
        assert pythons.status == 500, pythons
        assert _ask(server, query, variables) == pythons


# -- review (REQ-2404): a NaN, the deadline, a client that leaves, the pool --------------------


@pytest.mark.requires_oracle
def test_a_nan_is_answered_as_python_answers_it(postgres):
    """An Oracle BINARY_DOUBLE NaN is written as Python writes it, at a list root and at one row
    by its key."""
    source = _oracle()
    reads = {
        "rows": ("{ parcels(order_by: {id: asc}) { id ratio } }", None),
        "one row by its key": (
            "query($id: Int!) { parcels_by_pk(id: $id) { id ratio } }",
            {"id": 1},
        ),
    }
    with _launched(postgres, source, "provisa_kept_nan") as server:
        for query, variables in reads.values():
            _kept(server, query, variables)
        source.run(['UPDATE "kept_parcels" SET "ratio" = BINARY_DOUBLE_NAN WHERE "id" = 1'])
        for name, (query, variables) in reads.items():
            pythons = _ask(server, query, variables, **_PYTHONS)
            assert pythons.status == 200, (name, pythons)
            assert _ask(server, query, variables) == pythons, name


@contextmanager
def _mariadb_locked() -> Iterator[Callable[[], int]]:
    """Every read of the table waits. Gives the count of the statements that do."""
    import pymysql

    def connect() -> Any:
        return pymysql.connect(
            host="localhost",
            port=int(os.environ["MARIADB_PORT"]),
            user="root",
            password="provisa",
            database="provisa",
            autocommit=True,
        )

    holder, watcher = connect(), connect()
    try:
        with holder.cursor() as cur:
            cur.execute("LOCK TABLES kept_parcels WRITE")

        def waiting() -> int:
            with watcher.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(*) FROM information_schema.PROCESSLIST "
                    "WHERE STATE LIKE 'Waiting for table%' AND INFO LIKE '%kept_parcels%'"
                )
                return int(cur.fetchone()[0])

        yield waiting
    finally:
        holder.close()
        watcher.close()


@contextmanager
def _sqlserver_locked() -> Iterator[Callable[[], int]]:
    """Every read of the table waits. Gives the count of the statements that do."""
    import pyodbc

    def connect(autocommit: bool) -> Any:
        return pyodbc.connect(
            "DRIVER={ODBC Driver 18 for SQL Server};"
            f"SERVER=localhost,{os.environ['SQLSERVER_PORT']};DATABASE=master;UID=sa;"
            "PWD=Provisa_2026!;TrustServerCertificate=yes",
            autocommit=autocommit,
        )

    holder, watcher = connect(False), connect(True)
    try:
        holder.cursor().execute(
            "SELECT COUNT(*) FROM kept_parcels WITH (TABLOCKX, HOLDLOCK)"
        ).fetchall()

        def waiting() -> int:
            return int(
                watcher.cursor()
                .execute(
                    "SELECT COUNT(*) FROM sys.dm_exec_requests r "
                    "CROSS APPLY sys.dm_exec_sql_text(r.sql_handle) t "
                    "WHERE r.blocking_session_id <> 0 AND t.text LIKE '%kept_parcels%'"
                )
                .fetchone()[0]
            )

        yield waiting
    finally:
        holder.rollback()
        holder.close()
        watcher.close()


_LOCKED: dict[str, tuple[Callable[[], Source], Callable[[], Any], Any]] = {
    "mysql": (_mariadb, _mariadb_locked, pytest.mark.requires_mariadb),
    "sqlserver": (_sqlserver, _sqlserver_locked, pytest.mark.requires_sqlserver),
}

#: The source's pool, and so the threads that run its kept reads: each of the cases below runs
#: more reads than it holds, so a connection one of them kept would leave the next waiting.
_POOL_MAX = 2


@pytest.mark.parametrize(
    "kind", [pytest.param(name, marks=mark, id=name) for name, (*_, mark) in _LOCKED.items()]
)
def test_a_kept_read_ends_at_its_deadline_and_with_its_client_and_gives_back_its_connection(
    postgres, kind
):
    from tests.unit.test_http_graphql_adapter import _connect, _set, _until

    made, locked, _ = _LOCKED[kind]
    source = made()
    source = source._replace(config={**source.config, "pool_max": _POOL_MAX, "pool_min": 1})
    query, variables = _READS["rows"]
    with _launched(postgres, source, f"provisa_kept_ends_{kind}") as server:
        records = Records(server)

        # The request's deadline: answered as Python answers it, its statement cancelled.
        _set(server, limits__request_timeout=2)
        try:
            _kept(server, query, variables)
            records.settled()
            with locked() as waiting:
                lates = []
                for _ in range(_POOL_MAX + 1):
                    start = time.monotonic()
                    lates.append(_ask(server, query, variables))
                    assert 1.5 < time.monotonic() - start < 10
                kept = records.rest()
                records.settled()
                pythons = _ask(server, query, variables, **_PYTHONS)
                _until(lambda: waiting() == 0)
            assert pythons.status == 504, pythons
            assert lates == [pythons] * (_POOL_MAX + 1)
            assert [r["status_code"] for r in kept] == [
                r["status_code"] for r in records.rest()
            ] * (_POOL_MAX + 1)
        finally:
            _set(server, limits__request_timeout=None)
        assert _ask(server, query, variables).status == 200

        # A client that leaves: its statement is cancelled at once, not at the deadline.
        body = json.dumps({"query": query}).encode()
        with locked() as waiting:
            for _ in range(_POOL_MAX + 1):
                with _connect(server) as sock:
                    sock.sendall(
                        b"POST /data/graphql HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                        b"X-Provisa-Role: analyst\r\nContent-Type: application/json\r\n"
                        + f"Content-Length: {len(body)}\r\n\r\n".encode()
                        + body
                    )
                    _until(lambda: waiting() == 1)
                _until(lambda: waiting() == 0)

        # Every connection went back: as many reads as the pool holds and more are answered.
        served = _state(server)["served"]
        for _ in range(_POOL_MAX + 1):
            answer = _ask(server, query, variables)
            assert answer.status == 200, answer
        assert _state(server)["served"] == served + _POOL_MAX + 1


@pytest.mark.requires_mariadb
def test_a_kept_read_that_waits_for_a_connection_waits_as_long_as_pythons_does(postgres):
    """More reads at once than the source's pool holds: on Python's own path the one left over
    waits for a connection as long as the pool waits (``BlockingPool.getconn``, its driver's
    ``_ACQUIRE_TIMEOUT``) and is answered that none was returned (500), the others at the
    request's deadline (504). A kept read's run waits in its source's line for one of as many
    threads as the pool holds, and is answered as Python answers it."""
    from concurrent.futures import ThreadPoolExecutor

    from provisa.executor.drivers.mysql import MySQLDriver
    from tests.unit.test_http_graphql_adapter import _set, _until

    timeout = MySQLDriver._ACQUIRE_TIMEOUT + 6
    source = _mariadb()
    source = source._replace(config={**source.config, "pool_max": _POOL_MAX, "pool_min": 1})
    query, variables = _READS["rows"]
    with _launched(postgres, source, "provisa_kept_pool_wait") as server:
        _set(server, limits__request_timeout=timeout)
        try:
            _kept(server, query, variables)

            def at_once(**headers: str) -> list[tuple[int, bytes]]:
                def one(_: int) -> tuple[int, bytes]:
                    answer = _ask(server, query, variables, **headers)
                    return answer.status, answer.body

                with _mariadb_locked() as waiting:
                    with ThreadPoolExecutor(_POOL_MAX + 1) as pool:
                        answers = list(pool.map(one, range(_POOL_MAX + 1)))
                    _until(lambda: waiting() == 0)
                return sorted(answers)

            pythons = at_once(**_PYTHONS)
            assert [status for status, *_ in pythons] == [500] + [504] * _POOL_MAX, pythons
            kept = at_once()
            assert kept == pythons
        finally:
            _set(server, limits__request_timeout=None)


#: A role whose reads have less time than the source's pool has a borrower wait for a connection
#: (``MySQLDriver._ACQUIRE_TIMEOUT``): its wait for one ends with its deadline.
_HURRIED = {
    "id": "hurried",
    "description": "Test role whose reads end before the pool's wait does.",
    "capabilities": ["query_development"],
    "domain_access": ["*"],
    "rate_limit": {"max_query_time_ms": 2000},
}


@pytest.mark.requires_mariadb
@pytest.mark.parametrize("holders", ["pythons", "kept"])
def test_a_kept_read_whose_deadline_ends_its_wait_for_a_connection_is_answered_as_pythons_is(
    postgres, holders
):
    """Every connection of the source's pool is held by a read with time to spare, and a read of
    a role with less time than the pool's wait asks for one. On Python's own path the pool waits
    for one as long as the read has, and the read is answered as its timeout, naming the role's
    setting: its deadline ended the wait, not the pool's limit (``sync_pool.Wait``). A kept read
    is answered the same, whether the holders are Python's (its run is taken, and waits for
    a connection) or kept themselves (its run waits to be taken)."""
    from concurrent.futures import ThreadPoolExecutor

    from tests.unit.test_http_graphql_adapter import _until

    source = _mariadb()
    source = source._replace(config={**source.config, "pool_max": _POOL_MAX, "pool_min": 1})
    query, variables = _READS["rows"]
    held = _PYTHONS if holders == "pythons" else {}
    with _launched(postgres, source, f"provisa_kept_hurried_{holders}", (_HURRIED,)) as server:
        _kept(server, query, variables, role="hurried")
        if not held:
            _kept(server, query, variables)

        def hurried(**headers: str) -> tuple[Any, float]:
            """The hurried read's answer while the holders hold every connection, and how long it
            took. The holders are answered once the table is let go."""
            with ThreadPoolExecutor(_POOL_MAX) as pool:
                with _mariadb_locked() as waiting:
                    holding = [
                        pool.submit(_ask, server, query, variables, **held)
                        for _ in range(_POOL_MAX)
                    ]
                    _until(lambda: waiting() == _POOL_MAX)
                    start = time.monotonic()
                    answer = _ask(server, query, variables, role="hurried", **headers)
                    took = time.monotonic() - start
                assert [h.result().status for h in holding] == [200] * _POOL_MAX
            return answer, took

        pythons, pythons_took = hurried(**_PYTHONS)
        kept, kept_took = hurried()
        assert pythons.status == 504, pythons
        assert b"max_query_time_ms" in pythons.body, pythons
        # Each ends with its role's time, not the pool's wait.
        assert pythons_took < 6, pythons_took
        assert kept_took < 6, kept_took
        assert kept == pythons, (kept, pythons)


# -- review 5 (REQ-2404): a failure after the first batch of rows ---------------------------------


def _mariadb_failing_late(
    rows: int,
    fails_past: int,
    then: str = "SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'kept late boom'",
) -> Source:
    """A MariaDB view of ``rows`` rows whose read fails once a row past ``fails_past`` is made, but
    only while ``kept_late_flag`` holds a row: the read is kept first, then made to fail. Its
    columns are the model's (``_COLUMNS``); its rows come in key order. ``then``: what the view's
    function does with that row (``x`` is the row's key)."""
    mariadb = _mariadb()
    view = "kept_late_parcels"
    digits = ", ".join(f"({d})" for d in range(10))
    drop = (
        "DROP VIEW IF EXISTS kept_late_parcels",
        "DROP FUNCTION IF EXISTS kept_late_boom",
        "DROP TABLE IF EXISTS kept_late_many",
        "DROP TABLE IF EXISTS kept_late_digits",
        "DROP TABLE IF EXISTS kept_late_flag",
    )
    seed = [
        *drop,
        "CREATE TABLE kept_late_flag (on_ INT)",
        "CREATE TABLE kept_late_digits (d INT)",
        f"INSERT INTO kept_late_digits VALUES {digits}",
        "CREATE TABLE kept_late_many (id INT PRIMARY KEY)",
        "INSERT INTO kept_late_many SELECT a.d + 10 * b.d + 100 * c.d + 1000 * e.d "
        "+ 10000 * f.d + 1 FROM kept_late_digits a, kept_late_digits b, kept_late_digits c, "
        f"kept_late_digits e, kept_late_digits f WHERE a.d + 10 * b.d + 100 * c.d + 1000 * e.d "
        f"+ 10000 * f.d < {rows}",
        "CREATE FUNCTION kept_late_boom(x INT) RETURNS INT NOT DETERMINISTIC READS SQL DATA "
        f"BEGIN IF x > {fails_past} AND EXISTS (SELECT 1 FROM kept_late_flag) THEN "
        f"{then}; END IF; RETURN x; END",
        f"CREATE VIEW {view} AS SELECT kept_late_boom(id) AS id, CAST(NULL AS CHAR(40)) AS label, "
        "CAST(NULL AS DECIMAL(10,2)) AS weight, CAST(NULL AS DOUBLE) AS ratio, "
        "CAST(NULL AS DATETIME(3)) AS sent, CAST(NULL AS DATE) AS seen FROM kept_late_many",
    ]
    return mariadb._replace(table=view, seed=seed, drop=drop[0])


#: A role that reads every row: no row limit bounds its reads, so its list is streamed.
_WHOLE = {
    "id": "whole",
    "description": "Test role that reads every row.",
    "capabilities": ["query_development", "full_results"],
    "domain_access": ["*"],
}


@pytest.mark.requires_mariadb
def test_a_kept_read_that_fails_after_its_first_batch_is_answered_as_pythons_is(postgres):
    """A list read whose source fails after the first batch of its rows has been read. On
    Python's own path that batch is the field's, and the failure is its error in the answer
    (``cache.parts._guarded``: a 200 with the rows read and ``errors``). A kept read is answered
    the same, not handed to Python as a read that failed before its first row (a 500)."""
    from provisa.federation.runtime_support import _STREAM_BATCH_ROWS

    # Past the first batch, before the second ends: the rows of the first are read.
    source = _mariadb_failing_late(_STREAM_BATCH_ROWS + 4_000, _STREAM_BATCH_ROWS + 400)
    query = "{ parcels { id } }"
    with _launched(postgres, source, "provisa_kept_late", (_WHOLE,)) as server:
        _kept(server, query, None, role="whole")
        source.run(["INSERT INTO kept_late_flag VALUES (1)"])

        pythons = _ask(server, query, None, role="whole", **_PYTHONS)
        assert pythons.status == 200, pythons
        answered = json.loads(pythons.body)
        assert len(answered["data"]["parcels"]) == _STREAM_BATCH_ROWS, answered.get("errors")
        # The function's own text could quote its row, so it is never told: its SQLSTATE is (REQ-2087).
        said = [error["message"] for error in answered["errors"]]
        assert said == ["the source refused the statement (SQLSTATE 45000)"], answered["errors"]

        kept = _ask(server, query, None, role="whole")
        assert kept.status == pythons.status, kept
        assert kept == pythons


#: A role that reads every row, in less time than a row past the first batch takes to be made.
_BRIEF = {
    "id": "brief",
    "description": "Test role that reads every row, briefly.",
    "capabilities": ["query_development", "full_results"],
    "domain_access": ["*"],
    "rate_limit": {"max_query_time_ms": 6000},
}


@pytest.mark.requires_mariadb
def test_a_kept_read_whose_deadline_passes_after_its_first_batch_is_answered_as_pythons_is(
    postgres,
):
    """A list read whose role's time runs out after the first batch of its rows has been read,
    and before anything of the answer was sent. A kept read is answered as Python's own path
    answers it."""
    from provisa.federation.runtime_support import _STREAM_BATCH_ROWS

    # Each row past the first batch waits longer than the role's time.
    source = _mariadb_failing_late(
        _STREAM_BATCH_ROWS + 4_000, _STREAM_BATCH_ROWS + 400, then="SET x = x + SLEEP(30)"
    )
    query = "{ parcels { id } }"
    with _launched(postgres, source, "provisa_kept_late_deadline", (_BRIEF,)) as server:
        _kept(server, query, None, role="brief")
        source.run(["INSERT INTO kept_late_flag VALUES (1)"])

        start = time.monotonic()
        pythons = _ask(server, query, None, role="brief", **_PYTHONS)
        assert time.monotonic() - start < 20, pythons
        start = time.monotonic()
        kept = _ask(server, query, None, role="brief")
        assert time.monotonic() - start < 20, kept
        assert kept == pythons, (kept, pythons)


# -- a value root after a list already sent (REQ-2404) --------------------------------------------


def _sqlserver_doubled(rows: int) -> Source:
    """A SQL Server view of ``rows`` rows, keys from 1, that holds key 1 twice while
    ``kept_doubled_flag`` holds a row: the read is kept first, then its key made to match two rows.
    Its columns are the model's (``_COLUMNS``). SQL Server's, whose statements its Python driver
    runs for the adapter (``kept_reads.run_by_python``)."""
    sqlserver = _sqlserver()
    view = "kept_doubled_parcels"
    digits = ", ".join(f"({d})" for d in range(10))
    drop = (
        "DROP VIEW IF EXISTS kept_doubled_parcels",
        "DROP TABLE IF EXISTS kept_doubled_many",
        "DROP TABLE IF EXISTS kept_doubled_digits",
        "DROP TABLE IF EXISTS kept_doubled_flag",
    )
    columns = (
        "CAST(NULL AS NVARCHAR(40)) AS label, CAST(NULL AS DECIMAL(10,2)) AS weight, "
        "CAST(NULL AS FLOAT) AS ratio, CAST(NULL AS DATETIME2(3)) AS sent, "
        "CAST(NULL AS DATE) AS seen"
    )
    seed = [
        *drop,
        "CREATE TABLE kept_doubled_flag (on_ INT)",
        "CREATE TABLE kept_doubled_digits (d INT)",
        f"INSERT INTO kept_doubled_digits VALUES {digits}",
        "CREATE TABLE kept_doubled_many (id INT PRIMARY KEY)",
        "INSERT INTO kept_doubled_many SELECT a.d + 10 * b.d + 100 * c.d + 1000 * e.d "
        "+ 10000 * f.d + 1 FROM kept_doubled_digits a, kept_doubled_digits b, "
        "kept_doubled_digits c, kept_doubled_digits e, kept_doubled_digits f "
        f"WHERE a.d + 10 * b.d + 100 * c.d + 1000 * e.d + 10000 * f.d < {rows}",
        f"CREATE VIEW {view} AS SELECT id, {columns} FROM kept_doubled_many "
        f"UNION ALL SELECT 1 AS id, {columns} FROM kept_doubled_flag",
    ]
    return sqlserver._replace(table=view, seed=seed, drop=drop[0])


@pytest.mark.requires_sqlserver
def test_a_value_root_after_a_list_already_sent_fails_the_request_as_pythons_does(postgres):
    """A list root past a batch of rows, then a ``_by_pk`` root whose key matched two rows. Python's
    own path reads every value root before it writes anything of the answer
    (``endpoint._answer_of_parts``), so the ``_by_pk`` root's failure fails the request (a 500),
    however many rows of the list come before it in the document. A kept read is answered the same,
    never with the failure as an error beside the list's rows already sent (a 200)."""
    from provisa.federation.runtime_support import _STREAM_BATCH_ROWS

    source = _sqlserver_doubled(_STREAM_BATCH_ROWS + 4_000)
    query = "{ parcels { id } parcels_by_pk(id: 1) { id } }"
    with _launched(postgres, source, "provisa_kept_value_late", (_WHOLE,)) as server:
        _kept(server, query, None, role="whole")
        source.run(["INSERT INTO kept_doubled_flag VALUES (1)"])

        pythons = _ask(server, query, None, role="whole", **_PYTHONS)
        assert pythons.status == 500, pythons

        served = _state(server)["served"]
        kept = _ask(server, query, None, role="whole")
        assert _state(server)["served"] == served
        assert kept == pythons, (kept.status, kept.body[:300], pythons)
