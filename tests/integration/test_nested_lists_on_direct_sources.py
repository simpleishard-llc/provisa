# Copyright (c) 2026 Kenneth Stott
# Canary: 6e0b7a54-31cd-4f8e-9b62-d85a1c40f7e9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A nested list read DIRECT from its source is a list of objects (REQ-863, REQ-2404): each nested
read the route sends to a MySQL, MariaDB or Oracle source is run there through the pool's own
driver, and its answer is the flat joined rows'. One the route keeps from the source, for a
construct its dialect does not run (``dialect_capabilities``), is the engine's. SQLite, DuckDB and
PostgreSQL: tests/unit/test_nested_read_forms.py."""

# Requirements: REQ-863, REQ-2404, REQ-1660

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable
from typing import Any

import pytest

from provisa.executor.pool import SourcePool
from provisa.transpiler.dialect_capabilities import unsupported
from provisa.transpiler.transpile import lowered_statement
from tests import city_rows
from tests.nested_forms import QUERIES, answer, city, compiled

pytestmark = [pytest.mark.integration]

CITY = city(120)


def _mysql(port: int) -> dict[str, Any]:
    import pymysql

    at = {"host": "localhost", "port": port, "user": "root", "password": "provisa"}
    conn = pymysql.connect(**at, database="provisa", autocommit=True)
    try:
        with conn.cursor() as cur:
            cur.execute("DROP DATABASE IF EXISTS city")
            cur.execute("CREATE DATABASE city")
            for table, columns in city_rows.TABLES.items():
                cur.execute(f"CREATE TABLE city.{table} ({', '.join(f'{c} INT' for c in columns)})")
                cur.executemany(
                    f"INSERT INTO city.{table} VALUES ({', '.join('%s' for _ in columns)})",
                    CITY[table],
                )
    finally:
        conn.close()
    return {**at, "database": "city"}


def _oracle(port: int) -> dict[str, Any]:
    import oracledb  # pyright: ignore[reportMissingImports]

    dsn = oracledb.makedsn("localhost", port, service_name="FREEPDB1")
    conn = oracledb.connect(user="system", password="provisa", dsn=dsn)
    conn.autocommit = True
    try:
        cur = conn.cursor()
        cur.execute(
            "BEGIN EXECUTE IMMEDIATE 'DROP USER \"city\" CASCADE'; EXCEPTION WHEN OTHERS THEN "
            "IF SQLCODE != -1918 THEN RAISE; END IF; END;"
        )
        cur.execute('CREATE USER "city" IDENTIFIED BY provisa QUOTA UNLIMITED ON USERS')
        for table, columns in city_rows.TABLES.items():
            held = ", ".join(f'"{c}" NUMBER(10)' for c in columns)
            cur.execute(f'CREATE TABLE "city"."{table}" ({held}) TABLESPACE USERS')
            cur.executemany(
                f'INSERT INTO "city"."{table}" VALUES '
                f"({', '.join(f':{i}' for i, _ in enumerate(columns, 1))})",
                CITY[table],
            )
    finally:
        conn.close()
    return {
        "host": "localhost",
        "port": port,
        "user": "system",
        "password": "provisa",
        "database": "FREEPDB1",
    }


_SOURCES: dict[str, tuple[str, Callable[[int], dict[str, Any]], str, Any]] = {
    "mysql": ("mysql", _mysql, "MYSQL_PORT", pytest.mark.requires_mysql),
    "mariadb": ("mysql", _mysql, "MARIADB_PORT", pytest.mark.requires_mariadb),
    "oracle": ("oracle", _oracle, "ORACLE_PORT", pytest.mark.requires_oracle),
}

#: No order and no limit: each list its rows as they come.
UNORDERED = {
    "a list": "trips { id fare }",
    "a list with a to-one": "trips { id driver { id grade } }",
    "a list in an unordered list": "trips { id stops { place } zone { id signs { colour } } }",
}


def _in_any_order(value: Any) -> Any:
    if isinstance(value, dict):
        return {name: _in_any_order(held) for name, held in value.items()}
    if isinstance(value, list):
        return sorted((_in_any_order(held) for held in value), key=repr)
    return value


@pytest.mark.parametrize(
    "kind", [pytest.param(name, marks=mark) for name, (*_, mark) in _SOURCES.items()]
)
def test_a_nested_list_is_objects(kind):
    dialect, seeded, port, _mark = _SOURCES[kind]
    at = seeded(int(os.environ[port]))
    loop = asyncio.new_event_loop()
    pool = SourcePool()
    loop.run_until_complete(pool.add(source_id="src", source_type=kind, **at, made_at=0))

    def read(tree, params):
        statement = lowered_statement(tree, dialect, generated=True)
        bound = statement.bound(pool.bind_style("src"), params)
        return loop.run_until_complete(pool.now("a test").execute("src", bound)).rows

    said, direct = [], []
    try:
        for name, fields in {**QUERIES, **UNORDERED}.items():
            query = f"{{ zones(order_by: [{{id: asc}}]) {{ id kind {fields} }} }}"
            tree = compiled(query)[1]
            why = unsupported(tree.sql("postgres"), tree, dialect, source_type=kind)
            if why is not None:
                said.append(f"{name}: the engine's, for {why}")
                continue
            direct.append(name)
            try:
                nested = answer(read, query, flat=False)
            except Exception as failed:  # noqa: BLE001 -- each form's failure is reported below
                said.append(f"{name}: FAILED {type(failed).__name__} {str(failed)[:300]}")
                continue
            flat = answer(read, query, flat=True)
            if _in_any_order(nested) != _in_any_order(flat) or (name in QUERIES and nested != flat):
                said.append(f"{name}: FAILED {str(nested)[:300]} is not {str(flat)[:300]}")
    finally:
        loop.run_until_complete(pool.close_all())
        loop.close()
    print(kind, *said, sep="\n")
    assert not [s for s in said if "FAILED" in s], "\n".join(said)
    # MySQL orders no JSON list; MariaDB and Oracle have no JSON literal for a list of no rows.
    assert set(direct) == (set(UNORDERED) if kind == "mysql" else set()), "\n".join(said)
