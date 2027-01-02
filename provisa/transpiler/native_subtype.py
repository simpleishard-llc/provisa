# Copyright (c) 2026 Kenneth Stott
# Canary: 4c8f2b61-9e3d-4a75-b0c2-6d1e8f3a7b52
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A subtype's native semantics on the routed dialect (REQ-2171).

The compiler marks each sort, filter, join or operator use of a subtyped column
(``compiler.native_subtype``). Here, where the routed dialect is known, each marked use is
written the first of these ways that applies:

1. the dialect has the native type: the column, and what it is compared with, are given it;
2. the statement runs at a source that has the native type -- the route sent it there, and the
   source's dialect is the routed dialect, so this is (1) at the source;
3. the subtype declares an emulation for the dialect: the native answer, from the base value;
4. otherwise the operation is refused by name, never answered over the text form.

What a subtype's native form and emulations are is declared once, on ``ir_types.SUBTYPES``. A
range's or multirange's emulation is provisa.transpiler.pg_ranges, which writes them before this
runs on any dialect but PostgreSQL: what it leaves refused it has refused itself, by name.

A subtyped column read as a value is marked too, so that it leaves the source as PostgreSQL's
canonical text (``ir_types.read_form``), the form it lands in.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Callable
from typing import TypeGuard

import sqlglot.expressions as exp

from provisa.core.ir_types import SUBTYPES, read_form
from provisa.transpiler.semantic_dialect import ContainedByOrEqual, ContainsOrEqual
from provisa.transpiler.form_templates import fill
from provisa.transpiler.pg_literals import array_input

MARKER = "provisa_subtype"
READ_MARKER = "provisa_subtype_read"
#: What a marker says of a column compared with another of its type, each held in one text form: they
#: are equal where their texts are, on a dialect without the type too.
_ALIKE = "alike"

COMPARISONS = (
    exp.EQ,
    exp.NEQ,
    exp.GT,
    exp.GTE,
    exp.LT,
    exp.LTE,
    exp.NullSafeEQ,
    exp.NullSafeNEQ,
)
# The type's own operators: inet's << <<= >> >>= &&, a range's (and a shape's) && @> <@ << >> &<
# &> -|-, a tsvector's @@.
OPERATORS = (
    exp.BitwiseLeftShift,
    exp.BitwiseRightShift,
    ContainedByOrEqual,
    ContainsOrEqual,
    exp.ArrayOverlaps,
    exp.ArrayContainsAll,
    exp.ArrayContainedBy,
    exp.MatchAgainst,
    exp.ExtendsLeft,
    exp.ExtendsRight,
    exp.Adjacent,
)
_OPERATOR_NAMES = {
    exp.BitwiseLeftShift: "<<",
    exp.BitwiseRightShift: ">>",
    ContainedByOrEqual: "<<=",
    ContainsOrEqual: ">>=",
    exp.ArrayOverlaps: "&&",
    exp.ArrayContainsAll: "@>",
    exp.ArrayContainedBy: "<@",
    exp.MatchAgainst: "@@",
    exp.ExtendsLeft: "&<",
    exp.ExtendsRight: "&>",
    exp.Adjacent: "-|-",
}


class SubtypeOperationRefused(ValueError):
    """An operation on a subtyped column the routed dialect can neither run natively nor
    emulate: refused by name, never answered over the column's text form."""

    code = "query.subtype_operation_unsupported"

    def __init__(self, subtype: str, operation: str, dialect: str) -> None:
        self.params = {"subtype": subtype, "operation": operation, "dialect": dialect}
        super().__init__(
            f"{operation} on a {subtype} column needs {subtype}'s own semantics, which {dialect} "
            f"neither has nor emulates; it is not answered over the column's text form"
        )


def subtype_marker(column: exp.Expr, subtype: str, *, alike: bool = False) -> exp.Anonymous:
    """The marker the compiler emits for a use of a subtyped column. ``alike``: what it is compared
    with is held in the same text form (:data:`_ALIKE`)."""
    said = [column, exp.Literal.string(subtype)]
    if alike:
        said.append(exp.Literal.string(_ALIKE))
    return exp.Anonymous(this=MARKER, expressions=said)


