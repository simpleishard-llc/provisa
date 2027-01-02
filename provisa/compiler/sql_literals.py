# Copyright (c) 2026 Kenneth Stott
# Canary: a894ce98-2309-43b3-a88d-9d93e3c6826b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The one rule for writing a value into SQL text as a literal, per dialect.

A value is bound as a driver parameter wherever the target takes one. Where it does not, it is
written with :func:`sql_literal`, which knows each dialect's string escaping: a doubled quote is
the whole rule in standard SQL (PostgreSQL, DuckDB, Trino), while ClickHouse, the MySQL family,
Snowflake, BigQuery and Databricks also read a backslash as an escape. The string rendering is
sqlglot's own per-dialect generator. A value a dialect cannot hold -- a NUL character, a NaN or
infinity where the dialect has no spelling for it, a type with no literal form -- is refused by
name, never written approximately.
"""

from __future__ import annotations

import datetime as _dt
import ipaddress
import json
import math
import uuid
from decimal import Decimal
from typing import Any

from dateutil.relativedelta import relativedelta

from provisa.core.ir_types import (
    CalendarText,
    bytea_hex,
    infinity_of,
    interval_parts,
    iso8601_duration,
    json_instant,
    temporal_text,
)
from provisa.core.numeric_type import decimal_text
from provisa.core.session_terms import string_literal

#: Dialects whose SQL strings follow the standard rule but which sqlglot does not name.
_STANDARD_STRING_DIALECTS = {"pinot": "trino"}

#: NaN and infinity, where the dialect spells them.
_NON_FINITE = {
    "trino": {"nan": "nan()", "inf": "infinity()", "-inf": "-infinity()"},
    "postgres": {
        "nan": "'NaN'::float8",
        "inf": "'Infinity'::float8",
        "-inf": "'-Infinity'::float8",
    },
    "duckdb": {"nan": "'nan'::DOUBLE", "inf": "'inf'::DOUBLE", "-inf": "'-inf'::DOUBLE"},
}


class UnencodableLiteral(ValueError):
    """A value the dialect cannot hold as a SQL literal."""

    def __init__(self, value: Any, dialect: str, reason: str) -> None:
        self.dialect = dialect
        super().__init__(
            f"a {type(value).__name__} value cannot be written as a {dialect} literal: {reason}"
        )


def _string(text: str, dialect: str) -> str:
    import sqlglot.expressions as exp

    if "\x00" in text:
        raise UnencodableLiteral(text, dialect, "it holds a NUL character")
    # A literal made here is no one else's tree: it is rendered as is, never copied first.
    return exp.Literal.string(text).sql(
        dialect=_STANDARD_STRING_DIALECTS.get(dialect, dialect), copy=False
    )


def _typed(text: str, sql_type: str, dialect: str) -> str:
    """``CAST('<text>' AS <type>)`` in the dialect's own spelling."""
    import sqlglot.expressions as exp

    if "\x00" in text:
        raise UnencodableLiteral(text, dialect, "it holds a NUL character")
    cast = exp.cast(exp.Literal.string(text), sql_type)
    return cast.sql(dialect=_STANDARD_STRING_DIALECTS.get(dialect, dialect), copy=False)


def _float(value: float, dialect: str) -> str:
    if math.isfinite(value):
        return repr(value)
    name = "nan" if math.isnan(value) else ("inf" if value > 0 else "-inf")
    spelled = _NON_FINITE.get(dialect, {}).get(name)
    if spelled is None:
        raise UnencodableLiteral(value, dialect, f"{name} has no literal here")
    return spelled


#: The dialects a date or timestamp's infinity and an interval are written for as PostgreSQL's text
#: of them.
_PG_TEXT_READERS = frozenset({"postgres", "duckdb"})

_ADDRESSES = (
    ipaddress.IPv4Address,
    ipaddress.IPv6Address,
    ipaddress.IPv4Interface,
    ipaddress.IPv6Interface,
    ipaddress.IPv4Network,
    ipaddress.IPv6Network,
)


def _temporal(value: Any) -> tuple[str, str] | None:
    """The text and the PostgreSQL type of a date, time, timestamp or interval, an infinity
    included; None for any other value."""
    from provisa.transpiler.pg_type_literals import interval_text

    if isinstance(value, (_dt.timedelta, relativedelta)):
        return interval_text(*interval_parts(value)), "INTERVAL"
    sign = infinity_of(value)
    text = ("infinity" if sign > 0 else "-infinity") if sign else None
    if isinstance(value, _dt.datetime):  # before date: a datetime is a date
        zoned = value.tzinfo is not None and value.utcoffset() is not None
        return text or value.isoformat(), "TIMESTAMPTZ" if zoned else "TIMESTAMP"
    if isinstance(value, _dt.date):
        return text or value.isoformat(), "DATE"
    if isinstance(value, _dt.time):
        return value.isoformat(), "TIME" if value.tzinfo is None else "TIMETZ"
    return None


