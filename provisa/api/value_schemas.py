# Copyright (c) 2026 Kenneth Stott
# Canary: 547990b1-2a4b-46cf-84d5-77b63c58eb28
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""JSON Schemas of served values, shared by the OpenAPI descriptions of REST and JSON:API
(REQ-2171): a nullable value, and a float, a float array, a bigint and a JSON value as every JSON
body writes them."""

# Requirements: REQ-2171, REQ-2398, REQ-1159, REQ-1961, REQ-1867, REQ-1924

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from provisa.api.command_fields import CommandField
from provisa.api.data.action_governance import contract_columns
from provisa.core.ir_arrays import ArrayType, array_of
from provisa.core.ir_types import subtype_of, to_ir
from provisa.core.models import queried_name
from provisa.core.numeric_type import numeric_size

#: REQ-2171 (amended 2026-12-11): the IR's float types (real, double precision). Every JSON surface
#: writes a finite float as its shortest JSON number and NaN, Infinity and -Infinity as those
#: strings, a column's value and an array's element (declared a GraphQL String) alike.
FLOAT_TYPES = frozenset({"float", "double"})
FLOAT_SCHEMA: dict[str, Any] = {
    "anyOf": [
        {"type": "number", "format": "double"},
        {"type": "string", "enum": ["NaN", "Infinity", "-Infinity"]},
    ]
}
#: A bigint is a JSON number with all its digits (REQ-1867).
BIGINT_SCHEMA: dict[str, Any] = {"type": "integer", "format": "int64"}
#: A JSON column holds any JSON value: an object, an array, a scalar (REQ-1924).
JSON_SCHEMA: dict[str, Any] = {"description": "JSON"}


def nullable(schema: dict[str, Any]) -> dict[str, Any]:
    """``schema`` widened to admit null; a JSON value (no ``type``) and a schema already widened
    do."""
    if "anyOf" in schema:
        if {"type": "null"} in schema["anyOf"]:
            return schema
        return {**schema, "anyOf": [*schema["anyOf"], {"type": "null"}]}
    if "type" not in schema or isinstance(schema["type"], list):
        return schema
    out = {**schema, "type": [schema["type"], "null"]}
    if "enum" in out:
        out["enum"] = [*out["enum"], None]
    return out


def float_array_of(type_name: str, *, exact_decimals: bool) -> ArrayType | None:
    """The float array the IR type ``type_name`` spells, or None when it spells none. Where
    ``exact_decimals`` is off a decimal is written as a number too, its NaN and infinities as the
    same strings (REQ-2171, JSON FORM SETTINGS): an array of them is one."""
    typed = array_of(type_name)
    if typed is None:
        return None
    if typed.element in FLOAT_TYPES:
        return typed
    return None if exact_decimals or not _is_numeric(typed.element) else typed


def float_array_schema(array: ArrayType) -> dict[str, Any]:
    """The schema of a value of the float array ``array``, nested to its depth: each element a
    JSON number or one of the float specials' strings, as the body writes it (REQ-2171). An
    element, at any level, may be null; the array itself is not (:func:`nullable` widens it)."""
    schema = FLOAT_SCHEMA
    for _ in range(array.depth):
        schema = {"type": "array", "items": nullable(schema)}
    return schema


def float_array_fields(ctx: Any, table_id: int) -> dict[str, ArrayType]:
    """The GraphQL fields of table ``table_id`` that are float arrays (REQ-2171), each with its
    type, from the context's typed array columns (REQ-2398) by their physical names."""
    return {
        ctx.physical_to_gql[(table_id, physical)]: array
        for physical, ir_type in ctx.array_columns[table_id].items()
        if (array := float_array_of(ir_type, exact_decimals=ctx.exact_decimals)) is not None
    }


def _is_numeric(data_type: str) -> bool:
    """Whether the IR type ``data_type`` is a numeric, sized or not. Money, which holds no NaN, is
    not."""
    return to_ir(data_type) == "numeric" and subtype_of(data_type) is None


