# Copyright (c) 2026 Kenneth Stott
# Canary: 6e54ec52-ccbf-4e87-aa16-3d58243645bf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2050: a zoned timestamp is read as the instant it is -- by the readers that would lose its
offset (the MySQL family's TIMESTAMP, SQL Server's datetimeoffset, Oracle's TIMESTAMP WITH [LOCAL]
TIME ZONE) and through every
Arrow path, where it is UTC with its zone marked."""

# Requirements: REQ-2050

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pyarrow as pa
import pytest
import sqlglot

from provisa.executor.drivers.zoned import (
    SQL_SS_TIMESTAMPOFFSET,
    _DATETIMEOFFSET,
    _oracle_ltz,
    _oracle_output_type,
    execute_instants,
    datetimeoffset,
    mssql_connection,
)
from provisa.executor.drivers.mysql import CONVERSIONS

_UTC = datetime(2024, 1, 2, 1, 4, 5, 123456, tzinfo=timezone.utc)


def test_a_datetimeoffset_is_its_instant_in_utc():
    raw = _DATETIMEOFFSET.pack(2024, 1, 2, 3, 4, 5, 123456000, 2, 0)
    assert datetimeoffset(raw) == _UTC
    behind = _DATETIMEOFFSET.pack(2024, 1, 1, 20, 34, 5, 123456000, -4, -30)
    assert datetimeoffset(behind) == _UTC
    assert datetimeoffset(None) is None


def test_a_sql_server_connection_reads_datetimeoffset_through_the_converter():
    class _Conn:
        def __init__(self):
            self.converters = {}

        def add_output_converter(self, sql_type, func):
            self.converters[sql_type] = func

    conn = mssql_connection(_Conn())
    assert conn.converters == {SQL_SS_TIMESTAMPOFFSET: datetimeoffset}


def test_a_mysql_timestamp_is_its_instant_in_utc_and_a_datetime_stays_a_wall_time():
    from pymysql.constants import FIELD_TYPE

    conv = CONVERSIONS
    assert conv[FIELD_TYPE.TIMESTAMP]("2024-01-02 01:04:05.123456") == _UTC
    assert conv[FIELD_TYPE.TIMESTAMP]("0000-00-00 00:00:00") == "0000-00-00 00:00:00"
    assert conv[FIELD_TYPE.DATETIME]("2024-01-02 01:04:05") == datetime(2024, 1, 2, 1, 4, 5)


def test_oracle_zoned_values_are_their_instants_in_utc():
    # A local time zone value is read in the session's zone, which is UTC.
    assert _oracle_ltz(datetime(2024, 1, 2, 1, 4, 5, 123456)) == _UTC
    assert _oracle_ltz(None) is None


def test_oracle_reads_a_local_time_zone_value_in_the_sessions_utc():
    """A local time zone value is given in the session's zone, UTC. A zoned value is cast to one in
    the database (execute_instants), so the fetch asks for nothing of it; nor of any other type."""
    import oracledb

    class _Cursor:
        arraysize = 100

        def var(self, db_type, *, arraysize, outconverter):
            return (db_type, arraysize, outconverter)

    class _Meta:
        def __init__(self, type_code):
            self.type_code = type_code

    assert _oracle_output_type(_Cursor(), _Meta(oracledb.DB_TYPE_TIMESTAMP_LTZ)) == (
        oracledb.DB_TYPE_TIMESTAMP_LTZ,
        100,
        _oracle_ltz,
    )
    for plain in (
        oracledb.DB_TYPE_TIMESTAMP_TZ,
        oracledb.DB_TYPE_TIMESTAMP,
        oracledb.DB_TYPE_DATE,
        oracledb.DB_TYPE_VARCHAR,
    ):
        assert _oracle_output_type(_Cursor(), _Meta(plain)) is None


def _oracle(sql: str):
    """``sql`` as Oracle's driver is sent it (REQ-913: a tree written at the one render)."""
    from provisa.transpiler.bind_style import NUMERIC
    from provisa.transpiler.transpile import Lowered

    return Lowered(sqlglot.parse_one(sql, read="oracle"), "oracle").bound(NUMERIC, [])


class _Described:
    def __init__(self, name, type_code):
        self.name, self.type_code = name, type_code


class _StatementCursor:
    """Parses and runs statements, recording each; a parse describes the result's columns."""

    def __init__(self, description):
        self.parsed: list[str] = []
        self.ran: list[str] = []
        self._description = description
        self.description = None

    def parse(self, sql):
        self.parsed.append(sql)
        self.description = self._description

    def execute(self, sql, *bound, **kw):
        assert kw == {"fetch_lobs": False}
        assert self.parsed, "described before it runs"
        self.ran.append(sql)


