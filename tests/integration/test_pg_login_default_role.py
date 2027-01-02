# Copyright (c) 2027 Kenneth Stott
# Canary: 3d5a0a2e-6a0b-4c39-9d8e-5b0f6f0f7c11
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404, REQ-1895: a login that opens with a role of its own has it for every read of a pooled
connection, on a source's pool and on each of the engine's.

PostgreSQL 16.4, which this module starts on a leased port and removes: the embedded server is a
later minor, whose SET SESSION AUTHORIZATION treats the role differently (changed in 16.5)."""

# Requirements: REQ-2404, REQ-1895

from __future__ import annotations

import asyncio
import os
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import quote

import psycopg
import pytest

from provisa.core.port_lease import lease_ports
from provisa.executor.drivers.postgresql import PostgreSQLDriver, source_driver
from provisa.federation.pg_runtime import _AdbcConnectionPool, _WaitingThreadedPool
from tests.bound_statements import bound

pytestmark = [pytest.mark.integration]

_IMAGE = "postgres:16.4"
_PASSWORD = "provisa"
_DATABASE = "roles"
_MADE = """
CREATE ROLE narrow NOLOGIN;
CREATE ROLE other NOLOGIN;
CREATE TABLE seen (id integer, who text);
INSERT INTO seen VALUES (1, 'narrow'), (2, 'login');
GRANT SELECT ON seen TO PUBLIC;
ALTER TABLE seen ENABLE ROW LEVEL SECURITY;
CREATE POLICY narrows ON seen TO narrow USING (who = 'narrow');
"""
#: How a login comes to open with the role: the statement that says so, and its startup options.
_GIVEN = {
    "by_role": ("ALTER ROLE by_role SET role = 'narrow'", None),
    "by_database": (f"ALTER ROLE by_database IN DATABASE {_DATABASE} SET role = 'narrow'", None),
    "by_option": ("SELECT 1", "-c role=narrow"),
}
_SEEN = (
    "SELECT concat_ws('|', pg_backend_pid(), current_user, session_user, "
    "(SELECT string_agg(who, ',' ORDER BY id) FROM seen)) AS s"
)
_LEAVES = "SELECT set_config('role', 'other', false) AS r"


@pytest.fixture(scope="module")
def server() -> Iterator[int]:
    (port,) = lease_ports(1)
    name = f"provisa-itest-default-role-{os.getpid()}"
    subprocess.run(
        ["docker", "run", "-d", "--rm", "--memory", "512m", "--name", name]
        + ["-e", "POSTGRES_USER=provisa", "-e", f"POSTGRES_PASSWORD={_PASSWORD}"]
        + ["-e", f"POSTGRES_DB={_DATABASE}", "-p", f"127.0.0.1:{port}:{port}", _IMAGE]
        + ["-c", f"port={port}"],
        check=True,
        capture_output=True,
    )
    try:
        # The image restarts the server once after initdb, whose own server listens on no TCP port.
        deadline = time.monotonic() + 120
        while True:
            try:
                admin = psycopg.connect(_dsn(port, "provisa"), autocommit=True, connect_timeout=2)
                break
            except psycopg.OperationalError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(1)
        with admin:
            admin.execute(_MADE.encode())
            for login, (given, _) in _GIVEN.items():
                admin.execute(f"CREATE ROLE {login} LOGIN PASSWORD '{_PASSWORD}'".encode())
                admin.execute(f"GRANT narrow, other TO {login}".encode())
                admin.execute(f"CREATE POLICY {login} ON seen TO {login} USING (true)".encode())
                admin.execute(given.encode())
        yield port
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def _dsn(port: int, login: str, options: str | None = None) -> str:
    dsn = f"postgresql://{login}:{_PASSWORD}@127.0.0.1:{port}/{_DATABASE}"
    return dsn if options is None else f"{dsn}?options={quote(options, safe='')}"


@contextmanager
def _driver(port: int, login: str, options: str | None) -> Iterator[Callable[[str], Any]]:
    """A source's driver, as the engine's lent pool is too."""
    drv: PostgreSQLDriver = source_driver()
    libpq = None if options is None else {"options": options}
    asyncio.run(drv.connect("127.0.0.1", port, _DATABASE, login, _PASSWORD, 1, 1, libpq=libpq))
    try:
        yield lambda sql: asyncio.run(drv.execute(bound(sql, (), style=drv.bind_style))).rows[0][0]
    finally:
        asyncio.run(drv.close())


@contextmanager
def _pool(pool: Any) -> Iterator[Callable[[str], Any]]:
    def read(sql: str) -> Any:
        con = pool.getconn()
        cur = con.cursor()
        cur.execute(sql)
        ((value,),) = cur.fetchall()
        cur.close()
        pool.putconn(con)
        return value

    try:
        yield read
    finally:
        pool.closeall()


_READS: dict[str, Callable[[int, str, str | None], Any]] = {
    "source": _driver,
    "engine": lambda *login: _pool(_WaitingThreadedPool(1, 1, _dsn(*login))),
    "engine, Arrow": lambda *login: _pool(_AdbcConnectionPool(_dsn(*login), minconn=1, maxconn=1)),
}


@pytest.mark.parametrize("reads", _READS)
@pytest.mark.parametrize("login", _GIVEN)
def test_a_logins_own_role_is_kept_from_read_to_read(server, login, reads):
    with psycopg.connect(_dsn(server, login, _GIVEN[login][1]), autocommit=True) as opened:
        ((told,),) = opened.execute(_SEEN.encode()).fetchall()
    as_opened = told.split("|")[1:]
    assert as_opened == ["narrow", login, "narrow"]
    with _READS[reads](server, login, _GIVEN[login][1]) as read:
        sessions = set()
        for _ in range(3):
            pid, *now = read(_SEEN).split("|")
            assert now == as_opened
            sessions.add(pid)
            assert read(_LEAVES) == "other"
        pid, *now = read(_SEEN).split("|")
        assert now == as_opened
        assert sessions == {pid}
