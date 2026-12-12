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
(REQ-2171): a nullable value, and a float or float array as every JSON body writes it."""

# Requirements: REQ-2171, REQ-2398

from __future__ import annotations

from typing import Any

from provisa.core.ir_arrays import ArrayType, array_of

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


def float_array_of(type_name: str) -> ArrayType | None:
    """The float array the IR type ``type_name`` spells, or None when it spells none."""
    typed = array_of(type_name)
    return typed if typed is not None and typed.element in FLOAT_TYPES else None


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
        if (array := float_array_of(ir_type)) is not None
    }
