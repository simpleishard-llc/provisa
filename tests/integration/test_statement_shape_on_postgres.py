# Copyright (c) 2026 Kenneth Stott
# Canary: d140e631-863d-47e5-8a07-018142b0baeb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A statement kept by its shape is answered by PostgreSQL as its own text is (REQ-1877).

The engine takes two expressions written alike for one, so a value bound twice under two numbers
makes a statement PostgreSQL answers one it refuses. Every form of ``tests/statement_forms.py`` is
planned by the pipeline for a run of values, and each plan is run on a real server, through the
driver a PostgreSQL source is read by, beside the plan of the statement's own text."""

# Requirements: REQ-1877

from __future__ import annotations

import os
import uuid

import psycopg
import pytest

from provisa.executor.drivers.postgresql import PostgreSQLDriver
from tests.bound_statements import bound
from tests.statement_forms import (
    ASKED,
    ASKED_MOMENTS,
    EDGE_MOMENTS,
    EDGE_ROWS,
    FORMS,
    MOMENT_COLUMNS,
    MOMENT_FORMS,
    NOT_POSTGRES,
    TABLE_ROWS,
    on_its_own_text,
)
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_statement_shape import _built, _Engine, _sql, orders  # noqa: F401

pytestmark = [pytest.mark.integration]

_PG = {
    "host": os.environ.get("PG_HOST", "localhost"),
    "port": int(os.environ.get("PG_PORT", "5432")),
    "user": os.environ.get("PG_USER", "provisa"),
    "password": os.environ.get("PG_PASSWORD", "provisa"),
}
_ADMIN = os.environ.get("PG_DATABASE", "provisa")


@pytest.fixture(scope="module")
def database():
    """A database of the test's own, holding the table the model registers, ``sales.orders``."""
    name = f"statement_forms_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(**_PG, dbname=_ADMIN, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        try:
            with psycopg.connect(**_PG, dbname=name, autocommit=True) as db:
                db.execute("CREATE SCHEMA sales")
                db.execute(
                    "CREATE TABLE sales.orders (id int, region varchar(20), code char(5),"
                    f" amount numeric(10,2), placed date, kind int, {MOMENT_COLUMNS})"
                )
                db.execute(f"INSERT INTO sales.orders VALUES {TABLE_ROWS}")
            yield name
        finally:
            admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize("form", sorted(FORMS.keys() - NOT_POSTGRES))
async def test_a_kept_statement_answers_as_its_text_does_on_postgres(
    orders,  # noqa: F811
    database,
    ask,
    form,
):
    orders.state.roles["analyst"]["capabilities"] = ["ignore_relationships"]
    driver = PostgreSQLDriver()
    await driver.connect(min_pool=1, max_pool=1, database=database, **_PG)

    async def answered(plan):
        ran = await driver.execute(
            bound(plan.sql, plan.exec_params or (), style=PostgreSQLDriver.bind_style)
        )
        return ran.column_names, sorted(map(str, ran.rows))

    try:
        for values in ASKED:
            sql = FORMS[form].format(*values)
            own = await answered(await on_its_own_text(orders, ask, sql))
            assert await answered(await ask(orders, sql)) == own, values
    finally:
        await driver.close()


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize("form", sorted(MOMENT_FORMS))
async def test_a_kept_moment_answers_as_its_text_does_on_postgres(
    orders,  # noqa: F811
    database,
    ask,
    form,
):
    """A date or a timestamp bound as its column's type, an instant or a uuid kept in the text
    (REQ-1877, amended 2026-12-14), read through the PostgreSQL source's driver in a session not
    on UTC: the rows, or the refusal, of each value's own text."""
    driver = PostgreSQLDriver()
    await driver.connect(
        min_pool=1,
        max_pool=1,
        database=database,
        libpq={"options": "-c TimeZone=America/Sao_Paulo"},
        **_PG,
    )

    async def answered(plan):
        try:
            made = await plan
            ran = await driver.execute(
                bound(made.sql, made.exec_params or (), style=PostgreSQLDriver.bind_style)
            )
            return sorted(map(str, ran.rows))
        except Exception as refused:  # noqa: BLE001 -- compared: a refusal is the text's own too
            return type(refused).__name__

    try:
        zone = await driver.execute(bound("SHOW TimeZone", style=PostgreSQLDriver.bind_style))
        assert zone.rows == [("America/Sao_Paulo",)]
        for values in ASKED_MOMENTS:
            sql = MOMENT_FORMS[form].format(*values)
            own = await answered(on_its_own_text(orders, ask, sql))
            assert await answered(ask(orders, sql)) == own, values
    finally:
        await driver.close()


# -- on the ClickHouse engine, reading the PostgreSQL source through its PostgreSQL database engine --


@pytest.fixture(scope="module")
def edges():
    """A database of the test's own whose ``sales.orders`` holds a row on each edge day of
    ClickHouse's ``Date``, ``Date32`` and ``DateTime64`` too."""
    name = f"statement_edges_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(**_PG, dbname=_ADMIN, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        try:
            with psycopg.connect(**_PG, dbname=name, autocommit=True) as db:
                db.execute("CREATE SCHEMA sales")
                db.execute(
                    "CREATE TABLE sales.orders (id int, region varchar(20), code char(5),"
                    f" amount numeric(10,2), placed date, kind int, {MOMENT_COLUMNS})"
                )
                db.execute(f"INSERT INTO sales.orders VALUES {TABLE_ROWS}, {EDGE_ROWS}")
            yield name
        finally:
            admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


_CLICKHOUSE_ZONE = "Asia/Kolkata"


