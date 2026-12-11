# Copyright (c) 2026 Kenneth Stott
# Canary: 6f1d8b2e-4a7c-4e93-b0d5-2c8e9a1f7b34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Settling a column against what it natively is (REQ-1965), for every way a table is registered.

A column that is natively an array, a struct or a map registers as ``json`` and carries the
hidden attributes its native type states (array depth, element type, native type and whose
spelling that is). Registering one as any other type is refused by name
(``schema.column_natively_nested``). Admin registration states the native type from the source's
listing; a configuration states it as the column's declared ``data_type`` (REQ-1426: the config
carries the source's type, and nothing infers it), or, in the form a stored model is read back
in, as the column's ``native_type``. Either way the decision is ``column_typing``'s alone.
"""

# Requirements: REQ-1965, REQ-1426

from __future__ import annotations

from typing import Any

from provisa.core.ir_types import column_typing
from provisa.core.native_types import natively_nested, parse_native_type

NATIVELY_NESTED_CODE = "schema.column_natively_nested"


class NativelyNestedRefused(ValueError):
    """A natively nested column registered as a type other than ``json`` (REQ-1965)."""

    code = NATIVELY_NESTED_CODE

    def __init__(self, column: str, native_type: str, data_type: str | None) -> None:
        self.params = {"column": column, "native_type": native_type, "type": str(data_type)}
        super().__init__(
            f"Cannot register: column {column} is natively {native_type} at its source, so its "
            f"type is json, not {data_type}."
        )


def settle_natively_nested(column: Any, native: Any) -> None:
    """Record on ``column`` the hidden attributes ``native`` states for it (an
    ``AvailableColumnType`` the source listed, or a ``ColumnTyping``): ``native`` is natively
    nested. Refused by name when ``column`` is registered as any type but ``json``."""
    if (column.data_type or "").lower() != "json":
        raise NativelyNestedRefused(column.name, native.native_type, column.data_type)
    column.array_depth = native.array_depth
    column.element_type = native.element_type
    column.native_type = native.native_type
    column.native_platform = native.native_platform


def settle_declared_columns(columns: list[Any], platform: str | None) -> None:
    """Settle a configuration's declared columns (REQ-1965, REQ-1426). ``platform`` is the kind
    of the table's source, whose spelling a declared type is; None for a table with no source of
    its own (a derived view, expanded into the statement that reads it), whose native value no
    source stores, so nothing is ever cast into it.

    A column declared with a natively nested type (``bigint[]``, ``array(varchar)``,
    ``map(varchar, integer)``) registers as ``column_typing`` says, ``json`` with its hidden
    attributes. A column carrying a natively nested ``native_type`` (a stored model read back)
    must be ``json``. A parameter (REQ-1986: an argument, not a column) and an embedding
    (REQ-424: the native array a similarity search reads) are exempt, as at registration."""
    for column in columns:
        if column.native_filter_type is not None or column.embedding:
            continue
        if column.native_type:
            if natively_nested(column.native_type):
                settle_natively_nested(column, column)
            continue
        if not column.data_type or not parse_native_type(column.data_type).nested:
            continue
        typing = column_typing(column.data_type, platform)
        column.data_type = typing.data_type
        settle_natively_nested(column, typing)
