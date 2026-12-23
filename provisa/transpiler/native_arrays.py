# Copyright (c) 2026 Kenneth Stott
# Canary: cb13df0a-ebe3-46a0-8000-c46f10366e17
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An operation of PostgreSQL's arrays on a natively array column, and a JSON value cast into a
native type (REQ-2320, REQ-1965 section 5.2 of json-columns-design).

Semantic SQL names such a column JSON, and reads it as JSON; but ``tags = ARRAY['a']``,
``'a' = ANY(tags)`` and ``tags[1]`` are questions about the array. The compiler marks the column
of each (:data:`ARRAY_MARKER`) apart from a read of its JSON form, and :func:`resolve_native_arrays`
writes the operation once the dialect is known:

* the column bare where the source's array is read, or cast from its JSON where a replica holds
  it as JSON (:func:`held_as_json`);
* the value compared with it cast to the column's own type, since PostgreSQL has no operator of
  ``varchar[]`` and ``text[]``, and an index serves the bare column alone;
* the operators Trino does not have as the calls the polyfill grid writes there.

A value that is JSON is cast into the native type by the backend (:func:`from_json`); a backend
with no verified form is refused by name."""

# Requirements: REQ-2320, REQ-1965

from __future__ import annotations

import sqlglot.expressions as exp

from provisa.core.ir_arrays import column_array_type
from provisa.core.native_types import json_array_depth
from provisa.core.source_registry import engine_dialect
from provisa.transpiler.form_templates import fill
from provisa.transpiler.pg_literals import array_input
from provisa.transpiler.native_json import (
    ARRAY_MARKER,
    HELD_AS_JSON,
    VALUE_MARKER,
    NativeJsonUnsupported,
    NestedColumn,
    marker_of,
)

_POSTGRES = frozenset({"postgres", "postgresql"})
_TRINO = frozenset({"trino", "presto", "athena"})
#: The element types whose JSON form a dialect's own cast of a JSON array does not read back.
_NO_CAST_FROM_JSON = frozenset({"bytea", "interval"})

#: Compared whole: both operands are arrays.
COMPARED = (
    exp.EQ,
    exp.NEQ,
    exp.LT,
    exp.LTE,
    exp.GT,
    exp.GTE,
    exp.NullSafeEQ,
    exp.NullSafeNEQ,
    exp.ArrayContainsAll,
    exp.ArrayContainedBy,
    exp.ArrayOverlaps,
)
#: The calls PostgreSQL's array operators are by name.
COMPARED_CALLS = frozenset({"array_eq", "array_ne", "arraycontains", "arraycontained"})
#: PostgreSQL's array operators, as the calls the polyfill grid writes where there is no operator.
_CALLS: dict[type[exp.Expr], str] = {
    exp.EQ: "array_eq",
    exp.NEQ: "array_ne",
    exp.ArrayContainsAll: "arraycontains",
    exp.ArrayContainedBy: "arraycontained",
    exp.ArrayOverlaps: "arrayoverlap",
}
_MIRRORED: dict[type[exp.Expr], type[exp.Expr]] = {
    exp.LT: exp.GT,
    exp.GT: exp.LT,
    exp.LTE: exp.GTE,
    exp.GTE: exp.LTE,
}


def _is_array(to: object) -> bool:  # object-ok: a Cast's target, whatever sqlglot holds there
    return isinstance(to, exp.DataType) and to.is_type(exp.DataType.Type.ARRAY)


def is_json(node: exp.Expr) -> bool:
    """Whether ``node`` is a value the statement says is JSON."""
    held = node.unnest()
    return isinstance(held, exp.ParseJSON) or (
        isinstance(held, exp.Cast) and held.to.is_type("json", "jsonb")
    )


def json_text(node: exp.Expr) -> str | None:
    """The text of a JSON value written in the statement; None for any other value."""
    held = node.unnest()
    inner = held.this if is_json(held) else held
    return str(inner.this) if isinstance(inner, exp.Literal) and inner.is_string else None


def is_bound(node: exp.Expr) -> bool:
    return isinstance(node.unnest(), (exp.Placeholder, exp.Parameter))


def _sql_type(nested: NestedColumn, dialect: str, levels: int) -> exp.DataType:
    """The type of the column ``levels`` down (0: the array, its depth: an element): its own where
    ``dialect`` is its source's, its IR type on an engine that reads another system's."""
    if nested.platform and engine_dialect(nested.platform) == dialect:
        own = exp.DataType.build(nested.native_type, dialect=dialect, udt=True)
        if _is_array(own):  # PostgreSQL's catalog name of an array type (_int4) states no element
            for _ in range(levels):
                own = own.expressions[0]
            return own.copy()
    return _ir_type(nested, levels)


def _ir_type(nested: NestedColumn, levels: int) -> exp.DataType:
    """The column's semantic type, ``levels`` down."""
    typed = column_array_type(nested.array_depth, nested.element_type)
    assert typed is not None  # only a typed array is marked for its operation
    name = typed.element + "[]" * (typed.depth - levels)
    return exp.DataType.build(name, dialect="postgres")


