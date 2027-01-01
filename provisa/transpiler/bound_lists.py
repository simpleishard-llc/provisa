# Copyright (c) 2026 Kenneth Stott
# Canary: 0c0abc9f-6f8f-4ff5-8156-29519dccc2cc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A comparison with ANY or ALL of a bound list, for a dialect that has none of a list (REQ-913,
REQ-2236: polyfill.quantified's rows): Trino, Snowflake, SQL Server, MySQL, SQLite, Oracle and the
rest of :data:`WITHOUT_LISTS`.

How many values the list holds is known only when it is bound, so the statement keeps ``x = ANY($1)``
and is written for each list (:func:`with_elements`): ``x IN ($2, $3)``, each element a bound value
of its own beside the statement's, as the comparison is of a list the statement writes."""

# Requirements: REQ-913, REQ-2236, REQ-2168

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone

import sqlglot.expressions as exp

from provisa.transpiler.quantified_lists import (
    COMPARISONS,
    compared_with,
    mark,
    of_elements,
    uncast,
    with_lists_told,
)

#: The dialects that compare with ANY and ALL of no list, bound or written.
WITHOUT_LISTS = frozenset(
    {
        "trino",
        "presto",
        "athena",
        "snowflake",
        "tsql",
        "redshift",
        "mysql",
        "singlestore",
        "sqlite",
        "oracle",
        "hive",
        "exasol",
        "druid",
        "db2",
        "saphana",
    }
)

#: The most values one statement may bind on a dialect whose driver binds each on the server, as
#: its documentation says (REQ-2168). A statement of more is sent its lists' elements written in it.
#: The others' drivers write each value into the text (PyMySQL, Snowflake's, PyHive, PyAthena's
#: default, Trino's EXECUTE IMMEDIATE) or document no such limit (Druid, SingleStore).
MOST_BOUND = {
    # SQL Server, Maximum capacity specifications: "Parameters per stored procedure 2,100". The
    # ODBC driver's own call takes three of them: 2097 values bound, 2098 were refused (error 8003,
    # CI run 52216558388).
    "tsql": 2097,
    # sqlite.org/limits.html, SQLITE_MAX_VARIABLE_NUMBER: 32766 from SQLite 3.32.0.
    "sqlite": 32766,
    # Redshift, PREPARE: "The maximum number of parameters is 32767."
    "redshift": 32767,
    # Db2 11.5, SQL and XML limits: host variable references in a dynamic SQL statement.
    "db2": 32767,
    # SAP HANA, KBA 3040627: "exceeds maximum number of parameters, 32767".
    "saphana": 32767,
}

#: The most expressions one IN list may hold. Oracle, Expression Lists: "no more than 1000
#: expressions" (65535 from Oracle AI Database 26ai). A longer list is several lists, joined.
MOST_LISTED = {"oracle": 1000}

#: Those of them that hold UUIDs as a type. The others' UUIDs are text, as the client gives them.
_WITH_UUIDS = frozenset({"trino", "presto", "athena", "tsql"})

_DATED = frozenset(
    {
        exp.DataType.Type.TIMESTAMP,
        exp.DataType.Type.TIMESTAMPNTZ,
        exp.DataType.Type.TIMESTAMPTZ,
    }
)
_TIMES = _DATED | {exp.DataType.Type.TIME, exp.DataType.Type.TIMETZ}


