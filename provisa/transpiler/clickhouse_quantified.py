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

from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import date, datetime
from itertools import combinations
from types import MappingProxyType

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
#: The meta of an IN of bound values that tells a null from false.
_OF_BOUND = "in_of_bound_values"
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
    """A comparison with ANY or ALL by has, IN or the least and greatest element.

    An IN is written too where a null is told from false (:func:`_membership`).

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
    ``= ANY`` is; of a list it is the engine's own IN of the values written or bound
    (:func:`_among`), and each other element is compared by itself. None where it stands: a
    filter's; one of values the statement writes, none null; one of a query or of a VALUES that
    reads the row around it; and a row compared with a query."""
    if _is_a_condition(node) or filters(node):
        return None
    value = _row(node.this)
    rows = node.args.get("query")
    if rows is not None:
        query = rows.this if isinstance(rows, exp.Subquery) and rows.is_wrapper else rows
        if isinstance(value, exp.Tuple) or _reads_the_row_around(query):
            return None
        return _with_rows(node, False, True, query)
    elements = node.expressions
    if len(elements) == 1 and isinstance(elements[0], exp.Values):
        if _reads_past_its_query(node, elements[0]):
            return None
        written = [row.expressions for row in elements[0].expressions]
        elements = [r[0] if len(r) == 1 else exp.Tuple(expressions=r) for r in written]
    if isinstance(value, exp.Tuple):
        width = len(value.expressions)
        rows_of = [_row(e) for e in elements]
        if not all(isinstance(r, exp.Tuple) and len(r.expressions) == width for r in rows_of):
            return None  # no row, or one of another width: the engine's to refuse, as PostgreSQL
        return _row_among(value, rows_of)
    if all(map(_is_said, elements)):
        return None
    return _among(node.this, elements)


def _reads_past_its_query(node: exp.In, listed: exp.Values) -> bool:
    """Whether ``listed``, the VALUES of ``node``, reads a row of a query around the one ``node``
    is in: that IN stays as it is said, which ClickHouse refuses. A column of no table may be that
    row's where ``node`` is in a subquery of a condition or of a value."""
    select = node.find_ancestor(exp.Select)
    if select is None:
        return False
    own = _sources(select)
    # What a subquery of the VALUES reads of its own.
    own |= {t.alias_or_name.lower() for t in listed.find_all(exp.Table, exp.Subquery, exp.CTE)}
    within = _is_within_an_expression(select)
    return any(
        c.table.lower() not in own if c.table else within for c in listed.find_all(exp.Column)
    )


def _sources(select: exp.Select) -> set[str]:
    """The names ``select``'s own FROM, joins and laterals give, those joined in parentheses too."""
    kinds = (exp.Table, exp.Subquery, exp.Lateral, exp.Unnest)

    def of_its_own(held: exp.Expr) -> bool:
        return isinstance(held, exp.Select) or (isinstance(held, kinds[1:]) and bool(held.alias))

    parts = [select.args.get("from_")]
    parts += [*(select.args.get("joins") or ()), *(select.args.get("laterals") or ())]
    return {
        held.alias_or_name.lower()
        for part in parts
        if part is not None
        for held in part.walk(prune=of_its_own)
        if isinstance(held, kinds)
    }


def _is_within_an_expression(query: exp.Expr) -> bool:
    """Whether ``query`` is, at any depth, of a subquery that stands where a value does."""
    inner = query
    while inner.parent is not None:
        outer = inner.parent
        passes = (exp.Subquery, exp.From, exp.Join, exp.CTE, exp.With, exp.Query)
        if not isinstance(outer, (*passes, exp.DML, exp.DDL)):
            return True
        if isinstance(outer, exp.Select) and inner.arg_key not in ("from_", "joins", "with_"):
            return True
        inner = outer
    return False


def _bound_number(element: exp.Expr) -> str | None:
    """The number of the parameter ``element`` is, cast or not; None of any other element."""
    held = uncast(element)
    return held.name if isinstance(held, exp.Parameter) else None


def _is_listed(element: exp.Expr) -> bool:
    """Whether ``element`` is a value the statement writes or binds, which an IN takes."""
    return _is_said(element) or _bound_number(element) is not None


def _is_reckoned(element: exp.Expr) -> bool:
    """Whether ``element`` is a sum, a difference or a product of values the statement writes,
    which is never null."""
    held = uncast(element)
    if isinstance(held, (exp.Add, exp.Sub, exp.Mul)):
        return _is_reckoned(held.this) and _is_reckoned(held.expression)
    return _is_said(held)


