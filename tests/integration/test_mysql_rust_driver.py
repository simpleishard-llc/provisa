# Copyright (c) 2026 Kenneth Stott
# Canary: e13cf07b-b74f-4578-b64c-b9f2d2c25610
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: the Rust MySQL driver (REQ-2415) answers as the PyMySQL driver does, byte for
byte, on MySQL 8.4 and MariaDB 11.

Every MySQL type (integers signed and not, decimals, floats, BIT, YEAR, dates, TIME as a
duration, naive DATETIME and TIMESTAMP read as its instant in UTC, zero dates, text, binary,
JSON, ENUM, SET, a geometry, NULL) is read by both drivers: the Python rows are the same values
of the same types, and the JSON the GraphQL encoder writes from the PyMySQL driver's rows is the
JSON it writes from the Rust driver's raw result (``json.MyBatches``), which builds no Python
value. A governed read, with row rules and masks lowered for MySQL as the DIRECT path writes
them and string, date and decimal values bound into it, answers the same. Each sign-in method
the servers offer works; a statement past its deadline is killed at the server; a large result
is read in bounded batches."""

# Requirements: REQ-2415, REQ-1882, REQ-1190, REQ-2050

from __future__ import annotations

import asyncio
import datetime
import os
import subprocess
import time
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pymysql
import pytest

from provisa.compiler.sql_types import ColumnRef
from provisa.core import request_deadline
from provisa.executor import json_encoders as je
from provisa.executor.drivers.mysql import MySQLDriver
from provisa.executor.drivers.mysql_rust import MyRows, MySQLRustDriver
from provisa.security.masking import MaskingRule, MaskType, build_mask_expression
from provisa.transpiler.bind_style import FORMAT
from tests.bound_statements import authored, bound
from tests.conftest import _itest_compose_env
from tests.itest_stack import _REPO_ROOT, COMPOSE_ARGS

pytestmark = [pytest.mark.integration]

_TABLE = "provisa_rust_types"
_DDL = f"""
CREATE TABLE {_TABLE} (
  id INT PRIMARY KEY,
  t_tiny TINYINT, t_small SMALLINT, t_med MEDIUMINT, t_int INT, t_big BIGINT,
  t_ubig BIGINT UNSIGNED, t_dec DECIMAL(20,6), t_dec_wide DECIMAL(65,30), t_float FLOAT,
  t_double DOUBLE, t_bit8 BIT(8), t_bit64 BIT(64), t_year YEAR, t_date DATE, t_time TIME(6),
  t_dt DATETIME(6), t_ts TIMESTAMP(6) NULL DEFAULT NULL, t_char CHAR(10), t_varchar VARCHAR(100),
  t_text TEXT, t_bin BINARY(4), t_varbin VARBINARY(16), t_blob BLOB, t_json JSON,
  t_enum ENUM('a','b','c'), t_set SET('x','y','z'), t_geom GEOMETRY NULL,
  email VARCHAR(100), region VARCHAR(10), born DATETIME
)
"""
_ROWS = [
    "(1, 127, -32768, 8388607, -2147483648, 9223372036854775807, 18446744073709551615,"
    " -12345678901234.123456, 0.000000000000000000000000000001, 1.1, 1.7976931348623157e308,"
    " b'00000101', b'1111111111111111111111111111111111111111111111111111111111111111', 2024,"
    " '2024-02-29', '-838:59:59.000000', '9999-12-31 23:59:59.999999',"
    " '2038-01-19 03:14:07.999999', 'ab', 'héllo \"q\" 😀', CONCAT('line', CHAR(10), 'two'),"
    " 'ab', x'00ff10', x'deadbeef', '{\"a\": [1, 2.5, null], \"b\": \"é\"}', 'b', 'x,z',"
    " ST_GeomFromText('POINT(1 2)'), 'ann@example.com', 'east', '2020-05-17 10:11:12')",
    "(2, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,"
    " NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,"
    " 'east', NULL)",
    "(3, -128, 0, -8388608, 0, -9223372036854775808, 0, 0.000000, -0.5, -0, -1e-300, b'0',"
    " b'0', 1901, '0000-00-00', '838:59:59.999999', '0000-00-00 00:00:00',"
    " '0000-00-00 00:00:00', '', '', '', '', '', '', '[]', 'a', '', NULL,"
    " 'o''brien\\\\x@example.com', 'west', '1999-12-31 23:59:59')",
    "(4, 0, 1, 2, 3, 4, 5, 99999999999999.999999, 1, 3.4028235e38, 5e-324, b'1', b'0', 2155,"
    " '1000-01-01', '00:00:00.000001', '1000-01-01 00:00:00.000000',"
    " '1970-01-01 00:00:01.000000', 'z', 'tab\\tquote\\'', 'back\\\\slash', 'abcd',"
    " x'27', x'', 'null', 'c', 'x,y,z', NULL, 'zed@example.org', 'east', '2001-02-03 04:05:06')",
]


def _server_seed(port: int, statements: list[str]) -> None:
    conn = pymysql.connect(
        host="127.0.0.1", port=port, user="root", password="provisa", database="provisa"
    )
    try:
        with conn.cursor() as cur:
            # Zero dates are written only outside strict mode; each driver reads them as text.
            cur.execute("SET SESSION sql_mode = ''")
            for statement in statements:
                cur.execute(statement)
        conn.commit()
    finally:
        conn.close()


def _seed_types(port: int) -> None:
    _server_seed(
        port,
        [f"DROP TABLE IF EXISTS {_TABLE}", _DDL, f"INSERT INTO {_TABLE} VALUES {', '.join(_ROWS)}"],
    )


def _compose(*args: str) -> None:
    subprocess.run(
        ["docker", "compose", *COMPOSE_ARGS, *args],
        cwd=_REPO_ROOT,
        env=_itest_compose_env(),
        check=True,
    )


@pytest.fixture(scope="module")
def mysql_port() -> Iterator[int]:
    """The compose file's MySQL 8.4 (caching_sha2_password by default, TLS on with its own
    certificate): it declares no healthcheck, and answers over TCP once its first start is done."""
    port = int(os.environ["MYSQL_PORT"])
    try:
        _compose("up", "-d", "mysql")
        deadline = time.monotonic() + 180
        while True:
            try:
                pymysql.connect(
                    host="127.0.0.1", port=port, user="root", password="provisa"
                ).close()
                break
            except pymysql.err.OperationalError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(2)
        _seed_types(port)
        yield port
    finally:
        _compose("rm", "-fsv", "mysql")


@pytest.fixture
def mariadb_port() -> int:
    port = int(os.environ["MARIADB_PORT"])
    _seed_types(port)
    return port


def _drivers(port: int, user: str = "root", password: str = "provisa") -> tuple[Any, Any]:
    old, new = MySQLDriver(), MySQLRustDriver()

    async def _connect() -> None:
        await old.connect("127.0.0.1", port, "provisa", user, password, max_pool=2)
        await new.connect("127.0.0.1", port, "provisa", user, password, max_pool=2)

    asyncio.run(_connect())
    return old, new


def _close(*drivers: Any) -> None:
    async def _all() -> None:
        for d in drivers:
            await d.close()

    asyncio.run(_all())


def _typed(rows: list[tuple]) -> list[list[tuple[str, str]]]:
    """Each value's type and repr: equal values of another type, or another Decimal exponent or
    datetime zone, differ."""
    return [[(type(v).__name__, repr(v)) for v in row] for row in rows]


def _columns(names: list[str]) -> list[ColumnRef]:
    return [ColumnRef(alias=None, column=n, field_name=n, nested_in=None) for n in names]


async def _raw_batches(driver: MySQLRustDriver, statement: Any, size: int) -> list[MyRows]:
    stream = await driver.open_stream(statement)
    out = []
    try:
        while batch := await stream.fetch_raw(size):
            assert isinstance(batch, MyRows)
            out.append(batch)
    finally:
        await stream.close()
    return out


async def _rows_streamed(driver: Any, statement: Any, size: int) -> list[tuple]:
    stream = await driver.open_stream(statement)
    rows: list[tuple] = []
    try:
        while batch := await stream.fetch(size):
            rows.extend(batch)
    finally:
        await stream.close()
    return rows


def _assert_same_answers(port: int, statement: Any) -> None:
    old, new = _drivers(port)
    try:

        async def _read() -> tuple[Any, ...]:
            want = await old.execute(statement)
            got = await new.execute(statement)
            streamed_old = await _rows_streamed(old, statement, 2)
            streamed_new = await _rows_streamed(new, statement, 2)
            raw = await _raw_batches(new, statement, 3)
            return want, got, streamed_old, streamed_new, raw

        want, got, streamed_old, streamed_new, raw = asyncio.run(_read())
        assert got.column_names == want.column_names
        assert _typed(got.rows) == _typed(want.rows)
        assert _typed(streamed_new) == _typed(streamed_old) == _typed(want.rows)
        columns = _columns(want.column_names)
        from_pymysql = je.graphql_field(je._encoders().RowBatches([want.rows], None), columns)
        from_raw = je.graphql_field(je._encoders().MyBatches([b.my_result for b in raw]), columns)
        assert from_raw.body == from_pymysql.body
        assert from_raw.rows == from_pymysql.rows == len(want.rows)
        # The encoder read the server's bytes: no batch built its Python rows.
        assert all(b._rows is None for b in raw)
    finally:
        _close(old, new)


def _every_type() -> Any:
    return authored(f"SELECT * FROM {_TABLE} ORDER BY id", "mysql", FORMAT)


def _governed(regex: bool = True) -> Any:
    """A read as governance writes it: a regex mask, a constant mask and a truncate mask (the
    masking module's own expressions), and row rules with string, date and decimal values.
    ``regex`` False reads the email through a constant mask: MySQL's lowering of a regex mask
    calls REGEXP_LIKE, which MariaDB does not have (issue #433, a transpiler defect both drivers
    meet)."""
    email_rule = (
        MaskingRule(MaskType.regex, pattern="^[^@]+", replace="***")
        if regex
        else MaskingRule(MaskType.constant, value="***")
    )
    email = build_mask_expression(email_rule, '"t"."email"', "varchar")
    region = build_mask_expression(
        MaskingRule(MaskType.constant, value="hidden"), '"t"."region"', "varchar"
    )
    born = build_mask_expression(
        MaskingRule(MaskType.truncate, precision="month"), '"t"."born"', "timestamp"
    )
    sql = (
        f'SELECT "t"."id", {email} AS "email", {region} AS "region", {born} AS "born",'
        f' "t"."t_dec", "t"."t_ts", "t"."t_varchar" FROM "{_TABLE}" AS "t"'
        f' WHERE ("t"."region" = $1 OR "t"."email" = $2) AND "t"."born" >= $3'
        f' AND ("t"."t_dec" IS NULL OR "t"."t_dec" > $4) ORDER BY "t"."id"'
    )
    values = ["east", "o'brien\\x@example.com", datetime.datetime(1990, 1, 1), Decimal("-1e20")]
    return bound(sql, values, style=FORMAT, dialect="mysql")


@pytest.mark.requires_mariadb
def test_every_type_answers_as_pymysql_on_mariadb(mariadb_port):
    _assert_same_answers(mariadb_port, _every_type())


def test_every_type_answers_as_pymysql_on_mysql(mysql_port):
    _assert_same_answers(mysql_port, _every_type())


@pytest.mark.requires_mariadb
def test_a_governed_read_answers_as_pymysql_on_mariadb(mariadb_port):
    _assert_same_answers(mariadb_port, _governed(regex=False))


def test_a_governed_read_answers_as_pymysql_on_mysql(mysql_port):
    _assert_same_answers(mysql_port, _governed())


@pytest.mark.requires_mariadb
def test_a_write_reports_its_count_and_generated_key_as_pymysql(mariadb_port):
    _server_seed(
        mariadb_port,
        [
            "DROP TABLE IF EXISTS provisa_rust_writes",
            "CREATE TABLE provisa_rust_writes (id INT AUTO_INCREMENT PRIMARY KEY, v VARCHAR(10))",
        ],
    )
    old, new = _drivers(mariadb_port)
    try:
        write = bound(
            "INSERT INTO provisa_rust_writes (v) VALUES ($1), ($2)",
            ["a", "b"],
            style=FORMAT,
            dialect="mysql",
        )

        async def _both() -> tuple[Any, ...]:
            a = await old.execute_reporting_generated(write)
            b = await new.execute_reporting_generated(write)
            gen_old = await old.generated_columns(None, "provisa_rust_writes")
            gen_new = await new.generated_columns(None, "provisa_rust_writes")
            return a, b, gen_old, gen_new

        a, b, gen_old, gen_new = asyncio.run(_both())
        assert (a.rowcount, a.generated_key) == (2, 1)
        assert (b.rowcount, b.generated_key) == (2, 3)
        assert gen_new == gen_old
    finally:
        _close(old, new)


def test_each_sign_in_method_the_server_offers(mysql_port):
    """caching_sha2_password's full sign-in (the server's RSA key, its cache empty) and then its
    fast path, and sha256_password, each as PyMySQL signs in."""
    _server_seed(
        mysql_port,
        [
            "DROP USER IF EXISTS 'rust_sha2'@'%'",
            "CREATE USER 'rust_sha2'@'%' IDENTIFIED WITH caching_sha2_password BY 'pw-sha2'",
            "GRANT SELECT ON provisa.* TO 'rust_sha2'@'%'",
            "DROP USER IF EXISTS 'rust_sha256'@'%'",
            "CREATE USER 'rust_sha256'@'%' IDENTIFIED WITH sha256_password BY 'pw-sha256'",
            "GRANT SELECT ON provisa.* TO 'rust_sha256'@'%'",
            "FLUSH PRIVILEGES",
        ],
    )
    for user, password in (
        ("rust_sha2", "pw-sha2"),
        ("rust_sha2", "pw-sha2"),
        ("rust_sha256", "pw-sha256"),
    ):
        driver = MySQLRustDriver()
        asyncio.run(driver.connect("127.0.0.1", mysql_port, "provisa", user, password, 1, 1))
        try:
            answer = asyncio.run(driver.execute(authored("SELECT CURRENT_USER()", "mysql", FORMAT)))
            assert answer.rows == [(f"{user}@%",)]
        finally:
            asyncio.run(driver.close())
    wrong = MySQLRustDriver()
    with pytest.raises(pymysql.err.OperationalError) as refused:
        asyncio.run(wrong.connect("127.0.0.1", mysql_port, "provisa", "rust_sha2", "nope", 1, 1))
    assert refused.value.args[0] == 1045


def test_a_certificate_no_authority_signed_is_refused_as_pymysql_refuses_it(mysql_port):
    """MySQL's own generated certificate is signed by no authority the default store trusts: both
    drivers refuse the connection rather than sign in over it."""
    with pytest.raises(pymysql.err.OperationalError):
        asyncio.run(
            MySQLDriver(require_ssl=True).connect(
                "127.0.0.1", mysql_port, "provisa", "root", "provisa", 1, 1
            )
        )
    with pytest.raises(pymysql.err.OperationalError) as refused:
        asyncio.run(
            MySQLRustDriver(require_ssl=True).connect(
                "127.0.0.1", mysql_port, "provisa", "root", "provisa", 1, 1
            )
        )
    assert refused.value.args[0] == 2026


@pytest.mark.requires_mariadb
def test_a_statement_past_its_deadline_is_killed_at_the_server(mariadb_port):
    driver = MySQLRustDriver()
    asyncio.run(driver.connect("127.0.0.1", mariadb_port, "provisa", "root", "provisa", 1, 1))
    try:
        started = time.monotonic()
        with pytest.raises((TimeoutError, pymysql.err.OperationalError)):
            with request_deadline.within(1.0):
                # SLEEP beside a column, over several rows: a KILL ends it with an error, where
                # a bare SLEEP() answers 1.
                sleep = f"SELECT SLEEP(30) AS s, id FROM {_TABLE}"
                asyncio.run(driver.execute(authored(sleep, "mysql", FORMAT)))
        assert time.monotonic() - started < 10
        # Nothing of it runs on at the server, and the pool serves the next statement.
        running = asyncio.run(
            driver.execute(
                authored(
                    "SELECT COUNT(*) FROM information_schema.processlist"
                    " WHERE info LIKE 'SELECT SLEEP(30)%'",
                    "mysql",
                    FORMAT,
                )
            )
        )
        assert running.rows == [(0,)]
    finally:
        asyncio.run(driver.close())


@pytest.mark.requires_mariadb
def test_a_large_result_is_read_in_bounded_batches(mariadb_port):
    from tests.integration.test_direct_stream_bounded_memory import (
        _LABEL,
        _ROWS as ROWS,
        _assert_bounded,
    )

    table = "provisa_rust_stream_probe"
    _server_seed(
        mariadb_port,
        [
            f"DROP TABLE IF EXISTS {table}",
            f"CREATE TABLE {table} (id INT PRIMARY KEY, label VARCHAR(100))",
            f"INSERT INTO {table} SELECT seq, '{_LABEL}' FROM seq_1_to_{ROWS}",
        ],
    )
    driver = MySQLRustDriver()
    asyncio.run(driver.connect("127.0.0.1", mariadb_port, "provisa", "root", "provisa", 1, 2))
    try:
        asyncio.run(_assert_bounded(driver, "mysql", table, "id", "label"))
    finally:
        asyncio.run(driver.close())
        _server_seed(mariadb_port, [f"DROP TABLE IF EXISTS {table}"])
