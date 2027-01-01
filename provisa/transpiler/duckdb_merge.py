# Copyright (c) 2026 Kenneth Stott
# Canary: c91aff88-3f7b-40b6-b19d-12acbc2dde3b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A MERGE on DuckDB that writes a row of its target once, or is refused (REQ-066, REQ-2001).

PostgreSQL refuses a MERGE in which a second row of the source updates or deletes one row of the
target (SQLSTATE 21000), and DuckDB 2.0.0 refused it too. DuckDB 2.0.1 writes one of them and
counts each. So the MERGE's source is read through a check that raises PostgreSQL's error, in the
MERGE's own statement: nothing of it is then written."""

# Requirements: REQ-066, REQ-2001, REQ-913

from __future__ import annotations

from sqlglot import exp

from provisa.compiler.cte_utils import folded, relations_given
from provisa.compiler.name_binding import shown_to_each
from provisa.core.pg_error import raised_text

#: PostgreSQL's SQLSTATE and words.
_SQLSTATE, _MESSAGE = "21000", "MERGE command cannot affect row a second time"

#: The source's rows, read once.
_ROWS = "provisa_merge_rows"
#: The name the source is read by where its own cannot be kept (:func:`_source`).
_SOURCE = "provisa_merge_source"
#: Each target row's number, which its matches are counted by. Not DuckDB's ``rowid``: a table's own
#: column of that name hides it.
_ROW = "provisa_merge_row"
_MATCHES = "provisa_merge_matches"


def once_per_row(tree: exp.Expr) -> exp.Expr:
    """``tree``, where it is a MERGE that updates or deletes the rows it matches, made to refuse a
    second source row for one of them, in place; any other statement as it is."""
    if not isinstance(tree, exp.Merge):
        return tree
    matched = [
        w for w in tree.args["whens"].expressions if w.args["matched"] and not w.args.get("source")
    ]
    if not any(_writes(when) for when in matched):
        return tree
    target = _named(tree.this)
    source, read = _source(tree, target)
    rows = exp.CTE(
        this=read, alias=exp.TableAlias(this=exp.to_identifier(_ROWS)), materialized=True
    )
    checked = exp.select("*").from_(exp.to_table(_ROWS))
    checked = checked.where(exp.Subquery(this=_check(tree, matched, target, source)))
    checked.set("with_", exp.With(expressions=[rows]))
    tree.set("using", _as(exp.Subquery(this=checked), source))
    return tree


def _check(
    merge: exp.Merge, matched: list[exp.Expr], target: exp.Identifier, source: exp.Identifier
) -> exp.Select:
    """The query that is true where no target row is written for two of the source's rows, and
    raises PostgreSQL's error otherwise. A pair of rows the MERGE's ON joins is written by the
    first WHEN MATCHED whose condition holds, unless that one does nothing."""
    bare = merge.this.copy()
    bare.set("alias", None)
    number = exp.alias_(exp.Window(this=exp.RowNumber()), _ROW)
    numbered = exp.Subquery(this=exp.select(exp.Star(), number).from_(bare))
    written = exp.Case(
        ifs=[
            exp.If(
                this=(when.args.get("condition") or exp.true()).copy(),
                true=exp.Boolean(this=_writes(when)),
            )
            for when in matched
        ],
        default=exp.false(),
    )
    pairs = (
        exp.select(exp.alias_(exp.Count(this=exp.Star()), _MATCHES))
        .from_(_as(numbered, target))
        .join(_as(exp.to_table(_ROWS), source), on=merge.args["on"].copy())
        .where(written)
        .group_by(exp.column(_ROW, table=target.copy()))
    )
    raised = exp.Anonymous(
        this="error", expressions=[exp.Literal.string(raised_text(_SQLSTATE, _MESSAGE))]
    )
    twice = exp.GT(this=exp.Max(this=exp.column(_MATCHES)), expression=exp.Literal.number(1))
    once = exp.Case(ifs=[exp.If(this=twice, true=raised)], default=exp.true())
    return exp.select(exp.alias_(once, "provisa_merge_once")).from_(
        _as(exp.Subquery(this=pairs), exp.to_identifier("provisa_merge_pairs"))
    )


