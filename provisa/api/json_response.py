# Copyright (c) 2026 Kenneth Stott
# Canary: 5a1515aa-92fd-4aa1-ae7a-20eea9738688
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The app's JSON response class (REQ-1867), whose body the Rust writer (``ValueWriter``,
rust/encoders/json/src/value.rs) encodes from the values as they are, in orjson's compact format.

orjson's ``dumps`` is not used: PYSEC-2026-4406 (a heap overflow closing nested arrays in compact
output) has no fixed release, and a row value may be a nested array. The body is byte for byte
what ``orjson.dumps(content, default=..., option=OPT_NON_STR_KEYS | OPT_SERIALIZE_NUMPY)`` wrote:
compact separators, UTF-8 text, orjson's float spelling (``1e-7``, ``0.00001``, ``1e+16``),
orjson's UUID, enum, dataclass and numpy forms, non-string keys
written as strings, and orjson's nesting limit. A float that is no number is not orjson's ``null``:
it is the string PostgreSQL writes of it, ``"NaN"``, ``"Infinity"`` or ``"-Infinity"``
(REQ-1908, REQ-2171), as GraphQL writes it.

A data route returns this response directly, built from its rows. FastAPI otherwise runs
``jsonable_encoder`` over a returned dict before any response class sees it: a full Python walk of
every row. This encoder writes the types it knows (str, numbers, bool, None, lists, dicts,
datetimes, UUIDs, enums, dataclasses, numpy values) itself, and hands only the rest -- a Decimal, a
timedelta, a Pydantic model, a set -- to ``jsonable_encoder``, so the body is what jsonable_encoder
would have produced.

Values are exact (REQ-1867, amended 2026-11-02): a Decimal is the JSON number of its exact digits,
or the string of them where exact decimals are on (REQ-2171, JSON FORM SETTINGS), PostgreSQL's infinite date or timestamp is ``"infinity"`` / ``"-infinity"``, an integer of any size
is written with all its digits, and a number inside JSON text is written as that text. What JSON
cannot carry -- nesting past 255 levels, a lone surrogate -- is refused by name
(``JsonResponseRefused``), never a 500.

A date, time or timestamp is PostgreSQL's own JSON of it in a UTC session, as the encoders write
it (REQ-1908, amended 2026-12-12): no trailing zeros in a fraction, a timestamptz in UTC, a BC
date or one past year 9999 ``0044-03-15 BC`` or ``10000-01-01``, a timetz with its offset.
"""

# Requirements: REQ-1867, REQ-1908, REQ-2171

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import UUID

from dateutil.relativedelta import relativedelta
from fastapi.responses import JSONResponse

from provisa._encoders.json import ResponseRefused, ValueWriter
from provisa.core.ir_types import CalendarText, infinity_of, iso8601_duration, json_instant
from provisa.core.json_refusal import JsonResponseRefused
from provisa.core.numeric_type import DecimalText
from provisa.executor.serialize import JsonNumber, temporal_text


class Fragment:
    """JSON text written into a response as it is: an encoder's answer, kept bytes, a number's
    own digits. ``text`` is that JSON, as UTF-8 bytes or as text."""

    __slots__ = ("text",)

    def __init__(self, text: bytes | str) -> None:
        self.text = text


def _encode_unknown(value: Any) -> Any:  # noqa: ANN401 — whatever the encoder cannot write itself
    """A value the encoder has no encoding for, as jsonable_encoder would give it."""
    from fastapi.encoders import jsonable_encoder

    # A float subclass is written as its number: JPype's boxed java.lang.Double, in a govdata
    # row, which jsonable_encoder would hand back as it is.
    if isinstance(value, float):
        return float(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        # Binary as PostgreSQL writes it (\x and hex), the spelling a JSON read of a bytea column
        # gives (transpiler.native_json): jsonable_encoder decodes bytes as UTF-8, and refused a
        # BLOB/RAW value that is not text.
        return "\\x" + bytes(value).hex()
    if isinstance(value, (timedelta, relativedelta)):
        # An interval as its ISO 8601 duration, as on every surface (ir_types.iso8601_duration):
        # jsonable_encoder writes a timedelta as its total seconds, and a relativedelta not at all.
        return iso8601_duration(value)
    sign = infinity_of(value)
    if sign:
        # PostgreSQL's infinite date or timestamp (ir_types.infinite_date), as pgwire writes it:
        # jsonable_encoder writes the finite edge date the IR holds it as.
        return "infinity" if sign > 0 else "-infinity"
    if isinstance(value, datetime):
        return temporal_text(value) if value.tzinfo is None else json_instant(value)
    try:
        return jsonable_encoder(value)
    except ValueError as exc:  # jsonable_encoder's own, which names no type
        raise TypeError(f"a value of type {type(value).__name__} has no JSON form") from exc


def _exact_decimals() -> bool:
    from provisa.core.settings_catalog_responses import exact_decimals

    return exact_decimals()


_WRITER = ValueWriter(
    fragment=Fragment,
    json_number=JsonNumber,
    calendar_text=CalendarText,
    decimal_text=DecimalText,
    decimal=Decimal,
    uuid=UUID,
    enumeration=Enum,
    unknown=_encode_unknown,
    temporal_text=temporal_text,
    exact_decimals=_exact_decimals,
)


def dumps(content: Any, *, exact_decimals: bool | None = None) -> bytes:  # noqa: ANN401 — any body a route returns
    """``content`` as JSON bytes, in orjson's compact format: the encoder for what it knows,
    jsonable_encoder for the rest. A body JSON cannot carry is refused by name
    (JsonResponseRefused). A decimal is written as ``exact_decimals`` says, or where a caller
    states nothing as the setting in force does (REQ-2171), one value for the whole body."""
    try:
        return _WRITER.write(content, exact_decimals)
    except ResponseRefused as exc:
        raise JsonResponseRefused(exc.args[0]) from exc


def dumps_plain(content: Any) -> str:  # noqa: ANN401 — a frame, a tool's result
    """``content`` as JSON text, a value JSON has no type for as its ``str`` (a frame's or a tool
    result's form of a date, a UUID, an object), and a decimal as every answer writes it."""

    def plain(value: Any) -> Any:  # noqa: ANN401 — any part of it
        if value is None or isinstance(value, (str, int, float, Decimal)):
            return value
        if isinstance(value, dict):
            return {k: plain(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [plain(v) for v in value]
        return str(value)

    return dumps(plain(content)).decode()


def loads(text: bytes | str) -> Any:  # noqa: ANN401 — any JSON value
    """JSON an answer was written as, each number in it kept as the text it was written as
    (``serialize.JsonNumber``), which :func:`dumps` writes again."""
    return json.loads(text, parse_float=JsonNumber)


class AppJSONResponse(JSONResponse):
    """The app's JSON response, whose body :func:`dumps` encodes in orjson's compact format."""

    def render(self, content: Any) -> bytes:  # noqa: ANN401 — any body a route returns
        return dumps(content)