def marked(node: exp.Expr | None) -> tuple[exp.Expr, str] | None:
    """The column and subtype a marker carries; None when ``node`` is not a marker."""
    if not isinstance(node, exp.Anonymous) or str(node.this).lower() != MARKER:
        return None
    column, subtype = node.expressions[:2]
    return column, subtype.name


def read_marker(column: exp.Expr, subtype: str) -> exp.Anonymous:
    """The marker the compiler emits for a read of a subtyped column as a value."""
    return exp.Anonymous(this=READ_MARKER, expressions=[column, exp.Literal.string(subtype)])


def marked_read(node: exp.Expr | None) -> tuple[exp.Expr, str] | None:
    """The column and subtype a read marker carries; None when ``node`` is not one."""
    if not isinstance(node, exp.Anonymous) or str(node.this).lower() != READ_MARKER:
        return None
    column, subtype = node.expressions
    return column, subtype.name


def resolve_reads(tree: exp.Expr, dialect: str) -> exp.Expr:
    """``tree`` (to be written in ``dialect``) with every read marker replaced by the subtype's
    read form there, in place: the value as PostgreSQL's canonical text (REQ-2171)."""
    # The innermost first: a form takes a copy of its value, which may test another column's text.
    for node in reversed(list(tree.find_all(exp.Anonymous))):
        found = marked_read(node)
        if found is None:
            continue
        column, subtype = found
        form = read_form(subtype, dialect)
        if form is None:
            node.replace(column)
        else:
            # The subtype's read form, its column a hole the column's node takes.
            node.replace(fill(form.format(col="__col"), col=column, dialect=dialect))
    return tree


def strip_reads(tree: exp.Expr, held_as_text: Callable[[exp.Expr], bool]) -> None:
    """Replace, in place, each read marker whose column ``held_as_text`` accepts with the bare
    column: the address it is read from already holds the text (a replica)."""
    for node in list(tree.find_all(exp.Anonymous)):
        found = marked_read(node)
        if found is not None and held_as_text(found[0]):
            node.replace(found[0])


def is_spatial_call(node: exp.Expr | None) -> TypeGuard[exp.Func]:
    """Whether ``node`` is a spatial function's call (``ST_Contains``, ``ST_Intersects`` ...)."""
    return isinstance(node, exp.Func) and _function_name(node).lower().startswith("st_")


def _function_name(node: exp.Func) -> str:
    return str(node.this) if isinstance(node, exp.Anonymous) else node.sql_name()


# --- native forms -------------------------------------------------------------------------------

_CALL = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\((.*)\)$")


@functools.cache
def _native_template(form: str) -> exp.Expr:
    """The template of a subtype's declared native form (``ir_types.Subtype.native``), its hole
    ``__0`` the value: a type name a cast to it; a call (``f(g())``) its calls, the innermost
    applied first. The tree is shared: copy it to fill it (:func:`native_form` does)."""
    # REQ-913: template -- a subtype's native form, declared as text, read once into its calls
    call = _CALL.match(form)
    if call is None:
        return exp.Cast(this=exp.column("__0"), to=exp.DataType.build(form, udt=True))
    inner = call.group(2)
    argument = _native_template(inner) if inner else exp.column("__0")
    return exp.Anonymous(this=call.group(1), expressions=[argument.copy()])


def native_form(value: exp.Expr, form: str) -> exp.Expr:
    """``value`` given a native form: a type name casts to it; a call (``f(g())``) applies the
    innermost function first."""
    written = _native_template(form).copy()
    hole = next(c for c in written.find_all(exp.Column) if c.name == "__0" and not c.table)
    hole.replace(value)
    return written


def _call_arguments(node: exp.Func) -> list[exp.Expr]:
    args = [v for k, v in node.args.items() if k != "expressions" and isinstance(v, exp.Expr)]
    return [a for a in args if not isinstance(a, exp.Identifier)] + list(node.expressions)


def _unwrapped(node: exp.Expr) -> exp.Expr:
    while isinstance(node, exp.Paren):
        node = node.this
    return node


