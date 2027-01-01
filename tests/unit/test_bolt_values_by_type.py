# Copyright (c) 2026 Kenneth Stott
# Canary: 53e2bd60-6085-434a-9cdc-4d67020f28d4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every type DuckDB and PostgreSQL return is packed for Bolt in Rust from the engine's own batch,
alone and inside lists, structs and maps, and its bytes are those of the row Python makes of the same
batch (REQ-2404, REQ-2194). None is left to Python: each case says the encoder wrote it."""

# Requirements: REQ-2194, REQ-2404, REQ-1908, REQ-2173

from __future__ import annotations

import asyncio
from typing import Any

import duckdb
import psycopg
import pytest

from provisa.bolt import answer
from provisa.bolt.packstream import pack_records, unpack
from provisa.executor.drivers import postgresql as pgd
from provisa.executor.drivers.duckdb_arrow import LOSSLESS_ARROW, engine_rows
from provisa.executor.json_encoders import row_batches
from provisa.executor.result import ArrowResult
from provisa.gql.assembler import assemble_rows, to_serializable

VERSIONS = [(5, 4), (4, 4)]


def _of_rows(rows: list[tuple], version: tuple[int, int]) -> bytes:
    """The records as Bolt packed them of Python's rows."""
    named = [{f"c{i}": value for i, value in enumerate(row)} for row in rows]
    made = [to_serializable(row, keep_values=True) for row in assemble_rows(named, {})]
    packed, count = pack_records([list(row.values()) for row in made], 0, len(made), version)
    assert count == len(rows)
    return packed


def _of_batches(batches: list[Any], width: int, version: tuple[int, int], **how: Any) -> bytes:
    """The records the encoder writes of the engine's batches."""
    packer = answer._Packer([(f"c{i}", "value") for i in range(width)], version, **how)
    for batch in batches:
        packer.add(batch)
    records = asyncio.run(packer.finished(None))
    assert records is not None, "left to Python"
    return records.packed(0, len(records))[0]


# --- DuckDB ---------------------------------------------------------------------------------------

_DUCKDB = [
    "TIMETZ '12:34:56.789+02'",
    "TIMETZ '00:00:00-05:30'",
    "TIMETZ '23:59:59.999999+15:59:59'",
    "TIMETZ '24:00:00+00'",
    "TIMETZ '24:00:00+05:30'",
    "TIME '12:34:56.5'",
    "TIME '00:00:00'",
    "TIME '24:00:00'",
    "TIME_NS '12:34:56.123456789'",
    "TIME_NS '24:00:00'",
    "DATE '2024-02-29'",
    "DATE 'infinity'",
    "DATE '-infinity'",
    "DATE '0044-03-15 (BC)'",
    "DATE '10000-01-01'",
    "TIMESTAMP '2024-02-29 12:00:00.000001'",
    "TIMESTAMP '1969-12-31 23:59:59.999999'",
    "TIMESTAMP 'infinity'",
    "TIMESTAMP '-infinity'",
    "TIMESTAMP '0044-03-15 (BC) 01:02:03.50'",
    "TIMESTAMP '12024-01-01 00:00:00'",
    "TIMESTAMP_S '2024-02-29 12:00:00'",
    "TIMESTAMP_MS '2024-02-29 12:00:00.123'",
    "TIMESTAMP_NS '2024-02-29 12:00:00.123456789'",
    "TIMESTAMPTZ '2024-07-01 12:00:00+05:30'",
    "TIMESTAMPTZ '1850-01-01 00:00:00+00'",
    "TIMESTAMPTZ 'infinity'",
    "TIMESTAMPTZ '0044-03-15 (BC) 01:02:03+00'",
    "TIMESTAMPTZ '12024-01-01 00:00:00+00'",
    "INTERVAL '1 year 2 days'",
    "INTERVAL '3 days 04:05:06.5'",
    "INTERVAL '-1 days'",
    "INTERVAL '-00:00:00.000001'",
    "INTERVAL '1 month -1 days 25 hours'",
    "1.1::FLOAT",
    "'nan'::FLOAT",
    "1.1::DOUBLE",
    "'-inf'::DOUBLE",
    "-0.0::DOUBLE",
    "1.50::DECIMAL(4,2)",
    "-0.001::DECIMAL(9,3)",
    "1.250::DECIMAL(18,3)",
    "12345678901234567890123456789.123456789::DECIMAL(38,9)",
    "5::TINYINT",
    "-300::SMALLINT",
    "70000::INTEGER",
    "9223372036854775807::BIGINT",
    "-5::HUGEINT",
    "5::UHUGEINT",
    "5::UTINYINT",
    "5::USMALLINT",
    "5::UINTEGER",
    "5::UBIGINT",
    "123456789012345678901234567890::BIGNUM",
    "-5::BIGNUM",
    "'101'::BIT",
    "uuid '00000000-0000-0000-0000-000000000007'",
    "'\\x00\\xFF'::BLOB",
    "''::BLOB",
    "'{\"a\": 1.50}'::JSON",
    "true",
    "'a'::ENUM('a', 'b')",
    "'12:34:56+02:00'",
    "'é\"'",
    "union_value(n := 5)",
    "union_value(t := TIMETZ '12:34:56+02')",
    "[1, 2, NULL]",
    "[]",
    "{'a': 1, 'b': [1.5::DOUBLE, 2]}",
    "map(['k', 'l'], [1, NULL])",
]
_NESTS = [
    "{}",
    "[{}, NULL]",
    "[[{}]]",
    "{{'t': {}, 'l': [{}]}}",
    "map(['k'], [{}])",
    "[{{'m': map(['k'], [[{}]])}}]",
]


