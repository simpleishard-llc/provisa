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

from provisa.compiler.json_paths import (
    held_value,
    refuse_short_read,
    refuse_short_subscript,
    steps_of,
)
from provisa.core.ir_arrays import column_array_type
from provisa.core.json_refusal import JsonColumnDrift
from provisa.transpiler.native_arrays import (
    COMPARED,
    COMPARED_CALLS,
    is_bound,
    is_json,
    json_text,
    subscripted,
)
from provisa.transpiler.native_json import (
    ARRAY_MARKER,
    MARKER,
    VALUE_MARKER,
    NestedColumn,
    marker_of,
    native_json_marker,
)
from provisa.transpiler.sqlglot_nodes import SqlJsonExists, SqlJsonValue

MARKERS = (MARKER, ARRAY_MARKER, VALUE_MARKER)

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


#: The suffix of the name a derived table reads a natively nested column under, unconverted, for an
#: array operation of the statement that reads it (``_read_natively_through``).
NATIVE_SUFFIX = "$native"

#: PostgreSQL's array functions whose argument is the array.
_ARRAY_CALLS = frozenset(
    {
        "array_dims",
        "array_length",
        "array_lower",
        "array_ndims",
        "array_positions",
        "array_replace",
        "array_upper",
        "cardinality",
        "trim_array",
        "unnest",
    }
)
_ARRAY_NODES = (
    exp.ArrayAppend,
    exp.ArrayConcat,
    exp.ArrayPosition,
    exp.ArrayPrepend,
    exp.ArrayRemove,
    exp.ArraySize,
    exp.ArrayToString,
    exp.Explode,
    exp.Unnest,
)


def _held(value: exp.Expr) -> bool:
    """Whether ``value`` is one an array is compared with: an array, or a value whose type the
    statement leaves to the other operand."""
    held = value.unnest()
    return (
        isinstance(held, exp.Array)
        or is_bound(held)
        or (isinstance(held, exp.Literal) and held.is_string)
        or (isinstance(held, exp.Cast) and held.to.is_type(exp.DataType.Type.ARRAY))
    )


def _operates_on_array(col: exp.Column, nested: NestedColumn) -> bool:
    """Whether ``col``, an array of primitives, is an operand of one of PostgreSQL's array
    operations, so the array itself is read and not its JSON form (REQ-2398, REQ-2320)."""
    parent = col.parent
    if isinstance(parent, exp.Anonymous):
        name = parent.name.lower()
        if name == "all" and isinstance(parent.parent, exp.Binary):
            return True  # x <> ALL (tags): sqlglot's reading of it
        return name in COMPARED_CALLS or name in _ARRAY_CALLS
    if isinstance(parent, exp.Paren):
        return isinstance(parent.parent, (exp.Any, exp.All))
    if isinstance(parent, (exp.Any, exp.All, *_ARRAY_NODES)):
        return True
    if isinstance(parent, exp.Bracket):
        return col.arg_key == "this"
    if not isinstance(parent, (*COMPARED, exp.DPipe)):
        return False
    other = parent.expression if parent.this is col else parent.this
    if isinstance(other.unnest(), exp.Column):
        return False  # its own type is read from the model (_both_arrays)
    if isinstance(parent, exp.DPipe):
        return isinstance(other.unnest(), (exp.Array, exp.Cast)) and _held(other)
    if not is_json(other):
        return _held(other)
    if isinstance(parent, (exp.EQ, exp.NEQ, exp.NullSafeEQ, exp.NullSafeNEQ)):
        text = json_text(other)
        return is_bound(other.unnest().this) or (text or "").lstrip().startswith("[")
    # jsonb containment: the same question of a flat array given an array of values.
    text = json_text(other)
    return nested.array_depth == 1 and text is not None and text.lstrip().startswith("[")


def _compared_whole(col: exp.Column) -> bool:
    """Whether ``col``, a struct or a map, is compared whole with a JSON value."""
    parent = col.parent
    if not isinstance(parent, (exp.EQ, exp.NEQ, exp.NullSafeEQ, exp.NullSafeNEQ)):
        return False
    other = parent.expression if parent.this is col else parent.this
    return is_json(other) or is_bound(other) or json_text(other) is not None


def _read_as_held(col: exp.Column, nested: NestedColumn) -> bool:
    """Whether ``col`` is read as its source holds it, for the operation it is an operand of."""
    if column_array_type(nested.array_depth, nested.element_type) is None:
        # The array of no primitive (an enum's) a filter compares by name (REQ-2398) is its own.
        by_name = isinstance(col.parent, exp.Anonymous) and (
            col.parent.name.lower() in COMPARED_CALLS
        )
        return by_name or _compared_whole(col)
    return _operates_on_array(col, nested)


