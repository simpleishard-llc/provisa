# Copyright (c) 2026 Kenneth Stott
# Canary: 8b7e4c15-2f60-4d9a-a3c8-61d05f9e72ba
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A BC date or a year past 9999 that an engine answers as Arrow is read into rows (REQ-1908,
REQ-2171). Arrow holds it and Python's calendar does not: every reader of Arrow rows raised
OverflowError, so SQL and Cypher over HTTP refused the whole answer. It is PostgreSQL's text of
the value (ir_types.CalendarText), the one form the PostgreSQL driver reads it in, so each client
is sent what a PostgreSQL source's is."""

# Requirements: REQ-1908, REQ-2171, REQ-2173, REQ-2194

from __future__ import annotations

import json
import struct
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import duckdb
import pyarrow as pa
import pytest

from provisa._encoders import pgwire as encoder
from provisa.bolt.packstream import pack
from provisa.core import ir_arrow
from provisa.core.ir_arrow import column_values
from provisa.core.ir_types import CalendarText, infinity_of
from provisa.executor import trino_flight
from provisa.executor.drivers.duckdb_arrow import LOSSLESS_ARROW, arrow_rows
from provisa.gql.assembler import to_serializable
from tests.unit.test_buffered_auto_threshold import _Source
from tests.unit.test_cache_before_route import pipe  # noqa: F401  (served's own fixture)
from tests.unit.test_http_temporal_forms import (
    _WRITTEN,
    _cypher,
    _sql,
    served,  # noqa: F401  (the shared pipeline fixture)
)

_EPOCH = datetime(1970, 1, 1)

# tests.unit.test_http_temporal_forms._ROWS, as DuckDB writes the same values.
_ENGINE_ROWS = """
    SELECT * FROM (VALUES
      (DATE '0044-03-15 (BC)', TIMESTAMP '0044-03-15 (BC) 01:02:03.5',
       TIMESTAMPTZ '0044-03-15 (BC) 12:00:00+00', '01:02:03.5+02'::TIMETZ),
      (DATE '10000-01-01', TIMESTAMP '10000-01-01 00:00:00',
       TIMESTAMPTZ '10000-01-01 04:00:00+00', '00:00:00-05:30'::TIMETZ),
      ('infinity'::DATE, '-infinity'::TIMESTAMP, 'infinity'::TIMESTAMPTZ, '23:59:59+00'::TIMETZ),
      (DATE '2026-01-01', TIMESTAMP '2026-01-01 12:00:00.25',
       TIMESTAMPTZ '2026-01-01 17:00:00.5+00', '12:00:00+00'::TIMETZ)
    ) v(d, ts, tz, clock)
"""


def _duck(sql: str, zone: str = "UTC") -> pa.Table:
    """What DuckDB's reading cursor answers ``sql`` with, its session in ``zone``."""
    with duckdb.connect() as con:
        con.execute(f"SET TimeZone = '{zone}'")
        con.execute(LOSSLESS_ARROW)
        return con.sql(sql).to_arrow_table()


class _DuckDB(_Source):
    """The engine's read: its own Arrow, the rows built from it as a consumer reads them."""

    async def execute_native(self, pools, source_id, statement, span_attrs=None):
        from provisa.executor.result import ArrowResult

        self.statements.append((source_id, statement.text, list(statement.values)))
        kinds = ["DATE", "TIMESTAMP", "TIMESTAMP WITH TIME ZONE", "TIME WITH TIME ZONE"]
        return ArrowResult(_duck(_ENGINE_ROWS), kinds, to_rows=arrow_rows)


@pytest.fixture
def engine(served):  # noqa: F811
    served.state.federation_engine = _DuckDB(lambda sql, params: [])
    return served


@pytest.mark.asyncio
async def test_sql_over_http_writes_an_engines_date_past_the_calendar(engine):
    answer = await _sql(cached=False)
    assert json.loads(answer.body)["data"]["sql"] == _WRITTEN


