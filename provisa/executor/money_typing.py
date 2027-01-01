# Copyright (c) 2026 SimpleIsHard LLC
# Canary: fc4381ac-d6e8-49f0-9f01-ea03bd54c17f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Money is its number on a JSON surface (REQ-2171), Cypher over HTTP and NL answers alike: a
money column, and a money property of a returned node or relationship, is written as the number
it is, typed by registered column metadata, never by the value."""

from __future__ import annotations

from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from provisa.core.ir_types import to_ir
from provisa.core.numeric_type import DecimalText

if TYPE_CHECKING:
    from provisa.gql.assembler import NumberTexts


async def money_columns(result: Any, result_shape: Any) -> list[bool]:  # REQ-2171
    """For each result column, whether it is money: the governed statement's result shape (a
    registered column's subtype, or an expression money's operators decide) or the engine's own
    type for it names money."""
    from provisa.transpiler.pg_money import MONEY

    shape = None if result_shape is None else await result_shape()
    declared = dict(shape or [])
    types = result.column_types or [None] * len(result.column_names)
    return [
        declared.get(name) == MONEY or (t is not None and str(t).strip().lower() == MONEY)
        for name, t in zip(result.column_names, types, strict=True)
    ]


async def money_rows(result: Any, result_shape: Any) -> list[dict]:  # REQ-2171
    """``result``'s rows as dicts, each money column's value written as its number, and an array
    of decimals' elements as a decimal is."""
    from provisa.executor.serialize import number_value

    flags = await money_columns(result, result_shape)
    arrays = await decimal_arrays(result, result_shape)
    return [
        {
            name: number_value(v) if is_money else decimal_elements(v) if is_array else v
            for name, v, is_money, is_array in zip(
                result.column_names, row, flags, arrays, strict=True
            )
        }
        for row in result.rows
    ]


def _money_digits(value: Any) -> Any:
    """A money's decimal with the two decimals PostgreSQL's numeric of it has, and more only where
    it holds more (another database's money has four)."""
    if not isinstance(value, Decimal) or not value.is_finite():
        return value
    whole, _, fraction = f"{value:f}".partition(".")
    return Decimal(f"{whole}.{fraction.rstrip('0').ljust(2, '0')}")


async def money_digit_rows(result: Any, result_shape: Any) -> list[dict]:  # REQ-2171, REQ-2320
    """``result``'s rows as dicts for a surface that sends a decimal as its digits (Bolt), each
    money column's the same digits whether read of its source or through an engine, which holds
    money as its base, numeric(21,4). The statement's shape is asked for only by an answer that
    holds a decimal."""
    if not any(isinstance(v, Decimal) for row in result.rows for v in row):
        return [dict(zip(result.column_names, row, strict=True)) for row in result.rows]
    flags = await money_columns(result, result_shape)
    return [
        {
            name: _money_digits(v) if is_money else v
            for name, v, is_money in zip(result.column_names, row, flags, strict=True)
        }
        for row in result.rows
    ]


async def decimal_arrays(result: Any, result_shape: Any) -> list[bool]:  # REQ-2171
    """For each result column, whether it is a registered column typed an array of decimals, whose
    elements an engine writes as their digits' strings (``transpiler.native_json``)."""
    from provisa.compiler.result_shape import RegisteredType

    shape = None if result_shape is None else await result_shape()
    declared = dict(shape or [])
    return [
        isinstance(of := declared.get(name), RegisteredType)
        and of.endswith("[]")
        and of.split("(", 1)[0].split("[", 1)[0] == "numeric"
        for name in result.column_names
    ]


#: The registered types whose values are numbers that may be NaN or an infinity.
_NON_FINITE_TYPES = frozenset({"numeric", "float", "double"})


def _may_be_non_finite(data_type: str | None) -> bool:
    """Whether a column registered as ``data_type``, or as an array of it, may hold one. None: a
    column of no registered table (a session's own)."""
    if data_type is None:
        return False
    return to_ir(data_type.split("[", 1)[0]) in _NON_FINITE_TYPES