def from_json(value: exp.Expr, to: exp.DataType, nested: NestedColumn, dialect: str) -> exp.Expr:
    """The JSON ``value`` cast into the native type ``to`` by the backend; refused by name where
    it has no verified form."""
    held = value.unnest()
    text = held.this if is_json(held) else held

    def refused(reason: str) -> NativeJsonUnsupported:
        return NativeJsonUnsupported(
            dialect, nested.native_type, nested.native_type, reason, operation="from_json"
        )

    base = (nested.element_type or "").split("(", 1)[0]
    if dialect in _POSTGRES:
        if json_array_depth(nested.native_type):
            return exp.Cast(this=exp.paren(_json_values(text), copy=False), to=to.copy())
        if nested.array_depth == 0:
            if nested.native_type.strip().lower() == "hstore":
                raise refused("no from-JSON form of hstore")
            return _populated(text, to)
        if nested.array_depth > 1:
            raise refused("an array deeper than one level")
        read = fill(
            "CASE WHEN CAST(__text AS JSONB) IS NULL THEN NULL ELSE ARRAY(SELECT e.v FROM "
            "jsonb_array_elements_text(CAST(__text AS JSONB)) WITH ORDINALITY AS e(v, i) "
            "ORDER BY e.i) END",
            text=text,
        )
        return exp.Cast(this=exp.paren(read, copy=False), to=to.copy())
    if base in _NO_CAST_FROM_JSON or dialect not in {"duckdb", *_TRINO}:
        raise refused("no from-JSON form")
    if isinstance(text, exp.Column) and not is_json(held):
        parsed: exp.Expr = text.copy()
    elif dialect == "duckdb":
        parsed = exp.cast(text.copy(), "JSON")
    else:
        parsed = exp.ParseJSON(this=text.copy())
    return exp.Cast(this=parsed, to=to.copy())


def _json_values(text: exp.Expr) -> exp.Expr:
    """JSON ``text``, a list, as PostgreSQL's array of its values, a null among them NULL. A list
    in it is one value: ``jsonb_to_record`` reads one as a further dimension, which lists of
    different lengths have no array of."""
    return fill(
        "CASE WHEN CAST(__text AS JSON) IS NULL THEN NULL ELSE ARRAY(SELECT "
        "CASE WHEN json_typeof(e.v) <> 'null' THEN e.v END FROM "
        "json_array_elements(CAST(__text AS JSON)) WITH ORDINALITY AS e(v, i) ORDER BY e.i) END",
        text=text,
    )


def _populated(text: exp.Expr, to: exp.DataType) -> exp.Expr:
    """JSON ``text`` read into PostgreSQL's type ``to`` -- a composite, an enum's array, a
    composite's -- as PostgreSQL itself reads a member of a record."""
    read = fill(
        "(SELECT r.v FROM jsonb_to_record(jsonb_build_object('v', CAST(__text AS JSONB))) "
        "AS r(v INT))",
        text=text,
    )
    for column in read.find_all(exp.ColumnDef):
        column.set("kind", to.copy())
    return read


def _value(value: exp.Expr, nested: NestedColumn, dialect: str) -> exp.Expr:
    """``value``, compared with the whole array, in the array's type."""
    to = _sql_type(nested, dialect, 0)
    text = json_text(value)
    if is_json(value) or (text is not None and text.lstrip().startswith("[")):
        return from_json(value, to, nested, dialect)
    held = value.unnest()
    if isinstance(held, exp.Cast) and _is_array(held.to):
        if held.to == to:
            return held.copy()
        held = held.this
    typed = exp.Cast(this=held.copy(), to=to)
    # An array's text form is PostgreSQL's alone to read.
    return typed if dialect in _POSTGRES else array_input(typed)


def _element(value: exp.Expr, nested: NestedColumn, dialect: str, levels: int) -> exp.Expr:
    """``value``, compared with what ``levels`` down the array holds, in its type: a value whose
    type the statement does not say, as PostgreSQL types one by the other operand."""
    if json_text(value) is None and not is_bound(value):
        return value.copy()
    to = _sql_type(nested, dialect, levels)
    if to.is_type("text", "varchar") and not is_bound(value):
        return value.copy()
    return exp.Cast(this=value.copy(), to=to)