def _json_scalar(value: Any) -> Any:  # noqa: ANN401, PLR0911 -- one return per value kind
    """A value inside a JSON document as ``json.dumps`` takes it: the text every JSON surface
    writes of it (``executor.serialize``), a float that is no number its name."""
    if isinstance(value, CalendarText):
        return value.iso_text
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytea_hex(value)
    if isinstance(value, (_dt.timedelta, relativedelta)):
        return iso8601_duration(value)
    if isinstance(value, _dt.datetime) and value.tzinfo is not None and not infinity_of(value):
        return json_instant(value)
    if isinstance(value, (_dt.date, _dt.time)):
        return temporal_text(value)
    if isinstance(value, (uuid.UUID, *_ADDRESSES)):
        return str(value)
    if isinstance(value, float) and not math.isfinite(value):
        return float_text(value)
    return value


def _json_text(value: Any) -> str:
    """``value``, a document a driver read into Python values, as its JSON text. A decimal is the
    number of its exact digits; a key that is a list or a document itself, its JSON text."""
    if isinstance(value, dict):
        members = (
            f"{json.dumps(k if isinstance(k, str) else _json_key(k))}: {_json_text(v)}"
            for k, v in value.items()
        )
        return "{" + ", ".join(members) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(map(_json_text, value)) + "]"
    if isinstance(value, Decimal):
        return decimal_text(value) if value.is_finite() else json.dumps(decimal_text(value))
    return json.dumps(_json_scalar(value))


def _json_key(key: Any) -> str:
    said = _json_scalar(key)
    return said if isinstance(said, str) else _json_text(key)


def _bytes(value: bytes, dialect: str) -> str:
    if dialect in ("trino", "duckdb"):
        return f"X'{value.hex()}'"
    if dialect == "postgres":
        return (
            f"'\\x{value.hex()}'"  # bytea's hex input format; standard strings keep the backslash
        )
    raise UnencodableLiteral(value, dialect, "binary values have no literal here")


def sql_literal(value: Any, dialect: str) -> str:  # noqa: PLR0911 -- one return per value kind
    """``value`` as a SQL literal of ``dialect`` (a sqlglot dialect name, or ``pinot``).

    Raises :class:`UnencodableLiteral` for a value the dialect cannot hold, and for a type with
    no literal form."""
    import sqlglot.expressions as exp

    if value is None:
        return "NULL"
    if isinstance(value, bool):  # before int: a bool is an int
        return exp.Boolean(this=value).sql(dialect=_STANDARD_STRING_DIALECTS.get(dialect, dialect))
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _float(value, dialect)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise UnencodableLiteral(value, dialect, "it is not a finite number")
        return str(value)
    if isinstance(value, str):
        return _string(value, dialect)
    temporal = _temporal(value)
    if temporal is not None:
        text, sql_type = temporal
        if dialect not in _PG_TEXT_READERS and (sql_type == "INTERVAL" or infinity_of(value)):
            raise UnencodableLiteral(value, dialect, f"{text} has no literal here")
        return _typed(text, sql_type, dialect)
    if isinstance(value, (uuid.UUID, *_ADDRESSES)):
        return _string(str(value), dialect)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return _bytes(bytes(value), dialect)
    if isinstance(value, (dict, list, tuple)):
        return _string(_json_text(value), dialect)
    raise UnencodableLiteral(value, dialect, "the type has no literal form")


def float_text(value: float) -> str:
    """``value`` as the text an engine reads a double from: its shortest exact digits, or the name
    PostgreSQL, Trino and DuckDB alike give one that is no number."""
    if math.isfinite(value):
        return repr(value)
    return "NaN" if math.isnan(value) else "Infinity" if value > 0 else "-Infinity"


def literal_expr(value: Any) -> Any:  # noqa: PLR0911 -- one return per value kind  # REQ-913
    """``value`` as a PostgreSQL literal expression: what :func:`sql_literal` writes for
    ``postgres``, as a node, so a statement takes it without a text step. A float is typed DOUBLE
    PRECISION (a bare ``2.0`` is a numeric literal); non-finite ones are spelled as PostgreSQL
    spells them.

    Raises :class:`UnencodableLiteral` as :func:`sql_literal` does."""
    import sqlglot.expressions as exp

    def string(text: str) -> exp.Expression:
        if "\x00" in text:
            raise UnencodableLiteral(text, "postgres", "it holds a NUL character")
        return string_literal(text, text)  # REQ-2086

    def typed(text: str, sql_type: exp.DType) -> exp.Expression:
        # The type as its node, not a spelling: a spelling is read by the SQLGlot parser.
        return exp.cast(string(text), exp.DataType.build(sql_type))

    if value is None:
        return exp.Null()
    if isinstance(value, bool):  # before int: a bool is an int
        return exp.Boolean(this=value)
    if isinstance(value, int):
        return exp.Literal.number(value)
    if isinstance(value, float):
        if math.isfinite(value):
            return exp.Literal.number(float_text(value))
        return typed(float_text(value), exp.DType.DOUBLE)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise UnencodableLiteral(value, "postgres", "it is not a finite number")
        return exp.Literal.number(str(value))
    if isinstance(value, str):
        return string(value)
    temporal = _temporal(value)
    if temporal is not None:
        text, sql_type = temporal
        return typed(text, exp.DType[sql_type])
    if isinstance(value, (uuid.UUID, *_ADDRESSES)):
        return string(str(value))
    if isinstance(value, (bytes, bytearray, memoryview)):
        return exp.Literal.string(f"\\x{bytes(value).hex()}")  # bytea's hex input format
    if isinstance(value, (dict, list, tuple)):
        return string(_json_text(value))
    raise UnencodableLiteral(value, "postgres", "the type has no literal form")
