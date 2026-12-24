# Copyright (c) 2026 Kenneth Stott
# Canary: 5a1515aa-92fd-4aa1-ae7a-20eea9738688
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The app's JSON response class (REQ-1867): the standard library's string escaper and Python's
own number writing encode the body, in orjson's compact format.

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
import sys
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from json.encoder import encode_basestring
from typing import Any
from uuid import UUID

from dateutil.relativedelta import relativedelta
from fastapi.responses import JSONResponse

from provisa.core.ir_types import CalendarText, infinity_of, iso8601_duration, json_instant
from provisa.core.json_refusal import JsonResponseRefused
from provisa.core.numeric_type import DecimalText, decimal_text
from provisa.executor.serialize import temporal_text

#: orjson's nesting limit, kept so a body refused before is refused now: a dict, or a list with
#: anything in it, is refused at this depth less one (an empty list is never checked).
_DEPTH = 255
_DEEP = "nests deeper than the 255 levels a JSON response is written to"


class Fragment:
    """JSON text written into a response as it is: an encoder's answer, kept bytes, a number's
    own digits. ``text`` is that JSON, as UTF-8 bytes or as text."""

    __slots__ = ("text",)

    def __init__(self, text: bytes | str) -> None:
        self.text = text


#: REQ-1908, REQ-2171: PostgreSQL's text of each float that is no number, by Python's of it.
_NOT_NUMBERS = {"nan": "NaN", "inf": "Infinity", "-inf": "-Infinity"}


def _float(value: float) -> str:
    """A float as orjson spells it: Python's shortest round-trip digits, except a 1e-05 exponent
    written positionally and an exponent with no leading zero. One that is no number is the string
    of its text (REQ-1908, REQ-2171)."""
    text = float.__repr__(value)
    if "e" not in text:
        return f'"{_NOT_NUMBERS[text]}"' if "n" in text else text
    mantissa, exponent = text.split("e")
    power = int(exponent)
    if power == -5:
        digits = mantissa.lstrip("-").replace(".", "")
        return ("-" if value < 0 else "") + "0.0000" + digits
    return f"{mantissa}e{'+' if power > 0 else '-'}{abs(power)}"


def _numpy_float(value: Any) -> str:  # noqa: ANN401 — a numpy floating scalar
    """A numpy float as orjson writes it: a float64 as a float; a float32 or float16 by its
    float32 shortest digits, positional from 1e-6 to below 1e13, else scientific."""
    np = sys.modules["numpy"]
    if value.dtype == np.float64:
        return _float(float(value))
    single = np.float32(value)
    if not np.isfinite(single):
        return _float(float(single))
    mantissa, exponent = np.format_float_scientific(single, unique=True, trim="-").split("e")
    sign = "-" if mantissa.startswith("-") else ""
    digits = mantissa.lstrip("-").replace(".", "")
    power = int(exponent)
    if not -6 <= power < 13:
        lead = digits[0] + ("." + digits[1:] if len(digits) > 1 else "")
        return f"{sign}{lead}e{'+' if power > 0 else '-'}{abs(power)}"
    if power < 0:
        return sign + "0." + "0" * (-power - 1) + digits
    whole = digits[: power + 1].ljust(power + 1, "0")
    return sign + whole + "." + (digits[power + 1 :] or "0")


def _datetime(value: datetime) -> str:
    """A finite timestamp as PostgreSQL's JSON writes it, a timestamptz in UTC (REQ-1908)."""
    return temporal_text(value) if value.tzinfo is None else json_instant(value)


def _key(key: Any) -> str:  # noqa: ANN401 — a dict key
    """A non-string dict key as orjson's OPT_NON_STR_KEYS writes it."""
    if isinstance(key, CalendarText):
        return key.iso_text
    if isinstance(key, str):
        return str.__str__(key)
    if key is True or key is False:
        return "true" if key else "false"
    if key is None:
        return "null"
    if isinstance(key, int):
        return int.__repr__(key)
    kind = type(key)
    if kind is float:
        return _float(key).strip('"')  # one that is no number is a string already
    if kind is datetime:
        return _datetime(key)
    if kind is date or kind is time:
        return temporal_text(key)
    if kind is UUID:
        return str(key)
    if isinstance(key, Enum):
        return _key(key.value)
    raise TypeError("Dict key must a type serializable with OPT_NON_STR_KEYS")