@pytest.mark.asyncio
async def test_a_cached_answer_writes_the_dates_its_miss_wrote(engine):
    dated = [{c: row[c] for c in ("d", "ts", "tz")} for row in _WRITTEN]
    for said in ("MISS", "HIT", "HIT"):
        answer = await _sql(cached=True)
        assert answer.headers["X-Provisa-Cache"] == said
        rows = json.loads(answer.body)["data"]["sql"]
        assert [{c: row[c] for c in ("d", "ts", "tz")} for row in rows] == dated


@pytest.mark.asyncio
async def test_cypher_over_http_writes_an_engines_date_past_the_calendar(engine):
    answer = await _cypher(cached=False)
    assert json.loads(answer.body)["rows"] == [
        {**_WRITTEN[0], "clock": "01:02:03.5+02:00"},
        {**_WRITTEN[1], "clock": "00:00-05:30"},
        {**_WRITTEN[2], "clock": "23:59:59Z"},
        {**_WRITTEN[3], "tz": "2026-01-01T17:00:00.5Z", "clock": "12:00Z"},
    ]


# (DuckDB's literal, the session's zone, PostgreSQL's text of the value in that zone, its JSON)
_PAST = [
    ("DATE '0044-03-15 (BC)'", "UTC", "0044-03-15 BC", "0044-03-15 BC"),
    ("DATE '0001-12-31 (BC)'", "UTC", "0001-12-31 BC", "0001-12-31 BC"),
    ("DATE '0001-02-29 (BC)'", "UTC", "0001-02-29 BC", "0001-02-29 BC"),
    ("DATE '10000-01-01'", "UTC", "10000-01-01", "10000-01-01"),
    ("DATE '5874897-12-31'", "UTC", "5874897-12-31", "5874897-12-31"),
    (
        "TIMESTAMP '0044-03-15 (BC) 01:02:03.5'",
        "UTC",
        "0044-03-15 01:02:03.5 BC",
        "0044-03-15T01:02:03.5 BC",
    ),
    (
        "TIMESTAMP '294246-12-31 23:59:59.999999'",
        "UTC",
        "294246-12-31 23:59:59.999999",
        "294246-12-31T23:59:59.999999",
    ),
    (
        "'10000-01-01 00:00:00'::TIMESTAMP_S",
        "UTC",
        "10000-01-01 00:00:00",
        "10000-01-01T00:00:00",
    ),
    (
        "'10000-01-01 00:00:00.25'::TIMESTAMP_MS",
        "UTC",
        "10000-01-01 00:00:00.25",
        "10000-01-01T00:00:00.25",
    ),
    (
        "TIMESTAMPTZ '0044-03-15 (BC) 12:00:00+00'",
        "America/New_York",
        "0044-03-15 07:03:58-04:56:02 BC",
        "0044-03-15T12:00:00+00:00 BC",
    ),
    (
        "TIMESTAMPTZ '10000-07-01 12:00:00+00'",
        "America/New_York",
        "10000-07-01 08:00:00-04",
        "10000-07-01T12:00:00+00:00",
    ),
    (
        "TIMESTAMPTZ '10000-01-01 12:00:00+00'",
        "America/New_York",
        "10000-01-01 07:00:00-05",
        "10000-01-01T12:00:00+00:00",
    ),
    (  # The instant is in 9999 in UTC; the wall time of its zone is not.
        "TIMESTAMPTZ '9999-12-31 23:00:00+00'",
        "Asia/Kolkata",
        "10000-01-01 04:30:00+05:30",
        "9999-12-31T23:00:00+00:00",
    ),
]

_SHAPES = {
    "top": ("{v}", lambda v: v),
    "list": ("[{v}, NULL]", lambda v: [v, None]),
    "array": ("array_value({v}, NULL)", lambda v: (v, None)),
    "struct": ("{{'f': {v}}}", lambda v: {"f": v}),
    "map": ("MAP {{'k': {v}}}", lambda v: {"k": v}),
    "list_of_struct": ("[{{'f': [{v}]}}]", lambda v: [{"f": [v]}]),
}


