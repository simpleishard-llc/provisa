# Copyright (c) 2026 Kenneth Stott
# Canary: 3e9a7c52-8d14-4b0f-b2a6-6c1f5d8e0a47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Reads of a natively array, struct or map column, marked for the datasource cast (REQ-1965).

Semantic SQL sees such a column as JSON. Its source holds a native value, so every read of it in
the physical statement is wrapped in the marker ``provisa.transpiler.native_json`` resolves, once
the routed backend is known, into that backend's own to-JSON expression. This runs in both
physical rewrites, beside the epoch translation (REQ-1908), so it is derived with the governed
statement and kept with it -- never per request (REQ-1877).
"""

from __future__ import annotations

import sqlglot.expressions as exp

from provisa.transpiler.native_json import MARKER, NestedColumn, marked_column, native_json_marker

# (schema, physical table) lowercased -> {column name as emitted SQL spells it, lowercased:
# its hidden attributes}, for every registered column that is natively nested at its source.
NestedColumns = dict[tuple[str, str], dict[str, NestedColumn]]


def _resolve(
    col: exp.Column, tables: dict[str, tuple[str, str]], nested_columns: NestedColumns
) -> NestedColumn | None:
    name = col.name.lower()
    if col.table:
        phys = tables.get(col.table.lower())
        return (nested_columns.get(phys) or {}).get(name) if phys else None
    # Unqualified: SQL binds it to the one in-scope table that has it.
    owners = [
        nested_columns[phys][name]
        for phys in set(tables.values())
        if name in nested_columns.get(phys, {})
    ]
    return owners[0] if len(owners) == 1 else None


def _is_write_target(col: exp.Column, scope: exp.Expr) -> bool:
    if isinstance(scope, exp.Insert):
        return col.find_ancestor(exp.Returning) is None  # the target list / ON CONFLICT
    return (
        isinstance(scope, exp.Update) and col.parent in scope.expressions and col.arg_key == "this"
    )


#: The array comparisons (REQ-2398) whose operands are arrays as their engine holds them, never
#: their JSON form: equality either way and containment either way.
_ARRAY_COMPARISONS = frozenset({"array_eq", "array_ne", "arraycontains", "arraycontained"})
#: The suffix of the name a derived table reads a natively nested column under, unconverted, for an
#: array comparison of the statement that reads it (``_compared_natively``).
NATIVE_SUFFIX = "$native"


def _array_compared(col: exp.Column) -> bool:
    parent = col.parent
    return isinstance(parent, exp.Anonymous) and parent.name.lower() in _ARRAY_COMPARISONS


def _sources(scope: exp.Select) -> list[exp.Expr]:
    from_ = scope.args.get("from_")
    items = [from_.this] if from_ is not None else []
    return items + [join.this for join in scope.args.get("joins") or []]


def _derived_projection(
    col: exp.Column, scope: exp.Select
) -> tuple[exp.Select, exp.Alias | exp.Column] | None:
    """The select of the derived table of ``scope`` that ``col`` reads, and its projection of the
    column: the governed relation Stage 2 puts in a table's place (REQ-039). None where ``col``
    reads no derived table's column."""
    name = col.name.lower()
    found: list[tuple[exp.Select, exp.Alias | exp.Column]] = []
    for item in _sources(scope):
        if not isinstance(item, exp.Subquery) or not isinstance(item.this, exp.Select):
            continue
        if col.table and item.alias.lower() != col.table.lower():
            continue
        for projection in item.this.expressions:
            if isinstance(projection, (exp.Alias, exp.Column)) and (
                projection.alias_or_name.lower() == name
            ):
                found.append((item.this, projection))
    return found[0] if len(found) == 1 else None


def _compared_natively(tree: exp.Expr, nested_columns: NestedColumns) -> None:
    """``tree``, in place, with every array comparison (``_ARRAY_COMPARISONS``) of a natively
    nested column a derived table projects read from that table's projection of the column
    unconverted, under its name with ``NATIVE_SUFFIX``: its projection by its own name is the
    column's JSON form (the marker), which the statement's other reads take, and no array.
    REQ-2398."""
    from provisa.compiler.sql_rewrite import _scope_tables

    for call in list(tree.find_all(exp.Anonymous)):
        if call.name.lower() not in _ARRAY_COMPARISONS:
            continue
        for operand in list(call.expressions):
            if not isinstance(operand, exp.Column):
                continue
            scope = operand.find_ancestor(exp.Select)
            derived = None if scope is None else _derived_projection(operand, scope)
            if derived is None:
                continue
            inner, projection = derived
            read = projection.this if isinstance(projection, exp.Alias) else projection
            if not isinstance(read, exp.Column):
                continue
            if _resolve(read, _scope_tables(inner), nested_columns) is None:
                continue
            native = projection.alias_or_name + NATIVE_SUFFIX
            if not any(p.alias_or_name == native for p in inner.expressions):
                inner.append("expressions", exp.alias_(read.copy(), native, quoted=True))
            operand.replace(exp.column(native, table=operand.table or None, quoted=True))


def mark_native_nested_reads_tree(tree: exp.Expr, nested_columns: NestedColumns) -> bool:  # REQ-913
    """The statement ``tree`` (PostgreSQL dialect, physical table names), in place, with every
    read of a natively nested column wrapped in the datasource-cast marker, aliased to the column's
    own name in a select list so the output column keeps its name.

    A null test keeps the bare column: a NULL value is NULL as JSON, and the source's own null
    test needs no conversion. So does an array comparison (REQ-2398), of the array itself: read
    through a derived table, from its projection of the column under a name of its own
    (``_compared_natively``). A column a statement writes is left as written. Idempotent; whether
    it changed."""
    if not nested_columns or not any(
        (t.db.lower(), t.name.lower()) in nested_columns for t in tree.find_all(exp.Table) if t.db
    ):
        return False
    from provisa.compiler.sql_rewrite import _scope_tables

    _compared_natively(tree, nested_columns)
    scopes: dict[int, dict[str, tuple[str, str]]] = {}
    changed = False
    for col in list(tree.find_all(exp.Column)):
        if isinstance(col.this, exp.Star):
            continue
        scope = col.find_ancestor(exp.Select, exp.Update, exp.Delete, exp.Insert)
        if scope is None or _is_write_target(col, scope):
            continue
        parent = col.parent
        if isinstance(parent, exp.Is) or marked_column(parent) is not None:
            continue
        # REQ-2398: an array comparison compares the array, as is its derived table's projection
        # of it under its native name.
        if _array_compared(col) or (
            isinstance(parent, exp.Alias) and parent.alias.endswith(NATIVE_SUFFIX)
        ):
            continue
        tables = scopes.setdefault(id(scope), _scope_tables(scope))
        nested = _resolve(col, tables, nested_columns)
        if nested is None:
            continue
        read = native_json_marker(col.copy(), nested)
        if isinstance(parent, (exp.Select, exp.Returning)):
            col.replace(exp.alias_(read, col.name, quoted=True))
        else:
            col.replace(read)
        changed = True
    return changed


__all__ = [
    "MARKER",
    "NestedColumn",
    "NestedColumns",
    "mark_native_nested_reads_tree",
]
