# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0e6c1d-93f4-4a7e-8d25-71c6a4f0be38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The key a table's rows are told apart by in the graph (REQ-392, REQ-394).

It is the model's: resolved from the registry's columns and relationships, whoever may read them.
Resolved from what one role is served, a role not served the key would be given another column, by
which two rows are one node."""

# Requirements: REQ-392, REQ-394

from __future__ import annotations

from collections.abc import Hashable, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from provisa.compiler.sql_types import key_list

if TYPE_CHECKING:
    from provisa.compiler.introspect import ColumnMetadata

_ID_EXACT = {"id", "_id", "pk", "oid"}
_ID_SUFFIX = ("_id", "_pk", "_oid")
_ID_PREFIX = ("id_",)


def node_keys(
    tables: Iterable[Mapping],
    relationships: Iterable[Mapping],
    column_types: Mapping[int, Iterable[ColumnMetadata]],
) -> dict[int, tuple[str, ...]]:
    """Table id -> the columns of its key, in key order, for each registered table that has a
    column to be told by. ``column_types``: the columns its source has; a registered one it lacks (a field
    only GraphQL has) is no key unless it is declared one."""
    held: dict[int, list[dict]] = {}
    for table in tables:
        has = {c.column_name.lower() for c in column_types.get(table["id"], ())}
        held.setdefault(
            table["id"],
            [
                c
                for c in table["columns"]
                if c.get("is_primary_key") or c["column_name"].lower() in has
            ],
        )
    targets = _relationship_targets(held, relationships)
    return {
        table_id: registered_key(table_id, columns, targets)
        for table_id, columns in held.items()
        if _no_arguments(columns)
    }


def _no_arguments(columns: Iterable[dict]) -> list[dict]:
    """``columns`` without the table's parameters: an argument is no key."""
    return [c for c in columns if not c.get("native_filter_type")]


def _relationship_targets(
    held: Mapping[int, list[dict]], relationships: Iterable[Mapping]
) -> dict[Any, str]:
    """Table id -> the target column of the first relationship that reaches one row of it, which
    is its key. A join onto a parameter binds an argument (REQ-1986), and names none."""
    targets: dict[Any, str] = {}
    for rel in relationships:
        source, target, column = (
            rel["source_table_id"],
            rel["target_table_id"],
            rel.get("target_column"),
        )
        if source not in held or target not in held or not rel.get("source_column") or not column:
            continue
        if rel["cardinality"] not in ("many-to-one", "one-to-one"):
            continue
        if {c["column_name"] for c in _no_arguments(held[target])}.issuperset(key_list(column)):
            targets.setdefault(target, column)
    return targets


def registered_key(
    table: Hashable, columns: list[dict], targets: Mapping[Any, str]
) -> tuple[str, ...]:
    """The key of ``table``, of the registered ``columns``: its primary key, else what
    :func:`resolve_id_column` resolves."""
    columns = _no_arguments(columns)
    primary = tuple(c["column_name"] for c in columns if c.get("is_primary_key"))
    return primary or key_list(
        resolve_id_column(table, [c["column_name"] for c in columns], targets)
    )


def resolve_id_column(
    table: Hashable,
    col_names: list[str],
    targets: Mapping[Any, str],
    user_pks: list[str] | None = None,
) -> str:
    """Return the primary-key column name for a node type.

    Resolution order (first match wins):
    0. User-designated PK columns (first entry if multiple).
    1. The column named in a JoinMeta.target_column — only set for many-to-one/one-to-one
       joins, where the target column is the actual PK of the target table.
    2. Exact match against known id names: id, _id, pk, oid.
    3. Single column ending in _id / _pk / _oid (unambiguous).
    4. Single column starting with id_.
    5. First column in the column list.

    A table with no column to resolve one from is refused, naming it: its node has no identity,
    and none is invented for it.
    """
    # 0. User-designated PK
    if user_pks:
        return user_pks[0]

    # 1. Explicit join target — only populated for many-to-one/one-to-one cardinality, so
    # target_column is the actual PK (not a FK from a one-to-many join).
    if table in targets:
        return targets[table]

    # 2. Exact known names
    for col in col_names:
        if col.lower() in _ID_EXACT:
            return col

    # 3. Unambiguous suffix match
    suffix_matches = [c for c in col_names if c.lower().endswith(_ID_SUFFIX)]
    if len(suffix_matches) == 1:
        return suffix_matches[0]

    # 4. Unambiguous prefix match
    prefix_matches = [c for c in col_names if c.lower().startswith(_ID_PREFIX)]
    if len(prefix_matches) == 1:
        return prefix_matches[0]

    # 5. First column
    if col_names:
        return col_names[0]

    raise ValueError(f"{table!r} has no column to identify its rows by: it is no graph node")