@pytest.mark.parametrize("shape", list(_SHAPES))
@pytest.mark.parametrize("expr,zone,text,written", _PAST, ids=[p[2] for p in _PAST])
def test_duckdbs_reader_gives_postgresqls_text_at_every_depth(shape, expr, zone, text, written):
    sql, held = _SHAPES[shape]
    ((got,),) = arrow_rows(_duck(f"SELECT {sql.format(v=expr)} AS v", zone))
    assert got == held(text)
    leaf = got
    while not isinstance(leaf, str):
        leaf = next(iter(leaf.values())) if isinstance(leaf, dict) else leaf[0]
    assert isinstance(leaf, CalendarText) and leaf.iso_text == written


def test_a_year_a_zone_brings_back_into_the_calendar_is_a_datetime():
    """The instant is in year 10000 in UTC; the wall time of its zone Python holds."""
    table = _duck("SELECT TIMESTAMPTZ '10000-01-01 04:00:00+00' AS v", "America/New_York")
    ((got,),) = arrow_rows(table)
    assert got == datetime(9999, 12, 31, 23, tzinfo=ZoneInfo("America/New_York"))
    assert got.utcoffset() == timedelta(hours=-5)


def test_the_values_beside_one_past_the_calendar_are_read_as_without_it():
    """Each other value of the column is the one it is in a column of its own: in its zone, with
    the daylight time of its year, NULL and the infinities included."""
    beside = [
        "'2026-07-01 12:00:00.5+00'",
        "'2026-01-01 12:00:00+00'",
        "'1883-01-01 00:00:00+00'",
        "'1969-12-31 23:59:59.999999+00'",
        # The hour a change of clocks repeats, both times.
        "'2026-11-01 05:30:00+00'",
        "'2026-11-01 06:30:00+00'",
        "'infinity'",
        "'-infinity'",
        "NULL",
    ]
    listed = ", ".join(f"({v}::TIMESTAMPTZ)" for v in beside)
    sql = f"SELECT * FROM (VALUES {listed}) t(v)"
    alone = arrow_rows(_duck(sql, "America/New_York"))
    mixed = arrow_rows(
        _duck(f"{sql} UNION ALL SELECT '10000-07-01 12:00:00+00'::TIMESTAMPTZ", "America/New_York")
    )
    assert mixed[-1] == ("10000-07-01 08:00:00-04",)
    for (got,), (want,) in zip(mixed[:-1], alone, strict=True):
        assert repr(got) == repr(want) and infinity_of(got) == infinity_of(want)


def _days(*values: Any) -> pa.Array:
    stored = [(v - date(1970, 1, 1)).days if isinstance(v, date) else v for v in values]
    return pa.array(stored, pa.int32()).cast(pa.date32())


_Y10K = (date(9999, 12, 31) - date(1970, 1, 1)).days + 1


def test_a_nested_column_of_any_engine_is_read():
    """ir_arrow.column_values, which every engine's reader reads through: each list, struct and
    map keeps its NULLs and its empty ones, sliced and in chunks."""
    dates = _days(date(2024, 2, 29), _Y10K, None, 2**31 - 1)
    lists = pa.ListArray.from_arrays(
        pa.array([0, 2, 2, 2, 4]), dates, mask=pa.array([False, False, True, False])
    )
    read = column_values(lists)
    assert read[:3] == [[date(2024, 2, 29), "10000-01-01"], [], None]
    assert read[3][0] is None and infinity_of(read[3][1]) == 1
    assert column_values(pa.chunked_array([lists.slice(0, 1), lists.slice(1, 2)])) == read[:3]
    structs = pa.StructArray.from_arrays(
        [dates.slice(0, 3), pa.array([1, 2, 3])],
        names=["d", "n"],
        mask=pa.array([False, False, True]),
    )
    assert column_values(structs) == [
        {"d": date(2024, 2, 29), "n": 1},
        {"d": "10000-01-01", "n": 2},
        None,
    ]
    maps = pa.MapArray.from_arrays(
        pa.array([0, None, 1, 2]), pa.array(["a", "b"]), dates.slice(0, 2)
    )
    assert column_values(maps) == [[("a", date(2024, 2, 29))], None, [("b", "10000-01-01")]]
    assert column_values(maps.slice(1)) == [None, [("b", "10000-01-01")]]
    fixed = pa.FixedSizeListArray.from_arrays(dates.slice(0, 2), 1, mask=pa.array([True, False]))
    assert column_values(fixed) == [None, ["10000-01-01"]]