def _served_as_float(data_type: str, *, exact_decimals: bool) -> bool:
    """Whether a value of the IR type ``data_type`` is written as a number whose NaN and infinities
    are the same strings: a float or double, a numeric with no size (REQ-1961), and where
    ``exact_decimals`` is off a sized one (REQ-2171, JSON FORM SETTINGS)."""
    if to_ir(data_type) in FLOAT_TYPES:
        return True
    return _is_numeric(data_type) and (not exact_decimals or numeric_size(data_type) is None)


def _fields_of(ctx: Any, table_id: int, of_type: Callable[[str], bool]) -> frozenset[str]:
    """The GraphQL fields of table ``table_id`` whose column type ``of_type`` holds for, from the
    context's column types. A money column is registered as its base, a numeric, and is none."""
    where_values = ctx.where_values[table_id]
    return frozenset(
        ctx.physical_to_gql[(table_id, physical)]
        for physical, data_type in ctx.aggregate_columns[table_id]
        if of_type(data_type) and not (physical in where_values and where_values[physical].money)
    )


def float_fields(ctx: Any, table_id: int) -> frozenset[str]:
    """The GraphQL fields of table ``table_id`` written as floating point, so a float special too
    (REQ-2171): a float, a double, an unsized numeric, and a sized one where ``exact_decimals`` is
    off."""
    return _fields_of(
        ctx, table_id, lambda t: _served_as_float(t, exact_decimals=ctx.exact_decimals)
    )


def float_aggregate_fields(ctx: Any, table_id: int) -> frozenset[str]:
    """The GraphQL fields of table ``table_id`` whose average, deviation and variance may be a float
    special (REQ-2171), and whose sum may unless it is exact (:func:`exact_numeric_fields`): those
    of :func:`float_fields`, and a sized numeric, which holds a NaN."""
    return _fields_of(
        ctx,
        table_id,
        lambda t: _served_as_float(t, exact_decimals=ctx.exact_decimals) or _is_numeric(t),
    )


def exact_numeric_fields(ctx: Any, table_id: int) -> frozenset[str]:
    """The GraphQL fields of table ``table_id`` that are sized numerics, whose sum is written as
    the column is: the string of its exact digits (REQ-1961). None where ``exact_decimals`` is off
    (REQ-2171): the sum is a number, as the column is."""
    if not ctx.exact_decimals:
        return frozenset()
    return _fields_of(ctx, table_id, lambda t: _is_numeric(t) and numeric_size(t) is not None)


def command_table_id(cf: CommandField, ctx: Any) -> int | None:
    """The registered table whose rows the command returns, None for rows of its own."""
    row_type = cf.row_type
    if row_type is None:
        return None
    for table in ctx.tables.values():
        if table.type_name == row_type.name:
            return table.table_id
    return None


def _output_columns(cf: CommandField) -> list[dict]:
    """The command's declared output columns (REQ-1159); one that declares none has no typed row."""
    columns = contract_columns(cf.definition)
    return [] if columns is None else columns


def command_float_fields(cf: CommandField, ctx: Any) -> frozenset[str]:
    """The floats among a command's row fields (REQ-2171), from its column types: the registered
    table's whose rows it returns, else its declared output columns' (REQ-1159). The GraphQL
    schema does not say: money is a GraphQL Float as well."""
    table_id = command_table_id(cf, ctx)
    if table_id is not None:
        return float_fields(ctx, table_id)
    return frozenset(
        queried_name(c)
        for c in _output_columns(cf)
        if _served_as_float(c["type"], exact_decimals=ctx.exact_decimals)
    )


def command_float_arrays(cf: CommandField, ctx: Any) -> dict[str, ArrayType]:
    """The float arrays among a command's row fields (REQ-2171), from its column types, as
    :func:`command_float_fields` reads them. The GraphQL schema does not say: it declares a float
    array's element, and any array a command declares, a String."""
    table_id = command_table_id(cf, ctx)
    if table_id is not None:
        return float_array_fields(ctx, table_id)
    return {
        queried_name(c): array
        for c in _output_columns(cf)
        if (array := float_array_of(c["type"], exact_decimals=ctx.exact_decimals)) is not None
    }