def _marked_in(node: exp.Expr) -> bool:
    return any(
        marker_of(n, ARRAY_MARKER, HELD_AS_JSON) is not None for n in node.find_all(exp.Anonymous)
    )


def _compared(node: exp.Expr, nested: NestedColumn, dialect: str) -> None:
    """The other operand of a whole-array comparison in the array's type, unless it is a column
    marked for the same comparison."""
    operands = node.expressions if isinstance(node, exp.Anonymous) else [node.this, node.expression]
    for operand in list(operands):
        if not _marked_in(operand):
            operand.replace(_value(operand, nested, dialect))


def _quantified(node: exp.Expr) -> tuple[exp.Expr, bool] | None:
    """The comparison ``x <op> ANY|ALL (column)`` that ``node``, the column's parent, belongs to
    and whether it is ALL; None where it is neither."""
    held = node.parent if isinstance(node, exp.Paren) else node
    everywhere = isinstance(held, exp.Anonymous) and held.name.upper() == "ALL"
    if held is not None and (isinstance(held, (exp.Any, exp.All)) or everywhere):
        comparison = held.parent
        if isinstance(comparison, exp.Binary) and comparison.expression is held:
            return comparison, everywhere or isinstance(held, exp.All)
    return None


def subscripted(column: exp.Expr) -> tuple[exp.Expr, int]:
    """The outermost subscript of ``column`` and how many levels down it reads; a slice reads an
    array of the same depth."""
    node, levels = column, 0
    while isinstance(node.parent, (exp.Bracket, exp.Paren)) and node.arg_key == "this":
        node = node.parent
        if isinstance(node, exp.Bracket):
            levels += sum(not isinstance(e, exp.Slice) for e in node.expressions)
    return node, levels


def _struct(marker: exp.Expr, nested: NestedColumn, column: exp.Expr, dialect: str) -> None:
    """A struct or map compared whole with a JSON value, as values of its own type; PostgreSQL's
    as the jsonb both are, which it compares by content."""
    comparison = marker.parent
    assert isinstance(comparison, exp.Binary)
    key = "expression" if comparison.this is marker else "this"
    if dialect in _POSTGRES:
        marker.replace(fill("to_jsonb(__column)", column=column))
        comparison.set(key, exp.cast(comparison.args[key].copy(), "JSONB"))
        return
    marker.replace(column)
    comparison.set(key, _written_value(comparison.args[key], nested, dialect))


def _called_by_name(comparison: exp.Expr, nested: NestedColumn, dialect: str) -> None:
    """A whole-array comparison ``dialect`` has no operator of, as a call it has, in place."""
    flat = nested.array_depth == 1
    this, other = comparison.this, comparison.expression
    if dialect in _TRINO and flat and isinstance(comparison, exp.ArrayContainedBy):
        comparison.replace(exp.Anonymous(this="arraycontains", expressions=[other, this]))
    elif dialect in _TRINO and flat and isinstance(comparison, exp.ArrayOverlaps):
        comparison.replace(
            fill(
                # arrays_overlap of no common element is NULL where either holds one
                "CASE WHEN __a IS NOT NULL AND __b IS NOT NULL "
                "THEN COALESCE(arrays_overlap(__a, __b), FALSE) END",
                a=this,
                b=other,
                dialect="trino",
            )
        )
    elif type(comparison) in _CALLS and (
        dialect in _TRINO
        # PostgreSQL's containment reads a nested array's elements; DuckDB's operator, its lists.
        or (dialect == "duckdb" and not flat and not isinstance(comparison, (exp.EQ, exp.NEQ)))
    ):
        name = _CALLS[type(comparison)]
        comparison.replace(exp.Anonymous(this=name, expressions=[this, other]))


def _below_the_first(column: exp.Expr) -> bool:
    """Whether a subscript of ``column`` is a number the statement writes below 1."""
    node = column
    while isinstance(node.parent, (exp.Bracket, exp.Paren)) and node.arg_key == "this":
        node = node.parent
        for index in node.expressions if isinstance(node, exp.Bracket) else []:
            held = index.unnest()
            if isinstance(held, exp.Neg) or (
                isinstance(held, exp.Literal) and not held.is_string and held.name.startswith("-")
            ):
                return True  # sqlglot holds a subscript counted from 0
    return False