def _native_path(col: exp.Column, nested: NestedColumn) -> None:
    """A standard JSON path of array steps alone over ``col``, an array of primitives, as the
    array operation it is, in place: ``JSON_VALUE(c, '$[0]')`` its element, typed, and
    ``JSON_EXISTS(c, '$[*] ? (@ == $v)')`` its containment, which an index of the array serves."""
    call = col.parent
    if column_array_type(nested.array_depth, nested.element_type) is None:
        return
    if isinstance(call, SqlJsonValue):
        steps = steps_of(call.args["path"])
        plain = not any(call.args.get(a) for a in ("on_empty", "on_error", "passing"))
        if steps is None or "*" in steps or len(steps) != nested.array_depth or not plain:
            return
        read: exp.Expr = col.copy()
        for step in steps:  # sqlglot holds a subscript counted from 0
            read = exp.Bracket(this=read, expressions=[exp.Literal.number(step)])
        if call.args.get("to") is not None:
            read = exp.TryCast(this=read, to=call.args["to"].copy())
    elif isinstance(call, SqlJsonExists) and nested.array_depth == 1:
        value = held_value(call)
        if value is None:
            return
        read = exp.ArrayContainsAll(this=col.copy(), expression=exp.Array(expressions=[value]))
    else:
        return
    name = call.sql_name().lower()
    call.replace(exp.alias_(read, name) if isinstance(call.parent, exp.Select) else read)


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


def _derived_column(
    col: exp.Column, scope: exp.Select, nested_columns: NestedColumns
) -> tuple[exp.Select, exp.Alias | exp.Column, NestedColumn] | None:
    """The projection of ``_derived_projection`` and the natively nested column it reads; None
    where it reads none."""
    from provisa.compiler.sql_rewrite import _scope_tables

    derived = _derived_projection(col, scope)
    if derived is None:
        return None
    inner, projection = derived
    read = projection.this if isinstance(projection, exp.Alias) else projection
    if not isinstance(read, exp.Column):
        return None
    nested = _resolve(read, _scope_tables(inner), nested_columns)
    if nested is None:
        further = _derived_column(read, inner, nested_columns)
        if further is None:
            return None
        nested = further[2]
    return inner, projection, nested


def _read_natively_through(col: exp.Column, scope: exp.Select, columns: NestedColumns) -> None:
    """``col``, an operand of an array operation that a derived table projects, read from that
    table's projection of the column unconverted, under its name with ``NATIVE_SUFFIX``: its
    projection by its own name is the column's JSON form, which the statement's other reads take,
    and no array. REQ-2398."""
    derived = _derived_column(col, scope, columns)
    if derived is None:
        return
    inner, projection, _ = derived
    native = projection.alias_or_name + NATIVE_SUFFIX
    read = projection.this if isinstance(projection, exp.Alias) else projection
    if not any(p.alias_or_name == native for p in inner.expressions):
        inner.append("expressions", exp.alias_(read.copy(), native, quoted=True))
        further = inner.expressions[-1].this
        _read_natively_through(further, inner, columns)
    col.replace(exp.column(native, table=col.table or None, quoted=True))


def _scope_of(col: exp.Column) -> exp.Expr | None:
    """The statement whose relations ``col`` reads: the one it is written in, or the one around it
    that has the table it names (a correlated read)."""
    from provisa.compiler.sql_rewrite import _scope_tables

    kinds = (exp.Select, exp.Update, exp.Delete, exp.Insert)
    written_in = scope = col.find_ancestor(*kinds)
    named = col.table.lower()
    while scope is not None and named:
        derived = _sources(scope) if isinstance(scope, exp.Select) else []
        if named in _scope_tables(scope) or any(s.alias.lower() == named for s in derived):
            return scope
        scope = scope.find_ancestor(*kinds)
    return written_in


def _refuse_drifted(tree: exp.Expr, nested_columns: NestedColumns) -> None:
    """Refuse a statement that references a column whose type at its source is no longer the one
    every cast of it would be written from (REQ-2320)."""
    from provisa.compiler.sql_rewrite import _scope_tables

    for col in tree.find_all(exp.Column):
        scope = _scope_of(col)
        nested = None
        if scope is not None and not isinstance(col.this, exp.Star):
            nested = _resolve(col, _scope_tables(scope), nested_columns)
        if nested is not None and nested.drift is not None:
            table, current = nested.drift
            raise JsonColumnDrift(table, col.name, nested.native_type, current)


