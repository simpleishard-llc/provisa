# Copyright (c) 2026 Kenneth Stott
# Canary: fb7fd9b3-6a87-496b-b235-3c2566f636ca
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The rows of a statement's result as a command answers them (REQ-1159): each value checked against
its declared type as the source returned it, then written as that type is on every JSON surface.

The order matters for a number: a Decimal, and a float's NaN or infinity, is written as text, and
text is not of a declared number type. A numeric with no declared size is floating point (REQ-1961):
a finite one a JSON number, a special its text (REQ-2171). A sized one is its exact digits, a number
or their string as the setting says (REQ-2171, JSON FORM SETTINGS), and money is a number. A column
declared text is text under either value.
"""

# Requirements: REQ-1159, REQ-1961, REQ-2171

from __future__ import annotations

import math
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from provisa.core.ir_types import subtype_of, to_ir
from provisa.core.json_refusal import JsonValueRefused
from provisa.core.numeric_type import decimal_text, numeric_size
from provisa.executor.result import QueryResult, ResultStream
from provisa.executor.serialize import (
    FLOAT_SPECIALS,
    decimal_value,
    float_value,
    number_value,
    result_records,
)

#: What a command's implementation answers: rows as a service gave them, or a statement's result,
#: whose values are still the source's own.
type Answer = list[dict] | ResultStream

_FLOATS = frozenset({"float", "double"})


def _is_floating(declared: str) -> bool:
    """Whether the declared type is floating point: a float, a double, a numeric with no size."""
    ir = to_ir(declared)
    if ir in _FLOATS:
        return True
    return ir == "numeric" and subtype_of(declared) is None and numeric_size(declared) is None


def _decimal_as(value: Decimal, field: str, declared: str) -> object:
    """A source's Decimal as JSON writes a column of the type ``declared``, a number type or text."""
    if to_ir(declared) == "text":
        return decimal_text(value)
    if subtype_of(declared) == "money":
        return number_value(value)
    if not _is_floating(declared):
        return decimal_value(value, None)  # what writes the answer reads the setting
    number = float(value)
    if value.is_finite() and math.isinf(number):
        raise JsonValueRefused(field, f"holds {value:E}, past the range of its type, {declared}")
    return float_value(number, float4=False)


def _checked(
    read: object,  # object-ok: a value as the source returned it
    written: object,  # object-ok: the same value as JSON writes it
    declared: str,
) -> object:
    """What of a value is checked against its declared type: a number JSON writes as text is
    checked as the number the source returned, unless the column is declared text, which a
    Decimal's digits are. Any other value is checked as written (a date, a uuid: text)."""
    if not isinstance(written, str) or not isinstance(read, (float, Decimal)):
        return written
    if isinstance(read, Decimal) and to_ir(declared) == "text":
        return written
    return read


def written_rows(result: ResultStream, types: Mapping[str, str]) -> tuple[list[dict], list[dict]]:
    """``result``'s rows as (checked, written): the values its contract is checked with, and the
    rows the command answers. ``types`` is each column's declared type, by its name; a column it
    does not name is written as the source typed it."""
    read = QueryResult(
        rows=result.rows, column_names=result.column_names, column_types=result.column_types
    )
    written = result_records(read)
    checked: list[dict] = []
    for values, record in zip(read.rows, written, strict=True):
        check = dict(record)
        for name, value in zip(read.column_names, values, strict=True):
            declared = types.get(name)
            if declared is None:
                continue
            check[name] = _checked(value, record[name], declared)
            if isinstance(value, Decimal) and to_ir(declared) in (*_FLOATS, "numeric", "text"):
                record[name] = _decimal_as(value, name, declared)
        checked.append(check)
    return checked, written


def returned_table_types(fn: dict, state: Any, role_id: str | None) -> dict[str, str]:
    """The registered type of each column of the table ``fn`` returns the rows of (``returns``:
    schema.table), as the calling role reads it; none when it returns no registered table the role
    reads, whose rows have no declared type."""
    schema, _, table = (fn.get("returns") or "").partition(".")
    if not table or role_id is None:
        return {}
    ctx = state.contexts.get(role_id)
    if ctx is None:
        return {}
    for meta in ctx.tables.values():
        if (meta.schema_name, meta.original_table_name or meta.table_name) != (schema, table):
            continue
        where_values = ctx.where_values[meta.table_id]
        return {
            name: "money" if name in where_values and where_values[name].money else data_type
            for name, data_type in ctx.aggregate_columns[meta.table_id]
        }
    return {}


def engine_rows(rows: list[dict], types: Mapping[str, str]) -> list[dict]:
    """Written rows as an engine takes them back as literals: a float column's NaN and infinities
    are the floats their text names, not text among numbers."""
    floating = {name for name, declared in types.items() if _is_floating(declared)}
    return [
        {
            name: float(value)
            if name in floating and isinstance(value, str) and value in FLOAT_SPECIALS
            else value
            for name, value in row.items()
        }
        for row in rows
    ]