@pytest.fixture(scope="module")
def lossless():
    with duckdb.connect() as connection:
        connection.execute(LOSSLESS_ARROW)
        yield connection


def _duckdb_result(connection: Any, columns: list[str]) -> ArrowResult:
    listed = ", ".join(f"{column} AS c{i}" for i, column in enumerate(columns))
    nulls = ", ".join("NULL" for _ in columns)
    read = connection.execute(f"SELECT {listed} UNION ALL SELECT {nulls}")
    return ArrowResult(read.to_arrow_table(), to_rows=engine_rows)


@pytest.mark.parametrize("zone", ["UTC", "America/New_York"])
@pytest.mark.parametrize("value", _DUCKDB)
def test_a_value_of_duckdb_s(lossless, value, zone):
    lossless.execute(f"SET TimeZone = '{zone}'")
    for nest in _NESTS:
        result = _duckdb_result(lossless, [nest.format(value, value)])
        for version in VERSIONS:
            packed = _of_batches(list(answer._batches_of(result)), 1, version)
            assert packed == _of_rows(engine_rows(result.table), version), nest


def _values(packed: bytes) -> list[Any]:
    """What a client reads of the one record."""
    size = int.from_bytes(packed[:2], "big")
    assert packed[2 + size : 4 + size] == b"\0\0"
    return unpack(packed[4 : 2 + size])


def test_an_array_is_a_list_and_a_map_s_key_is_text(lossless):
    """The forms that are not those of Python's row: a row's tuple was sent as its text, a key as
    its own type, which a Bolt map cannot be keyed by, and a REAL in a union in a list as a double
    with more digits than the REAL alone was (REQ-2171)."""
    lossless.execute("SET TimeZone = 'UTC'")
    columns = [
        "[1, 2]::INTEGER[2]",
        "[TIMETZ '12:34:56+02']::TIMETZ[1]",
        "map([1], ['x'])",
        "map([DATE '2024-01-01'], ['x'])",
        "map([TIMETZ '12:34:56+02'], ['x'])",
        "[union_value(r := 1.1::FLOAT), NULL]",
    ]
    listed = ", ".join(f"{column} AS c{i}" for i, column in enumerate(columns))
    result = ArrowResult(lossless.execute(f"SELECT {listed}").to_arrow_table(), to_rows=engine_rows)
    values = _values(_of_batches(list(answer._batches_of(result)), len(columns), (5, 4)))
    assert values[0] == [1, 2]
    assert [t.isoformat() for t in values[1]] == ["12:34:56+02:00"]
    assert values[2:] == [{"1": "x"}, {"2024-01-01": "x"}, {"12:34:56+02:00": "x"}, [1.1, None]]


# --- PostgreSQL -----------------------------------------------------------------------------------

