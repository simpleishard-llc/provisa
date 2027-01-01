# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6c0a9e-58d2-4b17-9e41-c2a7d05b8e63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""DuckDB results read as Arrow, and the rows a row consumer is given from them (REQ-2194).

DuckDB's reads are taken from its Arrow reader, never from its DB-API rows: the engine hands
the result on as Arrow, and a consumer that still takes Python rows has them built from the
batches as it reads them (``arrow_rows``).

The reading cursor exports Arrow losslessly (:data:`LOSSLESS_ARROW`). DuckDB's default export
drops a ``TIMETZ`` value's offset and carries a UUID as its text; the lossless export keeps both,
and carries the types Arrow has no match for (``HUGEINT``, ``UHUGEINT``, ``VARINT``, ``BIT``,
``TIMETZ``) as DuckDB's own bytes, decoded here. The rows ``arrow_rows`` builds are the values
DuckDB's own Python rows hold, at every depth, with two exceptions DuckDB's rows get wrong and its
Arrow export does not: an interval keeps its months (``1 year 2 months`` is not 420 days) and an
infinite date or timestamp is the IR infinity, not the last date Python holds
(``ir_arrow.column_values``). A date or timestamp Python's calendar cannot hold (BC, past year
9999) is PostgreSQL's text of it, as every other reader gives it. A ``TIMESTAMP_NS`` or
``TIME_NS`` is read at microseconds, truncated, as DuckDB's rows read it, and a ``TIME`` or
``TIMETZ`` at ``24:00:00``, which PostgreSQL holds and Python's ``time`` does not, is the text
DuckDB's rows hold for it. A ``REAL`` a list, struct or map holds is the double its shortest text
names, as PostgreSQL's JSON writes it (``ir_arrow.reals_as_written``), and a map keyed by a list or
a struct is a dict too, its key held as a tuple or a ``StructKey`` (``ir_arrow.map_key``), where
DuckDB's rows give such a map as its lists of keys and values.

An Arrow client (Flight SQL) of the DuckDB engine, or of a DuckDB source read directly, is streamed
the read in Arrow's own types (``client_export``): what DuckDB's default export gives, but for the
values that one gets wrong or leaves in DuckDB's bytes. A ``TIMETZ``, a ``VARINT`` and a ``BIT`` are
their text, and a ``HUGEINT`` and a ``UHUGEINT`` a decimal wide enough for every value they hold. The
read itself is lossless for it too, so the response cache keeps the read every other protocol
answers from.

An error the engine meets while its reader produces a later batch is raised then, past the point
where the statement was run, as an ``OSError``; ``answered_batches`` raises it there as PostgreSQL's
own error, or as the exception DuckDB raises for the same error met as the statement is run.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterator
from datetime import time, timedelta, timezone
from typing import Any

import numpy as np
import pyarrow as pa

from provisa.codehost.duckdb_sql import engine_error
from provisa.core.ir_arrow import column_values, map_key, reals_as_written
from provisa.core.pg_error import from_engine
from provisa.core.ir_types import infinite_date, infinite_timestamp, interval_value
from provisa.security.source_errors import DatabasePostgresError

# Requirements: REQ-2194

#: Run on the reading cursor (session-scoped: the shared connection and its other cursors keep
#: DuckDB's default export).
LOSSLESS_ARROW = "SET SESSION arrow_lossless_conversion = true"

_Fix = Callable[[Any], Any]

_DATE_INFINITY = 2**31 - 1
_TIMESTAMP_INFINITY = 2**63 - 1
# DuckDB's dtime_tz_t: the time's microseconds in the high 40 bits, and the offset in the low 24
# bits stored as MAX_OFFSET - offset_seconds.
_TIMETZ_MAX_OFFSET = 16 * 60 * 60 - 1
_DAY_SECONDS = 24 * 60 * 60
_PER_SECOND = {"s": 1, "ms": 1_000, "us": 1_000_000, "ns": 1_000_000_000}
#: The time PostgreSQL holds and Python's ``time`` does not, as DuckDB's rows hold it.
_END_OF_DAY = "24:00:00"
#: The length from which a text or decimal column is read through pyarrow's numpy conversion
#: before pandas is loaded (_numpy_pays): at about 0.3 us a value, ``to_pylist`` of a shorter
#: column costs under a millisecond, against the 1.2 to 2.0 s import (REQ-2403).
_NUMPY_ROWS = 2_000