@pytest.fixture(scope="module")
def clickhouse(edges):
    """The ClickHouse engine (chdb) with the edge database's ``sales`` schema mounted as its
    database ``sales``, as the engine mounts a PostgreSQL source (``ClickHousePostgresConnector``)."""
    from provisa.federation.clickhouse_connectors import database_ddl, engine_call
    from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime

    runtime = ClickHouseFederationRuntime.embedded()
    mount = engine_call(
        "PostgreSQL",
        f"{_PG['host']}:{_PG['port']}",
        edges,
        _PG["user"],
        _PG["password"],
        "sales",
    )
    runtime.run_sync(_on_clickhouse(database_ddl("sales", mount), []))
    yield runtime
    runtime.close()


def _on_clickhouse(sql: str, values: list):
    """``sql`` (PostgreSQL, its values ``$1`` ...) as the ClickHouse engine sends it, in the
    session zone ``_CLICKHOUSE_ZONE``; DDL as written."""
    import sqlglot

    from provisa.federation.clickhouse_runtime import _with_setting
    from provisa.federation.engine import build_clickhouse_engine

    if sql.startswith("CREATE"):
        tree = sqlglot.parse_one(sql, read="clickhouse")
    else:
        tree = sqlglot.parse_one(sql, read="postgres")
        tree = _with_setting(tree, "session_timezone", _CLICKHOUSE_ZONE)
    return build_clickhouse_engine().backend.bound_physical(tree, values)


def test_the_clickhouse_engine_reads_a_postgresql_moment_as_its_own_type(clickhouse):
    """What the comparisons below are made on: PostgreSQL's date and timestamp as ClickHouse
    mounts them."""
    import sqlglot

    from provisa.federation.engine import build_clickhouse_engine

    describe = sqlglot.parse_one(
        "SELECT name, type FROM system.columns WHERE database = 'sales' AND table = 'orders'"
        " AND name IN ('placed', 'stamp') ORDER BY name",
        read="clickhouse",
    )
    ran = clickhouse.run_sync(build_clickhouse_engine().backend.bound_physical(describe, []))
    assert sorted(ran.rows) == [
        ("placed", "Nullable(Date32)"),
        ("stamp", "Nullable(DateTime64(6))"),
    ]


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize("form", sorted(MOMENT_FORMS))
async def test_a_kept_moment_answers_as_its_text_does_on_the_clickhouse_engine(
    orders,  # noqa: F811
    clickhouse,
    ask,
    form,
):
    """A PostgreSQL source read by the ClickHouse engine, which mounts its date as a ``Date32``
    and its timestamp as a ``DateTime64(6)``: the rows, or the refusal, of each value's own text,
    on and beyond each edge of ClickHouse's date types (REQ-1877, amended 2026-12-21). The engine
    sends a value in the text to PostgreSQL and compares a bound one itself: a timestamp bound in
    the session zone answered otherwise than its text on 2024-01-01 (run 50917089024), and a date
    did on the rows before 1900-01-02 for every day bound (runs 50924554690, 50932777423). Both stay
    in the text on this engine."""
    orders.state.federation_engine = _Engine("clickhouse")

    async def answered(plan):
        try:
            made = await plan
            ran = clickhouse.run_sync(_on_clickhouse(made.sql, list(made.exec_params or [])))
            return sorted(map(str, ran.rows))
        except Exception as refused:  # noqa: BLE001 -- compared: a refusal is the text's own too
            return type(refused).__name__

    for values in (*ASKED_MOMENTS, *EDGE_MOMENTS):
        sql = MOMENT_FORMS[form].format(*values)
        own = await answered(on_its_own_text(orders, ask, sql))
        assert await answered(ask(orders, sql)) == own, values


# -- on the DuckDB engine, reading the PostgreSQL source through its postgres extension ---------


@pytest.fixture(scope="module")
def duck(edges):
    """The DuckDB engine's connection with the edge database attached as ``pg``, as the engine
    attaches a PostgreSQL source, in a session zone not on UTC."""
    from provisa.federation import duckdb_extensions

    db = duckdb_extensions.connect()
    db.execute("INSTALL postgres")
    db.execute("LOAD postgres")
    db.execute("SET TimeZone = 'America/Sao_Paulo'")
    dsn = (
        f"host={_PG['host']} port={_PG['port']} dbname={edges}"
        f" user={_PG['user']} password={_PG['password']}"
    )
    db.execute(f"ATTACH '{dsn}' AS pg (TYPE postgres, READ_ONLY)")
    yield db
    db.close()


def _in_pg(sql: str) -> str:
    """``sql`` reading its tables of ``sales`` from the attached ``pg``."""
    import sqlglot
    from sqlglot import exp

    tree = sqlglot.parse_one(sql, read="postgres")
    for table in tree.find_all(exp.Table):
        if table.db == "sales":
            table.set("catalog", exp.to_identifier("pg"))
    return tree.sql("duckdb")


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize("form", sorted(MOMENT_FORMS))
async def test_a_kept_moment_answers_as_its_text_does_on_the_duckdb_engine(
    orders,  # noqa: F811
    duck,
    ask,
    form,
):
    """A PostgreSQL source read by the DuckDB engine through its postgres extension: the rows,
    or the refusal, of each value's own text, on and beyond the edges of other engines' date
    types (REQ-1877, amended 2026-12-21)."""
    orders.state.federation_engine = _Engine("duckdb")

    async def answered(plan):
        try:
            made = await plan
            ran = duck.execute(_in_pg(made.sql), list(made.exec_params or []))
            return sorted(map(str, ran.fetchall()))
        except Exception as refused:  # noqa: BLE001 -- compared: a refusal is the text's own too
            return type(refused).__name__

    for values in (*ASKED_MOMENTS, *EDGE_MOMENTS):
        sql = MOMENT_FORMS[form].format(*values)
        own = await answered(on_its_own_text(orders, ask, sql))
        assert await answered(ask(orders, sql)) == own, values