def _resolve(marker: exp.Expr, nested: NestedColumn, column: exp.Expr, dialect: str) -> None:
    """The operation ``marker`` is an operand of, written for ``dialect``, in place."""
    parent = marker.parent
    subscript, levels = subscripted(marker)
    quantified = None if parent is None else _quantified(parent)
    if quantified is not None:
        comparison, everywhere = quantified
        value = _element(comparison.this, nested, dialect, 1)
        comparison.set("this", value)
        if dialect in _TRINO:
            marker.replace(column)
            kind = _MIRRORED.get(type(comparison), type(comparison))
            test = exp.Lambda(
                this=kind(this=exp.to_identifier("_e"), expression=value.copy()),
                expressions=[exp.to_identifier("_e")],
            )
            name = "all_match" if everywhere else "any_match"
            comparison.replace(exp.Anonymous(this=name, expressions=[column.copy(), test]))
            return
    elif levels:
        if dialect not in _POSTGRES and _below_the_first(marker):
            subscript.replace(exp.null())  # no element there; an engine's own counts from the end
            return
        compared = subscript.parent
        if isinstance(compared, COMPARED) and levels == nested.array_depth:
            for key in ("this", "expression"):
                if compared.args[key] is not subscript:
                    compared.set(key, _element(compared.args[key], nested, dialect, levels))
        if dialect in _TRINO:
            node = marker.parent
            while isinstance(node, (exp.Bracket, exp.Paren)):
                if isinstance(node, exp.Bracket):
                    node.set("safe", True)  # element_at: a subscript past the end is NULL
                node = node.parent
    elif isinstance(parent, exp.DPipe):
        if dialect in _POSTGRES:
            # Its result is the column's semantic type: text[], which varchar[] is not equal to.
            marker.replace(exp.Cast(this=column, to=_ir_type(nested, 0)))
            return
        _compared(parent, nested, dialect)
        marker.replace(column)
        if dialect in _TRINO and not _marked_in(parent):
            # Its || of a NULL array is NULL, where PostgreSQL's is the other array.
            parent.replace(
                fill(
                    "CASE WHEN __a IS NULL THEN __b WHEN __b IS NULL THEN __a "
                    "ELSE concat(__a, __b) END",
                    a=parent.this,
                    b=parent.expression,
                    dialect="trino",
                )
            )
        return
    elif isinstance(parent, COMPARED) or (
        isinstance(parent, exp.Anonymous) and parent.name.lower() in COMPARED_CALLS
    ):
        _compared(parent, nested, dialect)
        marker.replace(column)
        if not _marked_in(parent):
            _called_by_name(parent, nested, dialect)
        return
    marker.replace(column)


def resolve_native_arrays(said: str, tree: exp.Expr, dialect: str) -> exp.Expr:
    """``tree`` (``said`` its text), in place, with every marked operation of a natively array
    column, and every value written into a natively nested one, in ``dialect``'s form."""
    text = said.lower()  # REQ-913: walk-test, decides only the walk
    if not any(marker in text for marker in (ARRAY_MARKER, HELD_AS_JSON, VALUE_MARKER)):
        return tree
    for node in list(tree.find_all(exp.Anonymous)):
        marked = marker_of(node, ARRAY_MARKER, HELD_AS_JSON, VALUE_MARKER)
        if marked is None:
            continue
        name, held, nested = marked
        if name == VALUE_MARKER:
            node.replace(_written_value(held, nested, dialect))
            continue
        column = held
        if column_array_type(nested.array_depth, nested.element_type) is None:
            if name == HELD_AS_JSON or not isinstance(node.parent, exp.Binary):
                # JSON both; or typed by the filter that compares it, or projected for one.
                node.replace(held)
            else:
                _struct(node, nested, held, dialect)
            continue
        if name == HELD_AS_JSON:
            column = from_json(held, _sql_type(nested, dialect, 0), nested, dialect)
        _resolve(node, nested, column, dialect)
    return tree


def _is_written_array(value: exp.Expr) -> bool:
    """Whether ``value`` is an array and no JSON list: ``ARRAY[...]``, a cast to an array, or the
    text PostgreSQL writes one as (``{...}``, which as JSON is an object and so no list)."""
    held = value.unnest()
    if isinstance(held, exp.Array) or (isinstance(held, exp.Cast) and _is_array(held.to)):
        return True
    return isinstance(held, exp.Literal) and held.is_string and held.name.lstrip().startswith("{")


def _written_value(value: exp.Expr, nested: NestedColumn, dialect: str) -> exp.Expr:
    """``value``, written into a natively nested column, in the column's own type."""
    if nested.array_depth and not json_array_depth(nested.native_type):
        return _value(value, nested, dialect)
    if not nested.platform or engine_dialect(nested.platform) != dialect:
        raise NativeJsonUnsupported(
            dialect,
            nested.native_type,
            nested.native_type,
            "the type is another system's",
            operation="from_json",
        )
    to = exp.DataType.build(nested.native_type, dialect=dialect, udt=True)
    if json_array_depth(nested.native_type) and _is_written_array(value):
        return exp.Cast(this=value.unnest().copy(), to=to)
    return from_json(value, to, nested, dialect)
