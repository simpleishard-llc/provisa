# Copyright (c) 2026 Kenneth Stott
# Canary: 2f83253c-ee25-430c-b9fa-5eb43943b6bc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Keeping a read for the compiled adapter imports nothing (REQ-2403, REQ-2404).

The first read a worker keeps is its first request after it reports ready. Asking whether that
read's driver runs a kept statement imported the MySQL, Oracle and SQL Server client libraries,
whatever the worker's own sources are: 15 ms of the first request, and over 100 ms where Python
had still to write their bytecode (integration runs 51621010056 and 51631679053)."""

# Requirements: REQ-2403, REQ-2404

from __future__ import annotations

import ast
import sqlite3
import subprocess
import sys

import pytest

from provisa.api import kept_reads
from provisa.executor.drivers.jdbc_source import JdbcSourceDriver
from provisa.executor.drivers.mysql import MySQLDriver
from provisa.executor.drivers.mysql_rust import MySQLRustDriver
from provisa.executor.drivers.oracle import OracleDriver
from provisa.executor.drivers.postgresql import PostgreSQLDriver
from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver
from provisa.executor.drivers.sqlserver import SQLServerDriver

pytestmark = [pytest.mark.unit]

# In a process of its own: this one has imported every driver.
_ASKED = """
import asyncio, sys
from provisa.api import kept_reads
from provisa.executor.drivers.postgresql import PostgreSQLDriver

def asked(driver):
    held = set(sys.modules)
    answers = kept_reads.run_by_python(driver), kept_reads.read_from_file(driver)
    if answers[1]:
        kept_reads.opened_file(driver, "SELECT id FROM pets", [])
    return answers, sorted(set(sys.modules) - held)

told = [asked(PostgreSQLDriver())]

from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver

async def file():
    driver = SQLAlchemyDriver("sqlite")
    await driver.connect("", 0, sys.argv[1], "", "")
    told.append(asked(driver))
    await driver.close()

asyncio.run(file())
print(told)
"""


def test_keeping_a_read_imports_nothing(tmp_path):
    path = tmp_path / "pets.sqlite"
    conn = sqlite3.connect(path)
    conn.executescript("CREATE TABLE pets (id INTEGER);")
    conn.close()
    ran = subprocess.run(
        [sys.executable, "-c", _ASKED, str(path)], capture_output=True, text=True, check=False
    )
    assert ran.returncode == 0, ran.stderr
    postgresql, sqlite = ast.literal_eval(ran.stdout.splitlines()[-1])
    assert postgresql == ((False, False), [])
    assert sqlite == ((False, True), [])


@pytest.mark.parametrize("driver", [MySQLDriver, MySQLRustDriver, OracleDriver, SQLServerDriver])
def test_the_measured_drivers_run_a_kept_read(driver):
    assert kept_reads.run_by_python(driver())
    assert not kept_reads.read_from_file(driver())


def test_any_other_driver_runs_none():
    for driver in (PostgreSQLDriver(), SQLAlchemyDriver("sqlite"), JdbcSourceDriver(), None):
        assert not kept_reads.run_by_python(driver)
        assert not kept_reads.read_from_file(driver)


async def test_a_jdbc_sources_sqlite_file_is_pythons(tmp_path):
    path = tmp_path / "pets.sqlite"
    sqlite3.connect(path).close()
    driver = JdbcSourceDriver()
    driver.configure({"url": f"sqlite:///{path}", "sql_dialect": "sqlite"})
    await driver.connect("", 0, "", "", "")
    try:
        assert driver.reads_sqlite_file
        assert not kept_reads.read_from_file(driver)
    finally:
        await driver.close()