def _value(node: exp.Expr) -> exp.Expr:
    """An operand with its marker removed."""
    found = marked(_unwrapped(node))
    return found[0].copy() if found is not None else node.copy()


def operation_named(node: exp.Expr) -> str:
    """What ``node`` does to a value, as a refusal names it: its operator, or its function."""
    if isinstance(node, OPERATORS):
        return _OPERATOR_NAMES[type(node)]
    if isinstance(node, exp.Ordered):
        return "ORDER BY"
    if isinstance(node, exp.Between):
        return "BETWEEN"
    if isinstance(node, exp.In):
        return "IN"
    if isinstance(node, exp.Func):
        return _function_name(node)
    return node.key.upper() if not isinstance(node, COMPARISONS) else _COMPARISON_NAMES[type(node)]


_COMPARISON_NAMES = {
    exp.EQ: "=",
    exp.NEQ: "<>",
    exp.GT: ">",
    exp.GTE: ">=",
    exp.LT: "<",
    exp.LTE: "<=",
    exp.NullSafeEQ: "IS NOT DISTINCT FROM",
    exp.NullSafeNEQ: "IS DISTINCT FROM",
}


def _operands(node: exp.Expr) -> list[tuple[str, exp.Expr]]:
    """``(arg key, operand)`` for each operand the operation compares or combines."""
    if isinstance(node, exp.Ordered):
        return [("this", node.this)]
    if isinstance(node, exp.Between):
        return [("this", node.this), ("low", node.args["low"]), ("high", node.args["high"])]
    if isinstance(node, exp.In):
        return [("this", node.this)] + [("expressions", e) for e in node.expressions]
    if isinstance(node, exp.MatchAgainst):
        return [("expressions", e) for e in node.expressions]
    return [("this", node.this), ("expression", node.expression)]


def _each_operand(node: exp.Expr, write) -> None:
    """Replace every operand of ``node`` with ``write(operand without its marker)``."""
    for _key, operand in _operands(node):
        operand.replace(write(_value(operand)))


# --- emulations ---------------------------------------------------------------------------------


def _mac_key(value: exp.Expr) -> exp.Expr:
    """A MAC address as fixed-width hex: separators removed, lower case."""
    stripped = value
    for separator in (":", "-", "."):
        stripped = exp.Anonymous(
            this="REPLACE",
            expressions=[stripped, exp.Literal.string(separator), exp.Literal.string("")],
        )
    return exp.Lower(this=stripped)


def _mac_among(node: exp.Expr) -> exp.Expr | None:
    """A comparison of a MAC address with any or all of a written array's elements or of a query's
    rows, each by its key; None for any other array, whose elements are not read here."""
    written: list[tuple[exp.Expr, exp.Expr]] = []
    operands = [node.this, node.args["query" if isinstance(node, exp.In) else "expression"]]
    for operand in operands:
        among = operand if isinstance(node, exp.In) else sought_among(operand)
        if among is None or operand is node.this and isinstance(node, exp.In):
            written.append((operand, _mac_key(_value(operand))))
        elif isinstance(among, exp.Query):
            written.append((among, _each_row(among, _mac_key)))
        elif isinstance(among, exp.Array):
            keys = [_mac_key(element.copy()) for element in among.expressions]
            written.append((among, exp.Array(expressions=keys)))
        else:
            return None
    for operand, key in written:
        operand.replace(key)
    return node


def _or(*parts: exp.Expr) -> exp.Expr:
    return exp.Paren(this=exp.or_(*parts))


def _and(*parts: exp.Expr) -> exp.Expr:
    return exp.Paren(this=exp.and_(*parts))


# --- address operators on DuckDB, which has <<= and >>= of its own ------------------------------