def _with_binds(form: exp.In, listed: Sequence[exp.Expr]) -> exp.In:
    """``form``, marked where it is an IN of bound values among ``listed``: what they are may
    change it (:func:`_bound_told`)."""
    bound = [uncast(e) for e in listed if _bound_number(e) is not None]
    for parameter in bound:
        mark(parameter, parameter, False)
    if bound:
        form.meta[_OF_BOUND] = True
    return form


def _among(value: exp.Expr, elements: Sequence[exp.Expr]) -> exp.Expr:
    """Whether ``value`` is one of ``elements``: by ClickHouse's own IN, null where the value is,
    of those written, reckoned or bound, which passes over a null among them."""
    takes = [_is_listed(e) or _is_reckoned(e) for e in elements]
    listed = [e.copy() for e, taken in zip(elements, takes, strict=True) if taken]
    others = [e for e, taken in zip(elements, takes, strict=True) if not taken]
    parts: list[exp.Expr] = []
    if listed:
        parts.append(_with_binds(exp.In(this=value.copy(), expressions=listed), listed))
    compared = [e for e in others if not isinstance(uncast(e), exp.Null)]
    parts += [exp.EQ(this=value.copy(), expression=e.copy()) for e in compared]
    if len(compared) < len(others):
        parts.append(unknown())
    return exp.Paren(this=exp.or_(*parts, copy=False))


def _kind(cell: exp.Expr, bound: Mapping[str, str]) -> str:
    """What one array holds ``cell`` beside: ClickHouse has no array of whole numbers of 64 bits
    and floats, nor of numbers and texts. ``bound`` names the kind of each bound value, by its number, once they are told."""
    if isinstance(cell, exp.Cast):
        return cell.to.sql(_DIALECT)
    held = uncast(cell)
    if isinstance(held, exp.Parameter):
        return f"bound {bound.get(held.name, '')}"
    held = held.this if isinstance(held, exp.Neg) else held
    if not isinstance(held, exp.Literal) or held.is_string:
        return type(held).__name__
    if not held.name.isdigit():
        return "fraction"
    # One of more than 32 bits is unsigned, or signed below zero.
    return f"whole {isinstance(cell, exp.Neg)}" if len(held.name) > 9 else "whole"


def _row_among(
    value: exp.Tuple, rows: Sequence[exp.Expr], bound: Mapping[str, str] = MappingProxyType({})
) -> exp.Expr:
    """Whether the row ``value`` is one of ``rows``: by ClickHouse's own IN of those of values
    written or ``bound`` (:func:`_kind`). Each other is compared by itself, and so are those of one
    kind where that is the shorter."""
    if len(value.expressions) == 1:
        return _among(value.expressions[0], [row.expressions[0] for row in rows])
    listed: dict[tuple[str, ...], list[exp.Expr]] = {}
    for row in rows:
        if all(map(_is_listed, row.expressions)):
            cells = row.expressions
            written = all(map(_is_plain, cells))
            kinds = () if written else tuple(_kind(cell, bound) for cell in cells)
            listed.setdefault(kinds, []).append(row)
    long = [of for of in listed.values() if len(of) > 2 ** len(value.expressions)]
    kept = {id(row) for of in long for row in of}
    parts = [_row_in_list(value, of) for of in long]
    parts += [_equal_rows(value, row) for row in rows if id(row) not in kept]
    return exp.Paren(this=exp.or_(*parts, copy=False))


def _is_plain(cell: exp.Expr) -> bool:
    """Whether ``cell`` is a number or a text: ClickHouse reads a list of rows of them as one."""
    return isinstance(cell.this if isinstance(cell, exp.Neg) else cell, exp.Literal)