def test_a_zoned_column_is_cast_to_its_instant_in_the_database():
    """python-oracledb hands a TIMESTAMP WITH TIME ZONE on as its wall time, its offset dropped,
    whatever the fetch asks: the statement, parsed first, is run once, with the column cast to
    TIMESTAMP WITH LOCAL TIME ZONE, which the UTC session gives as the instant. Its names stay the
    statement's."""
    import oracledb

    statement = _oracle("SELECT TIMESTAMP '2024-01-02 03:04:05 +02:00', n FROM dual")
    sql = statement.text
    cur = _StatementCursor(
        [
            _Described("TIMESTAMP'2024-01-0203:04:05+02:00'", oracledb.DB_TYPE_TIMESTAMP_TZ),
            _Described("N", oracledb.DB_TYPE_NUMBER),
        ]
    )
    assert execute_instants(cur, statement, fetch_lobs=False) == [
        "timestamp'2024-01-0203:04:05+02:00'",
        "n",
    ]
    assert cur.parsed == [sql]
    assert cur.ran == [  # one execution: the cast statement alone
        f"WITH provisa_zoned (c0, c1) AS ({sql}) SELECT "
        "CAST(c0 AS TIMESTAMP WITH LOCAL TIME ZONE) AS c0, c1 FROM provisa_zoned",
    ]


def test_a_statement_with_no_zoned_column_runs_as_given_once():
    import oracledb

    cur = _StatementCursor([_Described("N", oracledb.DB_TYPE_NUMBER)])
    read = _oracle("SELECT n FROM t")
    assert execute_instants(cur, read, fetch_lobs=False) == ["n"]
    assert cur.ran == [read.text]
    writes = _StatementCursor(None)
    write = _oracle("UPDATE t SET n = 1")
    assert execute_instants(writes, write, fetch_lobs=False) is None
    assert writes.ran == [write.text]


def test_an_instant_lands_and_reads_as_utc_with_its_zone_marked():
    from provisa.core.catalog_types import column_arrow_type
    from provisa.core.ir_arrow import arrow_type, arrow_value

    assert arrow_type("timestamptz") == pa.timestamp("us", tz="UTC")
    assert column_arrow_type("timestamptz") == pa.timestamp("us", tz="UTC")
    assert arrow_type("timestamp") == pa.timestamp("us")
    # Text with an offset, an aware value, and a value with no zone (UTC) are the same instant.
    for given in (
        "2024-01-02T03:04:05.123456+02:00",
        _UTC.astimezone(timezone(timedelta(hours=-5))),
        datetime(2024, 1, 2, 1, 4, 5, 123456),
    ):
        assert arrow_value(given, "timestamptz") == _UTC
    column = pa.array(
        [arrow_value("2024-01-02T03:04:05.123456+02:00", "timestamptz")], arrow_type("timestamptz")
    )
    assert column.to_pylist() == [_UTC]


def test_an_instant_literal_is_written_as_its_utc_wall_time_for_the_mysql_family():
    """MariaDB reads TIMESTAMP('2024-01-01 20:04:05-05:00') as 20:04:05, five hours early: the
    MySQL family is sent the instant in UTC, the zone its UTC session reads it in."""
    from provisa.transpiler.transpile import transpile

    def where(literal: str, dialect: str) -> str:
        sql = f"SELECT id FROM t WHERE ts = CAST('{literal}' AS TIMESTAMPTZ)"
        return transpile(sql, dialect, generated=False).split("WHERE ", 1)[1]

    assert where("2024-01-01 20:04:05-05:00", "mysql") == "ts = TIMESTAMP('2024-01-02 01:04:05')"
    assert where("2024-01-02 03:04:05.5+02", "mysql") == (
        "ts = TIMESTAMP('2024-01-02 01:04:05.500000')"
    )
    # No offset: read in the session's zone, UTC, as written.
    assert where("2024-01-02 01:04:05", "mysql") == "ts = TIMESTAMP('2024-01-02 01:04:05')"
    # A target that takes the offset keeps it.
    assert "-05:00" in where("2024-01-01 20:04:05-05:00", "postgres")


def _trino_state(source_type: str, data_type: str = "timestamptz"):
    from types import SimpleNamespace

    return SimpleNamespace(
        source_types={"src": source_type},
        source_catalogs={"src": "src"},
        tables=[
            {
                "source_id": "src",
                "schema_name": "Shop",
                "table_name": "Orders",
                "columns": [
                    {"column_name": "id", "data_type": "integer"},
                    {"column_name": "placed_at", "data_type": data_type},
                ],
            }
        ],
    )


