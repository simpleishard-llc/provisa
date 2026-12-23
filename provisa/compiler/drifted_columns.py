# Copyright (c) 2026 Kenneth Stott
# Canary: 871a10f3-d9bc-4b9e-abac-64e0b8ea1ecf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Reads of a column whose type at its source is no longer the one recorded, refused (REQ-2320).

``provisa.api.column_drift`` finds such a column and the build marks its row (``drifted_to``).
Every statement in physical names that references one is refused by the column's name."""

# Requirements: REQ-2320

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import sqlglot.expressions as exp

from provisa.compiler.native_nested import reads_any, resolve_column, scope_of
from provisa.core.json_refusal import JsonColumnDrift
from provisa.core.native_types import natively_nested

#: What a drifted column is refused with: its table, its name, its recorded type and its type now.
Drifted = tuple[str, str, str, str]
#: (schema, physical table) lowercased -> {column name as emitted SQL spells it, lowercased: ...}.
DriftedColumns = dict[tuple[str, str], dict[str, Drifted]]


def recorded_type(column: Mapping[str, Any]) -> str:
    """The type ``column``'s row records it with: its native type where that is an array, a struct
    or a map, which it is cast by, else its data type (REQ-1426: never absent)."""
    native = column.get("native_type")
    return native if natively_nested(native) else column["data_type"]


def drifted(table_name: str, column: Mapping[str, Any]) -> Drifted | None:
    """What ``column``, a row of ``table_name``, is refused with; None where it has not drifted."""
    current = column.get("drifted_to")
    if current is None:
        return None
    return (table_name, column["column_name"], recorded_type(column), current)


def refuse_drifted_reads(tree: exp.Expr, columns: DriftedColumns) -> None:
    """Refuse the statement ``tree`` (PostgreSQL dialect, physical table names) where it
    references a drifted column, naming it."""
    from provisa.compiler.sql_rewrite import _scope_tables

    if not reads_any(tree, columns):
        return
    for col in tree.find_all(exp.Column):
        scope = scope_of(col)
        if scope is None or isinstance(col.this, exp.Star):
            continue
        found = resolve_column(col, _scope_tables(scope), columns)
        if found is not None:
            raise JsonColumnDrift(*found)


__all__ = ["Drifted", "DriftedColumns", "drifted", "recorded_type", "refuse_drifted_reads"]