def _encode_unknown(value: Any) -> Any:  # noqa: ANN401 — whatever the encoder cannot write itself
    """A value the encoder has no encoding for, as jsonable_encoder would give it."""
    from fastapi.encoders import jsonable_encoder

    from provisa.executor.serialize import JsonNumber

    if isinstance(value, JsonNumber):
        # A number inside JSON text, written as the text it was (serialize.JsonNumber): every
        # digit, past a float's 17.
        return Fragment(value.text)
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
        return _datetime(value)
    try:
        return jsonable_encoder(value)
    except ValueError as exc:  # jsonable_encoder's own, which names no type
        raise TypeError(f"a value of type {type(value).__name__} has no JSON form") from exc


def _true_false(value: bool) -> str:
    return "true" if value else "false"


def _null(_value: None) -> str:
    return "null"


#: the exact types a value's JSON text is written for directly, with no call into the writer
_SCALARS: dict[type, Callable[[Any], str]] = {
    str: encode_basestring,
    int: int.__repr__,
    float: _float,
    bool: _true_false,
    type(None): _null,
}


class _Writer:
    """One body's text: ``chunks`` is the text since the last fragment, ``parts`` the encoded
    bytes before it."""

    __slots__ = ("chunks", "exact", "names", "parts")

    def __init__(self, exact_decimals: bool | None) -> None:
        #: whether a decimal is the string of its digits, not their number: the setting in force
        #: when the body's first decimal is met, where the caller states none
        self.exact = exact_decimals
        self.chunks: list[str] = []
        self.parts: list[bytes] = []
        #: each string key's text as it follows another (a comma, the key, a colon): a body's
        #: rows repeat their column names
        self.names: dict[str, str] = {}

    def fragment(self, text: bytes | str) -> None:
        self.parts.append(self._encoded())
        self.chunks.clear()
        self.parts.append(text if isinstance(text, bytes) else text.encode("utf-8"))

    def _encoded(self) -> bytes:
        try:
            return "".join(self.chunks).encode("utf-8")
        except UnicodeEncodeError as exc:
            raise JsonResponseRefused(
                "holds a lone UTF-16 surrogate, which is no character UTF-8 can carry"
            ) from exc

    def body(self) -> bytes:
        self.parts.append(self._encoded())
        return b"".join(self.parts)

    def value(self, value: Any, depth: int) -> None:  # noqa: ANN401 — any body a route returns
        kind = type(value)
        scalar = _SCALARS.get(kind)
        if scalar is not None:
            self.chunks.append(scalar(value))
        elif kind is dict:
            self.object(value, depth)
        elif kind is list or kind is tuple:
            self.array(value, depth)
        else:
            self.other(value, depth)

    def array(self, items: Any, depth: int) -> None:  # noqa: ANN401 — a list, tuple or ndarray
        if not len(items):
            self.chunks.append("[]")
            return
        if depth + 1 >= _DEPTH:
            raise JsonResponseRefused(_DEEP)
        append, value, scalars, inner = self.chunks.append, self.value, _SCALARS.get, depth + 1
        sep = "["
        for item in items:
            scalar = scalars(type(item))
            if scalar is not None:
                append(sep + scalar(item))
            else:
                append(sep)
                value(item, inner)
            sep = ","
        append("]")

    def object(self, mapping: Any, depth: int) -> None:  # noqa: ANN401 — a dict or dict subclass
        if depth + 1 >= _DEPTH:
            raise JsonResponseRefused(_DEEP)
        if not mapping:
            self.chunks.append("{}")
            return
        append, value, scalars, inner = self.chunks.append, self.value, _SCALARS.get, depth + 1
        names = self.names
        append("{")
        start = 1  # the first name is written without its leading comma
        for key, item in mapping.items():
            name = names.get(key) if type(key) is str else None
            if name is None:
                name = "," + encode_basestring(key if type(key) is str else _key(key)) + ":"
                if type(key) is str:
                    names[key] = name
            if start:
                name = name[1:]
                start = 0
            scalar = scalars(type(item))
            if scalar is not None:
                append(name + scalar(item))
            else:
                append(name)
                value(item, inner)
        append("}")

    def other(self, value: Any, depth: int) -> None:  # noqa: ANN401 — none of the exact types
        kind = type(value)
        if kind is Fragment:
            self.fragment(value.text)
        elif kind is datetime:
            self.chunks.append('"' + _datetime(value) + '"')
        elif kind is date or kind is time:
            self.chunks.append('"' + temporal_text(value) + '"')
        elif kind is CalendarText:
            # A BC date or one past year 9999, which is text to every writer but JSON (REQ-1908).
            self.chunks.append('"' + value.iso_text + '"')
        elif kind is UUID:
            self.chunks.append('"' + str(value) + '"')
        elif kind is DecimalText or isinstance(value, Decimal):
            self.decimal(value)
        elif isinstance(value, str):
            self.chunks.append(encode_basestring(value))
        elif isinstance(value, int) and not isinstance(value, Enum):
            self.chunks.append(int.__repr__(value))
        elif isinstance(value, dict):
            self.object(value, depth)
        elif isinstance(value, list):
            self.array(value, depth)
        elif isinstance(value, Enum):
            self.value(value.value, depth)
        elif hasattr(kind, "__dataclass_fields__"):
            self.dataclass(value, depth)
        elif kind.__module__ == "numpy" and self.numpy(value, depth):
            pass
        else:
            self.value(_encode_unknown(value), depth)

    def decimal(self, value: Decimal | DecimalText) -> None:
        """A decimal as its exact digits, as the encoders write one (REQ-2171): their number, or
        the string of them where exact decimals are on; its NaN and infinities are strings."""
        if self.exact is None:
            from provisa.core.settings_catalog_responses import exact_decimals

            self.exact = exact_decimals()
        written = (
            value.is_finite() and not self.exact if isinstance(value, Decimal) else not self.exact
        )
        text = decimal_text(value) if isinstance(value, Decimal) else str(value)
        self.chunks.append(text if written else f'"{text}"')

    def dataclass(self, value: Any, depth: int) -> None:  # noqa: ANN401 — a dataclass instance
        """Its fields as an object, as orjson writes one: a field named with ``_`` is left out."""
        import dataclasses

        if hasattr(value, "__dict__"):
            fields = dict(value.__dict__)
        else:
            fields = {f.name: getattr(value, f.name) for f in dataclasses.fields(value)}
        self.object({k: v for k, v in fields.items() if not k.startswith("_")}, depth)

    def numpy(self, value: Any, depth: int) -> bool:  # noqa: ANN401 — a numpy value
        """A numpy value as orjson's OPT_SERIALIZE_NUMPY writes it; False for one it does not
        write (a 0-d or non-contiguous array, a complex, string or object dtype)."""
        np = sys.modules["numpy"]
        if isinstance(value, np.ndarray):
            kind = value.dtype.kind
            if value.ndim == 0 or not value.flags.c_contiguous or kind not in "biufM":
                return False
            # Whole numbers, booleans and float64 are Python's own as a list; a float32 or
            # float16 and a datetime64 are written element by element, in their own forms.
            exact = kind in "biu" or value.dtype == np.float64
            self.array(value.tolist() if exact else value, depth)
        elif isinstance(value, np.bool_):
            self.chunks.append("true" if value else "false")
        elif isinstance(value, np.integer):
            self.chunks.append(int.__repr__(int(value)))
        elif isinstance(value, np.floating):
            self.chunks.append(_numpy_float(value))
        elif isinstance(value, np.datetime64):
            if np.isnat(value):
                raise TypeError("unsupported numpy.datetime64 unit: NaT")
            self.chunks.append('"' + _datetime(value.astype("datetime64[us]").item()) + '"')
        else:
            return False
        return True


def dumps(content: Any, *, exact_decimals: bool | None = None) -> bytes:  # noqa: ANN401 — any body a route returns
    """``content`` as JSON bytes, in orjson's compact format: the encoder for what it knows,
    jsonable_encoder for the rest. A body JSON cannot carry is refused by name
    (JsonResponseRefused). A decimal is written as ``exact_decimals`` says, or where a caller
    states nothing as the setting in force does (REQ-2171), one value for the whole body."""
    writer = _Writer(exact_decimals)
    writer.value(content, 0)
    return writer.body()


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
    from provisa.executor.serialize import JsonNumber

    return json.loads(text, parse_float=JsonNumber)


class AppJSONResponse(JSONResponse):
    """The app's JSON response, whose body :func:`dumps` encodes in orjson's compact format."""

    def render(self, content: Any) -> bytes:  # noqa: ANN401 — any body a route returns
        return dumps(content)