def _duckdb_inet_key(address: exp.Expr) -> exp.Expr:
    """DuckDB's inet orders by address before mask; PostgreSQL by network, then mask, then
    address (10.0.0.1/24 before 10.0.0.0/32). Its network, then itself, is PostgreSQL's order.
    The two of a NULL are a pair of NULLs, which DuckDB compares as a value after every other, so
    a NULL address gives none: NULL, as the address itself compares."""
    key = exp.Tuple(
        expressions=[exp.Anonymous(this="network", expressions=[address.copy()]), address]
    )
    if isinstance(address, exp.Cast) and address.this.is_string:
        return key  # a literal, never NULL
    held = exp.Not(this=exp.Is(this=address.copy(), expression=exp.Null()))
    return exp.Case(ifs=[exp.If(this=held, true=key)])


def sought_among(node: exp.Expr) -> exp.Expr | None:
    """The array or the query a comparison takes any or all of (``= ANY(ARRAY[..])``, ``<> ALL(SELECT
    ..)``); None for any other operand."""
    if isinstance(node, (exp.Any, exp.All)):
        return _unwrapped(node.this)
    if isinstance(node, exp.Anonymous) and str(node.this).upper() in ("ALL", "SOME"):
        return _unwrapped(node.expressions[0])
    return None


#: The name of the rows a comparison or a sort is given in place of a query, and of their value.
_ROWS, _VALUE = "_provisa_sought", "value"


def _each_row(query: exp.Query, write: Callable[[exp.Expr], exp.Expr]) -> exp.Expr:
    """The query of one column ``query`` with each of its values written by ``write``."""
    alias = exp.TableAlias(this=exp.to_identifier(_ROWS), columns=[exp.to_identifier(_VALUE)])
    body = query.this if isinstance(query, exp.Subquery) and not query.alias else query
    rows = exp.Subquery(this=body.copy(), alias=alias)
    value = write(exp.column(_VALUE, table=_ROWS))
    return exp.Subquery(this=exp.Select(expressions=[value]).from_(rows))


def _given_type(among: exp.Expr, form: str, dialect: str) -> exp.Expr:
    """The array or the query ``among`` with each of its values given the native type ``form``."""
    element = exp.DataType(this=exp.DataType.Type.USERDEFINED, kind=form)
    if isinstance(among, exp.Query):  # a Subquery is one
        return _each_row(among, lambda value: exp.Cast(this=value, to=element))
    listed = exp.DataType(this=exp.DataType.Type.ARRAY, expressions=[element], nested=True)
    if dialect != "duckdb":
        return exp.Cast(this=among.copy(), to=listed)
    # DuckDB reads no text of an array: one written in the statement is its elements.
    return array_input(exp.Cast(this=array_input(among.copy()), to=listed))


def _address_among(node: exp.Expr, form: str, dialect: str) -> exp.Expr | None:
    """A comparison of an address with any or all of an array's elements or a query's rows, each
    given the type; None where DuckDB has none: its order of two addresses is not PostgreSQL's
    (:func:`_duckdb_inet_key`)."""
    if isinstance(node, exp.In):
        node.this.replace(native_form(_value(node.this), form))
        node.args["query"].replace(_given_type(node.args["query"], form, dialect))
        return node
    if dialect == "duckdb" and not isinstance(node, (exp.EQ, exp.NEQ)):
        return None
    for operand in (node.this, node.expression):
        among = sought_among(operand)
        if among is None:
            operand.replace(native_form(_value(operand), form))
        else:
            among.replace(_given_type(among, form, dialect))
    return node


def _duckdb_address_compared(node: exp.Expr, form: str) -> exp.Expr:
    """A comparison of two addresses. One that is at least, or at most, the other is not before, or
    not after, it: DuckDB reads ``a >= b AND a <= c`` as the BETWEEN it has none of."""
    _each_operand(node, lambda value: _duckdb_inet_key(native_form(value, form)))
    opposite = {exp.GTE: exp.LT, exp.LTE: exp.GT}.get(type(node))
    if opposite is None:
        return node
    strict = opposite(this=node.this.copy(), expression=node.expression.copy())
    return exp.Paren(this=exp.Not(this=exp.Paren(this=strict)))


