# Copyright (c) 2026 Kenneth Stott
# Canary: 0e8f2750-fb5a-4327-9ec1-3f69ac1e67fd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The JSON surfaces' Python path as it was before the Rust encoders replaced it (J504w, REQ-2194),
frozen here as the differential's reference: ``serialize_rows`` / ``serialize_aggregate``
(executor/serialize.py), JSON:API's ``rows_to_jsonapi``, ``_extract_included``,
``rename_row_keys`` and ``build_pagination_links``, OData's ``expand.write`` and ``edm_value``.

The reference is the old path *corrected* where the wiring fixed a defect (each correction is
marked ``CORRECTED (n)`` with the defect's number in rust/encoders/json/RESULTS.md):

- (1) to-one objects compared for truncation are one when they are the same typed value (``_key``), not when Python's ``==`` or ``json.dumps(default=str)`` finds
  them equal;
- (2) a zoned timestamp is read as zoneinfo and PostgreSQL read it (tzdata, J498), not by pytz;
- (3) a nanosecond timestamp or duration is the instant floored to the microsecond (no pandas
  ``NaT``, no int64 bound on the local time);
- (4) a JSON:API group whose every key is NULL has that key, each field null;
- (5) an include named twice is the one include;
- (6) a JSON:API id is the text of the value as the answer writes it, and a column named ``id``
  is an attribute unless the id is that column;
- (7) a truncated to-one path is reported (JSON:API's ``meta.warnings``; GraphQL's and REST's
  warnings), the object compared as the row built it;
- (9) OData's Edm.Date, Edm.TimeOfDay and Edm.Boolean are typed: a value that is none raises, and
  an infinite date or timestamp is ``"infinity"`` / ``"-infinity"``;
- (10) a float's NaN and infinities, at any depth, are the strings PostgreSQL's float8out writes of
  them (``"NaN"``, ``"Infinity"``, ``"-Infinity"``), not null (REQ-1908, REQ-2171);
- (11) a finite float, at any depth, is its standard JSON number (REQ-2171, REQ-1908, amended
  2026-12-11): the shortest digits that read back as the same number at its width, a real (Arrow
  float32 or float16, OData's Edm.Single) at float32's, laid out as JSON.stringify lays them out,
  not orjson's spelling nor PostgreSQL's float4out/float8out: ``1``, ``-0``, ``1000000000000000``,
  ``1e+21``, a real 16777216 ``16777216``, a real 0.1 ``0.1``; ``str()`` of a real is that of the
  float its text reads as;
- (12) a row, and a list's element, is never one with another for holding the same values: a root
  and an element are their rows, told apart by the row numbers the statement carries (REQ-2405);
- (13) a JSON:API resource's key column is an attribute even when a relationship is named after it
  (``order_id`` and ``order``), beside the link it writes (REQ-1929);
- (14) a JSON:API link is read from the relationship's join column, not from a column named
  ``<relationship>_id``, and a join column ``fields[<type>]`` names is an attribute beside it
  (REQ-1929);
- (15) a date or timestamp of any year is written, not refused, and PostgreSQL's infinities are
  read at any depth: a BC one and one past year 9999 as PostgreSQL's JSON writes it
  (``0044-03-15 BC``, ``10000-01-01T00:00:00``), OData's in the years its ABNF has (``-0043``,
  ``10000``); a timestamptz is written in UTC (REQ-1908, REQ-2171, amended 2026-12-12), but by
  OData.
"""

from __future__ import annotations

import base64
import functools
import json
import math
from collections.abc import Mapping
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from importlib import resources
from typing import Any
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

import numpy as np
import orjson
import pyarrow as pa
import pyarrow.compute as pc

from provisa.api.json_response import Fragment
from provisa.compiler.sql_types import ColumnRef
from provisa.core.ir_arrow import column_values as product_column_values
from provisa.core.ir_types import infinite_date, infinite_timestamp, infinity_of
from provisa.executor.serialize import JsonNumber, json_float_text, to_one_truncated
from provisa.executor.serialize import column_value as _product_column_value
from tests.unit.json_encoder.python_writer import dumps

# ------------------------------------------------------------------ reading Arrow


def _has(t: pa.DataType, test: Any) -> bool:  # noqa: ANN401
    if test(t):
        return True
    if pa.types.is_struct(t):
        return any(_has(t.field(i).type, test) for i in range(t.num_fields))
    if pa.types.is_map(t):
        return _has(t.key_type, test) or _has(t.item_type, test)
    if pa.types.is_list(t) or pa.types.is_large_list(t) or pa.types.is_fixed_size_list(t):
        return _has(t.value_type, test)
    if pa.types.is_list_view(t) or pa.types.is_large_list_view(t):
        return _has(t.value_type, test)
    if pa.types.is_dictionary(t):
        return _has(t.value_type, test)
    return False


def _is_ns(t: pa.DataType) -> bool:
    return (pa.types.is_timestamp(t) or pa.types.is_duration(t)) and t.unit == "ns"


def _floor_us(a: pa.Array) -> pa.Array:
    """A nanosecond timestamp or duration array as microseconds, each floored."""
    raw = a.cast(pa.int64())
    q = pc.call_function("divide", [raw, pa.scalar(1000, pa.int64())])
    over = pc.call_function(
        "greater", [pc.call_function("multiply", [q, pa.scalar(1000, pa.int64())]), raw]
    )
    q = pc.call_function("subtract", [q, over.cast(pa.int64())])
    unit = pa.timestamp("us", a.type.tz) if pa.types.is_timestamp(a.type) else pa.duration("us")
    return q.cast(unit)


def _floored(a: pa.Array) -> pa.Array:
    """CORRECTED (3): ``a`` with every nanosecond value at any depth floored to the microsecond."""
    t = a.type
    if not _has(t, _is_ns):
        return a
    if _is_ns(t):
        return _floor_us(a)
    nulls = a.is_null() if a.null_count else None
    if pa.types.is_list(t) or pa.types.is_large_list(t):
        first = a.offsets[0].as_py()
        flat = a.values.slice(first, a.offsets[-1].as_py() - first)
        offsets = pc.call_function("subtract", [a.offsets, a.offsets[0]])
        cls = pa.ListArray if pa.types.is_list(t) else pa.LargeListArray
        return cls.from_arrays(offsets, _floored(flat), mask=nulls)
    if pa.types.is_fixed_size_list(t):
        flat = a.values.slice(a.offset * t.list_size, len(a) * t.list_size)
        return pa.FixedSizeListArray.from_arrays(_floored(flat), t.list_size, mask=nulls)
    if pa.types.is_struct(t):
        kids = [_floored(a.field(i)) for i in range(t.num_fields)]
        return pa.StructArray.from_arrays(
            kids, fields=[t.field(i).with_type(k.type) for i, k in enumerate(kids)], mask=nulls
        )
    if pa.types.is_map(t):
        first = a.offsets[0].as_py()
        n = a.offsets[-1].as_py() - first
        offsets = pc.call_function("subtract", [a.offsets, a.offsets[0]])
        return pa.MapArray.from_arrays(
            offsets,
            _floored(a.keys.slice(first, n)),
            _floored(a.items.slice(first, n)),
            mask=nulls,
        )
    if pa.types.is_dictionary(t):
        return pa.DictionaryArray.from_arrays(a.indices, _floored(a.dictionary))
    raise TypeError(f"the oracle floors no nanosecond value inside {t}")


@functools.cache
def tzdata_zone(name: str) -> ZoneInfo:
    """The IANA zone as the pinned ``tzdata`` release has it (the release the encoders' chrono-tz
    tables are built from, rust/pgwire/RESULTS.md), not the host's /usr/share/zoneinfo."""
    with resources.files("tzdata.zoneinfo").joinpath(name).open("rb") as f:
        return ZoneInfo.from_file(f, key=name)


def _zone(name: str) -> Any:  # noqa: ANN401 — a tzinfo
    """CORRECTED (2): ir_arrow._zone (J498): ``UTC`` and ``+HH:MM`` fixed, else the IANA zone."""
    if name == "UTC":
        return timezone.utc
    if len(name) == 6 and name[0] in "+-" and name[3] == ":":
        east = timedelta(hours=int(name[1:3]), minutes=int(name[4:6]))
        return timezone(-east if name[0] == "-" else east)
    return tzdata_zone(name)


_EPOCH = datetime(1970, 1, 1)
_EPOCH_ORDINAL = date(1970, 1, 1).toordinal()
_DAY_US = 86_400_000_000
#: The Gregorian calendar repeats every 400 years, a whole number of weeks.
_CYCLE_DAYS = 146_097
_CYCLE_US = _CYCLE_DAYS * _DAY_US
_YEAR_2_US = (date(2, 1, 1).toordinal() - _EPOCH_ORDINAL) * _DAY_US
_YEAR_9999_US = (date(9999, 1, 1).toordinal() - _EPOCH_ORDINAL) * _DAY_US
_UNIT_US = {"s": 1_000_000, "ms": 1_000, "us": 1}


class Past:
    """CORRECTED (15): a date (``us`` None) or timestamp Python's calendar cannot hold, BC or past
    year 9999: the days from 1970-01-01 and the time of day of its wall clock, and its zone, which
    is its offset when Python's calendar cannot hold the wall clock: PostgreSQL's text of one, what
    a row holds (ir_types.CalendarText), names no zone."""

    def __init__(self, days: int, us: int | None, offset: timedelta | None, tz: Any) -> None:  # noqa: ANN401
        if offset is not None and not 1 <= days + _EPOCH_ORDINAL <= date.max.toordinal():
            tz = timezone(offset)
        self.days, self.us, self.offset, self.tz = days, us, offset, tz

    @staticmethod
    def _ymd(days: int) -> tuple[int, int, int]:
        """Year (astronomical: 1 BC is 0), month and day."""
        cycles, within = divmod(days + _EPOCH_ORDINAL - 1, _CYCLE_DAYS)
        day = date.fromordinal(within + 1)
        return day.year + 400 * cycles, day.month, day.day

    @staticmethod
    def _clock(us: int) -> time:
        return (_EPOCH + timedelta(microseconds=us)).time()

    def date_text(self) -> str:
        """OData's Edm.Date: an astronomical year, signed before year 0 only."""
        year, month, day = self._ymd(self.days)
        return f"{'-' if year < 0 else ''}{abs(year):04d}-{month:02d}-{day:02d}"

    def iso(self, sep: str) -> str:
        if self.us is None:
            return self.date_text()
        text = self.date_text() + sep + self._clock(self.us).isoformat()
        if self.offset is None:
            return text
        return text + datetime(2000, 1, 1, tzinfo=timezone(self.offset)).isoformat()[19:]

    def json(self) -> str:
        """The text PostgreSQL's JSON writes of it, a timestamptz in UTC."""
        days, us = self.days, self.us
        if us is not None and self.offset is not None:
            days, us = divmod(
                days * _DAY_US + us - self.offset // timedelta(microseconds=1), _DAY_US
            )
        year, month, day = self._ymd(days)
        text = f"{year if year > 0 else 1 - year:04d}-{month:02d}-{day:02d}"
        if us is not None:
            clock = self._clock(us).isoformat()
            text += "T" + (clock.rstrip("0") if "." in clock else clock)
        if self.offset is not None:
            text += "+00:00"
        return text if year > 0 else f"{text} BC"

    def __str__(self) -> str:
        return self.iso(" ")

    def __repr__(self) -> str:
        parts = list(self._ymd(self.days))
        if self.us is None:
            return f"datetime.date({', '.join(map(str, parts))})"
        clock = self._clock(self.us)
        parts += [clock.hour, clock.minute]
        if clock.second or clock.microsecond:
            parts.append(clock.second)
        if clock.microsecond:
            parts.append(clock.microsecond)
        zone = "" if self.tz is None else f", tzinfo={self.tz!r}"
        return f"datetime.datetime({', '.join(map(str, parts))}{zone})"


def _is_calendar(t: pa.DataType) -> bool:
    return pa.types.is_date(t) or pa.types.is_timestamp(t)


def _day(days: int) -> Any:  # noqa: ANN401 — a date, or Past
    ordinal = days + _EPOCH_ORDINAL
    if 1 <= ordinal <= date.max.toordinal():
        return date.fromordinal(ordinal)
    return Past(days, None, None, None)


def _offset_at(zone: Any, us: int) -> timedelta:  # noqa: ANN401 — a tzinfo
    """``zone``'s offset at an instant of any year: before year 2 the zone's first, past 9998 the
    one its yearly rule gives a whole number of 400 years before."""
    if us < _YEAR_2_US:
        us = _YEAR_2_US
    elif us >= _YEAR_9999_US:
        us -= ((us - _YEAR_9999_US) // _CYCLE_US + 1) * _CYCLE_US
    at = zone.fromutc((_EPOCH + timedelta(microseconds=us)).replace(tzinfo=zone))
    offset = at.utcoffset()
    assert offset is not None
    return offset


def _instant(us: int, zone: Any) -> Any:  # noqa: ANN401 — a datetime, or Past
    """CORRECTED (2): a zoned instant is in its zone by zoneinfo (J498)."""
    try:
        at = _EPOCH + timedelta(microseconds=us)
        return at if zone is None else zone.fromutc(at.replace(tzinfo=zone))
    except OverflowError:
        offset = None if zone is None else _offset_at(zone, us)
        local = us if offset is None else us + offset // timedelta(microseconds=1)
        return Past(*divmod(local, _DAY_US), offset, zone)


def _calendar_leaf(a: pa.Array) -> list[Any]:
    """CORRECTED (15): a date or timestamp array's values, PostgreSQL's infinities at any depth."""
    t = a.type
    if pa.types.is_date32(t):
        end = 2**31 - 1
        return [
            None if r is None else infinite_date(1 if r > 0 else -1) if abs(r) == end else _day(r)
            for r in a.cast(pa.int32()).to_pylist()
        ]
    raw = a.cast(pa.int64()).to_pylist()
    if pa.types.is_date(t):
        return [None if r is None else _day(r // 86_400_000) for r in raw]
    zone = None if t.tz is None else _zone(t.tz)
    unit, end = _UNIT_US[t.unit], 2**63 - 1
    return [
        None
        if r is None
        else infinite_timestamp(1 if r > 0 else -1, aware=zone is not None)
        if abs(r) == end
        else _instant(r * unit, zone)
        for r in raw
    ]


def _calendar_values(a: pa.Array) -> list[Any]:
    """``to_pylist``, each date and timestamp at any depth as :func:`_calendar_leaf` reads it."""
    t = a.type
    if _is_calendar(t):
        return _calendar_leaf(a)
    if not _has(t, _is_calendar):
        return a.to_pylist()
    if pa.types.is_dictionary(t):
        held = _calendar_values(a.dictionary)
        return [None if i is None else held[i] for i in a.indices.to_pylist()]
    valid = a.is_valid().to_pylist()
    if pa.types.is_struct(t):
        names = [t.field(i).name for i in range(t.num_fields)]
        if len(set(names)) < len(names):
            raise ValueError("a struct names a field twice")
        kids = [_calendar_values(a.field(i)) for i in range(t.num_fields)]
        rows = zip(*kids, strict=True)
        return [dict(zip(names, row)) if ok else None for ok, row in zip(valid, rows, strict=True)]
    if pa.types.is_fixed_size_list(t):
        n = t.list_size
        flat = _calendar_values(a.values.slice(a.offset * n, len(a) * n))
        return [flat[i * n : (i + 1) * n] if ok else None for i, ok in enumerate(valid)]
    ends = a.offsets.to_pylist()
    if pa.types.is_list_view(t) or pa.types.is_large_list_view(t):
        flat = _calendar_values(a.values)
        return [
            flat[o : o + n] if ok else None
            for o, n, ok in zip(ends, a.sizes.to_pylist(), valid, strict=True)
        ]
    if pa.types.is_map(t):
        flat = list(zip(_calendar_values(a.keys), _calendar_values(a.items), strict=True))
        return [dict(flat[ends[i] : ends[i + 1]]) if ok else None for i, ok in enumerate(valid)]
    flat = _calendar_values(a.values)
    return [flat[ends[i] : ends[i + 1]] if ok else None for i, ok in enumerate(valid)]


def column_values(column: pa.Array) -> list[Any]:
    """ir_arrow.column_values, CORRECTED (2), (3) and (15): a zoned timestamp in its zone by
    zoneinfo, a nanosecond value floored to the microsecond, a date or timestamp of any year."""
    column = _floored(column)
    if _has(column.type, _is_calendar):
        return _calendar_values(column)
    return product_column_values(column)


def _past_text(v: Any) -> Any:  # noqa: ANN401 — a converted value
    """CORRECTED (15): each :class:`Past` in ``v``, at any depth, as PostgreSQL's JSON writes it."""
    if isinstance(v, Past):
        return v.json()
    if isinstance(v, list):
        return [_past_text(x) for x in v]
    if type(v) is tuple:
        return tuple(_past_text(x) for x in v)
    if isinstance(v, dict):
        return {k: _past_text(x) for k, x in v.items()}
    return v


class _Real(float):
    """CORRECTED (11): a value of a real (an Arrow float32 or float16), written at its own width."""


def _reals(t: pa.DataType, v: Any) -> Any:  # noqa: ANN401 — a column_values value
    """CORRECTED (11): ``v`` with each value of a real in it marked :class:`_Real`."""
    if v is None:
        return v
    if pa.types.is_floating(t):
        return _Real(v) if t.bit_width < 64 else v
    if pa.types.is_list(t) or pa.types.is_large_list(t) or pa.types.is_fixed_size_list(t):
        return [_reals(t.value_type, x) for x in v]
    if pa.types.is_struct(t) and isinstance(v, dict):
        return {k: _reals(t.field(k).type, x) for k, x in v.items()}
    if pa.types.is_map(t):
        return {k: _reals(t.item_type, x) for k, x in v.items()}
    return v


def arrow_rows(batches: list[Any]) -> list[tuple]:  # noqa: ANN401
    """The rows the drain collects, each column read as ``column_values`` reads it."""
    rows: list[tuple] = []
    for rb in batches:
        if not rb.num_rows:
            continue
        cols = [[_reals(c.type, v) for v in column_values(c)] for c in rb.columns]
        rows.extend(zip(*cols, strict=True))
    return rows


class _JsonFloat(JsonNumber):
    """CORRECTED (11): a float as its shortest JSON number, keyed as the float it is;
    ``str()`` is that of the float its text reads as."""

    def __str__(self) -> str:
        return repr(float(self))

    __repr__ = __str__


def _json_float(v: float, float4: bool) -> _JsonFloat:
    return _JsonFloat(json_float_text(v, float4=float4))


def _float_text(v: Any) -> Any:  # noqa: ANN401 — a converted value
    """CORRECTED (10): each non-finite float in ``v``, at any depth, as float8out's text of it;
    CORRECTED (11): each finite one as its shortest JSON number (a real at its own width)."""
    if isinstance(v, JsonNumber):
        return v  # a number inside JSON text keeps its digits, 1e400 included
    if isinstance(v, float) and not math.isfinite(v):
        return "NaN" if math.isnan(v) else ("Infinity" if v > 0 else "-Infinity")
    if isinstance(v, float):
        return _json_float(v, isinstance(v, _Real))
    if isinstance(v, list):
        return [_float_text(x) for x in v]
    if type(v) is tuple:  # a named tuple (pyarrow's MonthDayNano) is a value of its own
        return tuple(_float_text(x) for x in v)
    if isinstance(v, dict):
        return {k: _float_text(x) for k, x in v.items()}
    return v


def column_value(value: Any, col: ColumnRef) -> Any:  # noqa: ANN401
    """serialize.column_value, CORRECTED (10), (11) and (15)."""
    return _past_text(_float_text(_product_column_value(value, col)))


# ------------------------------------------------------------------ the dedup key


def _key(v: Any) -> Any:  # noqa: ANN401 — a converted value
    """CORRECTED (1): a value's identity as a typed value: a string is never a number, ``1`` is
    not ``1.0`` nor ``true`` (a JSON number keeps its digits), a JSON array is never the text of
    one, and NaN is NaN."""
    if v is None:
        return ("n",)
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, _JsonFloat):
        return ("f", "nan" if math.isnan(v) else float(v).hex())
    if isinstance(v, JsonNumber):
        return ("j", v.text)
    if isinstance(v, int):
        return ("i", v)
    if isinstance(v, float):
        return ("f", "nan" if math.isnan(v) else v.hex())
    if isinstance(v, str):
        return ("s", v)
    if isinstance(v, list):
        return ("l", tuple(_key(x) for x in v))
    if isinstance(v, tuple):
        return ("t", tuple(_key(x) for x in v))
    if isinstance(v, dict):
        return ("d", tuple((k, _key(x)) for k, x in v.items()))
    return ("o", repr(v))


# ------------------------------------------------------------------ serialize_rows


def _row_ids(columns: list[ColumnRef]) -> dict[str | None, tuple[int, str]]:
    """Each path's row identity: its column and what that says (``ColumnRef.row_id``)."""
    return {c.nested_in: (i, c.row_id) for i, c in enumerate(columns) if c.row_id is not None}


def _group_columns(columns: list[ColumnRef]):
    root_cols: list[tuple[int, ColumnRef]] = []
    nested_groups: dict[str, list[tuple[int, ColumnRef]]] = {}
    for i, col in enumerate(columns):
        if col.nested_in is not None:
            group = nested_groups.setdefault(col.nested_in, [])
            if col.row_id is None:
                group.append((i, col))
        elif col.row_id is None:
            root_cols.append((i, col))
    return root_cols, nested_groups


def _parent_path(path: str, placed: dict[str, dict | None]) -> str:
    parts = path.split(".")
    for i in range(len(parts) - 1, 0, -1):
        prefix = ".".join(parts[:i])
        if prefix in placed:
            return prefix
    return ""


def _serialize_with_one_to_many(
    rows, root_cols, nested_groups, one_to_many_paths, ids, result_limit
):
    """CORRECTED (12): a root and a list's element are their rows (REQ-2405), never their
    values: each is keyed by the number the statement gives its row."""
    unnamed = {None, *one_to_many_paths} - set(ids)
    if unnamed:
        raise ValueError(f"no row identity of {unnamed}")
    root_id, _ = ids[None]
    seen: dict[tuple, int] = {}
    result_rows: list[dict] = []
    elements: dict[tuple, dict] = {}
    lists: dict[tuple, tuple[list, int]] = {}
    paths = sorted(nested_groups)
    for at_row, row in enumerate(rows):
        root_key = (row[root_id],)
        new_root = root_key not in seen
        if new_root:
            obj: dict = {col.field_name: column_value(row[idx], col) for idx, col in root_cols}
            seen[root_key] = len(result_rows)
            result_rows.append(obj)
        placed: dict[str, dict | None] = {"": result_rows[seen[root_key]]}
        place: dict[str, tuple] = {"": root_key}
        for path in paths:
            parent = _parent_path(path, placed)
            holder = placed[parent]
            if holder is None:
                placed[path] = None
                continue
            parts = (path[len(parent) + 1 :] if parent else path).split(".")
            for part in parts[:-1]:
                holder = holder.setdefault(part, {})
            leaf = parts[-1]
            cols = nested_groups[path]
            if path in one_to_many_paths:
                at = (place[parent], path)
                arr = holder.get(leaf)
                known = lists.get(at)
                if known is None or known[0] is not arr:
                    if not isinstance(arr, list):
                        arr = holder[leaf] = []
                    known = lists[at] = (arr, known[1] + 1 if known else 0)
                arr = known[0]
                row_id, of = ids[path]
                if row[row_id] is None:
                    placed[path] = None
                    continue
                key = (at, known[1], at_row if of == "row" else row[row_id])
                element = elements.get(key)
                if element is None:  # a repeat of the row is not read again
                    element = {col.field_name: column_value(row[idx], col) for idx, col in cols}
                    elements[key] = element
                    arr.append(element)
                placed[path] = element
                place[path] = key
            else:
                values = {col.field_name: column_value(row[idx], col) for idx, col in cols}
                current = holder.get(leaf)
                if all(row[idx] is None for idx, _ in cols):
                    holder.setdefault(leaf, None)
                    placed[path] = None
                    continue
                if isinstance(current, dict):
                    current.update(values)
                else:
                    current = holder[leaf] = dict(values)
                placed[path] = current
                place[path] = (place[parent], path)
    if result_limit is not None:
        result_rows = result_rows[:result_limit]
    return result_rows, []


def _object_key(row: tuple, nest_cols: list[tuple[int, ColumnRef]]) -> Any:  # noqa: ANN401
    if all(row[idx] is None for idx, _ in nest_cols):
        return _key(None)
    return _key({col.field_name: column_value(row[idx], col) for idx, col in nest_cols})


def _build_nested_obj(obj: dict, nested_groups, row: tuple) -> dict[str, bool]:
    skipped: dict[str, bool] = {}
    for nest_path, nest_cols in nested_groups.items():
        all_none = all(row[idx] is None for idx, _ in nest_cols)
        parts = nest_path.split(".")
        target: dict | None = obj
        skip = False
        for part in parts[:-1]:
            assert target is not None
            if part not in target:
                target[part] = {}
            target = target[part]
            if target is None:
                skip = True
                break
        skipped[nest_path] = skip
        if skip:
            continue
        assert target is not None
        leaf = parts[-1]
        if all_none:
            target[leaf] = None
        else:
            target[leaf] = {col.field_name: column_value(row[idx], col) for idx, col in nest_cols}
    return skipped


def _walk_fails(prev_obj: dict, nested_groups) -> bool:
    """Whether _detect_truncated_paths' walk of the first row's object raises (a parent that is
    no object): the repeat is then an error, as it was."""
    for nest_path in nested_groups:
        parts = nest_path.split(".")
        target: Any = prev_obj
        for part in parts[:-1]:
            if not isinstance(target, dict) or part not in target:
                return True
            target = target[part]
            if target is None:
                break
        if target is not None and not isinstance(target, dict):
            return True  # the leaf is read with .get: a parent that is no object raises
    return False


def _serialize_flat(rows, columns, root_cols, nested_groups, ids, result_limit):
    """CORRECTED (12): every row is a result row (REQ-2405), but for one whose root row the
    statement numbers, and gave before."""
    root_id = ids.get(None)
    seen_root_keys: dict[tuple, int] = {}
    result_rows: list[dict] = []
    objects: list[dict[str, Any]] = []
    fails: list[bool] = []
    truncated_paths: set[str] = set()
    for at_row, row in enumerate(rows):
        root_key = (at_row if root_id is None else row[root_id[0]],)
        if root_key in seen_root_keys:
            at = seen_root_keys[root_key]
            # CORRECTED (7): each to-one object against the one the first row built.
            current = {p: _object_key(row, cols) for p, cols in nested_groups.items()}
            if fails[at]:
                raise KeyError("a repeated row's relationship path is not an object")
            truncated_paths |= {p for p in nested_groups if current[p] != objects[at][p]}
            continue
        obj: dict = {}
        for idx, col in root_cols:
            obj[col.field_name] = column_value(row[idx], col)
        skipped = _build_nested_obj(obj, nested_groups, row)
        fails.append(_walk_fails(obj, nested_groups))
        objects.append(
            {
                p: _key(None) if skipped[p] else _object_key(row, cols)
                for p, cols in nested_groups.items()
            }
        )
        seen_root_keys[root_key] = len(result_rows)
        result_rows.append(obj)
    if result_limit is not None:
        result_rows = result_rows[:result_limit]
    return result_rows, sorted(truncated_paths)


def serialize_rows(rows, columns, result_limit=None) -> tuple[list[dict], list[str]]:
    """The field's rows and the truncated to-one paths."""
    root_cols, nested_groups = _group_columns(columns)
    one_to_many = {
        p
        for p, cols in nested_groups.items()
        if any(c.cardinality == "one-to-many" for _, c in cols)
    }
    ids = _row_ids(columns)
    if one_to_many:
        return _serialize_with_one_to_many(
            rows, root_cols, nested_groups, one_to_many, ids, result_limit
        )
    return _serialize_flat(rows, columns, root_cols, nested_groups, ids, result_limit)


def serialize_aggregate(agg_rows, agg_columns, agg_alias: str) -> dict:
    agg_inner: dict = {}
    payload: dict = {agg_alias: agg_inner}
    if agg_rows:
        row = agg_rows[0]
        for i, col in enumerate(agg_columns):
            if col.nested_in is None and col.is_agg:
                payload[col.field_name] = column_value(row[i], col)
                continue
            path = col.nested_in or agg_alias
            if path == agg_alias:
                sub_path: list[str] = []
            elif path.startswith(f"{agg_alias}."):
                sub_path = path[len(f"{agg_alias}.") :].split(".")
            else:
                sub_path = path.split(".")
            target = agg_inner
            for part in sub_path:
                if part not in target or not isinstance(target[part], dict):
                    target[part] = {}
                target = target[part]
            target[col.field_name] = column_value(row[i], col)
    return payload


def truncation_warnings(truncated: list[str]) -> list[dict]:
    return [to_one_truncated(path).as_dict() for path in truncated]


# ------------------------------------------------------------------ JSON:API


def _id_text(value: Any) -> str:  # noqa: ANN401
    """CORRECTED (6): a string as itself, any other value as its JSON."""
    if isinstance(value, str):
        return value
    written = dumps(value)
    return json.loads(written) if written.startswith(b'"') else written.decode()


def resource_id(row: dict[str, Any], id_columns: list[str]) -> str:
    if len(id_columns) == 1:
        return _id_text(row[id_columns[0]])
    return ":".join(_id_text(row[c]).replace("\\", "\\\\").replace(":", "\\:") for c in id_columns)


def row_to_resource(
    row,
    resource_type,
    rel_links,
    *,
    id_columns,
    links=None,
    rid=None,
    fields=None,
    asked=(),
):
    """CORRECTED (14): ``rel_links`` is each relationship with its join column, and ``asked`` the
    columns ``fields[<type>]`` names."""
    if rid is None:
        rid = (
            resource_id(row, id_columns) if id_columns is not None else _id_text(row.get("id", ""))
        )
    # CORRECTED (6): ``id`` is the id's own column only when the id is that column.
    id_is_column = id_columns is None or list(id_columns) == ["id"]
    attributes: dict[str, Any] = {}
    relationships: dict[str, Any] = {}
    for key, value in row.items():
        joined = [rel for rel, column in rel_links if column == key]
        for rel in joined:
            relationships[rel] = {
                "data": {"type": rel, "id": _id_text(value)} if value is not None else None
            }
        if id_is_column and key == "id":
            continue
        if joined:
            # CORRECTED (13): a key column is an attribute whatever relationship it joins.
            # CORRECTED (14): so is one asked for by name.
            if key in (id_columns or ()) or key in asked:
                attributes[key] = value
        elif fields is None or key in fields:
            attributes[key] = value
    resource: dict[str, Any] = {"type": resource_type, "id": rid, "attributes": attributes}
    relationships.update(links or {})
    if relationships:
        resource["relationships"] = relationships
    return resource


def position_id(path: str | None, parent: str, n: int) -> str:
    """REQ-1929: a one-to-many include with no primary key names each child by its parent's id
    (each ``:`` and ``\\`` escaped) and its position among that parent's included resources;
    ``path``, its include path, first where another ends in the same relationship name."""
    of = [p.replace("\\", "\\\\").replace(":", "\\:") for p in (path, parent) if p is not None]
    return ":".join([*of, str(n)])


def _included_id(
    item: dict[str, Any], keys: list[str] | None, path: str | None, parent: str, n: int
) -> str:
    if keys is None:
        return _id_text(item["id"]) if "id" in item else ""
    if not keys:
        return position_id(path, parent, n)
    return resource_id(item, keys)


def include_tree(includes: list[str]) -> tuple[dict[str, list[str]], list[str]]:
    """Each prefix of a dotted ``?include=`` path a node: its child paths, and the root paths."""
    children: dict[str, list[str]] = {}
    roots: list[str] = []
    for inc in includes:
        parent: str | None = None
        path = ""
        for seg in inc.split("."):
            path = f"{path}.{seg}" if path else seg
            if path not in children:
                children[path] = []
                (children[parent] if parent is not None else roots).append(path)
            parent = path
    return children, roots


def extract_included(obj, oid, at, children, include_keys, include_names, buckets):
    """``obj``'s includes at paths ``at`` taken out into each type's bucket (by its last
    segment, deduplicated by id), recursing past them; returns ``obj``'s relationships."""
    links: dict[str, Any] = {}
    for path in at:
        name = path.rsplit(".", 1)[-1]
        names = include_names.get(path)
        nested = obj.pop(names[0] if names else name, None)
        items = nested if isinstance(nested, list) else [nested] if nested else []
        bucket = buckets.setdefault(name, {"keys": include_keys.get(path), "items": {}})
        keys = include_keys.get(path)
        shared = any(p != path and p.rsplit(".", 1)[-1] == name for p in children)
        identifiers = []
        for n, item in enumerate(items):
            if not isinstance(item, dict):
                raise TypeError("an included value is not an object")
            if names:
                item = {names[1].get(k, k): v for k, v in item.items()}
            rid = _included_id(item, keys, path if shared else None, oid, n)
            child_links = extract_included(
                item, rid, children[path], children, include_keys, include_names, buckets
            )
            identifiers.append({"type": name, "id": rid})
            bucket["items"].setdefault(rid, (item, child_links))
        if isinstance(nested, list):
            links[name] = {"data": identifiers}
        else:
            links[name] = {"data": identifiers[0] if identifiers else None}
    return links


def _rename_nested(value: Any, column_map: dict[str, str]) -> Any:  # noqa: ANN401
    if isinstance(value, dict):
        return {column_map.get(k, k): v for k, v in value.items()}
    if isinstance(value, list):
        return [_rename_nested(v, column_map) for v in value]
    return value


def rename_row_keys(row, gql_to_physical, rel_gql_to_physical, rel_scalar_maps):
    out: dict[str, Any] = {}
    for key, value in row.items():
        if key in rel_gql_to_physical:
            out[rel_gql_to_physical[key]] = _rename_nested(value, rel_scalar_maps.get(key, {}))
        else:
            out[gql_to_physical.get(key, key)] = value
    return out


def build_pagination_links(base_url, page_number, page_size, total, query_params, *, has_next):
    extra = query_params or {}

    def _url(pn: int) -> str:
        p = {"page[number]": str(pn), "page[size]": str(page_size)}
        p.update(extra)
        return f"{base_url}?{urlencode(p)}"

    links: dict[str, str | None] = {"self": _url(page_number), "first": _url(1)}
    if total is not None:
        last_page = max(1, (total + page_size - 1) // page_size)
        links["last"] = _url(last_page)
        has_next = page_number < last_page
    links["prev"] = _url(page_number - 1) if page_number > 1 else None
    links["next"] = _url(page_number + 1) if has_next else None
    return links


def jsonapi_document(
    rows,
    *,
    truncated: list[str],
    table_name: str,
    page_number: int,
    page_size: int,
    probe_rows: int,
    total_count: int | None,
    base_keys: list[str],
    gql_to_physical,
    rel_gql_to_physical,
    rel_links: list[tuple[str, str]],
    asked: list[str],
    rel_scalar_gql_to_physical,
    physical_include_names: list[str],
    include_keys,
    base_path: str,
    extra: dict[str, str],
    warnings: list[dict] | None,
    include_fields: dict[str, list[str]] | None = None,
    include_names: dict[str, tuple[str, dict[str, str]]] | None = None,
    single: bool = False,
) -> dict:
    """_jsonapi_table_endpoint, from the rows on. ``single``: a single-resource lookup
    (REQ-1929), whose data is its first resource or null and whose only link is self."""
    has_next = len(rows) > page_size if probe_rows else len(rows) == page_size
    rows = rows[:page_size]
    rows = [
        rename_row_keys(row, gql_to_physical, rel_gql_to_physical, rel_scalar_gql_to_physical)
        for row in rows
    ]
    # CORRECTED (5): an include named twice is the one include.
    includes = list(dict.fromkeys(physical_include_names))
    children, roots = include_tree(includes)
    buckets: dict[str, dict[str, Any]] = {}
    data = []
    for i, row in enumerate(rows):
        # REQ-1929: the root id (key columns, else position) is read before includes leave the row.
        rid = str(i) if not base_keys else resource_id(row, base_keys)
        row_links = extract_included(
            row, rid, roots, children, include_keys, include_names or {}, buckets
        )
        data.append(
            row_to_resource(
                row,
                table_name,
                rel_links,
                id_columns=base_keys,
                links=row_links if includes else None,
                rid=rid,
                asked=asked,
            )
        )
    doc: dict[str, Any] = {"data": (data[0] if data else None) if single else data}
    fields = include_fields or {}
    included = [
        row_to_resource(
            item, name, [], id_columns=b["keys"], links=links, rid=rid, fields=fields.get(name)
        )
        for name, b in buckets.items()
        for rid, (item, links) in b["items"].items()
    ]
    if included:
        doc["included"] = included
    meta: dict[str, Any] = {}
    if total_count is not None:
        meta["total"] = total_count
    # CORRECTED (7): each truncated to-one path's warning, after the request's.
    all_warnings = list(warnings or []) + truncation_warnings(truncated)
    if all_warnings:
        meta["warnings"] = all_warnings
    if meta:
        doc["meta"] = meta
    doc["links"] = (
        {"self": base_path}
        if single
        else build_pagination_links(
            base_path, page_number, page_size, total_count, extra or None, has_next=has_next
        )
    )
    # JSON:API 1.1 (JSON:API Object, REQ-257): a table read states the version it follows,
    # as the Rust encoder writes it (rust/encoders/json/src/surfaces.rs jsonapi()).
    doc["jsonapi"] = {"version": "1.1"}
    return doc


def jsonapi_group_by(
    group_rows,
    columns,
    *,
    table_name,
    gql_to_physical,
    rel_gql_to_physical,
    rel_scalar_gql_to_physical,
):
    key_fields = list(dict.fromkeys(c.field_name for c in columns if c.nested_in == "groupKey"))
    for row in group_rows:
        if "groupKey" in row:
            key = row["groupKey"]
            if key is None:
                # CORRECTED (4): a group whose every key is NULL is that key, each field null.
                key = dict.fromkeys(key_fields)
            row["groupKey"] = {gql_to_physical.get(k, k): v for k, v in key.items()}
        if "nodes" in row:
            row["nodes"] = [
                rename_row_keys(
                    node, gql_to_physical, rel_gql_to_physical, rel_scalar_gql_to_physical
                )
                for node in row["nodes"]
            ]
    return {
        "data": [
            {"type": f"{table_name}GroupBy", "id": str(idx), "attributes": row}
            for idx, row in enumerate(group_rows)
        ]
    }


# ------------------------------------------------------------------ OData


def _datetime_offset(value: Any) -> str:  # noqa: ANN401
    if infinity_of(value):
        # CORRECTED (9): PostgreSQL's infinity, as every JSON surface writes it.
        return "infinity" if infinity_of(value) > 0 else "-infinity"
    if isinstance(value, Past):  # CORRECTED (15)
        clocked = Past(value.days, value.us or 0, value.offset or timedelta(0), value.tz)
        return clocked.iso("T").replace("+00:00", "Z")
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    elif not isinstance(value, datetime):
        value = datetime(value.year, value.month, value.day)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat().replace("+00:00", "Z")


def _binary(value: Any) -> str:  # noqa: ANN401
    if isinstance(value, str):
        value = bytes.fromhex(value[2:]) if value.startswith("\\x") else value.encode()
    return base64.urlsafe_b64encode(bytes(value)).decode()


def _floating(value: Any, float4: bool = False) -> Any:  # noqa: ANN401
    number = float(value)
    if float4:  # CORRECTED (11): a real's value; past its range, its infinity
        with np.errstate(over="ignore", under="ignore"):
            number = float(np.float32(number))
    if math.isnan(number):
        return "NaN"
    if math.isinf(number):
        return "INF" if number > 0 else "-INF"
    return _json_float(number, float4)  # CORRECTED (11)


def _single(value: Any) -> Any:  # noqa: ANN401
    """An Edm.Single: a real, CORRECTED (11) to its shortest JSON number at its width."""
    return _floating(value, float4=True)


def _decimal(value: Any) -> Any:  # noqa: ANN401
    exact = value if isinstance(value, Decimal) else Decimal(_str(value))  # CORRECTED (11)
    if not exact.is_finite():
        return _floating(exact)
    return Fragment(format(exact, "f"))


def _text_default(value: Any) -> Any:  # noqa: ANN401
    """``default=str``, a float as its shortest JSON number (CORRECTED (11)), a date or timestamp of
    any year and an infinite one (CORRECTED (15))."""
    if isinstance(value, Past):
        return value.iso("T")
    if sign := infinity_of(value):
        return "infinity" if sign > 0 else "-infinity"
    return orjson.Fragment(value.text) if isinstance(value, JsonNumber) else str(value)


def _string(value: Any) -> str:  # noqa: ANN401
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list)):
        # CORRECTED (10) and (11): its floats as their JSON text
        return orjson.dumps(_float_text(value), default=_text_default).decode()
    return _str(value)


def _str(value: Any) -> str:  # noqa: ANN401
    """``str(value)``, CORRECTED (10) and (11): a float's NaN and infinities as their text, a real
    as the float its shortest float32 text reads as."""
    return str(_float_text(value))


def _date(value: Any) -> str:  # noqa: ANN401
    """CORRECTED (9): a date, a timestamp's date, or engine text of either; else it raises."""
    sign = infinity_of(value)
    if sign:
        return "infinity" if sign > 0 else "-infinity"
    if isinstance(value, Past):  # CORRECTED (15)
        return value.date_text()
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        return datetime.fromisoformat(value).date().isoformat()
    raise TypeError(f"is no Edm.Date: {value!r}")


def _time_of_day(value: Any) -> str:  # noqa: ANN401
    """CORRECTED (9): a time, a timestamp's time of day, or engine text of a time; else it
    raises."""
    if isinstance(value, time):
        return value.replace(tzinfo=None).isoformat()
    if isinstance(value, datetime):
        return value.time().isoformat()
    if isinstance(value, Past) and value.us is not None:  # CORRECTED (15)
        return value.iso("T").split("T")[1][: 15 if value.us % 1_000_000 else 8]
    if isinstance(value, str):
        return time.fromisoformat(value).isoformat()
    raise TypeError(f"is no Edm.TimeOfDay: {value!r}")


def _boolean(value: Any) -> bool:  # noqa: ANN401
    """CORRECTED (9): a boolean, 0 or 1, or text PostgreSQL's boolin reads; else it raises."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        t = value.strip().lower()

        def prefix(word: str, least: int) -> bool:
            return len(t) >= least and word.startswith(t)

        if t == "1" or prefix("true", 1) or prefix("yes", 1) or prefix("on", 2):
            return True
        if t == "0" or prefix("false", 1) or prefix("no", 1) or prefix("off", 2):
            return False
    raise TypeError(f"is no Edm.Boolean: {value!r}")


_WRITERS = {
    "Edm.Binary": _binary,
    "Edm.Boolean": _boolean,
    "Edm.Date": _date,
    "Edm.DateTimeOffset": _datetime_offset,
    "Edm.Decimal": _decimal,
    "Edm.Double": _floating,
    "Edm.Guid": _str,
    "Edm.Int16": int,
    "Edm.Int32": int,
    "Edm.Int64": int,
    "Edm.SByte": int,
    "Edm.Single": _single,
    "Edm.String": _string,
    "Edm.TimeOfDay": _time_of_day,
}


def edm_value(value: Any, edm: Any) -> Any:  # noqa: ANN401
    return None if value is None else _WRITERS[edm.name](value)


def _key_literal(value: Any, edm: Any) -> str:  # noqa: ANN401
    written = edm_value(value, edm)
    if edm.name == "Edm.String":
        return "'" + str(written).replace("'", "''") + "'"
    if isinstance(written, bool):
        return "true" if written else "false"
    if isinstance(written, Fragment):
        return format(Decimal(_str(value)), "f")  # CORRECTED (11)
    return str(written)


def _address(entity: Any, key: tuple[str, ...], values: Mapping[str, Any]) -> str:  # noqa: ANN401
    def literal(name: str) -> str:
        found = entity.property(name)
        assert found is not None
        return _key_literal(values[name], found.type)

    if len(key) == 1:
        return f"{entity.name}({literal(key[0])})"
    return f"{entity.name}({','.join(f'{name}={literal(name)}' for name in key)})"


def _link(root: str, entity: Any, values: Mapping[str, Any], plan: Any) -> str:  # noqa: ANN401
    from provisa.api.odata.errors import QueryOptionRefused
    from provisa.api.odata.expand import page_link

    name = plan.navigation.name
    if not plan.parent_key:
        raise QueryOptionRefused(
            501,
            "not_implemented",
            f"{name} of {entity.name} holds more than {plan.page} rows, and a row of "
            f"{entity.name} has no key this role can address the rest by",
        )
    address = quote(_address(entity, plan.parent_key, values), safe="(),='")
    return page_link(f"{root}/{address}/{name}", plan.raw, plan.options, plan.page)


def _decoded(value: Any) -> Any:  # noqa: ANN401
    return json.loads(value, parse_float=Decimal) if isinstance(value, str) else value


def _expanded(written: dict, values: Mapping[str, Any], entity: Any, plan: Any, root: str) -> None:  # noqa: ANN401
    name = plan.navigation.name
    if not plan.navigation.collection:
        found = _decoded(values[name])
        written[name] = (
            None if found is None else write(found, plan.target, plan.fields, plan.children, root)
        )
        return
    rows = _decoded(values[name]) if plan.page > 0 else []
    written[name] = [
        write(row, plan.target, plan.fields, plan.children, root) for row in rows[: plan.page]
    ]
    if len(rows) > plan.page:
        written[f"{name}@odata.nextLink"] = _link(root, entity, values, plan)


def write(values: Mapping[str, Any], entity: Any, fields, plans, root: str) -> dict:  # noqa: ANN401
    types = {p.name: p.type for p in entity.properties}
    written = {name: edm_value(values[name], types[name]) for name in fields}
    for plan in plans:
        _expanded(written, values, entity, plan, root)
    return written
