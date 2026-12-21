# Copyright (c) 2026 Kenneth Stott
# Canary: c35db0eb-3090-4931-80bd-66fc7d236e66
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A ClickHouse ``Time64`` and an interval of a minute or longer, answered at the top level as
PostgreSQL writes the same value (REQ-1867, REQ-2171). ClickHouse's Arrow has no form of either:
a Time64 is its raw bytes and such an interval a bare count of its unit (3 days reads 3). Each
value is read on the embedded engine (chdb) through every face of its answer: the rows, pgwire's
text and binary cells, the Arrow terminals Flight reads, and a gRPC string field. The JSON form,
at the top level and nested, is in tests/unit/test_nested_values_read_as_top_level.py."""

# Requirements: REQ-1867, REQ-2171

from __future__ import annotations

import asyncio
import struct
from datetime import time
from typing import Any

import pyarrow as pa
import pytest

from provisa._encoders import pgwire as encoder
from provisa.core.ir_types import interval_parts, iso8601_duration
from tests.bound_statements import ch

#: ClickHouse's value -> (its Arrow type, the row value's parts, pgwire text, pgwire binary).
#: A time's parts are its microseconds; an interval's its (months, days, microseconds).
_TIMES: dict[str, tuple[int, str, str]] = {
    "CAST('03:04:05.5' AS Nullable(Time64(6)))": (11_045_500_000, "03:04:05.5", "03:04:05.5"),
    "CAST('10:20:30.120' AS Time64(3))": (37_230_120_000, "10:20:30.12", "10:20:30.12"),
    "CAST('00:00:00' AS Time64(0))": (0, "00:00:00", "00:00:00"),
    # Past the microsecond, floored to it as PostgreSQL holds a time.
    "CAST('23:59:59.000001999' AS Time64(9))": (
        86_399_000_001,
        "23:59:59.000001",
        "23:59:59.000001",
    ),
}
_INTERVALS: dict[str, tuple[tuple[int, int, int], str, str]] = {
    "toIntervalMinute(3)": ((0, 0, 180_000_000), "00:03:00", "PT3M"),
    "toIntervalMinute(-90)": ((0, 0, -5_400_000_000), "-01:30:00", "-PT1H30M"),
    "toIntervalHour(25)": ((0, 0, 90_000_000_000), "25:00:00", "PT25H"),
    "toIntervalDay(40)": ((0, 40, 0), "40 days", "P40D"),
    "toIntervalDay(-3)": ((0, -3, 0), "-3 days", "-P3D"),
    "toIntervalWeek(1)": ((0, 7, 0), "7 days", "P7D"),
    "toIntervalMonth(14)": ((14, 0, 0), "1 year 2 mons", "P1Y2M"),
    "toIntervalQuarter(3)": ((9, 0, 0), "9 mons", "P9M"),
    "toIntervalYear(3)": ((36, 0, 0), "3 years", "P3Y"),
    "toIntervalYear(0)": ((0, 0, 0), "00:00:00", "PT0S"),
}


@pytest.fixture(scope="module")
def chdb():
    from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime

    return ClickHouseFederationRuntime.embedded()


def _sql(value: str) -> str:
    """Its value and a NULL of it, beside an Int64 that stays one."""
    return f"SELECT v, n FROM (SELECT {value} AS v, toInt64(7) AS n UNION ALL SELECT NULL, toInt64(8)) ORDER BY n"


def _wire(batch: pa.RecordBatch, types: list[str], fmt: int) -> list[bytes | None]:
    """Each row's cell of the first column, as pgwire sends the batch in format ``fmt``."""
    message = encoder.encode_batch(batch, types, [fmt] * len(types))
    sent: list[bytes | None] = []
    at = 0
    while at < len(message):
        (length,) = struct.unpack_from("!i", message, at + 1)
        (size,) = struct.unpack_from("!i", message, at + 7)
        sent.append(None if size < 0 else message[at + 11 : at + 11 + size])
        at += 1 + length
    return sent


def _streamed(chdb: Any, sql: str) -> tuple[list[str], pa.RecordBatch]:  # noqa: ANN401
    result = chdb.run_sync(ch(sql))
    table = pa.Table.from_batches(list(result.arrow_batches()), schema=result.schema)
    (batch,) = table.combine_chunks().to_batches()
    return result.column_types, batch


