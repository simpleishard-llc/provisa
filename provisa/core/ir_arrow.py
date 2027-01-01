# Copyright (c) 2026 Kenneth Stott
# Canary: 236d6c0a-c95b-4b20-8d0d-a8eb74ba6e6c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Canonical IR types as Arrow types (REQ-846, REQ-1915).

A table's declared columns carry IR types (``provisa.core.ir_types``). When rows that arrive as
Python values have to travel as Arrow record batches — a staged Parquet batch, a replication
batch — this is the one place the Arrow type of each IR type is decided, so an all-NULL column
is typed by its declaration and never inferred.

``numeric`` has no declared precision in the IR. The default carries it as text, the exact
digits the source gave, which every store parses back without loss; a caller that lands into a
fixed decimal type passes that type instead.
"""

from __future__ import annotations

import ipaddress
import json
import math
import re
from collections.abc import Callable, Sequence
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from decimal import Decimal, localcontext
from itertools import islice
from typing import Any
from zoneinfo import ZoneInfo

import pyarrow as pa
from dateutil.relativedelta import relativedelta

from provisa.core.ir_types import (
    calendar_text,
    infinite_date,
    infinite_timestamp,
    infinity_of,
    interval_parts,
    interval_value,
    to_ir,
)

# Canonical IR name → the pyarrow factory name, or one of the two spellings decided below.
_IR_TO_ARROW: dict[str, str] = {
    "smallint": "int16",
    "integer": "int32",
    "bigint": "int64",
    "text": "string",
    "boolean": "bool_",
    "float": "float32",
    "double": "float64",
    "numeric": "decimal",
    "date": "date32",
    "timestamp": "timestamp",
    "timestamptz": "timestamptz",  # REQ-2050: an instant, in UTC with its zone marked
    "time": "string",
    "interval": "string",  # its text form: months, days and microseconds, which a store parses
    "uuid": "string",
    "bytea": "binary",
    "json": "string",
    "vector": "vector",  # REQ-424: an embedding, a list of float32
}


#: The Arrow decimal of a ``numeric`` column, by its landing type (``numeric(20,5)``).
DecimalOf = Callable[[str], pa.DataType]


def arrow_type(ir_type: str, *, decimal: DecimalOf | None = None) -> pa.DataType:
    """The Arrow type of a canonical IR type. Raises on an unknown type (never a silent widen).
    ``decimal`` gives the Arrow decimal a ``numeric`` column of a landing type takes (its
    size is the column's own, REQ-826); None carries every one as text."""
    spelling = _IR_TO_ARROW.get(to_ir(ir_type))
    if spelling is None:
        raise ValueError(f"no Arrow type for IR type {ir_type!r}")
    if spelling == "decimal":
        return decimal(ir_type) if decimal is not None else pa.string()
    if spelling == "timestamp":
        return pa.timestamp("us")
    if spelling == "timestamptz":
        return pa.timestamp("us", tz="UTC")
    if spelling == "vector":
        return pa.list_(pa.float32())
    return getattr(pa, spelling)()


def arrow_schema(columns: list[tuple[str, str]], *, decimal: DecimalOf | None = None) -> pa.Schema:
    """The Arrow schema of ``columns`` ((name, IR type) pairs), in their order."""
    return pa.schema([(name, arrow_type(ir, decimal=decimal)) for name, ir in columns])


def arrow_value(
    value: Any, ir_type: str, *, decimal: DecimalOf | None = None, column: str | None = None
) -> Any:
    """A row value as its column's Arrow type accepts it: JSON as its text; ``numeric`` as a
    Decimal for a decimal column, else as its text; a Decimal, or a number's text, in a float
    column as the nearest float (a decimal with no declared size lands as a double, REQ-826);
    ISO-8601 text in a date or timestamp column as that date or (UTC) timestamp. A value the type
    does not hold is refused naming the type, and ``column`` where the caller gives it, and not the
    value, which can be of a row the reader's rules hide (REQ-2087)."""
    if value is None:
        return None
    canonical = to_ir(ir_type)
    try:
        if canonical == "json" and not isinstance(value, str):
            return json.dumps(value)
        if canonical == "numeric":
            return Decimal(str(value)) if decimal is not None else str(value)
        if canonical in ("float", "double") and isinstance(value, (Decimal, str)):
            return float(value)
        if canonical == "interval" and isinstance(value, (timedelta, relativedelta)):
            months, days, micros = interval_parts(value)
            return f"{months} months {days} days {micros} microseconds"
        if canonical in ("time", "uuid", "interval") and not isinstance(value, str):
            return str(value)
        # A JSON source (Elasticsearch) gives a date as its ISO-8601 text; Arrow does not parse text.
        # A string that is not ISO-8601 raises ValueError here.
        if canonical == "timestamp" and isinstance(value, str):
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
            return parsed
        if canonical == "timestamptz":
            # REQ-2050: an instant. Text is ISO-8601; a value with no zone is UTC, as the readers
            # that normalize a zoned source (Oracle, SQL Server) hand it on.
            parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
            if isinstance(parsed, datetime):
                return (
                    parsed.replace(tzinfo=timezone.utc)
                    if parsed.tzinfo is None
                    else parsed.astimezone(timezone.utc)
                )
            return parsed
        if canonical == "date" and isinstance(value, str):
            return date.fromisoformat(value)
        # REQ-424: a source that holds an embedding as its JSON text gives the text.
        if canonical == "vector" and isinstance(value, str):
            return json.loads(value)
        return value
    except (ValueError, TypeError, ArithmeticError):
        pass  # refused below, where Python's own error is no longer the context of the refusal
    named = "a column" if column is None else f"column {column!r}"
    raise ValueError(f"{named} was given a value that is not of type {ir_type}")


# DuckDB stores PostgreSQL's infinity and -infinity at the ends of the storage integer's range
# but one: a date as its day count, a timestamp as its microseconds.
_DATE_INFINITY = 2**31 - 1
_TIMESTAMP_INFINITY = 2**63 - 1


def column_values(column: pa.Array | pa.ChunkedArray) -> list[Any]:
    """An Arrow column's values as row values: ``to_pylist``, an interval, at any depth, the IR
    interval it is (ir_types.interval_value) rather than Arrow's own ``MonthDayNano``, an
    infinite date or timestamp the IR infinity it is (ir_types.infinite_date,
    infinite_timestamp), which ``to_pylist`` cannot hold, and a timestamp in a zone, at any
    depth, in that zone as zoneinfo and PostgreSQL write it (``_zone``). A map, at any depth, is a dict, as a
    driver's own rows hold one, each key a dict cannot hold (a list, a struct) of the same form
    held as one it can (:func:`map_key`). A REAL a list, struct or map holds is the double its
    shortest text names (:func:`reals_as_written`). A date or timestamp Python's calendar
    cannot hold (BC, past year 9999), at any depth, is PostgreSQL's text of it
    (ir_types.CalendarText), as the PostgreSQL driver reads one (REQ-1908, REQ-2171)."""
    column = reals_as_written(column)
    try:
        return _calendar_values(column)
    except OverflowError:
        # Arrow holds years Python's calendar does not. A column is read again only when it has
        # one, so a column whose values all fit is never looked through for them.
        if not _holds_dates(column.type):
            raise
        return _past_calendar(column)


def _calendar_values(column: pa.Array | pa.ChunkedArray) -> list[Any]:
    """:func:`column_values` of a column whose dates and timestamps Python's calendar holds;
    OverflowError where it holds one it does not."""
    if pa.types.is_date32(column.type):
        return _with_infinities(column, pa.int32(), _DATE_INFINITY, infinite_date)
    if pa.types.is_timestamp(column.type) and column.type.tz is not None:
        return _zoned_values(column)
    if pa.types.is_timestamp(column.type) and column.type.unit == "us":
        return _with_infinities(
            column,
            pa.int64(),
            _TIMESTAMP_INFINITY,
            lambda sign: infinite_timestamp(sign, aware=False),
        )
    mapped = _nested_reader(column.type)
    values = column.to_pylist()
    return values if mapped is None else [None if v is None else mapped(v) for v in values]


def _is_list(t: pa.DataType) -> bool:
    return pa.types.is_list(t) or pa.types.is_large_list(t) or pa.types.is_fixed_size_list(t)


def _ir_interval(v: Any) -> Any:  # noqa: ANN401 — pyarrow.MonthDayNano
    return interval_value(v.months, v.days, v.nanoseconds // 1000)


def _nested_reader(t: pa.DataType) -> Callable[[Any], Any] | None:
    """What makes of ``to_pylist``'s value of ``t`` the one a row holds: each map (which it gives as
    pairs) a dict, each interval the IR interval, each timestamp in a zone in the one its type
    names (:func:`_zone`); None when ``t`` holds none of them."""
    if pa.types.is_interval(t):
        return _ir_interval
    if pa.types.is_timestamp(t) and t.tz is not None:
        zone = _zone(t.tz)
        return lambda v: v.astimezone(zone)
    if pa.types.is_union(t):
        # ClickHouse's value of a type that cannot be Nullable (an array, a map) or NULL is its
        # Variant of that type and NULL: a value of the type it holds (arrow_type_name).
        held = [f.type for f in t if not pa.types.is_null(f.type)]
        return _nested_reader(held[0]) if len(held) == 1 else None
    if pa.types.is_dictionary(t):
        return _nested_reader(t.value_type)
    if _is_list(t):
        item = _nested_reader(t.value_type)
        return None if item is None else lambda v: [None if x is None else item(x) for x in v]
    if pa.types.is_struct(t):
        # By name, as to_pylist's dict holds a struct: a repeated name is its last field.
        fields = {f.name: read for f in t if (read := _nested_reader(f.type)) is not None}
        return (
            (
                lambda v: {
                    n: fields[n](x) if n in fields and x is not None else x for n, x in v.items()
                }
            )
            if fields
            else None
        )
    if pa.types.is_map(t):
        key, value = _nested_reader(t.key_type), _nested_reader(t.item_type)
        return lambda v: {
            map_key(k if key is None else key(k)): x if value is None or x is None else value(x)
            for k, x in v
        }
    return None


class StructKey(dict):
    """A struct a map is keyed by, as a row holds it: a dict, which a dict can be keyed by. Its
    values are map keys too (:func:`map_key`), so it hashes; nothing changes it once made."""

    def __hash__(self) -> int:  # type: ignore[override]
        return hash(frozenset(self.items()))


def map_key(key: Any) -> Any:  # noqa: ANN401 — any value a map is keyed by
    """``key`` as a dict holds it: a list (or an ARRAY's tuple) a tuple, a struct or map a
    :class:`StructKey`, at any depth; any other value as it is. The encoders write each as they
    write the list or struct it was, so a map's key has one form from Arrow and from rows."""
    if isinstance(key, (list, tuple)):
        return tuple(map_key(k) for k in key)
    if isinstance(key, dict):
        return StructKey({n: map_key(k) for n, k in key.items()})
    return key


def _with_float_members(t: pa.DataType, leaf: pa.DataType) -> pa.DataType:
    """``t`` with each REAL it nests, at any depth, as ``leaf``; a REAL that is ``t`` itself is
    kept."""

    def field(f: pa.Field) -> pa.Field:
        if pa.types.is_float32(f.type):
            return f.with_type(leaf)
        return f.with_type(_with_float_members(f.type, leaf))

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
    return t


def reals_as_written(column: pa.Array | pa.ChunkedArray) -> pa.Array | pa.ChunkedArray:
    """``column`` with each REAL a list, struct or map holds the double its shortest text names
    (0.1, not 0.10000000149011612), as PostgreSQL's JSON writes a REAL and as the encoders write
    one read from Arrow; a column that holds none is returned as it is. A top-level REAL keeps
    its value: its column's type says what it is."""
    written = _with_float_members(column.type, pa.string())
    if written == column.type:
        return column
    return column.cast(written).cast(_with_float_members(column.type, pa.float64()))


def _holds_dates(t: pa.DataType) -> bool:
    """Whether ``t`` is a date or timestamp, or a list, struct or map with one at any depth."""
    if _is_list(t):
        return _holds_dates(t.value_type)
    if pa.types.is_map(t):
        return _holds_dates(t.key_type) or _holds_dates(t.item_type)
    if pa.types.is_struct(t):
        return any(_holds_dates(f.type) for f in t)
    return pa.types.is_date(t) or pa.types.is_timestamp(t)


def _past_calendar(column: pa.Array | pa.ChunkedArray) -> list[Any]:
    """The values of a column holding a date or timestamp Python's calendar does not: that one as
    PostgreSQL's text, each other as :func:`column_values` reads it, a nested column's parts each
    by it."""
    if isinstance(column, pa.ChunkedArray):
        return [v for chunk in column.chunks for v in _past_calendar(chunk)]
    t = column.type
    if pa.types.is_map(t):
        # A map is stored as a list of its entries, each a key and a value.
        entry = pa.struct([t.key_field, t.item_field])
        maps = _past_calendar(column.cast(pa.list_(entry)))
        return [
            None if m is None else {map_key(k): x for k, x in (e.values() for e in m)} for m in maps
        ]
    if _is_list(t):
        import pyarrow.compute as pc

        # flatten: the elements of the lists that are not NULL, one after another.
        items = iter(column_values(column.flatten()))
        lengths = pc.call_function("list_value_length", [column]).to_pylist()
        return [None if n is None else list(islice(items, n)) for n in lengths]
    if pa.types.is_struct(t):
        names = [f.name for f in t]
        fields = [column_values(f) for f in column.flatten()]
        return [
            dict(zip(names, row, strict=True)) if valid else None
            for valid, *row in zip(column.is_valid().to_pylist(), *fields, strict=True)
        ]
    if pa.types.is_date(t):
        per_day = 1 if pa.types.is_date32(t) else 86_400_000
        stored = column.cast(pa.int32() if per_day == 1 else pa.int64()).to_pylist()
        return [None if v is None else _date_of(v, per_day) for v in stored]
    zone = None if t.tz is None else _zone(t.tz)
    if t.unit == "ns":
        column = _floor_to_micros(column)
    micros = {"s": 1_000_000, "ms": 1_000, "us": 1, "ns": 1}[t.unit]
    stored = column.cast(pa.int64()).to_pylist()
    return [None if v is None else _timestamp_of(v, micros, zone) for v in stored]


# The calendar repeats every 400 years, so a date of any year is read in the cycle from 2000.
_CYCLE = date(2000, 1, 1)
_CYCLE_DAYS = 146_097


def _date_of(stored: int, per_day: int) -> date | str:
    if per_day == 1 and abs(stored) == _DATE_INFINITY:
        return infinite_date(1 if stored > 0 else -1)
    days = stored // per_day - (_CYCLE - _EPOCH_DATE).days
    cycles, within = divmod(days, _CYCLE_DAYS)
    at = _CYCLE + timedelta(days=within)
    year = at.year + 400 * cycles
    if date.min.year <= year <= date.max.year:
        return at.replace(year=year)
    shown, era = _shown_year(year)
    return calendar_text(f"{shown}-{at.month:02d}-{at.day:02d}{era}")


def _timestamp_of(stored: int, micros: int, zone: tzinfo | None) -> datetime | str:
    """The timestamp ``stored`` units of ``micros`` microseconds from the epoch, in ``zone``."""
    if abs(stored) == _TIMESTAMP_INFINITY:
        return infinite_timestamp(1 if stored > 0 else -1, aware=zone is not None)
    days, within = divmod(stored * micros, 86_400_000_000)
    cycles, day = divmod(days - (_CYCLE - _EPOCH_DATE).days, _CYCLE_DAYS)
    at = datetime.combine(_CYCLE, time()) + timedelta(days=day, microseconds=within)
    year = at.year + 400 * cycles
    if date.min.year < year < date.max.year:
        at = at.replace(year=year)
        return at if zone is None else zone.fromutc(at.replace(tzinfo=zone))
    # At the calendar's ends and past them a zone's rule no longer changes: it is read in a year
    # of the same calendar Python holds, before any zone's first change or after its last.
    stand_in = at.year - _CYCLE.year + (400 if year <= date.min.year else 2400)
    at = at.replace(year=stand_in)
    if zone is not None:
        at = zone.fromutc(at.replace(tzinfo=zone))
    year += at.year - stand_in
    if date.min.year <= year <= date.max.year:
        return at.replace(year=year)
    shown, era = _shown_year(year)
    offset = at.utcoffset()
    said = "" if offset is None else _offset_text(offset)
    clock = _clock_text(at.time())
    return calendar_text(f"{shown}-{at.month:02d}-{at.day:02d} {clock}{said}{era}")


def _shown_year(year: int) -> tuple[str, str]:
    """An astronomical year (1 BC is 0) as PostgreSQL writes it: its digits and its era."""
    return (f"{year:04d}", "") if year > 0 else (f"{1 - year:04d}", " BC")


# Arrow writes a fixed offset as its zone like this; any other zone is an IANA name.
_FIXED_OFFSET = re.compile(r"(?P<sign>[+-])(?P<hours>\d\d):(?P<minutes>\d\d)")


def _zone(name: str) -> tzinfo:
    """The zone an Arrow timestamp column names, as PostgreSQL reads it: a fixed offset, else the
    IANA zone by zoneinfo. ``UTC``, the zone DuckDB's session writes, is the offset zero (the same
    UTC as ``+00:00``), not a region: openCypher writes it ``Z`` and names no region. pyarrow's own
    to_pylist takes it for the region (since 25.0.0; for pytz's UTC before), so a value of its is
    brought to this zone wherever a column holds one.
    An unknown name raises (ZoneInfoNotFoundError)."""
    if name == "UTC":
        return timezone.utc
    fixed = _FIXED_OFFSET.fullmatch(name)
    if fixed is None:
        return ZoneInfo(name)
    east = timedelta(hours=int(fixed["hours"]), minutes=int(fixed["minutes"]))
    return timezone(-east if fixed["sign"] == "-" else east)


def _floor_to_micros(column: pa.Array | pa.ChunkedArray) -> pa.Array | pa.ChunkedArray:
    """A nanosecond timestamp column as microseconds in UTC, each floored, as PostgreSQL holds an
    instant to the microsecond. Arrow's cast and division truncate toward zero."""
    import pyarrow.compute as pc

    nanos = column.cast(pa.int64())
    micros = pc.call_function("divide", [nanos, pa.scalar(1000, pa.int64())])
    over = pc.call_function(
        "greater", [pc.call_function("multiply", [micros, pa.scalar(1000, pa.int64())]), nanos]
    )
    micros = pc.call_function("subtract", [micros, over.cast(pa.int64())])
    return micros.cast(pa.timestamp("us"))


def _zoned_values(column: pa.Array | pa.ChunkedArray) -> list[Any]:
    """A timestamp column in a zone: each value the instant it holds, in that zone by zoneinfo (or
    its fixed offset: ``_zone``). A nanosecond value is floored to the microsecond
    and never passes through pandas, whose range ends in 1677 and 2262; an infinite microsecond
    value is the IR infinity, in UTC."""
    zone = _zone(column.type.tz)
    unit = column.type.unit
    utc = _floor_to_micros(column) if unit == "ns" else column.cast(pa.timestamp(unit))
    values = (
        _with_infinities(
            utc, pa.int64(), _TIMESTAMP_INFINITY, lambda sign: infinite_timestamp(sign, aware=True)
        )
        if unit == "us"
        else utc.to_pylist()
    )
    return [
        v if v is None or infinity_of(v) else zone.fromutc(v.replace(tzinfo=zone)) for v in values
    ]


def _with_infinities(
    column: pa.Array | pa.ChunkedArray, storage: pa.DataType, end: int, infinite: Any
) -> list[Any]:
    import pyarrow.compute as pc

    # call_function: the comparison and selection kernels are generated at import, so a type
    # checker sees no pc.equal or pc.if_else (as scheduler/jobs.py reads them).
    raw = column.cast(storage)
    positive = pc.fill_null(pc.call_function("equal", [raw, pa.scalar(end, storage)]), False)
    negative = pc.fill_null(pc.call_function("equal", [raw, pa.scalar(-end, storage)]), False)
    infinite_at = pc.call_function("or", [positive, negative])
    if not pc.call_function("any", [infinite_at]).as_py():
        return column.to_pylist()
    finite = pc.call_function("if_else", [infinite_at, pa.scalar(None, column.type), column])
    return [
        infinite(1) if up else infinite(-1) if down else value
        for value, up, down in zip(
            finite.to_pylist(), positive.to_pylist(), negative.to_pylist(), strict=True
        )
    ]


def rows_to_batch(
    rows: list[dict],
    columns: list[tuple[str, str]],
    schema: pa.Schema,
    *,
    decimal: DecimalOf | None = None,
) -> pa.RecordBatch:
    """One record batch of ``rows`` (dicts keyed by column name) typed by ``schema``. A column a
    row does not carry is NULL in it."""
    arrays = [
        pa.array(
            [arrow_value(r.get(name), ir, decimal=decimal, column=name) for r in rows],
            type=schema.field(i).type,
        )
        for i, (name, ir) in enumerate(columns)
    ]
    return pa.RecordBatch.from_arrays(arrays, schema=schema)


_EPOCH_DATE = date(1970, 1, 1)
_EPOCH = datetime(1970, 1, 1)
_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=timezone.utc)
_JSON_TYPES = frozenset({"JSON", "JSONB"})


def row_batch(  # REQ-2194
    rows: Sequence[Any], names: Sequence[str], declared: Sequence[str | None] | None = None
) -> pa.RecordBatch:
    """Rows, as one Arrow record batch. No encoder reads a row result through this (REQ-2195:
    each encoder takes a row result's rows as they are, docs/arch/fetch-paths.md); it is what a
    row result's Arrow would be, for a reader that needs Arrow of rows it holds.

    Each column holds its values as :func:`column_values` reads them back: the same Python value,
    of the same type (a Decimal with its own exponent, an aware datetime with its own offset), so
    what the encoder writes of the cell is what it writes of the value. Where Arrow cannot hold a
    column's values as they are, it holds what PostgreSQL writes of them (``declared``, the
    engine's type name for the column, says which type that is): a numeric of mixed scales or
    NaN as numeric_out's text (as a money or a float the numeric it is, at its widest scale), a
    time with a zone of differing offsets as timetz_out's text, an address as inet_out's or
    cidr_out's, a JSON document of varying keys as its JSON text, anything else as its str().
    Aware datetimes of differing offsets are held as instants in UTC."""
    width = len(names)
    types = list(declared) if declared else [None] * width
    arrays = [_column([row[i] for row in rows], types[i]) for i in range(width)]
    return pa.RecordBatch.from_arrays(arrays, names=list(names))


_FLOAT_TYPES = frozenset({"DOUBLE", "DOUBLE PRECISION", "FLOAT", "FLOAT4", "FLOAT8", "REAL"})
_ADDRESSES = (
    ipaddress.IPv4Address,
    ipaddress.IPv6Address,
    ipaddress.IPv4Interface,
    ipaddress.IPv6Interface,
    ipaddress.IPv4Network,
    ipaddress.IPv6Network,
)


def _declared(declared: str | None) -> str:
    return "" if declared is None else str(declared).strip().upper()


def _column(values: list[Any], declared: str | None) -> pa.Array:
    values = [
        bytes(v)
        if isinstance(v, (memoryview, bytearray))
        else _by_zoneinfo(v)
        if isinstance(v, datetime)
        else v
        for v in values
    ]
    present = [v for v in values if v is not None]
    if not present:
        return pa.nulls(len(values))
    if any(getattr(v, "pg_infinity", 0) for v in present):
        held = _with_sentinels(values, present)
        if held is not None:
            return held
    if any(isinstance(v, relativedelta) for v in present):
        held = _intervals(values)
        if held is not None:
            return held
    if all(isinstance(v, time) and v.tzinfo is not None for v in present):
        held = _clocks(values)
        if held is not None:
            return held
    if all(isinstance(v, Decimal) for v in present):
        held = _decimals(values, present, _declared(declared))
        if held is not None:
            return held
    array = _inferred(values)
    if array is not None and _read_same(array, values):
        return array
    if all(isinstance(v, datetime) and v.tzinfo is not None for v in present):
        array = _instants(values)
        if array is not None:
            return array
    kind = _declared(declared)
    texts = [None if v is None else _text(v, kind) for v in values]
    return _inferred(texts) or pa.array([None if v is None else str(v) for v in values])


def _by_zoneinfo(value: datetime) -> datetime:
    """A datetime in a pytz zone (DuckDB's rows) as the same instant in that
    zone by zoneinfo (``_zone``), whose rules PostgreSQL's agree with; pytz has no daylight time
    after 2037, no transitions before 1901 and offsets rounded to the minute. Any other value is
    itself."""
    name = getattr(value.tzinfo, "zone", None)
    if not isinstance(name, str) or getattr(value, "pg_infinity", 0):
        return value
    return value.astimezone(_zone(name))


def _inferred(values: list[Any]) -> pa.Array | None:
    try:
        return pa.array(values)
    except (
        pa.ArrowInvalid,
        pa.ArrowTypeError,
        pa.ArrowNotImplementedError,
        OverflowError,
        TypeError,
        ValueError,
    ):
        return None


def _decimals(values: list[Any], present: list[Decimal], kind: str) -> pa.Array | None:
    """A numeric column: exact at the one scale its values share; else, for a money or a float,
    exact at its widest scale; else numeric_out's text of each."""
    finite = all(v.is_finite() for v in present)
    exponents = {v.as_tuple().exponent for v in present} if finite else set()
    if finite and (len(exponents) == 1 or kind == "MONEY" or kind in _FLOAT_TYPES):
        scale = max(0, -min(int(e) for e in exponents))
        if kind in _FLOAT_TYPES:
            return pa.array([None if v is None else float(v) for v in values], pa.float64())
        if len(exponents) == 1 and min(int(e) for e in exponents) <= 0:
            held = values
        else:
            # Mixed scales, or a positive exponent (1E+3): each value at the one scale, exact
            # (1000, as numeric_out writes it).
            quantum = Decimal(1).scaleb(-scale)
            with localcontext() as wide:
                wide.prec = 1000  # quantize refuses a result past the context's 28 digits
                held = [None if v is None else v.quantize(quantum) for v in values]
        # J518 (J502b): a coefficient with a positive exponent (4E+38) has that many more
        # integer digits, as numeric_out writes it; past decimal256 it is numeric_out's text
        digits = max(
            len(v.as_tuple().digits) + max(0, int(v.as_tuple().exponent))
            for v in held
            if v is not None
        )
        precision = max(digits, scale, 1)
        if precision <= 76:
            kind_of = pa.decimal128 if precision <= 38 else pa.decimal256
            return pa.array(held, kind_of(max(precision, scale), scale))
    return pa.array([None if v is None else _numeric_text(v) for v in values], pa.string())


def _numeric_text(value: Decimal) -> str:
    """numeric_out: the plain digits, NaN and the infinities by name, no negative zero."""
    if value.is_nan():
        return "NaN"
    if value.is_infinite():
        return "Infinity" if value > 0 else "-Infinity"
    return format(value.copy_abs() if value.is_zero() else value, "f")


def _clocks(values: list[Any]) -> pa.Array | None:
    """A timetz column of one offset, as Arrow times of day on 1970-01-01 in that offset."""
    offsets = {v.utcoffset() for v in values if v is not None}
    if len(offsets) != 1:
        return None
    (offset,) = offsets
    if offset is None or offset.seconds % 60 or offset.microseconds:
        return None
    zone = timezone(offset)
    stamps = [
        None if v is None else datetime.combine(_EPOCH_DATE, v.replace(tzinfo=None), tzinfo=zone)
        for v in values
    ]
    try:
        return pa.array(stamps)
    except (pa.ArrowInvalid, pa.ArrowTypeError):
        return None


def _offset_text(offset: timedelta) -> str:
    """The offset as PostgreSQL writes it: +HH, then :MM and :SS only where not zero."""
    seconds = int(offset.total_seconds())
    sign = "-" if seconds < 0 else "+"
    hours, rest = divmod(abs(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    text = f"{sign}{hours:02d}"
    if minutes or secs:
        text += f":{minutes:02d}"
    if secs:
        text += f":{secs:02d}"
    return text


def _clock_text(value: time | datetime) -> str:
    """time_out or timestamp_out of a naive value: a fraction without its trailing zeros."""
    clock = value.isoformat(" ") if isinstance(value, datetime) else value.isoformat()
    return clock.rstrip("0") if value.microsecond else clock


def _timetz_text(value: time) -> str:
    """timetz_out: a fraction without its trailing zeros, then the offset."""
    clock = _clock_text(value.replace(tzinfo=None))
    offset = value.utcoffset()
    return clock if offset is None else clock + _offset_text(offset)


def _pg_address(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str:
    """inet_net_ntop: an IPv6 address whose first 80 bits are zero and next 16 zero or ffff (its
    longest run of zero words, at its start, six long or five then ffff) ends in dotted quad."""
    if ip.version == 4:
        return str(ip)
    words = [int.from_bytes(ip.packed[k : k + 2], "big") for k in range(0, 16, 2)]
    best_base, best_len, cur_base, cur_len = -1, 0, -1, 0
    for k, word in enumerate([*words, 1]):
        if word == 0 and k < 8:
            cur_base, cur_len = (k, 1) if cur_base == -1 else (cur_base, cur_len + 1)
            continue
        if cur_base != -1 and (best_base == -1 or cur_len > best_len):
            best_base, best_len = cur_base, cur_len
        cur_base, cur_len = -1, 0
    if best_base != 0 or not (best_len == 6 or (best_len == 5 and words[5] == 0xFFFF)):
        return str(ip)
    head = "::" if best_len == 6 else "::ffff:"
    return head + str(ipaddress.IPv4Address(ip.packed[12:]))


def _address_text(value: Any, kind: str) -> str:
    """inet_out (an address with its whole prefix written without it) or cidr_out."""
    if isinstance(value, (ipaddress.IPv4Network, ipaddress.IPv6Network)):
        ip, prefix = value.network_address, value.prefixlen
    elif isinstance(value, (ipaddress.IPv4Interface, ipaddress.IPv6Interface)):
        ip, prefix = value.ip, value.network.prefixlen
    else:
        ip, prefix = value, value.max_prefixlen
    if kind != "CIDR" and prefix == ip.max_prefixlen:
        return _pg_address(ip)
    return f"{_pg_address(ip)}/{prefix}"


def _text(value: Any, kind: str) -> Any:
    """What PostgreSQL writes of a value Arrow cannot hold as it is (a list: each element's)."""
    if isinstance(value, str):
        return value
    if kind in _JSON_TYPES:
        return json.dumps(value)
    if isinstance(value, list):
        return [None if v is None else _text(v, "") for v in value]
    if isinstance(value, Decimal):
        return _numeric_text(value)
    sign = infinity_of(value)
    if sign:
        return "infinity" if sign > 0 else "-infinity"
    if isinstance(value, time) and value.tzinfo is not None:
        return _timetz_text(value)
    if isinstance(value, (time, datetime)) and value.tzinfo is None:
        return _clock_text(value)
    if isinstance(value, _ADDRESSES):
        return _address_text(value, kind)
    return str(value)


def text_of(value: Any, declared: str | None) -> Any:  # REQ-2195
    """What PostgreSQL writes of a row result's cell that no encoder reads by its type (a range,
    a point, an address, a time with a zone), ``declared`` the engine's type name of its column:
    the encoders read a row result's cells as they are and take this text of any other."""
    return _text(value, _declared(declared))


def _instants(values: list[Any]) -> pa.Array | None:
    try:
        return pa.array(
            [None if v is None else v.astimezone(timezone.utc) for v in values],
            pa.timestamp("us", tz="UTC"),
        )
    except (pa.ArrowInvalid, pa.ArrowTypeError, OverflowError):
        return None


def _with_sentinels(values: list[Any], present: list[Any]) -> pa.Array | None:
    """A date or timestamp column holding PostgreSQL's infinities, as the sentinels
    :func:`column_values` reads back as them."""
    if all(isinstance(v, datetime) for v in present):
        aware = {v.tzinfo is not None for v in present}
        if len(aware) != 1:
            return None
        zoned = aware.pop()
        epoch = _EPOCH_UTC if zoned else _EPOCH

        def micros(v: datetime) -> int:
            sign = getattr(v, "pg_infinity", 0)
            if sign:
                return sign * _TIMESTAMP_INFINITY
            delta = v - epoch
            return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds

        raw = pa.array([None if v is None else micros(v) for v in values], pa.int64())
        return raw.cast(pa.timestamp("us", tz="UTC" if zoned else None))
    if all(isinstance(v, date) and not isinstance(v, datetime) for v in present):

        def days(v: date) -> int:
            sign = getattr(v, "pg_infinity", 0)
            return sign * _DATE_INFINITY if sign else (v - _EPOCH_DATE).days

        return pa.array([None if v is None else days(v) for v in values], pa.int32()).cast(
            pa.date32()
        )
    return None


def _intervals(values: list[Any]) -> pa.Array | None:
    """An interval column some of whose values have months, as Arrow's month-day-nano."""
    if not all(v is None or isinstance(v, (timedelta, relativedelta)) for v in values):
        return None
    parts = [None if v is None else interval_parts(v) for v in values]
    array = pa.array(
        [None if p is None else (p[0], p[1], p[2] * 1000) for p in parts],
        pa.month_day_nano_interval(),
    )
    return array if _same_values(column_values(array), values) else None


def _read_same(column: pa.Array, values: list[Any]) -> bool:
    try:
        return _same_values(column_values(column), values)
    except UnicodeDecodeError:  # Arrow took bytes beside text for text of their own
        return False


def reads_back(column: pa.Array, values: list[Any]) -> bool:
    """Whether ``column``, :func:`row_batch`'s of ``values``, is read back by
    :func:`column_values` as the values themselves, a tuple as a tuple. One that is not holds
    PostgreSQL's text of them, or their Arrow in another type's."""
    t = column.type
    if pa.types.is_null(t) or pa.types.is_boolean(t) or pa.types.is_integer(t):
        return True  # only ever Arrow's own reading of them, compared as it was built
    if pa.types.is_nested(t) and any(_holds_tuple(v) for v in values):
        return False
    return _read_same(column, values)


def _holds_tuple(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_holds_tuple(v) for v in value.values())
    return isinstance(value, tuple) or (isinstance(value, list) and any(map(_holds_tuple, value)))


def _same_values(back: list[Any], values: list[Any]) -> bool:
    return len(back) == len(values) and all(_same(b, v) for b, v in zip(back, values, strict=True))


def _same(back: Any, value: Any) -> bool:
    """Whether ``back`` is ``value`` to every writer of it: equal, of the same type, a Decimal
    with the same digits and exponent, a datetime or time at the same offset, a float of the same
    bits."""
    if value is None or back is None:
        return value is None and back is None
    if isinstance(value, tuple) and isinstance(back, list):
        # Arrow holds a tuple (a point's coordinates, a record) as a list: its writers take either.
        return len(back) == len(value) and all(
            _same(b, v) for b, v in zip(back, value, strict=True)
        )
    if type(back) is not type(value):
        return False
    if isinstance(value, Decimal):
        # numeric has no negative zero: -0.00 is 0.00 to PostgreSQL
        b, v = back.as_tuple(), value.as_tuple()
        return (b.digits, b.exponent) == (v.digits, v.exponent) and (
            back.is_zero() or b.sign == v.sign
        )
    if isinstance(value, float):
        return (back != back and value != value) or (
            back == value and math.copysign(1.0, back) == math.copysign(1.0, value)
        )
    if isinstance(value, (datetime, time)):
        return back == value and back.utcoffset() == value.utcoffset()
    if isinstance(value, (list, tuple)):
        return len(back) == len(value) and all(
            _same(b, v) for b, v in zip(back, value, strict=True)
        )
    if isinstance(value, dict):
        return list(back) == list(value) and all(_same(back[k], value[k]) for k in value)
    return bool(back == value)