def quantified(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """``node`` itself, marked, where it is a comparison with ANY or ALL of a bound list; None for
    any other."""
    compared = compared_with(node) if isinstance(node, COMPARISONS) else None
    if compared is None or not isinstance(uncast(compared[1]), exp.Parameter):
        return None
    every, held = compared
    if (
        dialect not in _WITH_UUIDS
        and isinstance(held, exp.Cast)
        and held.to.expressions[0].this == exp.DataType.Type.UUID
    ):
        plain = uncast(held)
        held.replace(plain)
        held = plain
    return mark(node, held, every)


def _constant(answer: bool | None) -> exp.Expr:
    """``answer`` as a comparison: SQL Server and Oracle have no truth value to write."""
    if answer is None:
        return exp.Paren(this=exp.EQ(this=exp.null(), expression=exp.null()))
    left, right = exp.Literal.number(1), exp.Literal.number(1 if answer else 0)
    return exp.Paren(this=exp.EQ(this=left, expression=right))


def _to_the_microsecond(to: exp.DataType) -> exp.DataType:
    """``to``, a time of no written precision as PostgreSQL's, of six digits: Trino's own is of
    three and MySQL's of none."""
    if to.this not in _TIMES or to.expressions:
        return to
    exact = to.copy()
    exact.set("expressions", [exp.DataTypeParam(this=exp.Literal.number(6))])
    return exact


def _plain_time(
    element: object,  # object-ok: any bindable value
    to: exp.DataType,
) -> object:  # object-ok: any bindable value
    """``element``, the text of a date and time to be read as ``to``, with a space between the two
    and an instant in UTC: Trino reads no ``T``, MySQL no ``Z``, and MariaDB passes over an offset
    (REQ-2050). Text that is no such value, or past the years Python holds, is the engine's to read
    or refuse."""
    if to.this not in _DATED or not isinstance(element, str):
        return element
    try:
        at = datetime.fromisoformat(element)
        if to.this == exp.DataType.Type.TIMESTAMPTZ and at.tzinfo is not None:
            at = at.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return element
    return at.isoformat(sep=" ")


def with_elements(
    tree: exp.Expr,
    values: Sequence[object],  # object-ok: the statement's bound values, of any bindable type
    dialect: str,
) -> tuple[exp.Expr, tuple[object, ...]] | None:
    """A copy of ``tree`` with each of its comparisons with a bound list written of that list's
    elements, and the values it then binds; None where ``values`` hold no list and no null.

    Each element is a bound value of its own, unless the statement would then bind more than the
    dialect's driver takes (:data:`MOST_BOUND`): then each is written as a literal."""
    written = _with_elements(tree, values, dialect, literal=False)
    most = MOST_BOUND.get(dialect)
    if written is None or most is None:
        return written
    # Each placeholder a driver is sent binds a value, a parameter read twice twice.
    if sum(1 for _ in written[0].find_all(exp.Parameter)) <= most:
        return written
    return _with_elements(tree, values, dialect, literal=True)


def _with_elements(
    tree: exp.Expr,
    values: Sequence[object],  # object-ok: the statement's bound values, of any bindable type
    dialect: str,
    *,
    literal: bool,
) -> tuple[exp.Expr, tuple[object, ...]] | None:
    bound = list(values)
    most_listed = MOST_LISTED.get(dialect)

    def told(form: exp.Expr, value: object, every: bool) -> exp.Expr:  # object-ok: bound
        if value is None:
            return _constant(None)
        assert isinstance(value, (list, tuple))  # with_lists_told's: what told_of picked
        if not value:
            return _constant(every)
        compared = compared_with(form)
        assert compared is not None  # only a comparison is marked
        held = compared[1]
        to = _to_the_microsecond(held.to.expressions[0]) if isinstance(held, exp.Cast) else None
        elements: list[exp.Expr] = []
        for element in value:
            sent = element if to is None else _plain_time(element, to)
            if literal:
                # SQL Server reads a string of no N as its code page's, which may hold no such text.
                unicode = dialect == "tsql" and isinstance(sent, str)
                node: exp.Expr = exp.National(this=sent) if unicode else exp.convert(sent)
            else:
                bound.append(sent)
                node = exp.Parameter(this=exp.Literal.number(len(bound)))
            elements.append(node if to is None else exp.Cast(this=node, to=to.copy()))
        membership = isinstance(form, exp.NEQ if every else exp.EQ)
        if membership and most_listed is not None and len(elements) > most_listed:
            # x IN (a, b) is x IN (a) OR x IN (b), by SQL's null rules as by Cypher's.
            lists = [elements[i : i + most_listed] for i in range(0, len(elements), most_listed)]
            each = [of_elements(form, every, True, listed) for listed in lists]
            return exp.Paren(this=(exp.and_ if every else exp.or_)(*each, copy=False))
        return of_elements(form, every, membership, elements)

    wrap = with_lists_told(values, lambda v: v is None or isinstance(v, (list, tuple)), told)
    if wrap is None:
        return None
    written = wrap(tree.copy())
    read = {int(p.name) for p in written.find_all(exp.Parameter)}
    if not read:
        return written, ()
    # A list read only by its elements is sent to no driver: most of these take none.
    return written, tuple(v if n in read else None for n, v in enumerate(bound, start=1))
