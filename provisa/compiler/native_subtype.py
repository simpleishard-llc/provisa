# Copyright (c) 2026 Kenneth Stott
# Canary: 7a3d5e19-c2b8-4f60-9e14-0b6c8d2f5a73
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Operations on a subtyped column, marked for its native semantics (REQ-2171).

A subtyped column is stored and read as its base (an inet as text). Where a sort, a filter, a
join or one of the type's own operators touches it, what it means is the native type's: an inet
orders by address, not as text; a range overlaps another by its bounds. Each such use of the
column in the physical statement is wrapped in the marker ``provisa.transpiler.native_subtype``
resolves once the routed dialect is known -- into the dialect's native type, an emulation, or a
refusal by name. A column projected as a value, held as text, is wrapped in the read marker, which
resolves into the subtype's read form there: PostgreSQL's canonical text, nothing after correcting
it. This runs in both physical rewrites, beside the datasource cast (REQ-1965), so it is derived
with the governed statement and kept with it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlglot.expressions as exp

from provisa.core.ir_types import SUBTYPES
from provisa.core.pg_range import MULTIRANGE_TYPES
from provisa.transpiler.native_subtype import (
    COMPARISONS,
    OPERATORS,
    is_spatial_call,
    marked,
    read_marker,
    subtype_marker,
)

if TYPE_CHECKING:
    from provisa.compiler.sql_rewrite import _Read

# (schema, physical table) lowercased -> {column name as emitted SQL spells it, lowercased: its
# subtype}, for every registered column whose subtype has semantics of its own.
SubtypeColumns = dict[tuple[str, str], dict[str, str]]

# The semantics a comparison, a membership or an ordering on a column changes.
_ORDERED = frozenset({"address", "mac", "range", "multirange", "zoned_time"})
_RANGED = frozenset({"range", "multirange"})
# A range's own value operators, which on any other column are arithmetic.
_RANGE_OPERATORS = (exp.Add, exp.Sub, exp.Mul)
# What reads a range's parts or takes one as its argument: the functions of the name, which on a
# text column are something else or nothing.
_RANGE_FUNCTIONS = (exp.Lower, exp.Upper, exp.Explode, exp.Unnest)
_RANGE_FUNCTION_NAMES = frozenset(
    {
        "isempty",
        "lower_inc",
        "upper_inc",
        "lower_inf",
        "upper_inf",
        "range_merge",
        "multirange",
        "range_agg",
        "range_intersect_agg",
        *MULTIRANGE_TYPES,
    }
)


def _resolve(
    col: exp.Column, tables: dict[str, tuple[str, str]], subtype_columns: SubtypeColumns
) -> str | None:
    name = col.name.lower()
    if col.table:
        phys = tables.get(col.table.lower())
        return (subtype_columns.get(phys) or {}).get(name) if phys else None
    # Unqualified: SQL binds it to the one in-scope table that has it.
    owners = [
        subtype_columns[phys][name]
        for phys in set(tables.values())
        if name in subtype_columns.get(phys, {})
    ]
    return owners[0] if len(owners) == 1 else None


def _touches(col: exp.Column, subtype: str) -> bool:
    """Whether ``col`` is used where its subtype's semantics decide the answer."""
    semantics = SUBTYPES[subtype].semantics
    node: exp.Expr = col
    parent = node.parent
    while isinstance(parent, exp.Paren):
        node, parent = parent, parent.parent
    if semantics == "money":
        # Read as a value it is its source's own; any use of it is money's. A source's form of it
        # groups as its value does, and a grouped column is named as the projection names it.
        return not isinstance(parent, (exp.Select, exp.Alias, exp.Group))
    if isinstance(parent, OPERATORS):
        return True
    if semantics == "spatial":
        return is_spatial_call(parent)
    if semantics in _RANGED and _reads_a_range(parent):
        return True
    if semantics not in _ORDERED:
        return False
    if isinstance(parent, exp.Ordered):
        return True
    if isinstance(parent, (*COMPARISONS, exp.Between)):
        return True
    return isinstance(parent, exp.In) and parent.this is node


