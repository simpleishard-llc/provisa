# Copyright (c) 2026 Kenneth Stott
# Canary: 43e80d91-61cb-4efa-9fc5-04b5078fca68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A timestamp in a zone read from Arrow is in the zone its column names (ir_arrow._zone), wherever
the column holds it: ``UTC`` is the offset zero, which openCypher writes ``Z``, and not the region
``UTC``, whose name it would write after it. pyarrow's own ``to_pylist`` names the region since
25.0.0, and pytz's object before it."""

# Requirements: REQ-2404, REQ-1867, REQ-1908, REQ-2194

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

import pyarrow as pa
import pytest

from provisa.bolt import packstream
from provisa.codesource.arrow_rows import column_values as code_values
from provisa.codesource.arrow_rows import rows_of
from provisa.codesource.direct import code_rows
from provisa.core.ir_arrow import column_values
from provisa.gql.temporal import cypher_text

pytestmark = pytest.mark.unit

_AT = dt.datetime(2026, 7, 1, 12, 0, 0, 250000, dt.timezone.utc)
_ZONES = {
    "UTC": (dt.timezone.utc, "2026-07-01T12:00:00.25Z"),
    "+02:00": (dt.timezone(dt.timedelta(hours=2)), "2026-07-01T14:00:00.25+02:00"),
    "America/New_York": (
        ZoneInfo("America/New_York"),
        "2026-07-01T08:00:00.25-04:00[America/New_York]",
    ),
}
# What holds the timestamp: its Arrow type, a value of it, and the timestamps read back of it.
_SHAPES = {
    "top": (lambda t: t, _AT, lambda v: [v]),
    "list": (pa.list_, [_AT, None], lambda v: v[:1]),
    "large_list": (pa.large_list, [_AT], lambda v: v),
    "list_of_list": (lambda t: pa.list_(pa.list_(t)), [[_AT], None], lambda v: v[0]),
    "struct": (lambda t: pa.struct([("n", pa.int64()), ("at", t)]), {"n": 1, "at": _AT},
               lambda v: [v["at"]]),
    "map": (lambda t: pa.map_(t, t), [(_AT, _AT)], lambda v: [*v, *v.values()]),
    "dictionary": (lambda t: t, _AT, lambda v: [v]),
}  # fmt: skip


def _column(shape: str, zone: str) -> pa.Array:
    of, value, _ = _SHAPES[shape]
    column = pa.array([value, None], of(pa.timestamp("us", zone)))
    return column.dictionary_encode() if shape == "dictionary" else column


@pytest.mark.parametrize("zone", _ZONES)
@pytest.mark.parametrize("shape", _SHAPES)
def test_a_timestamp_is_in_its_columns_zone_at_every_depth(shape, zone):
    expected, text = _ZONES[zone]
    value, null = column_values(_column(shape, zone))
    assert null is None
    held = _SHAPES[shape][2](value)
    assert held
    for at in held:
        assert at == _AT
        assert repr(at.tzinfo) == repr(expected)
        assert cypher_text(at) == text
        assert packstream.pack(at) == packstream.pack(_AT.astimezone(expected))


def test_a_clickhouse_array_or_null_is_read_as_the_array():
    """ClickHouse's array that may be NULL is a union of the array and NULL."""
    items = pa.array([[_AT]], pa.list_(pa.timestamp("ms", "UTC")))
    column = pa.UnionArray.from_dense(
        pa.array([0, 1], pa.int8()), pa.array([0, 0], pa.int32()), [items, pa.nulls(1)]
    )
    value, null = column_values(column)
    assert null is None
    assert [at.tzinfo for at in value] == [dt.timezone.utc]


@pytest.mark.parametrize("shape", ["top", "list", "struct"])
def test_a_code_sources_timestamp_is_at_the_offset_zero(shape):
    """A code source's rows are in UTC (arrow_rows._SCALARS), in every form they are read in."""
    column = _column(shape, "UTC")
    table = pa.table({"v": column})
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, table.schema) as writer:
        writer.write_table(table)
    direct = [value for (value,) in code_rows(table)]
    landed = code_values(table.column("v"), table.schema.field("v"))
    sent = [row["v"] for row in rows_of(sink.getvalue().to_pybytes())]
    for value, null in (direct, landed, sent):
        assert null is None
        (at,) = _SHAPES[shape][2](value)
        assert at == _AT
        assert at.tzinfo is dt.timezone.utc
