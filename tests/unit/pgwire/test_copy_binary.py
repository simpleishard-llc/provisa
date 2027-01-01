# Copyright (c) 2026 Kenneth Stott
# Canary: 4b8d2c60-7a19-4d53-9e02-1c7a0d6f8b41
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-883: PostgreSQL binary COPY output (DuckDB postgres-extension bulk read): what COPY sends of a
result, each column in the binary form of the type a SELECT describes it with (REQ-2498)."""

# Requirements: REQ-883, REQ-2498

from __future__ import annotations

import datetime as dt
import struct
import uuid
from decimal import Decimal

import pyarrow as pa
import pytest

from provisa.executor.result import ArrowResult, QueryResult, ResultStream
from provisa.pgwire.copy_handler import _binary_copy, _copy_out_messages
from provisa.pgwire.server import PostgresError, ProvisaQueryResult
from tests.unit.pgwire_encoder.copy_corpus import payloads

_NULL = struct.pack("!i", -1)
_HEADER = b"PGCOPY\n\xff\r\n\x00" + struct.pack("!ii", 0, 0)
_TRAILER = struct.pack("!h", -1)


def _copied(result: ResultStream) -> list[bytes]:
    """What each CopyData message of ``result``'s binary COPY carries."""
    writes: list[bytes] = []
    count = _binary_copy(ProvisaQueryResult(result), writes.append)
    sent = payloads(b"".join(writes))
    assert len(sent) == max(count, 0) + 1
    return sent


def _rows(rows: list[tuple], *types: str | None) -> QueryResult:
    return QueryResult(
        rows=rows, column_names=[f"c{i}" for i in range(len(types))], column_types=list(types)
    )


def _field(value: object, engine_type: str | None) -> bytes:
    """The one field of the one row COPY sends of ``value``: its length, then its bytes."""
    first, trailer = _copied(_rows([(value,)], engine_type))
    assert first.startswith(_HEADER + struct.pack("!h", 1)) and trailer == _TRAILER
    return first[len(_HEADER) + 2 :]


# ---- per-field encoding -----------------------------------------------------


def test_null_is_length_minus_one():
    assert _field(None, "INTEGER") == _NULL


def test_int4_encoding():
    assert _field(42, "INTEGER") == struct.pack("!i", 4) + struct.pack("!i", 42)


def test_int8_encoding():
    assert _field(42, "BIGINT") == struct.pack("!i", 8) + struct.pack("!q", 42)


def test_bool_encoding():
    assert _field(True, "BOOLEAN") == struct.pack("!i", 1) + b"\x01"
    assert _field(False, "BOOLEAN") == struct.pack("!i", 1) + b"\x00"


def test_float8_encoding():
    assert _field(1.5, "DOUBLE") == struct.pack("!i", 8) + struct.pack("!d", 1.5)


def test_text_encoding_utf8():
    body = "aé".encode("utf-8")
    assert _field("aé", "VARCHAR") == struct.pack("!i", len(body)) + body


def test_bytea_encoding_raw():
    assert _field(b"\x00\x01", "BLOB") == struct.pack("!i", 2) + b"\x00\x01"


def test_a_type_the_engine_gives_none_for_is_text():
    assert _field("x", None) == struct.pack("!i", 1) + b"x"


@pytest.mark.parametrize(
    "value,engine_type,body",
    [
        (dt.date(2000, 1, 2), "DATE", struct.pack("!i", 1)),
        (dt.datetime(2000, 1, 1, 0, 0, 1), "TIMESTAMP", struct.pack("!q", 1_000_000)),
        (
            dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc),
            "TIMESTAMP WITH TIME ZONE",
            struct.pack("!q", 0),
        ),
        # numeric_send: 3 digits, weight 0, sign +, dscale 2; then 12, 3400.
        (Decimal("12.34"), "DECIMAL(10,2)", struct.pack("!hhhhhh", 2, 0, 0, 2, 12, 3400)),
        (uuid.UUID(int=1), "UUID", uuid.UUID(int=1).bytes),
        (7, "SMALLINT", struct.pack("!h", 7)),
        (1.5, "FLOAT", struct.pack("!f", 1.5)),
    ],
)
def test_each_type_goes_in_its_own_binary_form(value, engine_type, body):
    """Never as its text, which a client reading a binary COPY by the column's type misreads."""
    assert _field(value, engine_type) == struct.pack("!i", len(body)) + body


# ---- stream framing ---------------------------------------------------------


def test_stream_header_and_trailer():
    # signature + flags(0) + header-ext-length(0) + trailer(-1)
    assert _copied(_rows([], "INTEGER")) == [_HEADER + _TRAILER]


def test_stream_one_row_two_columns():
    assert _copied(_rows([(7, "hi")], "INTEGER", "VARCHAR")) == [
        _HEADER
        + struct.pack("!h", 2)  # field count
        + struct.pack("!ii", 4, 7)
        + struct.pack("!i", 2)
        + b"hi",
        _TRAILER,
    ]


def test_null_field_in_row():
    assert _copied(_rows([(1,), (None,)], "INTEGER"))[1] == struct.pack("!h", 1) + _NULL


# ---- the result's form ------------------------------------------------------


def test_an_engines_batches_are_sent_as_its_rows_are():
    rows = [(1, dt.date(2024, 3, 1)), (2, None)]
    types = ["INTEGER", "DATE"]
    table = pa.table(
        {"c0": pa.array([1, 2], pa.int32()), "c1": pa.array([r[1] for r in rows], pa.date32())}
    )
    arrow = ArrowResult(table, column_types=types, to_rows=pa.Table.to_pylist)
    assert _copied(arrow) == _copied(_rows(rows, *types))


def test_text_unchanged():
    assert _copy_out_messages([(1,)], 1, "text") == [b"1\n"]


def test_a_value_with_no_binary_form_is_the_statements_error():
    with pytest.raises(PostgresError):
        _copied(_rows([(Decimal("1e200000"),)], "DECIMAL"))


def test_the_sources_error_is_raised_as_it_is():
    class _Failing(QueryResult):
        def batches(self):
            raise ValueError("the source's own")
            yield

    failing = _Failing(rows=[], column_names=["c"], column_types=["INTEGER"])
    with pytest.raises(ValueError, match="the source's own"):
        _copied(failing)
