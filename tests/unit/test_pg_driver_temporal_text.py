# Copyright (c) 2026 Kenneth Stott
# Canary: 676a3ef8-ef43-4050-80cb-4827ae8b2fd5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The PostgreSQL driver reads every date and time PostgreSQL holds (REQ-2171). The type fidelity
bench (REQ-2396) found a direct PostgreSQL read of a date, timestamp or timestamptz column (and
their arrays, and a domain over one) answering HTTP 500 when the column held ``infinity`` or
``-infinity`` (psycopg: "timestamp too large (after year 10K)"), and of a time column holding
``24:00:00`` ("hour must be in 0..23"). ``infinity`` and ``-infinity`` are read as the IR
infinities and written by name; 24:00:00 as the text PostgreSQL wrote of it; a BC date or a year
past 9999 as that text (pgwire's), which every JSON surface writes as PostgreSQL's own JSON does, a
timestamptz in UTC (REQ-1908, REQ-2171, amended 2026-12-12)."""

# Requirements: REQ-1908, REQ-2171

from __future__ import annotations

import datetime as dt
import json
from typing import Any

import psycopg
import pytest
from psycopg.adapt import AdaptersMap, Transformer
from psycopg.pq import Format

from provisa._encoders import json as encoders
from provisa.compiler.type_map import Date, DateTime, Time
from provisa.core.ir_types import infinity_of
from provisa.executor import json_encoders as je
from provisa.executor.drivers.postgresql import _configure
from provisa.executor.result import QueryResult
from provisa.executor.serialize import result_records
from tests.unit.json_encoder.cases import C

_DATE, _TIME, _TIMETZ, _TIMESTAMP, _TIMESTAMPTZ = 1082, 1083, 1266, 1114, 1184
_DATE_ARRAY, _TIME_ARRAY, _TIMESTAMP_ARRAY, _TIMESTAMPTZ_ARRAY = 1182, 1183, 1115, 1185


class _Conn:
    """What _configure sets up on a connection: its adapters."""

    def __init__(self) -> None:
        self.adapters = AdaptersMap(psycopg.adapters)
        self.connection = None


def _load(oid: int, text: str) -> Any:  # noqa: ANN401 — whatever the loader answers
    conn = _Conn()
    _configure(conn)  # type: ignore[arg-type]
    return Transformer(conn).get_loader(oid, Format.TEXT).load(text.encode())  # type: ignore[arg-type]


def _written(value: Any, kind: str) -> Any:  # noqa: ANN401 — the JSON value
    """``value`` as the REST encoder writes a row result's cell of type ``kind``."""
    body, _ = je.rest(encoders.RowBatches([[(value,)]], [kind]), [C("v")])
    return json.loads(body)["data"][0]["v"]


def _jsonapi_written(value: Any, kind: str) -> Any:  # noqa: ANN401 — the JSON value
    """``value`` as the JSON:API encoder writes a row result's cell of type ``kind``."""
    body, _ = je.jsonapi(
        encoders.RowBatches([[(1, value)]], ["integer", kind]),
        [C("id"), C("v")],
        resource_type="t",
        page_size=10,
        page_number=1,
        probe=True,
        total=None,
        id_columns=["id"],
        scalar_names={},
        rel_names=[],
        rel_links=[],
        asked=[],
        rel_scalar_names={},
        includes=[],
        include_keys={},
        base_path="/data/jsonapi/t",
        link_params=[],
    )
    return json.loads(body)["data"][0]["attributes"]["v"]


def _graphql_written(value: Any, kind: str) -> Any:  # noqa: ANN401 — the JSON value
    """``value`` as the GraphQL encoder writes a row result's cell of type ``kind``."""
    answer = je.graphql_field(encoders.RowBatches([[(value,)]], [kind]), [C("v")])
    return json.loads(answer.body)[0]["v"]


# (oid, the engine's type name, PostgreSQL's text): each value the bench found refused.
INFINITIES = [
    (_DATE, "date", "infinity"),
    (_DATE, "date", "-infinity"),
    (_TIMESTAMP, "timestamp", "infinity"),
    (_TIMESTAMP, "timestamp", "-infinity"),
    (_TIMESTAMPTZ, "timestamptz", "infinity"),
    (_TIMESTAMPTZ, "timestamptz", "-infinity"),
]


@pytest.mark.parametrize("oid,kind,text", INFINITIES)
def test_an_infinity_is_read_as_the_ir_infinity(oid: int, kind: str, text: str) -> None:
    loaded = _load(oid, text)
    assert infinity_of(loaded) == (-1 if text.startswith("-") else 1)
    assert isinstance(loaded, dt.datetime) == (kind != "date")
    if kind == "timestamptz":
        assert loaded.tzinfo is not None


@pytest.mark.parametrize("oid,kind,text", INFINITIES)
def test_an_infinity_is_written_as_postgresql_writes_it(oid: int, kind: str, text: str) -> None:
    loaded = _load(oid, text)
    assert _written(loaded, kind) == text
    assert _graphql_written(loaded, kind) == text
    scalar = Date if kind == "date" else DateTime
    assert scalar.serialize(loaded) == text


# (oid, the engine's type name, PostgreSQL's text): times of day Python's time cannot hold, read
# and written as that text.
PAST_PYTHON_CLOCK = [
    (_TIME, "time", "24:00:00"),
    (_TIMETZ, "timetz", "24:00:00+05:30"),
]


@pytest.mark.parametrize("oid,kind,text", PAST_PYTHON_CLOCK)
def test_a_time_python_cannot_hold_is_read_as_its_text(oid: int, kind: str, text: str) -> None:
    assert _load(oid, text) == text
    assert _written(_load(oid, text), kind) == text
    assert _graphql_written(_load(oid, text), kind) == text


# (oid, the engine's type name, PostgreSQL's text, what its JSON writes of it in UTC): dates and
# timestamps Python's calendar cannot hold, BC or past year 9999 (REQ-1908, REQ-2171).
PAST_PYTHON_CALENDAR = [
    (_DATE, "date", "0044-03-15 BC", "0044-03-15 BC"),
    (_DATE, "date", "0001-01-01 BC", "0001-01-01 BC"),
    (_DATE, "date", "4713-01-01 BC", "4713-01-01 BC"),
    (_DATE, "date", "10000-01-01", "10000-01-01"),
    (_DATE, "date", "5874897-12-31", "5874897-12-31"),
    (_TIMESTAMP, "timestamp", "0044-03-15 12:00:00 BC", "0044-03-15T12:00:00 BC"),
    (_TIMESTAMP, "timestamp", "10000-01-01 00:00:00", "10000-01-01T00:00:00"),
    (
        _TIMESTAMP,
        "timestamp",
        "294276-12-31 23:59:59.999999",
        "294276-12-31T23:59:59.999999",
    ),
    (
        _TIMESTAMPTZ,
        "timestamptz",
        "0044-03-15 07:03:58-04:56:02 BC",
        "0044-03-15T12:00:00+00:00 BC",
    ),
    (_TIMESTAMPTZ, "timestamptz", "0044-03-15 12:00:00+00 BC", "0044-03-15T12:00:00+00:00 BC"),
    (_TIMESTAMPTZ, "timestamptz", "10000-01-01 07:00:00-05", "10000-01-01T12:00:00+00:00"),
    (
        _TIMESTAMPTZ,
        "timestamptz",
        "10000-01-01 07:00:00+05:30",
        "10000-01-01T01:30:00+00:00",
    ),
    (
        _TIMESTAMPTZ,
        "timestamptz",
        "294276-12-31 18:59:59.999999-05",
        "294276-12-31T23:59:59.999999+00:00",
    ),
]


@pytest.mark.parametrize("oid,kind,text,written", PAST_PYTHON_CALENDAR)
def test_a_date_python_cannot_hold_is_read_as_postgresql_text(
    oid: int, kind: str, text: str, written: str
) -> None:
    """pgwire sends the value as it is: PostgreSQL's text."""
    assert _load(oid, text) == text


@pytest.mark.parametrize("oid,kind,text,written", PAST_PYTHON_CALENDAR)
def test_a_date_python_cannot_hold_is_written_as_postgresqls_json(
    oid: int, kind: str, text: str, written: str
) -> None:
    loaded = _load(oid, text)
    assert _written(loaded, kind) == written
    assert _graphql_written(loaded, kind) == written
    assert _jsonapi_written(loaded, kind) == written
    scalar = Date if kind == "date" else DateTime
    assert scalar.serialize(loaded) == written


#: an aware value whose UTC date Python's calendar cannot hold: its instant is written all the same
EDGE_INSTANTS = [
    (dt.datetime(9999, 12, 31, 23, 59, 59, 500000), -5, "10000-01-01T04:59:59.5+00:00"),
    (dt.datetime(1, 1, 1, 0, 30), 1, "0001-12-31T23:30:00+00:00 BC"),
    (dt.datetime(2024, 1, 2, 3, 4, 5), 2, "2024-01-02T01:04:05+00:00"),
]


@pytest.mark.parametrize("wall,hours,written", EDGE_INSTANTS)
def test_a_timestamptz_is_written_in_utc(wall: dt.datetime, hours: int, written: str) -> None:
    value = wall.replace(tzinfo=dt.timezone(dt.timedelta(hours=hours)))
    assert _written(value, "timestamptz") == written
    assert _graphql_written(value, "timestamptz") == written
    answer = QueryResult(rows=[(value,)], column_names=["v"], column_types=["timestamptz"])
    assert result_records(answer) == [{"v": written}]


@pytest.mark.parametrize("oid,kind,text,written", PAST_PYTHON_CALENDAR)
def test_a_command_writes_a_date_python_cannot_hold_as_the_encoders_do(
    oid: int, kind: str, text: str, written: str
) -> None:
    answer = QueryResult(rows=[(_load(oid, text),)], column_names=["v"], column_types=[kind])
    assert result_records(answer) == [{"v": written}]


def test_end_of_day_is_written_by_the_time_scalar_as_postgresql_writes_it() -> None:
    assert Time.serialize(_load(_TIME, "24:00:00")) == "24:00:00"


# (oid, PostgreSQL's text, the value psycopg reads of it): what Python holds is read as before.
FINITE = [
    (_DATE, "2024-02-29", dt.date(2024, 2, 29)),
    (_DATE, "0001-01-01", dt.date(1, 1, 1)),
    (_TIME, "00:00:00", dt.time(0, 0)),
    (_TIME, "23:59:59.999999", dt.time(23, 59, 59, 999999)),
    (
        _TIMETZ,
        "12:34:56.123456+05:30",
        dt.time(12, 34, 56, 123456, dt.timezone(dt.timedelta(hours=5, minutes=30))),
    ),
    (_TIMESTAMP, "2020-01-02 03:04:05.123456", dt.datetime(2020, 1, 2, 3, 4, 5, 123456)),
    (
        _TIMESTAMPTZ,
        "2020-01-01 22:04:05.123456-05",
        dt.datetime(2020, 1, 2, 3, 4, 5, 123456, tzinfo=dt.timezone.utc),
    ),
]


@pytest.mark.parametrize("oid,text,value", FINITE)
def test_a_value_python_holds_is_read_as_psycopg_reads_it(oid: int, text: str, value: Any) -> None:
    loaded = _load(oid, text)
    assert type(loaded) is type(value) and loaded == value
    assert not infinity_of(loaded)


def test_an_array_holding_an_infinity_is_read() -> None:
    dates = _load(_DATE_ARRAY, "{infinity,-infinity,2024-02-29,NULL}")
    assert [infinity_of(d) for d in dates[:2]] == [1, -1]
    assert dates[2:] == [dt.date(2024, 2, 29), None]
    stamps = _load(_TIMESTAMP_ARRAY, '{infinity,"2020-01-02 03:04:05"}')
    assert infinity_of(stamps[0]) == 1 and stamps[1] == dt.datetime(2020, 1, 2, 3, 4, 5)
    instants = _load(_TIMESTAMPTZ_ARRAY, '{-infinity,"10000-01-01 07:00:00-05"}')
    assert infinity_of(instants[0]) == -1 and instants[1] == "10000-01-01 07:00:00-05"
    assert _load(_TIME_ARRAY, '{"24:00:00",00:00:00}') == ["24:00:00", dt.time(0, 0)]


def test_an_array_holding_an_infinity_is_written_as_postgresql_writes_it() -> None:
    dates = _load(_DATE_ARRAY, "{infinity,-infinity,2024-02-29}")
    assert _written(dates, "date[]") == ["infinity", "-infinity", "2024-02-29"]


def test_an_array_holding_a_bc_date_is_written_as_postgresqls_json() -> None:
    dates = _load(_DATE_ARRAY, '{"0044-03-15 BC",10000-01-01,2024-02-29}')
    assert dates[:2] == ["0044-03-15 BC", "10000-01-01"]
    assert _written(dates, "date[]") == ["0044-03-15 BC", "10000-01-01", "2024-02-29"]
    assert _graphql_written(dates, "date[]") == ["0044-03-15 BC", "10000-01-01", "2024-02-29"]


# The bench's columns (demo/named/perf/bench/pg_types.py): each read whole, as a GraphQL field
# reads it, so one value no read held failed every row. (oid, type, [(text, written)]).
BENCH_COLUMNS = [
    (
        _DATE,
        "date",
        [
            ("2024-02-29", "2024-02-29"),
            ("infinity", "infinity"),
            ("-infinity", "-infinity"),
            ("0001-01-01", "0001-01-01"),
            ("0044-03-15 BC", "0044-03-15 BC"),
            ("4713-01-01 BC", "4713-01-01 BC"),
            ("10000-01-01", "10000-01-01"),
            ("5874897-12-31", "5874897-12-31"),
        ],
    ),
    (
        _TIME,
        "time",
        [
            ("00:00:00", "00:00:00"),
            ("12:34:56.123456", "12:34:56.123456"),
            ("23:59:59.999999", "23:59:59.999999"),
            ("24:00:00", "24:00:00"),
        ],
    ),
    (
        _TIMESTAMP,
        "timestamp",
        [
            ("2020-01-02 03:04:05.123456", "2020-01-02T03:04:05.123456"),
            ("infinity", "infinity"),
            ("-infinity", "-infinity"),
            ("0044-03-15 12:00:00 BC", "0044-03-15T12:00:00 BC"),
            ("294276-12-31 23:59:59.999999", "294276-12-31T23:59:59.999999"),
        ],
    ),
    (
        _TIMESTAMPTZ,
        "timestamptz",
        [
            ("infinity", "infinity"),
            ("-infinity", "-infinity"),
            ("10000-01-01 07:00:00-05", "10000-01-01T12:00:00+00:00"),
        ],
    ),
]


@pytest.mark.parametrize("oid,kind,cells", BENCH_COLUMNS, ids=[k for _, k, _ in BENCH_COLUMNS])
def test_a_bench_column_is_read_whole_on_every_json_surface(
    oid: int, kind: str, cells: list[tuple[str, str]]
) -> None:
    rows = [(_load(oid, text),) for text, _ in cells]
    written = [w for _, w in cells]
    batches = encoders.RowBatches([rows], [kind])
    graphql = json.loads(je.graphql_field(batches, [C("v")]).body)
    assert [r["v"] for r in graphql] == written
    rest, _ = je.rest(encoders.RowBatches([rows], [kind]), [C("v")])
    assert [r["v"] for r in json.loads(rest)["data"]] == written