def test_a_millisecond_date_is_read():
    assert column_values(pa.array([_Y10K * 86_400_000, 0, None], pa.int64()).cast(pa.date64())) == [
        "10000-01-01",
        date(1970, 1, 1),
        None,
    ]


def test_a_column_whose_values_all_fit_is_read_once(monkeypatch):
    def _again(column):
        raise AssertionError("a column Python's calendar holds was read again")

    monkeypatch.setattr(ir_arrow, "_past_calendar", _again)
    table = _duck(
        "SELECT DATE '0001-01-01' AS a, DATE '9999-12-31' AS b, 'infinity'::DATE AS c, "
        "TIMESTAMP '9999-12-31 23:59:59.999999' AS d, TIMESTAMPTZ '2026-01-01 00:00:00+00' AS e"
    )
    ((a, b, c, d, e),) = arrow_rows(table)
    assert (a, b, infinity_of(c)) == (date(1, 1, 1), date(9999, 12, 31), 1)
    assert d == datetime(9999, 12, 31, 23, 59, 59, 999999)
    assert e == datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_an_overflow_that_is_no_date_is_still_raised():
    """An interval past Python's is not read as a date."""
    months = pa.array([(2**31 - 1, 2**31 - 1, 0)], pa.month_day_nano_interval())
    with pytest.raises(OverflowError):
        _raise_for(months)


def _raise_for(column: pa.Array) -> None:
    def _overflow(_column):
        raise OverflowError("out of range")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ir_arrow, "_calendar_values", _overflow)
        column_values(column)


_WIRE = [p for p in _PAST if not p[0].endswith(("_S", "_MS"))]


@pytest.mark.parametrize("expr,zone,text,written", _WIRE, ids=[p[2] for p in _WIRE])
def test_pgwire_and_bolt_are_sent_the_one_form(expr, zone, text, written):
    """pgwire writes of the row value PostgreSQL's text; Bolt, as from a PostgreSQL source, the
    JSON form as a string."""
    ((value,),) = arrow_rows(_duck(f"SELECT {expr} AS v", zone))
    kind = "DATE" if expr.startswith("DATE") else expr.split(" ")[0]
    message = encoder.encode_rows([(value,)], [kind], [0])
    (size,) = struct.unpack_from("!i", message, 7)
    assert message[11 : 11 + size].decode() == text
    assert pack(to_serializable(value, keep_values=True)) == pack(written)


def _trino(trino_type: str, column: pa.Array) -> pa.Table:
    field = pa.field(
        "v",
        column.type,
        metadata={
            trino_flight.TYPE_KEY: trino_type.encode(),
            trino_flight.ENCODING_KEY: b"native",
        },
    )
    return pa.Table.from_arrays([column], schema=pa.schema([field]))


def test_trinos_rows_hold_it_with_an_instant_in_utc():
    """REQ-2050: an instant is carried at UTC, whatever zone the engine's column names."""
    last = int((datetime(9999, 12, 31) - _EPOCH).total_seconds()) * 1_000_000
    hour = 3_600_000_000
    stored = [last + 23 * hour, last + 28 * hour, 0]
    zoned = pa.array(stored, pa.int64()).cast(pa.timestamp("us", tz="America/New_York"))
    read = [
        datetime(9999, 12, 31, 23, tzinfo=timezone.utc),
        "10000-01-01 04:00:00+00",
        datetime(1970, 1, 1, tzinfo=timezone.utc),
    ]
    rows = trino_flight.trino_rows(_trino("timestamp(6) with time zone", zoned))
    assert rows == [(v,) for v in read]
    assert rows[0][0].tzinfo is timezone.utc
    lists = pa.ListArray.from_arrays(pa.array([0, 3]), zoned)
    ((listed,),) = trino_flight.trino_rows(_trino("array(timestamp(6) with time zone)", lists))
    assert listed == read and listed[2].tzinfo is timezone.utc
    assert trino_flight.trino_rows(_trino("date", _days(_Y10K))) == [("10000-01-01",)]
