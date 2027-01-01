# Copyright (c) 2026 Kenneth Stott
# Canary: d2718f7a-f428-4a00-9b29-b6308a70594b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The type a source itself gives a column, as recorded (``table_columns.listed_type``, REQ-2320).

It is kept apart from the column's ``data_type``, which a steward or a configuration may set to
another: a column has drifted when its source's type is no longer the one recorded, never because
the model's type differs from it."""

# Requirements: REQ-2320

from __future__ import annotations

import re
from typing import Any, NamedTuple

from provisa.core.ir_types import column_typing, is_ir_type, subtype_of, to_ir
from provisa.core.native_types import natively_nested

#: A column, as the model names it: its source, schema, table and name.
ColumnKey = tuple[str, str, str, str]


class Listed(NamedTuple):
    """A column's type as its source was found to give it. ``by``: the engine that listed it, in
    whose spelling it is; None where the source's own driver or reader did."""

    type: str
    by: str | None = None


#: The source types whose column listing is not the source's: a fixed one the registration form
#: offers (``schema_query._introspect_available_columns``), or the model's own columns read back
#: (``schema_query._remote_source_columns``).
_NOT_THE_SOURCES = frozenset(
    {"graphql_remote", "grpc_remote", "ingest", "kafka", "rss", "websocket"}
)


def states_types(source_id: str, schema_name: str, source_type: str | None) -> bool:
    """Whether a listing of this source's columns says what types the SOURCE gives them. A built-in
    source's tables are Provisa's own, registered with each release, and a log table's columns are
    its log's format's (REQ-2451)."""
    from provisa.core.db import SEEDED_SOURCE_IDS
    from provisa.core.table_log import HELD_SCHEMA

    return (
        source_id not in SEEDED_SOURCE_IDS
        and schema_name != HELD_SCHEMA
        and source_type not in _NOT_THE_SOURCES
    )


def listed_of(column: Any) -> Listed | None:
    """The type ``column``, as a listing gives it (``AvailableColumnType``), has at its source: the
    source's own spelling where the listing keeps it -- an unsized numeric's is ``numeric``, whose
    size in the model was measured from its values (REQ-826). None: listed untyped."""
    spelling = column.native_type or column.data_type
    return Listed(spelling, column.listed_by) if spelling else None


def _nested(spelling: str) -> bool:
    """Whether a type is compared by its shape: an array, or one no IR type names."""
    if column_typing(spelling).array_depth:
        return True
    return natively_nested(spelling) and not is_ir_type(spelling)


_SIZE = re.compile(r"\(([^()]*)\)")


def _scalar(spelling: str) -> tuple[str, str | None, tuple[str, ...]]:
    """What a scalar spelling says: its IR type, its subtype and the size it gives."""
    size = _SIZE.search(spelling)
    given = tuple(part.strip() for part in size[1].split(",")) if size else ()
    return to_ir(spelling), subtype_of(spelling), given


def differs(recorded: Listed, current: Listed) -> bool | None:
    """Whether ``current`` is another type than ``recorded``, by what they say and not how they
    are spelled: ``int4[]`` is ``integer[]``. None where the two cannot be told apart from two
    listers' views of one type: an engine gives a source's unsized numeric as a double, and leaves
    out the length of a varchar."""
    was, now = recorded.type.strip().lower(), current.type.strip().lower()
    same_lister = recorded.by == current.by
    if was == now:
        return False
    if _nested(was) and _nested(now):
        before, after = column_typing(was), column_typing(now)
        if before.array_depth != after.array_depth:
            return True
        if before.array_depth and before.element_type == after.element_type:
            return False
        # Another element, or a struct, a map or a named type of another spelling: another type
        # to one lister, and to two perhaps their own names for one.
        return True if same_lister else None
    if not same_lister:
        return None
    if _nested(was) or _nested(now) or not (is_ir_type(was) and is_ir_type(now)):
        return True
    return _scalar(was) != _scalar(now)


__all__ = ["ColumnKey", "Listed", "differs", "listed_of", "states_types"]