def _zoned(sql: str, columns: dict) -> str:
    """``sql`` with each UTC-wall instant output read at UTC (rewrite_instants_for_trino)."""
    from provisa.transpiler.transpile import rewrite_instants_for_trino

    tree = sqlglot.parse_one(sql, read="trino")
    return rewrite_instants_for_trino(tree, columns).sql(dialect="trino")


@pytest.mark.parametrize("source_type", ["mariadb", "mysql", "tidb", "elasticsearch"])
def test_an_instant_trino_reads_as_a_plain_timestamp_is_an_output_at_utc(source_type):
    """Trino types a MySQL-family TIMESTAMP and an Elasticsearch date as a plain TIMESTAMP, the UTC
    wall time with no zone: a declared instant is written with_timezone(col, 'UTC') where it is
    an output, and nowhere else (its predicate pushes down as before)."""
    from provisa.federation.trino_connectors import trino_utc_wall_columns

    columns = trino_utc_wall_columns(_trino_state(source_type))
    assert columns == {("src", "shop", "orders"): {"placed_at"}}
    sql = (
        "SELECT o.id, o.placed_at FROM src.shop.orders AS o "
        "WHERE o.placed_at > TIMESTAMP '2024-01-01 00:00:00'"
    )
    assert _zoned(sql, columns) == (
        "SELECT o.id, WITH_TIMEZONE(o.placed_at, 'UTC') AS placed_at FROM src.shop.orders AS o "
        "WHERE o.placed_at > CAST('2024-01-01 00:00:00' AS TIMESTAMP(0))"
    )


def test_an_instant_read_through_its_governed_relation_is_read_with_its_zone():
    """REQ-039: a governed read of the table is a derived table of its served columns. The
    outermost column reads the derived table's bare column, and is the instant all the same."""

    columns = {("src", "shop", "orders"): {"placed_at"}}
    sql = (
        'SELECT "id", "placed_at" FROM (SELECT "orders"."id" AS "id", '
        '"orders"."placed_at" AS "placed_at" FROM "src"."shop"."orders" AS "orders") AS "orders"'
    )
    assert _zoned(sql, columns) == (
        'SELECT "id", WITH_TIMEZONE("placed_at", \'UTC\') AS placed_at FROM (SELECT '
        '"orders"."id" AS "id", "orders"."placed_at" AS "placed_at" FROM "src"."shop"."orders" '
        'AS "orders") AS "orders"'
    )


def test_an_instant_trino_reads_with_its_zone_or_a_wall_time_is_left_as_read():
    from provisa.federation.trino_connectors import trino_utc_wall_columns

    assert trino_utc_wall_columns(_trino_state("postgresql")) == {}
    assert trino_utc_wall_columns(_trino_state("mariadb", data_type="timestamp")) == {}


def test_a_zoned_trino_value_is_carried_at_utc():
    """REQ-2050/REQ-2194: the Zaychik proxy sends a timestamp with time zone as the instant (UTC
    microseconds); its row value is that instant at datetime.timezone.utc. A time with time zone
    has no instant and keeps its offset."""
    import json

    from provisa.executor.trino_flight import trino_rows

    def _meta(trino_type: str, raw: str, encoding: str) -> dict[str, str]:
        signature = {"rawType": raw, "arguments": [{"kind": "LONG", "value": 6}]}
        return {
            "trino.type": trino_type,
            "trino.type_signature": json.dumps(signature),
            "trino.encoding": encoding,
        }

    at_two = datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone(timedelta(hours=2)))
    schema = pa.schema(
        [
            pa.field(
                "at",
                pa.timestamp("us", tz="UTC"),
                metadata=_meta("timestamp(6) with time zone", "timestamp with time zone", "arrow"),
            ),
            pa.field(
                "t",
                pa.string(),
                metadata=_meta("time(6) with time zone", "time with time zone", "text"),
            ),
        ]
    )
    table = pa.Table.from_arrays(
        [pa.array([at_two], pa.timestamp("us", tz="UTC")), pa.array(["03:04:05.000000+02:00"])],
        schema=schema,
    )
    rows = trino_rows(table)
    assert rows[0][0] == datetime(2024, 1, 2, 1, 4, 5, tzinfo=timezone.utc)
    assert rows[0][0].tzinfo is timezone.utc
    assert rows[0][1] == at_two.timetz()