def _writes(when: exp.Expr) -> bool:
    """Whether ``when`` updates or deletes the row it matches: its action is not DO NOTHING."""
    then = when.args["then"]
    return isinstance(then, exp.Update) or then.name.upper() == "DELETE"


def _as(relation: exp.Expr, name: exp.Identifier) -> exp.Expr:
    relation.set("alias", exp.TableAlias(this=name.copy()))
    return relation


def _said(item: exp.Expr) -> exp.Identifier | None:
    """The name ``item``, a relation of a FROM, is read by."""
    alias = item.args.get("alias")
    said = alias.this if isinstance(alias, exp.TableAlias) else item.args.get("this")
    return said if isinstance(said, exp.Identifier) else None


def _named(target: exp.Expr) -> exp.Identifier:
    """The name ``target`` is read by, its own where it has no alias, which it is then given: a
    reference to it is written the same in the MERGE and in the check."""
    name = _said(target)
    assert name is not None  # a write names the table it writes
    _as(target, name)
    return name


def _before(item: exp.Expr, parts: list[exp.Expr]) -> int | None:
    """How many of ``parts``, a column reference's, stand before the name of ``item`` that
    qualifies it: none, or a table's schema, or its catalog and schema. None where the reference
    is not qualified by ``item``."""
    said = [folded(part.name) for part in parts[:-1]]
    names = [folded(item.text("catalog")), folded(item.text("db")), folded(item.alias_or_name)]
    return next((n for n in range(3) if said[: n + 1] == names[2 - n :]), None)


def _source(merge: exp.Merge, target: exp.Identifier) -> tuple[exp.Identifier, exp.Select]:
    """The name ``merge`` reads its source by, and the query of the source's rows; each reference
    to the source or the target is written as the two are then named, in place.

    A source of one relation keeps its name and every column. One of several (a join in
    parentheses), or one that has the target's name, is read by :data:`_SOURCE`, each column the
    MERGE reads of it under a name of its own."""
    using = merge.args["using"]
    given = relations_given(using)
    own = _said(given[0]) if len(given) == 1 else None
    kept = own is not None and folded(own.name) != folded(target.name)
    name = own if own is not None and kept else exp.to_identifier(_SOURCE)
    inside = {id(column) for column in using.find_all(exp.Column)}
    read: list[exp.Expr] = []
    for column, around in list(shown_to_each(merge)):
        if id(column) in inside:
            continue
        parts = list(column.parts)
        # It names a relation of the nearest statement around it that shows one of its name.
        found = ((i, n) for shown in around for i in shown if (n := _before(i, parts)) is not None)
        item, before = next(found, (None, 0))
        if item is merge.this or (kept and item is given[0]):
            held = [*reversed(parts[before:]), None, None, None]
            for key, part in zip(("this", "table", "db", "catalog"), held):
                column.set(key, part)
        elif any(item is relation for relation in given):
            read.append(column)
    if kept:
        return name, exp.select("*").from_(using.copy())
    read += _unqualified(merge)
    listed = list(dict.fromkeys(column.copy() for column in read))
    for column in read:
        column.replace(exp.column(f"c{listed.index(column)}", table=name.copy()))
    columns = [exp.alias_(column, f"c{n}") for n, column in enumerate(listed)]
    return name, exp.select(*(columns or [exp.true()])).from_(using.copy())


def _unqualified(merge: exp.Merge) -> list[exp.Expr]:
    """The columns of its source ``merge`` reads by no relation's name: those of a WHEN NOT
    MATCHED, which reads its source alone, outside any query of its own."""
    return [
        column
        for when in merge.args["whens"].expressions
        if not when.args["matched"] and not when.args.get("source")
        for part in (when.args.get("condition"), when.args["then"].args.get("expression"))
        if part is not None
        for column in part.find_all(exp.Column)
        if not column.table and column.find_ancestor(exp.Query, exp.When) is when
    ]