def _operations_marked(tree: exp.Expr, nested_columns: NestedColumns) -> None:
    """``tree``, in place, with each read of a natively nested column its recorded depth refuses
    refused, each standard path that is an array operation written as one, and the array
    operations of a column a derived table projects read from its unconverted projection."""
    from provisa.compiler.sql_rewrite import _scope_tables

    for through in (False, True):
        for col in list(tree.find_all(exp.Column)):
            scope = _scope_of(col)
            if isinstance(col.this, exp.Star) or scope is None or _is_write_target(col, scope):
                continue
            nested = _resolve(col, _scope_tables(scope), nested_columns)
            derived = None
            if nested is None and isinstance(scope, exp.Select):
                derived = _derived_column(col, scope, nested_columns)
                nested = None if derived is None else derived[2]
            if nested is None:
                continue
            if not through:
                refuse_short_read(col, nested)
                _native_path(col, nested)
                continue
            if _read_as_held(col, nested):
                if isinstance(col.parent, exp.Bracket):
                    refuse_short_subscript(col, nested, subscripted(col)[1])
                if derived is not None and isinstance(scope, exp.Select):
                    # Its type goes with it: the operation is written once the dialect is known.
                    held = exp.column(col.name, table=col.table or None, quoted=True)
                    marker = native_json_marker(held, nested, ARRAY_MARKER)
                    col.replace(marker)
                    _read_natively_through(held, scope, nested_columns)


def mark_native_nested_reads_tree(tree: exp.Expr, nested_columns: NestedColumns) -> bool:  # REQ-913
    """The statement ``tree`` (PostgreSQL dialect, physical table names), in place, with every
    read of a natively nested column wrapped in the datasource-cast marker, aliased to the column's
    own name in a select list so the output column keeps its name.

    A null test keeps the bare column: a NULL value is NULL as JSON, and the source's own null
    test needs no conversion. An operand of an array operation (REQ-2398, REQ-2320) is marked as
    the array itself: read through a derived table, from its projection of the column under a name
    of its own (``_read_natively_through``). A column a statement writes is left as written, and
    the value written to it marked with the column's type. Idempotent; whether it changed.

    Raises ``JsonPathNotScalar`` for a typed extraction short of the column's depth."""
    if not nested_columns or not any(
        (t.db.lower(), t.name.lower()) in nested_columns for t in tree.find_all(exp.Table) if t.db
    ):
        return False
    from provisa.compiler.sql_rewrite import _scope_tables

    if any(c.drift is not None for columns in nested_columns.values() for c in columns.values()):
        _refuse_drifted(tree, nested_columns)
    changed = _writes_marked(tree, nested_columns)
    _operations_marked(tree, nested_columns)
    scopes: dict[int, dict[str, tuple[str, str]]] = {}
    for col in list(tree.find_all(exp.Column)):
        if isinstance(col.this, exp.Star):
            continue
        scope = _scope_of(col)
        if scope is None or _is_write_target(col, scope):
            continue
        parent = col.parent
        if isinstance(parent, exp.Is) or marker_of(parent, *MARKERS) is not None:
            continue
        # A derived table's projection of the column as it is held.
        if isinstance(parent, exp.Alias) and parent.alias.endswith(NATIVE_SUFFIX):
            nested = _resolve(
                col, scopes.setdefault(id(scope), _scope_tables(scope)), nested_columns
            )
            if nested is not None:
                col.replace(native_json_marker(col.copy(), nested, ARRAY_MARKER))
                changed = True
            continue
        tables = scopes.setdefault(id(scope), _scope_tables(scope))
        nested = _resolve(col, tables, nested_columns)
        if nested is None:
            continue
        held = _read_as_held(col, nested)
        read = native_json_marker(col.copy(), nested, ARRAY_MARKER if held else MARKER)
        if isinstance(parent, (exp.Select, exp.Returning)):
            col.replace(exp.alias_(read, col.name, quoted=True))
        else:
            col.replace(read)
        changed = True
    return changed


def _writes_marked(tree: exp.Expr, nested_columns: NestedColumns) -> bool:
    """``tree``, in place, with each value written into a natively nested column marked with the
    column's type, which the backend casts it into (REQ-2320)."""
    from provisa.compiler.sql_rewrite import _scope_tables

    changed = False
    for stmt in list(tree.find_all(exp.Insert, exp.Update)):
        tables = _scope_tables(stmt)
        columns = nested_columns.get(next(iter(tables.values())), {}) if tables else {}
        if not columns:
            continue
        if isinstance(stmt, exp.Update):
            written = [
                (columns[a.this.name.lower()], a.expression)
                for a in stmt.expressions
                if isinstance(a, exp.EQ) and a.this.name.lower() in columns
            ]
        else:
            names = stmt.this.expressions if isinstance(stmt.this, exp.Schema) else []
            places = [
                (i, columns[n.name.lower()])
                for i, n in enumerate(names)
                if n.name.lower() in columns
            ]
            rows = stmt.expression.expressions if isinstance(stmt.expression, exp.Values) else []
            written = [(nested, row.expressions[i]) for row in rows for i, nested in places]
        for nested, value in written:
            if isinstance(value, (exp.Null, exp.Var)) or marker_of(value, VALUE_MARKER) is not None:
                continue  # NULL and DEFAULT are no value of any type
            value.replace(native_json_marker(value.copy(), nested, VALUE_MARKER))
            changed = True
    return changed


__all__ = [
    "MARKER",
    "NestedColumn",
    "NestedColumns",
    "mark_native_nested_reads_tree",
]