@pytest.mark.parametrize("value", list(_TIMES))
def test_a_time64_is_a_time(chdb, value):
    micros, text, _ = _TIMES[value]
    types, batch = _streamed(chdb, _sql(value))
    assert types == ["TIME", "BIGINT"]
    assert batch.schema.field("v").type == pa.time64("us")
    held = time(micros // 3_600_000_000, micros // 60_000_000 % 60, micros // 1_000_000 % 60)
    assert batch.column("v").to_pylist() == [held.replace(microsecond=micros % 1_000_000), None]
    assert batch.column("n").to_pylist() == [7, 8]
    assert _wire(batch, types, 0)[:2] == [text.encode(), None]
    assert _wire(batch, types, 1)[0] == struct.pack("!q", micros)


@pytest.mark.parametrize("value", list(_INTERVALS))
def test_an_interval_of_a_longer_unit_is_its_months_days_and_microseconds(chdb, value):
    parts, text, duration = _INTERVALS[value]
    types, batch = _streamed(chdb, _sql(value))
    assert types == ["INTERVAL", "BIGINT"]
    held, null = batch.column("v").to_pylist()
    assert null is None
    assert (held.months, held.days, held.nanoseconds // 1000) == parts
    (row, _) = list(chdb.run_sync(ch(_sql(value))).iter_rows())
    assert interval_parts(row[0]) == parts
    assert iso8601_duration(row[0]) == duration
    assert _wire(batch, types, 0)[:2] == [text.encode(), None]
    months, days, micros = parts
    assert _wire(batch, types, 1)[0] == struct.pack("!qii", micros, days, months)


@pytest.mark.parametrize(
    ("value", "typed"),
    [
        (list(_TIMES)[0], pa.time64("us")),
        ("toIntervalDay(40)", pa.month_day_nano_interval()),
        ("toIntervalMonth(14)", pa.month_day_nano_interval()),
    ],
)
def test_the_arrow_terminals_answer_the_same_types(chdb, value, typed):
    """What Flight reads: the materialized table and the stream, typed as the rows are."""
    sql = _sql(value)
    want = chdb.run_sync(ch(sql)).schema
    assert want.field("v").type == typed
    table = chdb.run_arrow(ch(sql))
    schema, batches = chdb.run_arrow_stream(ch(sql))
    streamed = pa.Table.from_batches(list(batches), schema=schema)
    for read in (table, streamed):
        assert read.schema.field("v").type == want.field("v").type
        assert read.schema.field("n").type == pa.int64()
    assert table.to_pylist() == streamed.to_pylist()


def test_the_materialized_answer_reads_the_same_rows(chdb):
    sql = _sql("toIntervalWeek(1)")
    result = asyncio.run(chdb.run(ch(sql)))
    assert result.column_types[0] == "INTERVAL"
    assert interval_parts(result.rows[0][0]) == (0, 7, 0)


def test_grpc_writes_the_interval_as_its_duration(chdb):
    from provisa.grpc.descriptor import OrgDescriptor
    from provisa.grpc.server import _row_encoder

    service = OrgDescriptor(
        'syntax = "proto3"; package provisa.v1; message Spans { optional string span = 1; }'
    )
    sql = "SELECT toIntervalMonth(14) AS span"
    (batch,) = list(chdb.run_sync(ch(sql)).arrow_batches())
    (sent,) = _row_encoder(service.Spans, ["span"]).encode(batch)
    assert service.Spans.FromString(sent).span == "P1Y2M"


def test_a_column_of_no_such_type_is_answered_as_engine_gave_it(chdb):
    """An Int64 and a String of bytes keep their Arrow types: only a ClickHouse type Arrow has no
    form of is retyped."""
    sql = "SELECT toInt64(3) AS n, unhex('FF') AS b, 'x' AS s"
    result = chdb.run_sync(ch(sql))
    (batch,) = list(result.arrow_batches())
    assert [f.type for f in batch.schema] == [pa.int64(), pa.binary(), pa.string()]
    assert batch.to_pylist() == [{"n": 3, "b": b"\xff", "s": "x"}]