def answered_batches(reader: Any) -> Iterator[pa.RecordBatch]:  # noqa: ANN401 — a reader
    """The batches of DuckDB's Arrow ``reader``. DuckDB produces them as they are read, so an
    error the engine meets in a later batch is raised here, as an ``OSError`` carrying its
    message: PostgreSQL's own (raised by ``provisa.core.pg_error.raising``) is raised as that
    PostgreSQL error, and any other as the exception DuckDB raises for it when it is met as the
    statement is run, so the client is answered with its SQLSTATE either way."""
    batches = iter(reader)
    while True:
        try:
            batch = next(batches)
        except StopIteration:
            return
        except OSError as error:
            answered = from_engine(error)
            # Its words are the engine's, a value of a row among them (REQ-2087).
            raised = (
                engine_error(error)
                if answered is None
                else DatabasePostgresError(answered.sqlstate, str(answered))
            )
            if raised is error:
                raise  # DuckDB has no exception for it: raised as it is, never as its own cause
            raise raised from error
        yield batch


def _hugeint(raw: bytes) -> int:
    return int.from_bytes(raw, "little", signed=True)


def _uhugeint(raw: bytes) -> int:
    return int.from_bytes(raw, "little", signed=False)


def _varint(raw: bytes) -> str:
    # A three-byte header (sign in its top bit, set for a non-negative value) then the magnitude,
    # big-endian; a negative value has every byte inverted. DuckDB's rows read a VARINT as text.
    if raw[0] & 0x80:
        return str(int.from_bytes(raw[3:], "big"))
    return str(-int.from_bytes(bytes(b ^ 0xFF for b in raw[3:]), "big"))


def _bit(raw: bytes) -> str:
    # The first byte counts the padding bits that open the bit string; DuckDB's rows read it as
    # its '0'/'1' text.
    bits = "".join(f"{b:08b}" for b in raw[1:])
    return bits[raw[0] :]


def _clock(seconds: int, micro: int, tzinfo: timezone | None = None) -> time:
    minutes, second = divmod(seconds, 60)
    hour, minute = divmod(minutes, 60)
    return time(hour, minute, second, micro, tzinfo=tzinfo)


def _offset_text(offset: int) -> str:
    # DuckDB's spelling of a zone offset: its hours, then its minutes and seconds where not zero.
    sign = "-" if offset < 0 else "+"
    minutes, second = divmod(abs(offset), 60)
    hour, minute = divmod(minutes, 60)
    text = f"{sign}{hour:02d}"
    if minute or second:
        text += f":{minute:02d}"
    if second:
        text += f":{second:02d}"
    return text


def _timetz_parts(raw: bytes) -> tuple[int, int, int]:
    """A TIMETZ's seconds of the day, its microseconds and its offset in seconds."""
    packed = int.from_bytes(raw, "little", signed=False)
    seconds, micro = divmod(packed >> 24, 1_000_000)
    return seconds, micro, _TIMETZ_MAX_OFFSET - (packed & 0xFFFFFF)


def _timetz_text(raw: bytes) -> str:
    """The text PostgreSQL writes of it (timetz_out), to the end of the day."""
    seconds, micro, offset = _timetz_parts(raw)
    if seconds >= _DAY_SECONDS:
        return _END_OF_DAY + _offset_text(offset)
    clock = _clock(seconds, micro).isoformat()
    return (clock.rstrip("0") if micro else clock) + _offset_text(offset)


def _timetz(raw: bytes) -> time | str:
    seconds, micro, offset = _timetz_parts(raw)
    if seconds >= _DAY_SECONDS:
        return _END_OF_DAY + _offset_text(offset)
    return _clock(seconds, micro, timezone(timedelta(seconds=offset)))


