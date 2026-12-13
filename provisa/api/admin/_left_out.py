# Copyright (c) 2026 Kenneth Stott
# Canary: 5351d2fe-23ed-4552-83e6-a7e421ce7d46
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a table save leaves out (REQ-1320, REQ-1361).

A ``TableInput`` field a client does not send arrives UNSET. An update keeps the stored value of
each (:func:`keep_left_out`); a registration gives each its starting value
(:func:`register_left_out`). A value is cleared only by sending it: null, or an empty list. Both
run before anything else reads the input, so every later step sees a whole table."""

# Requirements: REQ-1320, REQ-1361, REQ-1318

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Any

import strawberry

if TYPE_CHECKING:
    from collections.abc import Mapping

    from provisa.api.admin.types import ColumnInput, TableInput


def _settings(input_: Any) -> dict[str, Any]:
    """The fields of ``input_`` a save may leave out, each with what a registration gives it."""
    from provisa.api.admin.types import REGISTERS_AS

    return {
        f.name: f.metadata[REGISTERS_AS]
        for f in dataclasses.fields(input_)
        if REGISTERS_AS in f.metadata
    }


def _registered(registers_as: Any) -> Any:
    return registers_as() if callable(registers_as) else registers_as


def _camel(name: str) -> str:
    first, *rest = name.split("_")
    return first + "".join(part.capitalize() for part in rest)


def null_setting(input_: "TableInput") -> str | None:
    """The first setting ``input_`` gives as null that cannot be null, by its GraphQL name."""
    for at, part in (("", input_), *((f"{c.name}.", c) for c in input_.columns)):
        for name, registers_as in _settings(part).items():
            if registers_as is not None and getattr(part, name) is None:
                return at + _camel(name)
    return None


def _fill(input_: Any, stored: "Mapping[str, Any]") -> None:
    for name, registers_as in _settings(input_).items():
        if getattr(input_, name) is strawberry.UNSET:
            setattr(input_, name, stored.get(name, _registered(registers_as)))


def register_left_out(input_: "TableInput") -> None:
    """Give each setting ``input_`` leaves out what a new table has."""
    _fill(input_, {})
    for column in input_.columns:
        register_column_left_out(column)


def register_column_left_out(column: "ColumnInput") -> None:
    """Give each setting ``column`` leaves out what a new column has."""
    _fill(column, {})


def keep_left_out(input_: "TableInput", stored: "Mapping[str, Any]") -> dict[str, Any] | None:
    """Give each setting ``input_`` leaves out what ``stored``, the table's registration
    (``table_repo.get_by_name``), has. A column the table does not have yet is a new one.

    A view is defined by SQL or by the metrics it is composed of, never both (REQ-1318), so its
    definition is kept or replaced whole: metrics given replace the SQL, and SQL given replaces the
    metrics. SQL given as stored is no change, since a form sends back the SQL the metrics were
    compiled to. Returned: the stored metrics when the view keeps them."""
    metrics = stored["view_metrics"] or None
    if input_.view_metrics is strawberry.UNSET:
        input_.view_metrics = None
        if input_.view_sql not in (strawberry.UNSET, stored["view_sql"]):
            metrics = None
    elif input_.view_metrics is not None:
        metrics = None
        if input_.view_sql is strawberry.UNSET:
            input_.view_sql = None
    else:
        metrics = None
    _fill(input_, _stored_settings(stored))
    held = {c["column_name"]: c for c in stored["columns"]}
    for column in input_.columns:
        if column.name in held:
            _fill(column, _stored_column(column, held[column.name]))
        else:
            register_column_left_out(column)
    return metrics


def _stored_settings(stored: "Mapping[str, Any]") -> dict[str, Any]:
    """The table's stored settings as its input states them: each by the mappers the editor's own
    read and save of a table use."""
    from provisa.api.admin._row_mappers import _delta_type_from_row, _live_type_from_row
    from provisa.api.admin.types import DeltaConfigInput, UniqueConstraintInput
    from provisa.api.mcp.table_edit import live_input

    # A NULL in a column written before its setting had one reads as a new table's value, as the
    # table's own read answers it (schema_helpers), so it is left for _fill to give.
    found = {name: value for name, value in stored.items() if value is not None}
    found["unique_constraints"] = [
        UniqueConstraintInput(name=u["name"], columns=list(u["columns"]))
        for u in stored["unique_constraints"] or []
    ]
    found["live"] = live_input(_live_type_from_row(stored["live"]))
    delta = _delta_type_from_row(stored["delta"])
    found["delta"] = None if delta is None else DeltaConfigInput(**vars(delta))
    return found


def _stored_column(given: "ColumnInput", held: "Mapping[str, Any]") -> dict[str, Any]:
    from provisa.api.admin.types import mask_entry_types
    from provisa.api.mcp.table_edit import mask_inputs

    found = {name: value for name, value in held.items() if value is not None}
    found["masks"] = mask_inputs(mask_entry_types(held["masks"] or []))
    if given.data_type not in (strawberry.UNSET, held["data_type"]):
        # REQ-2171, REQ-1908: a subtype and an epoch unit say how the stored type is held; a column
        # given another type keeps neither.
        found.pop("subtype", None)
        found.pop("epoch_unit", None)
    return found