_POSTGRES = [
    "timetz '12:34:56.789+02'",
    "timetz '00:00:00-05:30'",
    "timetz '23:59:59.999999+05:30:15'",
    "timetz '24:00:00+00'",
    "timetz '24:00:00+05:30'",
    "time '12:34:56.5'",
    "time '24:00:00'",
    "date '2024-02-29'",
    "date 'infinity'",
    "date '-infinity'",
    "date '0044-03-15 BC'",
    "date '10000-01-01'",
    "timestamp '2024-02-29 12:00:00.000001'",
    "timestamp 'infinity'",
    "timestamp '0044-03-15 01:02:03.50 BC'",
    "timestamp '12024-01-01 00:00:00'",
    "timestamptz '2024-07-01 12:00:00+05:30'",
    "timestamptz '1850-01-01 00:00:00+00'",
    "timestamptz '-infinity'",
    "timestamptz '0044-03-15 01:02:03+00 BC'",
    "timestamptz '12024-01-01 00:00:00+00'",
    "interval '1 year 2 mons 3 days 04:05:06.5'",
    "interval '-1 days +02:00:00'",
    "interval '26:01:00'",
    "interval '-00:00:00.000001'",
    "interval '1 mon -1 days'",
    "interval '-178000000 years'",
    "1.1::float4",
    "'NaN'::float4",
    "1.1::float8",
    "'-Infinity'::float8",
    "1.50::numeric",
    "'NaN'::numeric",
    "'-Infinity'::numeric",
    "123456789012345678901234567890.123456789::numeric",
    "0.0000000001::numeric",
    "(-1234.56)::money",
    "1::int2",
    "70000::int4",
    "9223372036854775807::int8",
    "4000000000::oid",
    "true",
    "'é\"\\'::text",
    "'v'::varchar(5)",
    "'ab'::char(5)",
    "'nm'::name",
    "'a'::\"char\"",
    "'{\"a\": 1.50}'::json",
    "'{\"a\": 1.50}'::jsonb",
    "'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'::uuid",
    "'\\x00ff'::bytea",
    "''::bytea",
    "inet '1.2.3.4'",
    "inet '10.0.0.1/8'",
    "inet '::1'",
    "inet '2001:db8::1/64'",
    "inet '::1.2.3.4'",
    "cidr '10.0.0.0/8'",
    "cidr '1.2.3.4/32'",
    "cidr '2001:db8::/32'",
    "cidr '::1/128'",
    "macaddr '08:00:2b:01:02:03'",
    "B'101'::bit(3)",
    "int4range(1, 5)",
    "tstzrange('2024-01-01+00', NULL)",
    "point(1, 2)",
    "box(point(1, 2), point(3, 4))",
    "to_tsvector('simple', 'a b')",
]


@pytest.fixture(scope="module")
def source(embedded_postgres):
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as connection:
        pgd._configure(connection)
        yield connection


def _libpq_rows(connection: Any, value: str) -> pgd.PgRows:
    cursor = connection.cursor()
    cursor.execute(
        f"SELECT {value} AS c0, ARRAY[{value}, NULL] AS c1, ARRAY[ARRAY[{value}]] AS c2 "
        "UNION ALL SELECT NULL, NULL, NULL"
    )
    rows = pgd._raw_rows(connection, cursor.pgresult)
    assert rows is not None, "read by psycopg, not from libpq's buffer"
    return rows


@pytest.mark.parametrize("zone", ["UTC", "America/New_York", "+05:30"])
@pytest.mark.parametrize("value", _POSTGRES)
def test_a_value_of_postgresql_s(source, value, zone):
    source.execute(f"SET TimeZone = '{zone}'")
    rows = _libpq_rows(source, value)
    for version in VERSIONS:
        packed = _of_batches([row_batches([rows], None)], 3, version)
        assert packed == _of_rows(list(rows), version)


@pytest.mark.parametrize("value", _POSTGRES)
def test_a_value_of_postgresql_s_that_came_as_rows(source, value):
    """The rows the driver gives where libpq's result is not kept: the buffered terminal's."""
    source.execute("SET TimeZone = 'America/New_York'")
    rows = list(_libpq_rows(source, value))
    for version in VERSIONS:
        packed = _of_batches([row_batches([rows], None)], 3, version)
        assert packed == _of_rows(rows, version)


def test_an_ipv4_address_mapped_to_ipv6_is_postgresql_s_text(source):
    """Which releases of Python 3.12 write in two ways: the later ones as PostgreSQL does."""
    values = ["inet '::ffff:1.2.3.4'", "inet '::ffff:1.2.3.4/120'", "cidr '::ffff:1.2.3.4/128'"]
    texts = ["::ffff:1.2.3.4", "::ffff:1.2.3.4/120", "::ffff:1.2.3.4/128"]
    for value, text in zip(values, texts, strict=True):
        cursor = source.cursor()
        cursor.execute(f"SELECT {value}, ARRAY[{value}]")
        rows = pgd._raw_rows(source, cursor.pgresult)
        assert _values(_of_batches([row_batches([rows], None)], 2, (5, 4))) == [text, [text]]