def _sorted_by(node: exp.Expr, scope: exp.Expr) -> exp.Expr | None:
    """The projection of ``scope`` an ORDER BY's ``node`` names, as PostgreSQL reads it: a bare
    name is the output column of that name before any input column, an integer the column at that
    position. None for any other sort key."""
    if not isinstance(node.parent, exp.Ordered) or not isinstance(scope, exp.Select):
        return None
    if isinstance(node, exp.Literal) and node.is_int:
        position = int(node.this)
        projections = scope.selects
        chosen = projections[position - 1] if 0 < position <= len(projections) else None
    elif isinstance(node, exp.Column) and not node.table:
        named = [s for s in scope.selects if s.alias_or_name.lower() == node.name.lower()]
        chosen = named[0] if len(named) == 1 else None
    else:
        chosen = None
    return None if chosen is None else chosen.unalias()


def _mark_sorted_projections(
    tree: exp.Expr,
    scopes: dict[int, dict[str, tuple[str, str]]],
    subtype_columns: SubtypeColumns,
) -> bool:
    """Each ORDER BY of an alias or a position naming a subtyped column, sorted as the column is
    (the sort is of the column's value, which the alias's text form does not order)."""
    from provisa.compiler.sql_rewrite import _scope_tables

    changed = False
    for ordered in list(tree.find_all(exp.Ordered)):
        key = ordered.this
        scope = key.find_ancestor(exp.Select)
        if scope is None or not isinstance(key, (exp.Column, exp.Literal)):
            continue
        projected = _sorted_by(key, scope)
        if not isinstance(projected, exp.Column) or marked(projected.parent) is not None:
            continue
        tables = scopes.setdefault(id(scope), _scope_tables(scope))
        subtype = _resolve(projected, tables, subtype_columns)
        if subtype is None or not _sorts_by_semantics(subtype):
            continue
        key.replace(subtype_marker(projected.copy(), subtype))
        changed = True
    return changed


def _sorts_by_semantics(subtype: str) -> bool:
    return SUBTYPES[subtype].semantics in (*_ORDERED, "money")


def _reads_a_range(parent: exp.Expr | None) -> bool:
    if isinstance(parent, (*_RANGE_OPERATORS, *_RANGE_FUNCTIONS)):
        return True
    if not isinstance(parent, exp.Anonymous):
        return False
    name = parent.name.lower()
    return name in _RANGE_FUNCTION_NAMES or name.startswith(("range_", "multirange_"))


def mark_subtype_operations_tree(
    tree: exp.Expr, subtype_columns: SubtypeColumns
) -> bool:  # REQ-913
    """The statement ``tree`` (PostgreSQL dialect, physical table names), in place, with every
    sort, filter, join or operator use of a subtyped column wrapped in the native-semantics marker.
    Idempotent; whether it changed."""
    if not subtype_columns or not any(
        (t.db.lower(), t.name.lower()) in subtype_columns for t in tree.find_all(exp.Table) if t.db
    ):
        return False
    from provisa.compiler.sql_rewrite import _scope_tables

    scopes: dict[int, dict[str, tuple[str, str]]] = {}
    changed = _mark_sorted_projections(tree, scopes, subtype_columns)
    for col in list(tree.find_all(exp.Column)):
        if isinstance(col.this, exp.Star) or marked(col.parent) is not None:
            continue
        scope = col.find_ancestor(exp.Select, exp.Update, exp.Delete)
        if scope is None:
            continue
        tables = scopes.setdefault(id(scope), _scope_tables(scope))
        subtype = _resolve(col, tables, subtype_columns)
        if subtype is None or not _touches(col, subtype):
            continue
        col.replace(subtype_marker(col.copy(), subtype))
        changed = True
    return changed


def mark_subtype_reads_tree(tree: exp.Expr, read_columns: SubtypeColumns) -> bool:  # REQ-913
    """The statement ``tree`` (PostgreSQL dialect, physical table names), in place, with every
    column of ``read_columns`` projected by a select list wrapped in the read marker, keeping its
    output name. Idempotent; whether it changed."""
    if not read_columns or not any(
        (t.db.lower(), t.name.lower()) in read_columns for t in tree.find_all(exp.Table) if t.db
    ):
        return False
    from provisa.compiler.sql_rewrite import _scope_tables

    scopes: dict[int, dict[str, tuple[str, str]]] = {}
    changed = False
    for col in list(tree.find_all(exp.Column)):
        parent = col.parent
        aliased = isinstance(parent, exp.Alias) and isinstance(parent.parent, exp.Select)
        if isinstance(col.this, exp.Star) or not (aliased or isinstance(parent, exp.Select)):
            continue
        scope = col.find_ancestor(exp.Select)
        if scope is None or (parent if aliased else col) not in scope.expressions:
            continue  # a clause of the select, not its list
        tables = scopes.setdefault(id(scope), _scope_tables(scope))
        subtype = _resolve(col, tables, read_columns)
        if subtype is None:
            continue
        read = read_marker(col.copy(), subtype)
        col.replace(read if aliased else exp.alias_(read, col.name, quoted=True))
        changed = True
    return changed