def _time(unit: str) -> _Fix:
    """A time from its stored count of ``unit``: at microseconds, truncated, as DuckDB's rows read
    it, and ``24:00:00`` as its text (``to_pylist`` reads that as midnight)."""
    per_second = _PER_SECOND[unit]

    def fix(stored: int) -> time | str:
        seconds, part = divmod(stored, per_second)
        if seconds >= _DAY_SECONDS:
            return _END_OF_DAY
        return _clock(seconds, part * 1_000_000 // per_second)

    return fix


def _duckdb_name(t: pa.DataType) -> str | None:
    """DuckDB's name of a type its lossless export carries as its own bytes; None for any other."""
    return t.type_name if isinstance(t, pa.OpaqueType) and t.vendor_name == "DuckDB" else None


_OPAQUE: dict[str, _Fix] = {
    "hugeint": _hugeint,
    "uhugeint": _uhugeint,
    "bignum": _varint,
    "varint": _varint,
    "bit": _bit,
    "time_tz": _timetz,
}


def _retyped(t: pa.DataType, leaf: Callable[[pa.DataType], pa.DataType]) -> pa.DataType:
    """``t`` with ``leaf`` of each type it nests, at every depth, or of itself."""

    def field(f: pa.Field) -> pa.Field:
        return f.with_type(_retyped(f.type, leaf))

    if pa.types.is_list(t):
        return pa.list_(field(t.value_field))
    if pa.types.is_large_list(t):
        return pa.large_list(field(t.value_field))
    if pa.types.is_fixed_size_list(t):
        return pa.list_(field(t.value_field), t.list_size)
    if pa.types.is_struct(t):
        return pa.struct([field(f) for f in t])
    if pa.types.is_map(t):
        return pa.map_(field(t.key_field), field(t.item_field))
    return leaf(t)


def _read_leaf(t: pa.DataType) -> pa.DataType:
    """A nanosecond timestamp read at microseconds, as DuckDB's rows read one."""
    if pa.types.is_timestamp(t) and t.unit == "ns":
        return pa.timestamp("us", t.tz)
    return t


def _nested_temporal(t: pa.DataType) -> _Fix:
    """A nested date or timestamp read from its stored integer, so an infinite one is the IR
    infinity rather than a value Python cannot hold, and one in a zone is in that zone as a
    top-level one is (ir_arrow.column_values: zoneinfo, never pytz)."""
    if pa.types.is_date32(t):
        end, infinite = _DATE_INFINITY, infinite_date
    else:
        aware = t.tz is not None
        end = _TIMESTAMP_INFINITY

        def infinite(sign: int) -> Any:
            return infinite_timestamp(sign, aware=aware)

    def fix(stored: int) -> Any:
        if stored == end:
            return infinite(1)
        if stored == -end:
            return infinite(-1)
        if pa.types.is_timestamp(t) and t.tz is not None:
            return column_values(pa.array([stored], pa.int64()).cast(t))[0]
        storage = pa.int64() if not pa.types.is_date32(t) else pa.int32()
        try:
            return pa.scalar(stored, storage).cast(t).as_py()
        except OverflowError:  # past Python's calendar: PostgreSQL's text, as a top-level one is
            return column_values(pa.array([stored], storage).cast(t))[0]

    return fix


def _storage_leaf(t: pa.DataType) -> pa.DataType:
    """What a column is read as before its values are fixed: nested dates and timestamps, and
    times at any depth, as their stored integers (see :func:`_nested_temporal`, :func:`_time`)."""
    if pa.types.is_date32(t) or pa.types.is_time32(t):
        return pa.int32()
    if pa.types.is_timestamp(t) or pa.types.is_time64(t):
        return pa.int64()
    return t


def _fix(t: pa.DataType) -> _Fix | None:
    """How a value of ``t``, as ``to_pylist`` gives it (after :func:`_storage_leaf`), becomes the
    value DuckDB's rows hold; None where it already is."""
    named = _duckdb_name(t)
    if named in _OPAQUE:
        return _OPAQUE[named]
    if pa.types.is_interval(t):
        return lambda v: interval_value(v.months, v.days, v.nanoseconds // 1000)
    if pa.types.is_date32(t) or pa.types.is_timestamp(t):
        return _nested_temporal(t)
    if pa.types.is_time(t):
        return _time(t.unit)
    if pa.types.is_list(t) or pa.types.is_large_list(t):
        item = _fix(t.value_type)
        if item is None:
            return None
        return lambda v: [None if x is None else item(x) for x in v]
    if pa.types.is_fixed_size_list(t):
        # DuckDB's rows read an ARRAY as a tuple.
        item = _fix(t.value_type)
        if item is None:
            return tuple
        return lambda v: tuple(None if x is None else item(x) for x in v)
    if pa.types.is_struct(t):
        fields = [(f.name, _fix(f.type)) for f in t]
        if all(f is None for _, f in fields):
            return None
        return lambda v: {
            name: (v[name] if f is None or v[name] is None else f(v[name])) for name, f in fields
        }
    if pa.types.is_map(t):
        # DuckDB's rows read a MAP as a dict.
        key, item = _fix(t.key_type), _fix(t.item_type)
        return lambda v: {
            map_key(k if key is None else key(k)): (x if item is None or x is None else item(x))
            for k, x in v
        }
    return None


def _chunks(column: pa.Array | pa.ChunkedArray) -> list[pa.Array]:
    return list(column.chunks) if isinstance(column, pa.ChunkedArray) else [column]


def _fixed_width(column: pa.Array | pa.ChunkedArray) -> list[Any]:
    """A null-free integer, float or boolean column, as Python values, read from its value buffer
    by numpy itself: as fast as pyarrow's numpy conversion, without the pandas import that
    conversion makes (REQ-2403)."""
    t = column.type
    values: list[Any] = []
    for chunk in _chunks(column):
        data = chunk.buffers()[1]
        if pa.types.is_boolean(t):
            bits = np.unpackbits(np.frombuffer(data, np.uint8), bitorder="little")
            values += bits[chunk.offset : chunk.offset + len(chunk)].astype(bool).tolist()
        else:
            # Not pyarrow's to_pandas_dtype: it imports pandas.
            kind = "f" if pa.types.is_floating(t) else "i" if pa.types.is_signed_integer(t) else "u"
            dtype = np.dtype(f"<{kind}{t.byte_width}")
            values += np.frombuffer(data, dtype, len(chunk), chunk.offset * dtype.itemsize).tolist()
    return values


def _numpy_pays(column: pa.Array | pa.ChunkedArray) -> bool:
    """Whether text or decimals are read through pyarrow's numpy conversion. It is five to ten
    times faster than ``to_pylist``, but its first use in a process imports pandas (1.2 to 2.0 s,
    REQ-2403 cold start). So it is taken once pandas is loaded, or for a column of at least
    :data:`_NUMPY_ROWS` values; the boot's small reads (row counts, column lists) never load it."""
    return "pandas" in sys.modules or len(column) >= _NUMPY_ROWS


def _plain(column: pa.Array | pa.ChunkedArray) -> list[Any]:
    """A column that needs no fixing, as Python values. Numbers and booleans holding no null are
    read from their buffers through numpy (it would read a null as NaN); text and decimals through
    pyarrow's numpy conversion where :func:`_numpy_pays` (a null is None either way). Both give the
    values ``to_pylist`` does."""
    t = column.type
    numeric = pa.types.is_integer(t) or pa.types.is_floating(t) or pa.types.is_boolean(t)
    if numeric and column.null_count == 0:
        return _fixed_width(column)
    textual = pa.types.is_string(t) or pa.types.is_large_string(t) or pa.types.is_decimal(t)
    if textual and _numpy_pays(column):
        return column.to_numpy(zero_copy_only=False).tolist()
    return column.to_pylist()


def _by_parts(t: pa.DataType) -> bool:
    """Whether ``t`` is, or nests at any depth, what pyarrow does not read whole: a UNION, or a MAP
    whose keys are read from their storage, as its cast of a map's keys ends the process."""
    if pa.types.is_union(t):
        return True
    if pa.types.is_struct(t):
        return any(_by_parts(f.type) for f in t)
    if pa.types.is_map(t):
        stored = _retyped(_retyped(t.key_type, _read_leaf), _storage_leaf)
        return stored != t.key_type or _by_parts(t.key_type) or _by_parts(t.item_type)
    if pa.types.is_list(t) or pa.types.is_large_list(t) or pa.types.is_fixed_size_list(t):
        return _by_parts(t.value_type)
    return False


def _union_codes(column: pa.Array) -> pa.Array:
    """The type code of each value of a union column. Read from its buffer: pyarrow's own
    ``type_codes`` ignores a slice's offset."""
    return pa.Array.from_buffers(
        pa.int8(), len(column), [None, column.buffers()[1]], offset=column.offset
    )


def _part_values(column: pa.Array) -> list[Any]:
    """A column read by its parts (:func:`_by_parts`). A value of a UNION is of the type of the
    member it holds, which only its type code tells, so each member is read as a column of its own
    type and each value taken from its member's; what nests one is built from its parts read so."""
    t = column.type
    if pa.types.is_union(t):  # DuckDB's is sparse: each member is as long as the column
        members = {code: _column(column.field(i)) for i, code in enumerate(t.type_codes)}
        return [members[code][i] for i, code in enumerate(_union_codes(column).to_pylist())]
    valid = column.is_valid().to_pylist()
    if pa.types.is_struct(t):
        fields = [_column(column.field(i)) for i in range(t.num_fields)]
        names = [f.name for f in t]
        rows = zip(*fields, strict=True)
        return [
            dict(zip(names, row, strict=True)) if ok else None
            for ok, row in zip(valid, rows, strict=True)
        ]
    if pa.types.is_fixed_size_list(t):
        values, size = _column(column.values), t.list_size
        starts = range(column.offset * size, (column.offset + len(column)) * size, size)
        return [
            tuple(values[at : at + size]) if ok else None
            for ok, at in zip(valid, starts, strict=True)
        ]
    ends = column.offsets.to_pylist()
    spans = list(zip(valid, ends, ends[1:], strict=False))
    if pa.types.is_map(t):
        keys, items = _column(column.keys), _column(column.items)
        return [
            {map_key(k): x for k, x in zip(keys[a:b], items[a:b], strict=True)} if ok else None
            for ok, a, b in spans
        ]
    values = _column(column.values)
    return [values[a:b] if ok else None for ok, a, b in spans]


def _column(column: pa.Array | pa.ChunkedArray) -> list[Any]:
    column = reals_as_written(column)
    if _by_parts(column.type):
        return [v for chunk in _chunks(column) for v in _part_values(chunk)]
    read = _retyped(column.type, _read_leaf)
    if read != column.type:
        column = column.cast(read, safe=False)
    t = column.type
    if pa.types.is_interval(t) or pa.types.is_date32(t) or pa.types.is_timestamp(t):
        return column_values(column)
    fix = _fix(t)
    if fix is None:
        return _plain(column)
    storage = _retyped(t, _storage_leaf)
    values = (column if storage == t else column.cast(storage)).to_pylist()
    return [None if v is None else fix(v) for v in values]


def arrow_rows(data: pa.RecordBatch | pa.Table) -> list[tuple]:
    """The rows of a DuckDB Arrow batch or table, each value as DuckDB's own rows hold it (see the
    module docstring for the two it gets wrong and this does not)."""
    return list(zip(*(_column(c) for c in data.columns)))


def written_as_its_rows(schema: pa.Schema) -> bool:
    """Whether an encoder writes a batch of ``schema`` as it writes the batch's :func:`arrow_rows`,
    byte for byte. Not a REAL column, whose row holds a Python float and is written with a
    double's digits (REQ-2404: a kept read's bytes are Python's), nor a TIME_NS at any depth,
    whose 24:00:00 only the rows spell."""
    return not any(pa.types.is_float32(f.type) or _holds_time_ns(f.type) for f in schema)


def _holds_time_ns(t: pa.DataType) -> bool:
    if pa.types.is_time64(t):
        return t.unit == "ns"
    if isinstance(t, pa.BaseExtensionType):
        return _holds_time_ns(t.storage_type)
    return any(_holds_time_ns(t.field(n).type) for n in range(t.num_fields))


def engine_rows(data: pa.RecordBatch | pa.Table) -> list[tuple]:
    """:func:`arrow_rows` of a read of the DuckDB engine: the response cache keeps this reader's
    name beside the engine's batches."""
    return arrow_rows(data)


# -- a lossless read as an Arrow client is streamed it ------------------------------------------

#: The types an Arrow client is given as their text, and what writes it. Arrow's time has no offset,
#: and it has no integer of any size and no bit string.
_TEXTS: dict[str | None, Callable[[bytes], str]] = {
    "time_tz": _timetz_text,
    "bignum": _varint,
    "varint": _varint,
    "bit": _bit,
}


def _client_leaf(t: pa.DataType) -> pa.DataType:
    """The type an Arrow client is given a value the lossless export carries as ``t`` in."""
    named = _duckdb_name(t)
    if named in _TEXTS:
        return pa.string()
    if named in ("hugeint", "uhugeint"):
        return pa.decimal256(39, 0)  # a decimal128 holds 38 digits, and 2**127 has 39
    if isinstance(t, pa.UuidType):
        return pa.string()
    if isinstance(t, pa.JsonType):
        return t.storage_type
    if isinstance(t, pa.Bool8Type):
        return pa.bool_()
    if pa.types.is_union(t):
        return pa.sparse_union(
            [f.with_type(_retyped(f.type, _client_leaf)) for f in t], type_codes=t.type_codes
        )
    return t


def _client_array(column: pa.Array) -> pa.Array:
    """``column`` as an Arrow client is given it, its buffers kept where they are the same."""
    t = column.type
    want = _retyped(t, _client_leaf)
    if want == t:
        return column
    if isinstance(t, pa.BaseExtensionType):
        return _client_values(column.storage, t, want)
    if pa.types.is_union(t):  # DuckDB's is sparse: each member is as long as the column
        # Codes starting at their own first value: from_sparse takes a slice's offset for the
        # union's, and looks past the end of its members.
        codes = pa.array(_union_codes(column).to_numpy(), pa.int8())
        return pa.UnionArray.from_sparse(
            codes,
            [_client_array(column.field(i)) for i in range(t.num_fields)],
            field_names=[f.name for f in t],
            type_codes=t.type_codes,
        )
    valid = column.buffers()[0]
    if pa.types.is_struct(t):
        return pa.StructArray.from_arrays(
            [_client_array(column.field(i)) for i in range(t.num_fields)],
            fields=list(want),
            mask=column.is_null(),
        )
    if pa.types.is_map(t):
        entries = pa.StructArray.from_arrays(
            [_client_array(column.keys), _client_array(column.items)],
            fields=[want.key_field, want.item_field],
        )
        kept, children = [valid, column.buffers()[1]], [entries]
    elif pa.types.is_fixed_size_list(t):
        kept, children = [valid], [_client_array(column.values)]
    else:
        kept, children = [valid, column.buffers()[1]], [_client_array(column.values)]
    return pa.Array.from_buffers(
        want, len(column), kept, column.null_count, column.offset, children=children
    )


def _client_values(stored: pa.Array, t: pa.DataType, want: pa.DataType) -> pa.Array:
    """The values of a column of the extension type ``t``, from the bytes it stores them in."""
    if isinstance(t, pa.UuidType):
        from provisa.executor.drivers.clickhouse_arrow import uuid_text

        return uuid_text(stored)
    if stored.type == want:  # a JSON value's text
        return stored
    if pa.types.is_boolean(want):
        return stored.cast(want)
    if pa.types.is_string(want):
        text = _TEXTS[_duckdb_name(t)]
        return pa.array([None if v is None else text(v) for v in stored.to_pylist()], want)
    # A HUGEINT's or UHUGEINT's bytes are the low half of a decimal256's, little-endian two's
    # complement; the high half repeats a HUGEINT's sign, and is zero for a UHUGEINT.
    valid, data = stored.buffers()
    low = np.frombuffer(data, "<u8", 2 * (stored.offset + len(stored))).reshape(-1, 2)
    high = np.zeros_like(low)
    if _duckdb_name(t) == "hugeint":
        high[(low[:, 1] >> 63) == 1] = 2**64 - 1
    wide = pa.py_buffer(np.hstack([low, high]).tobytes())
    return pa.Array.from_buffers(want, len(stored), [valid, wide], stored.null_count, stored.offset)


def client_export(
    schema: pa.Schema,
) -> tuple[pa.Schema, Callable[[pa.RecordBatch], pa.RecordBatch] | None]:
    """The schema an Arrow client is given a lossless read in, and what gives each batch in it;
    None where the read holds nothing that differs. A ``TIMETZ`` is its text with its offset, a
    ``HUGEINT`` and a ``UHUGEINT`` a ``decimal256(39, 0)``, a ``VARINT``, a ``BIT``, a UUID and a
    JSON value their text, a ``BOOLEAN`` a bit rather than a byte, at every depth. Every other type
    is the lossless read's own."""
    exported = pa.schema(
        [f.with_type(_retyped(f.type, _client_leaf)) for f in schema], metadata=schema.metadata
    )
    if exported == schema:
        return schema, None

    def convert(batch: pa.RecordBatch) -> pa.RecordBatch:
        return pa.RecordBatch.from_arrays(
            [_client_array(c) for c in batch.columns], schema=exported
        )

    return exported, convert