async def number_texts(
    result: Any,
    result_shape: Any,
    label_map: Any,
    column_types: Mapping[tuple[int, str], str],
) -> NumberTexts:  # REQ-778
    """Where a text of ``result``'s answer is a number, by the registered types
    (``CompilationContext.column_types``)."""
    from provisa.gql.assembler import NumberTexts

    flags = await decimal_arrays(result, result_shape)
    edges: dict[str, frozenset[str]] = {}
    for rms in (
        *label_map.relationships.values(),
        *(r for rs in label_map.aliases.values() for r in rs),
    ):
        if rms.via is not None:
            edges[rms.via.table_name] = edges.get(rms.via.table_name, frozenset()) | {
                prop for prop, kind in rms.via.attribute_types if _may_be_non_finite(kind)
            }
    return NumberTexts(
        columns=frozenset(n for n, held in zip(result.column_names, flags, strict=True) if held),
        nodes={
            nm.label: frozenset(
                prop
                for prop, phys in nm.physical_properties.items()
                if _may_be_non_finite(column_types.get((nm.table_id, phys.lower())))
            )
            for nm in label_map.nodes.values()
        },
        edges=edges,
    )


def decimal_elements(value: Any) -> Any:  # REQ-2171
    """An array of decimals with each element its digits as what writes the answer writes a
    decimal (:class:`DecimalText`); a NaN or an infinity stays its string."""
    if isinstance(value, list):
        return [decimal_elements(v) for v in value]
    if isinstance(value, str) and Decimal(value).is_finite():
        return DecimalText(value)
    return value


def number_properties(
    label_map: Any, number_columns: AbstractSet[tuple[int, str]]
) -> dict[str, frozenset[str]]:  # REQ-2171
    """Each node label's properties whose registered column is declared a number (money, an
    unsized numeric: ``CompilationContext.number_columns``), by the label a returned node
    carries."""
    return {
        nm.label: frozenset(
            prop
            for prop, phys in nm.physical_properties.items()
            if (nm.table_id, phys.lower()) in number_columns
        )
        for nm in label_map.nodes.values()
    }


def number_attributes(label_map: Any) -> dict[str, frozenset[str]]:  # REQ-2171
    """Each junction table's relationship attributes declared a number (``JunctionMapping.
    number_attributes``), by the table name an edge reads from (``Edge.junction_table``)."""
    out: dict[str, frozenset[str]] = {}
    for rms in (
        *label_map.relationships.values(),
        *(r for rs in label_map.aliases.values() for r in rs),
    ):
        if rms.via is not None:
            out[rms.via.table_name] = (
                out.get(rms.via.table_name, frozenset()) | rms.via.number_attributes
            )
    return out


def number_graph_values(
    value: Any, numbered: dict[str, frozenset[str]], numbered_edges: dict[str, frozenset[str]]
) -> Any:  # REQ-2171
    """``value`` with every Node's and Edge's number-declared property written as its number,
    through nested rows, lists, paths and an edge's end nodes."""
    from provisa.executor.serialize import number_value
    from provisa.gql.assembler import Edge, Node, Path

    if isinstance(value, Node):
        # An end stub of an edge's id, or a virtual node (REQ-2168): no registered label to read.
        if not value.properties or value.virtual:
            return value
        for prop in numbered[value.label].intersection(value.properties):
            value.properties[prop] = number_value(value.properties[prop])
        return value
    if isinstance(value, Edge):
        number_graph_values(value.start_node, numbered, numbered_edges)
        number_graph_values(value.end_node, numbered, numbered_edges)
        if value.junction_table is not None:
            for prop in numbered_edges[value.junction_table].intersection(value.properties):
                value.properties[prop] = number_value(value.properties[prop])
        return value
    if isinstance(value, Path):
        for element in (*value.nodes, *value.edges):
            number_graph_values(element, numbered, numbered_edges)
        return value
    if isinstance(value, dict):
        return {k: number_graph_values(v, numbered, numbered_edges) for k, v in value.items()}
    if isinstance(value, list):
        return [number_graph_values(v, numbered, numbered_edges) for v in value]
    return value