def _duckdb_address_between(node: exp.Between, form: str) -> exp.Expr:
    """BETWEEN as neither before nor after: DuckDB has none of a tuple, and reads one in ``a >= b
    AND a <= c`` too."""
    value, low, high = (
        _duckdb_inet_key(native_form(_value(operand), form)) for _key, operand in _operands(node)
    )

    def within(least: exp.Expr, most: exp.Expr) -> exp.Expr:
        return exp.Not(
            this=_or(
                exp.LT(this=value.copy(), expression=least.copy()),
                exp.GT(this=value.copy(), expression=most.copy()),
            )
        )

    if node.args.get("symmetric"):
        return _or(within(low, high), within(high, low))
    return exp.Paren(this=within(low, high))


def _duckdb_address_operator(node: exp.Expr, a: exp.Expr, b: exp.Expr) -> exp.Expr:
    within = ContainedByOrEqual(this=a.copy(), expression=b.copy())
    around = ContainsOrEqual(this=a.copy(), expression=b.copy())
    if isinstance(node, exp.BitwiseLeftShift):  # a << b: strictly within
        return _and(within, exp.Not(this=ContainedByOrEqual(this=b.copy(), expression=a.copy())))
    if isinstance(node, exp.BitwiseRightShift):  # a >> b: strictly around
        return _and(around, exp.Not(this=ContainedByOrEqual(this=a.copy(), expression=b.copy())))
    if isinstance(node, exp.ArrayOverlaps):
        return _or(within, around)
    return within if isinstance(node, ContainedByOrEqual) else around


# --- resolution ---------------------------------------------------------------------------------


def _is_among(node: exp.Expr) -> bool:
    """Whether ``node`` looks for a value among an array's elements or a query's rows."""
    if isinstance(node, exp.In):
        return node.args.get("query") is not None
    return isinstance(node, COMPARISONS) and any(
        sought_among(operand) is not None for _key, operand in _operands(node)
    )


def _native(node: exp.Expr, subtype: str, dialect: str, form: str) -> exp.Expr | None:
    """``node`` with the native type given where it decides the answer; None when the dialect's
    native type has no form of this operation."""
    semantics = SUBTYPES[subtype].semantics
    if semantics in ("address", "mac") and _is_among(node):
        return _address_among(node, form, dialect)
    if isinstance(node, (exp.Ordered, exp.Between, exp.In, *COMPARISONS)):
        if semantics == "address" and dialect == "duckdb":
            if isinstance(node, exp.Between):
                return _duckdb_address_between(node, form)
            return _duckdb_address_compared(node, form)
        _each_operand(node, lambda v: native_form(v, form))
        return node
    if is_spatial_call(node):
        # The marked column, and a shape written as WKT text beside it, get the native type.
        for arg in _call_arguments(node):
            inner = _unwrapped(arg)
            found = marked(inner)
            if found is not None:
                arg.replace(native_form(found[0].copy(), form))
            elif isinstance(inner, exp.Literal) and inner.is_string:
                arg.replace(native_form(inner.copy(), form))
        return node
    if dialect == "postgres" and isinstance(node, exp.Func):
        # A function of the type (lower(range)): the marked argument gets the type.
        for arg in _call_arguments(node):
            found = marked(_unwrapped(arg))
            if found is not None:
                arg.replace(native_form(found[0].copy(), form))
        return node
    if dialect == "postgres":
        # Every operator is PostgreSQL's own; the marked side gets the type, the other side's
        # type (a range or an element, a tsquery) PostgreSQL infers.
        for _key, operand in _operands(node):
            found = marked(_unwrapped(operand))
            if found is not None:
                operand.replace(native_form(found[0].copy(), form))
        return node
    if semantics == "address" and dialect == "duckdb" and isinstance(node, OPERATORS):
        a = native_form(_value(node.this), form)
        b = native_form(_value(node.expression), form)
        return _duckdb_address_operator(node, a, b)
    return None


def _emulated(node: exp.Expr, subtype: str) -> exp.Expr | None:
    semantics = SUBTYPES[subtype].semantics
    if semantics == "mac" and _is_among(node):
        return _mac_among(node)
    if semantics == "mac" and isinstance(node, (exp.Ordered, exp.Between, exp.In, *COMPARISONS)):
        _each_operand(node, _mac_key)
        return node
    return None


