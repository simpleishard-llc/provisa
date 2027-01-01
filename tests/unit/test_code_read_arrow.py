# Copyright (c) 2026 Kenneth Stott
# Canary: 62d20827-d72c-41ee-b9f4-7693354118f6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A code source's rows are handed on as the worker's Arrow (REQ-2194): a read's rows, its record
batch and a direct statement's answer are the values rows read one by one gave."""

# Requirements: REQ-1984, REQ-2100, REQ-2194
from __future__ import annotations

import datetime as dt
from decimal import Decimal
from types import SimpleNamespace

import pyarrow as pa
import pytest

from provisa.codesource.arrow_rows import IR_KEY, rows_of, table_of
from provisa.codesource.landed import CodeRead
from provisa.core.ir_arrow import arrow_schema, rows_to_batch
from provisa.mongodb.pipeline_rows import OutputColumn, PipelineOutputMismatch, project

pytestmark = pytest.mark.unit

_NUMERIC = {IR_KEY: b"numeric"}
_JSON = {IR_KEY: b"json"}
_SENT = pa.schema(
    [
        pa.field("id", pa.int64()),
        pa.field("real", pa.float64()),
        pa.field("name", pa.utf8()),
        pa.field("yes", pa.bool_()),
        pa.field("at", pa.timestamp("us", tz="UTC")),
        pa.field("day", pa.date32()),
        pa.field("wide", pa.utf8(), metadata=_NUMERIC),
        pa.field("any", pa.utf8(), metadata=_JSON),
        pa.field("tags", pa.list_(pa.field("item", pa.int64()))),
        pa.field("spot", pa.struct([pa.field("x", pa.int64()), pa.field("y", pa.utf8())])),
    ]
)
_ROWS = [
    {
        "id": 1,
        "real": 1.5,
        "name": "é",
        "yes": True,
        "at": dt.datetime(2026, 1, 2, 3, 4, 5, 678901, dt.UTC),
        "day": dt.date(2026, 1, 2),
        "wide": "1.10",
        "any": '{"a": [1, 2.5, "x"], "b": null}',
        "tags": [1, None],
        "spot": {"x": 1, "y": "n"},
    },
    dict.fromkeys(_SENT.names),
    {
        "id": 2**40,
        "real": float("inf"),
        "name": "",
        "yes": False,
        "at": dt.datetime(1969, 1, 1, tzinfo=dt.UTC),
        "day": dt.date(1, 1, 1),
        "wide": "12345678901234567890.123",
        "any": '"text"',
        "tags": [],
        "spot": {"x": None, "y": None},
    },
]
_COLUMNS = [
    ("id", "bigint"),
    ("real", "double"),
    ("name", "text"),
    ("yes", "boolean"),
    ("at", "timestamp"),
    ("day", "date"),
    ("wide", "numeric(30,3)"),
    ("any", "json"),
    ("tags", "json"),
    ("spot", "json"),
]


def _ipc(rows: list[dict]) -> bytes:
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, _SENT) as writer:
        writer.write_table(pa.Table.from_pylist(rows, schema=_SENT))
    return sink.getvalue().to_pybytes()


def _outputs(columns: list[tuple[str, str]]) -> list[OutputColumn]:
    return [OutputColumn(name, data_type, None) for name, data_type in columns]


def _read(columns: list[tuple[str, str]], batches: list[bytes], given: dict | None = None):
    return CodeRead("orders", table_of(batches, _SENT), _outputs(columns), columns, given)


_BATCHES = [_ipc(_ROWS[:2]), _ipc([]), _ipc(_ROWS[2:])]


@pytest.mark.parametrize("batches", [_BATCHES, [_ipc([])], []], ids=["rows", "empty", "none"])
def test_a_reads_rows_and_batch_are_the_values_rows_read_one_by_one_gave(batches):
    outputs = _outputs(_COLUMNS)
    one_by_one = [project("orders", row, outputs) for ipc in batches for row in rows_of(ipc)]
    read = _read(_COLUMNS, batches)
    assert read.num_rows == len(one_by_one)
    assert read.rows == one_by_one
    landed = rows_to_batch(one_by_one, _COLUMNS, arrow_schema(_COLUMNS))
    assert read.arrow().equals(landed)
    assert read.arrow().schema == landed.schema


def test_a_column_sent_as_it_is_registered_stays_arrow_and_is_never_made_python(monkeypatch):
    from provisa.codesource import arrow_rows

    def _refused(*_args):
        raise AssertionError("a value was made Python")

    monkeypatch.setattr(arrow_rows, "column_values", _refused)
    plain = _COLUMNS[:6]
    assert _read(plain, _BATCHES).arrow().num_rows == 3


def test_a_value_not_of_its_registered_type_is_refused_as_the_read_is_made():
    columns = [("id", "bigint"), ("name", "boolean")]
    outputs = _outputs(columns)
    with pytest.raises(PipelineOutputMismatch) as one_by_one:
        [project("orders", row, outputs) for ipc in _BATCHES for row in rows_of(ipc)]
    with pytest.raises(PipelineOutputMismatch) as refused:
        _read(columns, _BATCHES)
    assert str(refused.value) == str(one_by_one.value)


def test_a_joins_own_values_stand_in_place_of_what_the_loader_answered():
    columns = [("id", "bigint"), ("name", "text")]
    read = _read(columns, _BATCHES, {"name": ["gold", None, "silver"], "id": [7, 8, None]})
    assert read.rows == [
        {"id": 7, "name": "gold"},
        {"id": 8, "name": None},
        {"id": 2**40, "name": "silver"},
    ]
    assert read.arrow().to_pylist() == read.rows


def test_a_direct_statements_answer_is_its_arrow_and_its_rows_when_they_are_asked_for():
    from provisa.cache import raw_sql
    from provisa.codesource.direct import code_rows

    answer = pa.table({"n": [1, None], "d": pa.array([Decimal("1.10"), None])})
    assert code_rows(answer) == [(1, Decimal("1.10")), (None, None)]
    assert code_rows(answer.slice(0, 0)) == []
    # The response cache keeps an Arrow answer by its reader's name.
    assert raw_sql._reader_named(code_rows) == ("code", {})


async def test_a_replica_reads_a_code_table_as_arrow(monkeypatch):
    from provisa.codesource import table as code_table

    asked = []

    async def read_whole(source, table, columns=None):
        asked.append((source.id, columns))
        return _read(columns, _BATCHES)

    monkeypatch.setattr(code_table, "read_whole", read_whole)
    loader = code_table.make_code_loader()
    source = SimpleNamespace(id="orders-src")
    columns = [("id", "bigint"), ("name", "text")]
    streamed = loader.replica_source(source, SimpleNamespace(), columns)
    batches = [batch async for batch in streamed.batches(2)]
    assert [b.num_rows for b in batches] == [2, 1]
    assert pa.Table.from_batches(batches).to_pylist() == _read(columns, _BATCHES).rows
    assert asked == [("orders-src", columns)]