#: The semantics of the subtypes held as their canonical text that a comparison compares by that
#: text: those with no operation of their own here (a regclass, an xml, a pg_snapshot) and the
#: shapes, which PostgreSQL gives no equality. Each is declared a string and filtered as one.
_COMPARED_AS_TEXT = frozenset({None, "shape"})
#: What compares a column with a value: a comparison, a membership, a pattern.
_TEXT_COMPARISONS = (*COMPARISONS, exp.In, exp.Like, exp.ILike, exp.RegexpLike, exp.RegexpILike)


def _compared(col: exp.Column) -> bool:
    """Whether ``col`` is an operand of a comparison with a value (``_TEXT_COMPARISONS``), or of
    a LIKE through the LOWER an ilike compares by."""
    parent = col.parent
    if isinstance(parent, exp.Lower):
        parent = parent.parent
        return isinstance(parent, (exp.Like, exp.ILike))
    if isinstance(parent, exp.In):
        return parent.this is col
    return isinstance(parent, _TEXT_COMPARISONS)


def _scope_reads(scope: exp.Expr) -> dict[str, "_Read"]:
    """alias (lowercased) -> the registered table each FROM or JOIN item of ``scope`` reads: a
    table, or the governed relation Stage 2 puts in its place (REQ-039), read as its table."""
    from provisa.compiler.sql_rewrite import _Read, _read_aliases, _scope_tables

    if isinstance(scope, exp.Select):
        return _read_aliases(scope)
    return {alias: _Read(table) for alias, table in _scope_tables(scope).items()}


def _resolve_read(
    col: exp.Column, reads: dict[str, "_Read"], subtype_columns: SubtypeColumns
) -> str | None:
    """The subtype of the registered column ``col`` reads as it is, through the governed relation
    its item stands as; None for any other column, or a value the relation masks or computes."""

    def subtype_of(read: "_Read") -> str | None:
        physical = read.column(col.name)
        return None if physical is None else (subtype_columns.get(read.table) or {}).get(physical)

    if col.table:
        read = reads.get(col.table.lower())
        return None if read is None else subtype_of(read)
    # Unqualified: SQL binds it to the one in-scope item that has it.
    owners = [found for read in reads.values() if (found := subtype_of(read)) is not None]
    return owners[0] if len(owners) == 1 else None


def mark_subtype_comparisons_tree(  # REQ-2171, REQ-2398
    tree: exp.Expr, read_columns: SubtypeColumns
) -> bool:
    """The statement ``tree`` (PostgreSQL dialect, physical table names), in place, with every
    comparison of a column held as its canonical text whose subtype has no comparison of its own
    (``_COMPARED_AS_TEXT``) made of that text: ``CAST(col AS TEXT)``. Its filter takes a string
    (type_map's subtype filter), so the value is that text, and PostgreSQL compares a regclass with
    an unknown as an oid. Idempotent; whether it changed."""
    if not read_columns or not any(
        (t.db.lower(), t.name.lower()) in read_columns for t in tree.find_all(exp.Table) if t.db
    ):
        return False
    scopes: dict[int, dict[str, "_Read"]] = {}
    changed = False
    for col in list(tree.find_all(exp.Column)):
        if isinstance(col.this, exp.Star) or not _compared(col):
            continue
        scope = col.find_ancestor(exp.Select, exp.Update, exp.Delete)
        if scope is None:
            continue
        reads = scopes.get(id(scope))
        if reads is None:
            reads = scopes[id(scope)] = _scope_reads(scope)
        subtype = _resolve_read(col, reads, read_columns)
        if subtype is None or SUBTYPES[subtype].semantics not in _COMPARED_AS_TEXT:
            continue
        col.replace(exp.Cast(this=col.copy(), to=exp.DataType.build("TEXT")))
        changed = True
    return changed


__all__ = [
    "SubtypeColumns",
    "mark_subtype_comparisons_tree",
    "mark_subtype_operations_tree",
    "mark_subtype_reads_tree",
]