def _keeps_a_row_by(node: exp.Expr) -> bool:
    """Whether a row is kept only where ``node`` finds its value, so that not found and not known are
    one. ClickHouse says "not found" of a value missing among a query's rows where one is NULL, for
    which PostgreSQL says NULL: a NOT IN would keep the row."""
    if not isinstance(node, exp.In):
        if not (isinstance(node, exp.EQ) and isinstance(node.expression, exp.Any)):
            return False
    at = node
    while isinstance(at.parent, (exp.And, exp.Or, exp.Paren)):
        at = at.parent
    return isinstance(at.parent, (exp.Where, exp.Having)) or (
        isinstance(at.parent, exp.Join) and at.arg_key == "on"
    )


def _resolve_one(node: exp.Expr, marker: exp.Expr, subtype: str, dialect: str) -> exp.Expr:
    sub = SUBTYPES[subtype]
    form = sub.native.get(dialect)
    if form is not None:
        written = _native(node, subtype, dialect, form)
        if written is not None:
            return written
    elif "*" in sub.emulated or dialect in sub.emulated:
        written = _emulated(node, subtype)
        if written is not None:
            return written
    elif marker.expressions[2:] and (  # held alike (:data:`_ALIKE`)
        dialect != "clickhouse" or not _is_among(node) or _keeps_a_row_by(node)
    ):
        _each_operand(node, lambda value: value)
        return node
    raise SubtypeOperationRefused(subtype, operation_named(node), dialect)


def _sorted_apart(tree: exp.Expr) -> exp.Expr:
    """``tree`` with each set operation, and each query in parentheses, sorted by a marked column
    read by a SELECT of its own, which sorts it: such a sort takes the name of a column of the
    result and no value made of one."""
    for query in reversed(list(tree.find_all(exp.SetOperation, exp.Subquery))):
        order = query.args.get("order")
        if order is None or not any(
            marked(_unwrapped(ordered.this)) is not None for ordered in order.expressions
        ):
            continue
        body = query.copy()
        sorts = {part: body.args.get(part) for part in ("order", "limit", "offset")}
        alias = body.args.get("alias")
        for part in (*sorts, "alias"):
            body.set(part, None)
        body = body.unnest() if isinstance(body, exp.Subquery) else body
        rows = exp.Subquery(this=body, alias=exp.TableAlias(this=exp.to_identifier(_ROWS)))
        outer: exp.Expr = exp.Select(expressions=[exp.Star()]).from_(rows)
        for part, said in sorts.items():
            outer.set(part, said)
        if isinstance(query, exp.Subquery):
            outer = exp.Subquery(this=outer, alias=alias)
        outer.meta.update(query.meta)
        if query is tree:
            tree = outer
        else:
            query.replace(outer)
    return tree


def resolve_subtypes(tree: exp.Expr, dialect: str) -> exp.Expr:
    """``tree`` (parsed from PostgreSQL) with every marked operation written for ``dialect``.
    Raises :class:`SubtypeOperationRefused` for one the dialect cannot answer natively."""
    tree = _sorted_apart(tree)
    # The innermost first: an operation takes a copy of its operands.
    for marker in reversed(list(tree.find_all(exp.Anonymous))):
        found = marked(marker)
        if found is None or marker.parent is None:
            continue  # not a marker, or one an earlier operation already wrote
        node: exp.Expr = marker
        while isinstance(node.parent, exp.Paren):
            node = node.parent
        operation = node.parent
        if operation is None:
            continue  # in parentheses an earlier operation already wrote without
        written = _resolve_one(operation, marker, found[1], dialect)
        if written is not operation:
            operation.replace(written)
    return tree


__all__ = [
    "MARKER",
    "READ_MARKER",
    "SubtypeOperationRefused",
    "is_spatial_call",
    "marked",
    "marked_read",
    "native_form",
    "operation_named",
    "read_marker",
    "resolve_reads",
    "resolve_subtypes",
    "sought_among",
    "strip_reads",
    "subtype_marker",
]
