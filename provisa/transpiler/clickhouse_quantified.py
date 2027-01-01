# Copyright (c) 2026 Kenneth Stott
# Canary: 1c267c47-024d-436c-a54b-276a743af08f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A value compared with ANY (SOME) or ALL of a list or of a query's rows on ClickHouse (REQ-913,
REQ-2236: polyfill.quantified's rows).

ClickHouse has no comparison with ANY or ALL of a list, and one with a query's rows that passes over
their nulls. ``has(list, x)`` and ``x IN (query)`` tell whether an element is equal, never that a
null leaves it unknown, and ``x > ANY`` is ``x`` above the least element, ``x > ALL`` above the
greatest. So each is written as: what it is of no element; what the elements there are decide;
null where ``x`` or an element is null; else the rest.

A filter reads null as false, so there ``= ANY`` is ``has`` or ``IN`` alone, which ClickHouse's
indexes serve.

``IN`` itself is ``= ANY``: where a null is told from false (``NOT IN``, a value selected), it is
written as that is."""

# Requirements: REQ-913, REQ-2236

from __future__ import annotations

import hashlib

from collections.abc import Callable, Sequence
from datetime import date, datetime

import sqlglot.expressions as exp

from provisa.transpiler.form_templates import fill
from provisa.transpiler.quantified_lists import (
    COMPARISONS,
    compared_with,
    filters,
    holding_none,
    holds_none,
    mark,
    of_elements,
    placed,
    query_of,
    uncast,
    unknown,
    with_lists_told,
    written_elements,
)

_DIALECT = "clickhouse"
#: The rows of the query compared with, as its subquery names them: how many, how many not null
#: and, for an ordered comparison, the least and the greatest.
_COUNTS = "(SELECT (COUNT(), COUNT(_e)) FROM _rows AS _q(_e))"
_EXTREMES = "(SELECT (COUNT(), COUNT(_e), MIN(_e), MAX(_e)) FROM _rows AS _q(_e))"
#: The rows of the query a row of values is compared with: how many, and how many hold a null.
_ROW_COUNTS = "(SELECT (COUNT(), countIf(__null)) FROM _rows AS _q)"
#: What a row of values is refused with where a null leaves it unknown, as it is read.
_ROW_NULLS = (
    "a row of values compared by IN with the rows of a query has no answer here where a value of "
    "either is null: leave out the nulls, or compare each value by itself"
)
#: Whether a row is equal to a value, of a query IN does not take: one that reads the row around it.
_EQUAL_ROW = "EXISTS(SELECT 1 FROM _rows AS _q(_e) WHERE _e = __value)"


def _form(written: str, **holes: exp.Expr) -> exp.Expr:
    return fill(written, dialect=_DIALECT, **holes)


def _of_rows(written: str, rows: exp.Expr, **holes: exp.Expr) -> exp.Expr:
    """The form ``written``, its ``_rows`` the query ``rows``."""
    form = _form(written, **holes)
    source = next(t for t in form.find_all(exp.Table) if t.name == "_rows")
    source.replace(exp.Subquery(this=rows.copy(), alias=source.args["alias"]))
    return form


def _reads_the_row_around(rows: exp.Expr) -> bool:
    """Whether the query ``rows`` names a column of a table that is not its own."""
    own = {
        source.alias_or_name.lower()
        for source in rows.find_all(exp.Table, exp.Subquery, exp.CTE, exp.Lateral, exp.Unnest)
    }
    return any(c.table and c.table.lower() not in own for c in rows.find_all(exp.Column))


def _is_said(element: exp.Expr) -> bool:
    """Whether ``element`` is a value the statement writes."""
    held = uncast(element)
    held = held.this if isinstance(held, exp.Neg) else held
    return isinstance(held, (exp.Literal, exp.Boolean))


def _of_written(
    node: exp.Expr, every: bool, membership: bool, elements: list[exp.Expr]
) -> exp.Expr:
    """The comparison with each element the statement writes. ClickHouse's IN passes over a null
    of its list, so it is of the values written and the null beside it."""
    values = [e for e in elements if not isinstance(uncast(e), exp.Null)]
    if not (membership and values and all(map(_is_said, values))):
        return of_elements(node, every, False, elements)
    form: exp.Expr = exp.In(this=node.this.copy(), expressions=values)
    if len(values) < len(elements):
        form = exp.Or(this=form, expression=unknown())
        form = exp.Paren(this=form) if every else form
    return exp.Paren(this=exp.Not(this=form) if every else form)


def _holds(node: exp.Expr, every: bool, least: exp.Expr, greatest: exp.Expr) -> exp.Expr:
    """Whether the comparison ``node`` holds of the elements that are not null, by the ``least``
    and the ``greatest`` of them: of one for ANY, of every one for ALL."""
    kind = type(node)

    def test(element: exp.Expr) -> exp.Expr:
        return kind(this=node.this.copy(), expression=element.copy())

    if kind in (exp.EQ, exp.NEQ):
        both = exp.And if every else exp.Or
        return exp.Paren(this=both(this=test(least), expression=test(greatest)))
    above = kind in (exp.GT, exp.GTE)
    return test(greatest if above == every else least)


def _answered(every: bool, decided: exp.Expr, unknown_where: exp.Expr) -> exp.Case:
    """ANY true, or ALL false, where the elements there are have ``decided`` it; null
    ``unknown_where``; else ANY false and ALL true."""
    return exp.Case(
        ifs=[
            exp.If(this=decided, true=exp.Boolean(this=not every)),
            exp.If(this=unknown_where, true=exp.Null()),
        ],
        default=exp.Boolean(this=every),
    )


def _with_rows(node: exp.Expr, every: bool, membership: bool, rows: exp.Expr) -> exp.Expr:
    """The comparison with the rows of the query ``rows``."""
    value = node.this
    if membership:
        if _reads_the_row_around(rows):
            decided = _of_rows(_EQUAL_ROW, rows, value=value)
        else:
            decided = exp.In(this=value.copy(), query=exp.Subquery(this=rows.copy()))
        if not every and filters(node):
            return placed(decided, node)
        told = _of_rows(_COUNTS, rows)
    else:
        told = _of_rows(_EXTREMES, rows)
        least, greatest = (
            _form("tupleElement(__told, __at)", told=told, at=exp.Literal.number(at))
            for at in (3, 4)
        )
        decided = _holds(node, every, least, greatest)
        decided = exp.Not(this=exp.Paren(this=decided)) if every else decided
    unknown_where = _form(
        "__value IS NULL OR tupleElement(__told, 2) < tupleElement(__told, 1)",
        value=value,
        told=told,
    )
    form = _answered(every, decided, unknown_where)
    # A query of no rows that reads the row around it answers null, not a tuple.
    none = _form("ifNull(tupleElement(__told, 1), 0) = 0", told=told)
    form.set("ifs", [exp.If(this=none, true=exp.Boolean(this=every)), *form.args["ifs"]])
    return form


def _may_be_null(held: exp.Expr) -> bool:
    """Whether the list ``held`` is a CASE that answers null somewhere: a Variant on ClickHouse,
    whose arrays are never null."""
    of = uncast(held)
    if not isinstance(of, exp.Case):
        return isinstance(of, exp.Null)
    default = of.args.get("default")
    return default is None or any(
        map(_may_be_null, (default, *(i.args["true"] for i in of.args["ifs"])))
    )


def _with_list(node: exp.Expr, every: bool, membership: bool, held: exp.Expr) -> exp.Expr:
    """The comparison with the elements of the list ``held``."""
    bound = isinstance(uncast(held), exp.Parameter)
    null = _may_be_null(held)
    if not (bound or isinstance(held, exp.Column) or (membership and not every and filters(node))):
        # A computed list is named where the form first reads it, not written again at each place
        # (its text can be past what ClickHouse takes). A name is the statement's, so it is the
        # list's own: one name of two lists is refused. Not a lambda's parameter: ClickHouse's
        # query condition cache answers one lambda in a filter with the rows of another.
        name = f"_list_{hashlib.sha256(held.sql('clickhouse').encode()).hexdigest()[:16]}"
        form = _tested(node, every, membership, exp.column(name), null=null, bound=False)
        first = next(c for c in form.find_all(exp.Column) if c.name == name)
        first.replace(exp.Paren(this=exp.alias_(held.copy(), name)))
        return form
    return _tested(node, every, membership, held, null=null, bound=bound)


def _tested(
    node: exp.Expr, every: bool, membership: bool, held: exp.Expr, *, null: bool, bound: bool
) -> exp.Expr:
    """The comparison with the elements of the list ``held``, which may be ``null`` or is
    ``bound``."""
    value = node.this
    # has() does not take a Variant; this makes it an array, a null one empty.
    listed = _form("arrayConcat(__list)", list=held) if null else held
    if membership and not every and filters(node):
        own = exp.EQ(this=value.copy(), expression=exp.Any(this=exp.Paren(this=listed.copy())))
        return mark(own if bound or _is_said(value) else _of_a_value(own), held, every)
    if membership:
        decided = _form("NOT __value IS NULL AND has(__list, __value)", value=value, list=listed)
    else:
        least, greatest = (_form(f"{f}(__list)", list=listed) for f in ("arrayMin", "arrayMax"))
        decided = _holds(node, every, least, greatest)
        decided = exp.Not(this=exp.Paren(this=decided)) if every else decided
    form = _answered(
        every, decided, _form("__value IS NULL OR has(__list, NULL)", value=value, list=listed)
    )
    first = []
    if null:
        first.append(exp.If(this=_form("__list IS NULL", list=held), true=exp.Null()))
    if not bound:  # a bound list of none is told with the values
        none = _form("empty(__list)", list=listed)
        first.append(exp.If(this=none, true=exp.Boolean(this=every)))
    form.set("ifs", [*first, *form.args["ifs"]])
    return mark(form, held, every)


def _of_a_value(comparison: exp.Expr) -> exp.Expr:
    """``comparison``, which ClickHouse's writer writes as a has(), of a value that is not null:
    has() finds a null in a list."""
    told = exp.Not(this=exp.Is(this=comparison.this.copy(), expression=exp.Null()))
    return exp.Paren(this=exp.And(this=told, expression=comparison.copy()))


def quantified(node: exp.Expr, _dialect: str) -> exp.Expr | None:
    """A comparison with ANY or ALL by has, IN or the least and greatest element; and an IN where
    a null is told from false (:func:`_membership`).

    Of elements the statement writes it is made with each; it is null where PostgreSQL's is.

    None for any other node."""
    if isinstance(node, exp.In):
        return _membership(node)
    if not isinstance(node, COMPARISONS):
        return None
    compared = compared_with(node)
    if compared is None:
        return None
    every, held = compared
    membership = isinstance(node, exp.NEQ if every else exp.EQ)
    elements = written_elements(held, node.this)
    if elements is not None:
        return _of_written(node, every, membership, elements)
    if isinstance(uncast(held), exp.Null):
        return unknown()
    rows = query_of(held)
    if rows is not None:
        return _with_rows(node, every, membership, rows)
    return _with_list(node, every, membership, held)


def _membership(node: exp.In) -> exp.Expr | None:
    """``node``, an IN, where a null answer is told from a false one: that of a query is as
    ``= ANY`` is; of a list, or of rows, it is made with each element. None where it stands: a
    filter's, one of a list of values the statement writes, none null, and one of a query that
    reads the row around it, which ClickHouse has no IN of and refuses."""
    if _is_a_condition(node) or filters(node):
        return None
    value = _row(node.this)
    rows = node.args.get("query")
    if rows is not None:
        query = rows.this if isinstance(rows, exp.Subquery) and rows.is_wrapper else rows
        if _reads_the_row_around(query):
            return None
        if isinstance(value, exp.Tuple):
            return _row_in_rows(value, query)
        return _with_rows(node, False, True, query)
    elements = node.expressions
    if len(elements) == 1 and isinstance(elements[0], exp.Values):
        written = [row.expressions for row in elements[0].expressions]
        elements = [r[0] if len(r) == 1 else exp.Tuple(expressions=r) for r in written]
    if isinstance(value, exp.Tuple):
        width = len(value.expressions)
        rows_of = [_row(e) for e in elements]
        if not all(isinstance(r, exp.Tuple) and len(r.expressions) == width for r in rows_of):
            return None  # no row, or one of another width: the engine's to refuse, as PostgreSQL
        return exp.Paren(this=exp.or_(*(_equal_rows(value, r) for r in rows_of), copy=False))
    if all(map(_is_said, elements)):
        return None
    said = exp.EQ(this=node.this.copy(), expression=exp.null())
    return _of_written(said, False, True, [e.copy() for e in elements])


def _is_a_condition(node: exp.Expr) -> bool:
    """Whether ``node`` is what a WHEN asks, which a null answer does not meet, as a false one does
    not. A CASE of a value compares that value with it, and tells the two apart."""
    parent = node.parent
    if not isinstance(parent, exp.If) or node.arg_key != "this":
        return False
    case = parent.parent
    return not (isinstance(case, exp.Case) and case.args.get("this") is not None)


def _row(value: exp.Expr) -> exp.Expr:
    """``value`` out of its parentheses; ``ROW(a, b)`` as the row ``(a, b)`` it is."""
    value = value.unnest()
    if isinstance(value, exp.Anonymous) and value.name.upper() == "ROW":
        return exp.Tuple(expressions=[item.copy() for item in value.expressions])
    return value


def _equal_rows(one: exp.Expr, other: exp.Expr) -> exp.Expr:
    """Whether the row ``one`` equals the row ``other``: null where a value of either is null and
    no other pair tells them apart."""
    pairs = zip(one.expressions, other.expressions, strict=True)
    return exp.and_(*(exp.EQ(this=a.copy(), expression=b.copy()) for a, b in pairs), copy=False)


def _any_null(values: Sequence[exp.Expr]) -> exp.Expr:
    each = (exp.Is(this=value.copy(), expression=exp.null()) for value in values)
    return exp.or_(*each, copy=False)


def _row_in_rows(value: exp.Tuple, rows: exp.Expr) -> exp.Expr:
    """Whether the row ``value`` is among the rows of the query ``rows``: true and false as ClickHouse
    tells them where neither holds a null, and refused as it is read where one does."""
    names = [f"_e{at}" for at in range(len(value.expressions))]
    told = _of_rows(_ROW_COUNTS, rows, null=_any_null([exp.column(name) for name in names]))
    counted = next(alias for alias in told.find_all(exp.TableAlias) if alias.name == "_q")
    counted.set("columns", [exp.to_identifier(name) for name in names])
    null = _form(
        "throwIf(__here OR tupleElement(__told, 2) > 0, __why)",
        here=exp.Paren(this=_any_null(value.expressions)),
        told=told,
        why=exp.Literal.string(_ROW_NULLS),
    )
    among = exp.In(this=value.copy(), query=exp.Subquery(this=rows.copy()))
    form = _answered(False, among, null)
    none = _form("tupleElement(__told, 1) = 0", told=told)
    form.set("ifs", [exp.If(this=none, true=exp.Boolean(this=False)), *form.args["ifs"]])
    return form


def _holds_a_null(value: object) -> bool:  # object-ok: any bound value
    return holds_none(value) or (
        isinstance(value, (list, tuple)) and any(element is None for element in value)
    )


def _told(form: exp.Expr, value: object, every: bool) -> exp.Expr | None:  # object-ok: bound
    if holds_none(value):
        return holding_none(form, value, every)
    # Every other form asks for a null itself.
    return _of_a_value(form) if isinstance(form, exp.EQ) else None


def _moments(value: object) -> str | None:  # object-ok: any bound value
    """The array type of a bound list of dates or of timestamps; None of any other value."""
    if not isinstance(value, (list, tuple)):
        return None
    kinds = {type(element) for element in value if element is not None}
    if kinds == {date}:
        return "Array(Nullable(Date32))"
    return "Array(Nullable(DateTime64(6)))" if kinds == {datetime} else None


def without_values(
    values: Sequence[object],  # object-ok: the statement's bound values, of any bindable type
) -> Callable[[exp.Expr], exp.Expr] | None:
    """A tree wrapper (``bind_style``) that writes what ``values`` say of the lists compared with
    ANY or ALL; None where they say nothing.

    The comparison with one that holds no value is what PostgreSQL answers of it, and a has() over
    one that holds a null is of a value that is not. A null cast to a list, which ClickHouse has
    none of, is the null it is. A list of dates is cast to one: a driver that writes its values
    into the statement writes each as text, which has() compares with no date."""
    told = with_lists_told(values, _holds_a_null, _told)
    null = {str(n) for n, value in enumerate(values, start=1) if value is None}
    typed = {str(n): kind for n, value in enumerate(values, start=1) if (kind := _moments(value))}
    if told is None and not typed:
        return None

    def wrap(tree: exp.Expr) -> exp.Expr:
        tree = tree if told is None else told(tree)
        for parameter in list(tree.find_all(exp.Parameter)):
            number = parameter.name
            cast = parameter.parent
            is_cast = isinstance(cast, exp.Cast)
            if number in null and is_cast and cast.to.is_type(exp.DataType.Type.ARRAY):
                cast.replace(exp.null())
            elif number in typed and not is_cast:
                to = exp.DataType.build(typed[number], dialect="clickhouse")
                parameter.replace(exp.Cast(this=parameter.copy(), to=to))
        return tree

    return wrap