def _row_in_list(value: exp.Tuple, rows: Sequence[exp.Expr]) -> exp.Expr:
    """Whether the row ``value`` is one of ``rows``, which hold no null. ClickHouse's IN answers
    false of a row that holds a null; it is unknown where the rest of it is the rest of a row's."""
    written = all(_is_plain(cell) for row in rows for cell in row.expressions)
    places = range(len(value.expressions))
    if written:  # one literal to ClickHouse, however long
        name = ""
        among = exp.In(this=value.copy(), expressions=[row.copy() for row in rows])
    else:
        # Named, so that it is written once: ClickHouse bounds how many parts a statement has.
        held = exp.Array(expressions=[row.copy() for row in rows])
        name = f"_list_{hashlib.sha256(held.sql('clickhouse').encode()).hexdigest()[:16]}"
        among = exp.In(this=value.copy(), expressions=[exp.alias_(held, name, copy=False)])
        _with_binds(among, [cell for row in held.expressions for cell in row.expressions])

    def rest_of_a_row(at: Sequence[int]) -> exp.Expr:
        """Whether what ``value`` holds at ``at`` is what a row holds there."""
        these = [value.expressions[i].copy() for i in at]
        one = these[0] if len(at) == 1 else exp.Tuple(expressions=these)
        if written:
            of = [[row.expressions[i].copy() for i in at] for row in rows]
            listed = [r[0] if len(at) == 1 else exp.Tuple(expressions=r) for r in of]
        else:
            columns = [
                _form(
                    "tupleElement(__list, __at)",
                    list=exp.column(name),
                    at=exp.Literal.number(i + 1),
                )
                for i in at
            ]
            listed = [
                columns[0] if len(at) == 1 else exp.Anonymous(this="arrayZip", expressions=columns)
            ]
        return exp.In(this=one, expressions=listed)

    nullable = [i for i in places if not _is_said(value.expressions[i])]
    unknown_where: list[exp.Expr] = []
    for count in range(1, len(nullable) + 1):
        for nulls in combinations(nullable, count):
            null = [exp.Is(this=value.expressions[i].copy(), expression=exp.null()) for i in nulls]
            rest = [i for i in places if i not in nulls]
            unknown_where.append(exp.and_(*null, *([rest_of_a_row(rest)] if rest else ())))
    if not unknown_where:
        return among
    return _answered(False, among, exp.or_(*unknown_where, copy=False))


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


def _holds_a_null(value: object) -> bool:  # object-ok: any bound value
    return holds_none(value) or (
        isinstance(value, (list, tuple)) and any(element is None for element in value)
    )


def _bound_told(form: exp.In, bound: Mapping[str, str], null: Collection[str]) -> None:
    """``form``, an IN of bound values (:func:`_with_binds`), written in place as it is of them:
    those numbered ``null`` are compared apart, and rows of other kinds (``bound``) are in lists of
    their own."""
    (held, *_) = form.expressions
    if not isinstance(held, exp.Alias):
        kept = [e for e in form.expressions if _bound_number(e) not in null]
        if len(kept) < len(form.expressions):
            alone = exp.In(this=form.this.copy(), expressions=kept)
            form.replace(exp.Paren(this=exp.or_(alone, unknown())) if kept else unknown())
        return
    rows = held.this.expressions
    nulls = [c for row in rows for c in row.expressions if _bound_number(c) in null]
    kinds = {tuple(_kind(cell, bound) for cell in row.expressions) for row in rows}
    if not nulls and len(kinds) == 1:
        return
    for cell in nulls:
        cell.replace(exp.null())
    # Its CASE, where the row compared may hold a null (_row_in_list).
    asked = form.parent
    of_a_case = isinstance(asked, exp.If) and form.arg_key == "this"
    answered = asked.parent if asked is not None and of_a_case else form
    assert answered is not None
    answered.replace(_row_among(form.this, rows, bound))


def _told(form: exp.Expr, value: object, every: bool) -> exp.Expr | None:  # object-ok: bound
    if isinstance(form, exp.Parameter):
        return None  # of an IN: one null among its values, not a list (_bound_told)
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
    into the statement writes each as text, which has() compares with no date. An IN of bound
    values is told of those that are null and, of rows, of values of several kinds."""
    told = with_lists_told(values, _holds_a_null, _told)
    null = {str(n) for n, value in enumerate(values, start=1) if value is None}
    typed = {str(n): kind for n, value in enumerate(values, start=1) if (kind := _moments(value))}
    bound = {str(n): type(value).__name__ for n, value in enumerate(values, start=1)}
    mixed = len(set(bound.values()) - {"NoneType", "list", "tuple"}) > 1
    if told is None and not typed and not mixed:
        return None

    def wrap(tree: exp.Expr) -> exp.Expr:
        tree = tree if told is None else told(tree)
        # The innermost first: an answer copies the value it compares, as that is written.
        for node in reversed(list(tree.find_all(exp.In))) if null or mixed else ():
            if node.meta_get(_OF_BOUND):
                _bound_told(node, bound, null)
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
