# Copyright (c) 2026 Kenneth Stott
# Canary: db9d73e8-b834-470b-ac2c-ce8f656a0519
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A CTE read through a column alias list (``w AS t(fare, id)``) on ClickHouse (REQ-263, REQ-1676).

PostgreSQL names the CTE's first columns by the list, in order, and leaves those after it their
own names. ClickHouse parses the list on a CTE's name and ignores it, so ``t.fare`` read the column called
``fare``; on a derived table, and in a CTE's own definition, it takes only a list as long as the
relation. Each column of a CTE read through a list, and of a derived table read through a shorter
one, is read here as the one at its place, ``tupleElement(tuple(*), n)``, in a derived table under
the table's alias: the listed names first, then the CTE's other columns. So the CTE's columns are
counted, and a CTE whose columns the statement does not say is refused. A registered table is never
read so: its place is the model's, not the physical table's, and governance has read it by name
already (``compiler.rule_column_lists``, a governed relation).

ClickHouse also names a column of a join that two of its relations have by its relation too
(``z.id``), so a derived table or a CTE that gives one gives no ``id``: each such output is given
the name PostgreSQL gives it (:func:`outputs_named`)."""

# Requirements: REQ-263, REQ-1676

from __future__ import annotations

from sqlglot import exp

from provisa.compiler.cte_utils import (
    cte_in_scope,
    first_select,
    folded_identifier,
    is_a_group,
    names_a_cte_in_scope,
    relation_name,
    relation_named,
    relations_starred,
)
from provisa.transpiler.function_macros import RowRefused, column_name
from provisa.transpiler.polyfill.notation import Refusal


#: A column's name, or the unaliased output PostgreSQL figures it from: named only where it is read.
Name = str | exp.Expr


def _names(relation: exp.Expr, read: frozenset[int] = frozenset()) -> list[Name] | None:
    """The names of ``relation``'s columns, in the order ClickHouse gives them and PostgreSQL does;
    None where the statement does not say. ``read``: the CTEs being read."""
    given = _own_names(relation, read)
    alias = relation.args.get("alias")
    listed = (alias.args.get("columns") or []) if isinstance(alias, exp.TableAlias) else []
    said = [folded_identifier(c.this if isinstance(c, exp.ColumnDef) else c) for c in listed]
    return None if given is None else [*said, *given[len(said) :]]


def _own_names(relation: exp.Expr, read: frozenset[int]) -> list[Name] | None:
    """:func:`_names` before ``relation``'s own list."""
    if isinstance(relation, exp.Table):
        cte = cte_in_scope(relation)
        if cte is not None and id(cte) not in read:
            return _names(cte, read | {id(cte)})
        return _own_names(relation.this, read) if isinstance(relation.this, exp.Values) else None
    if isinstance(relation, exp.Values):
        return [f"column{n}" for n, _ in enumerate(relation.expressions[0].expressions, 1)]
    if not isinstance(relation, (exp.Subquery, exp.CTE)):
        return None
    query = relation.this
    while isinstance(query, exp.SetOperation) or (
        isinstance(query, exp.Subquery) and not is_a_group(query)
    ):
        query = query.this
    if isinstance(query, exp.Values):
        return _own_names(query, read)
    return _outputs(query, read) if isinstance(query, exp.Select) else None


def _outputs(select: exp.Select, read: frozenset[int]) -> list[Name] | None:
    """The names of ``select``'s outputs, as PostgreSQL gives them."""
    names: list[Name] = []
    for item in select.expressions:
        given = _starred(select, item, read) if item.is_star else [_output(item)]
        if given is None:
            return None
        names += given
    return names


def _output(item: exp.Expr) -> Name:
    if isinstance(item, exp.Alias):
        return folded_identifier(item.args["alias"])
    return folded_identifier(item.this) if isinstance(item, exp.Column) else item


def _starred(select: exp.Select, item: exp.Expr, read: frozenset[int]) -> list[Name] | None:
    """The names of the columns the star ``item`` gives. A join by name (USING, NATURAL) gives the
    columns it merges once, ClickHouse where its first relation has them and PostgreSQL first of
    all: known where the two are one place."""
    star = item.this if isinstance(item, exp.Column) else item
    if not isinstance(star, exp.Star) or any(star.args.values()):
        return None
    if isinstance(item, exp.Column):
        named = relation_named(item)
        return None if named is None else _names(named, read)
    each = [_names(relation, read) for relation in relations_starred(select)]
    names: list[Name] = []
    for given in each:
        if given is None:
            return None
        names += given
    joins = select.args.get("joins") or []
    if any((join.args.get("method") or "").upper() == "NATURAL" for join in joins):
        return None
    # A comma binds last, so a join by name after one merges its columns where that item starts.
    comma = any(
        not any(join.args.get(k) for k in ("kind", "side", "method", "on", "using"))
        for join in joins
    )
    using = [[folded_identifier(n) for n in join.args.get("using") or []] for join in joins]
    merged = next((one for one in using if one), None)
    if merged is None:
        return names
    if comma or any(one and one != merged for one in using) or names[: len(merged)] != merged:
        return None
    if sum(names.count(name) for name in merged) != len(merged) * (1 + sum(map(bool, using))):
        return None  # a relation joined ON has the name too
    return [*merged, *(name for name in names if name not in merged)]


def _placed(
    table: exp.Table | exp.Subquery, alias: exp.TableAlias, own: list[Name]
) -> exp.Subquery:
    """``table``, whose columns are ``own``, read through ``alias``'s column list as a derived
    table under ``alias``'s name: each column of the table's at its place, the listed ones by the
    list's names and those after them by their own."""

    def at(place: int) -> exp.Expr:
        columns = exp.Anonymous(this="tuple", expressions=[exp.Star()])
        return exp.Anonymous(this="tupleElement", expressions=[columns, exp.Literal.number(place)])

    listed = [
        name.copy() if isinstance(name, exp.Identifier) else exp.to_identifier(name.name)
        for name in alias.args["columns"]
    ]
    projections = [exp.alias_(at(n), name, copy=False) for n, name in enumerate(listed, 1)]
    rest = [n if isinstance(n, str) else column_name(n) for n in own[len(listed) :]]
    called = [*(name.name for name in listed), *rest]
    for place, name in enumerate(rest, len(listed) + 1):
        # A name two of them have reads neither, in PostgreSQL too, and ClickHouse takes it once.
        once = called.count(name) == 1
        projections.append(exp.alias_(at(place), name, quoted=True) if once else at(place))
    inner = table.copy()
    inner.set("alias", None)
    joins = inner.args.pop("joins", None)
    body = exp.select(*projections, copy=False).from_(inner, copy=False)
    relation = exp.Subquery(this=body, alias=exp.TableAlias(this=alias.this.copy()))
    if joins:
        relation.set("joins", joins)
    return relation


def _short(derived: exp.Subquery | exp.CTE) -> list[Name] | None:
    """The columns of ``derived`` where its column alias list is shorter than they are; else None."""
    names = _own_names(derived, frozenset())
    listed = derived.args["alias"].args["columns"]
    return names if names is not None and len(names) > len(listed) else None


def _columns_of(table: exp.Table) -> list[Name]:
    """The names of the CTE's columns ``table`` reads; refused where they cannot be counted."""
    names = _own_names(table, frozenset())
    if names is None:
        raise RowRefused(
            table.name,
            "clickhouse",
            Refusal(
                "0A000",
                f"the column alias list of {table.alias_or_name!r} names by place the columns of "
                f"{table.name!r}, which cannot be counted on ClickHouse. Name the columns of its "
                "SELECT instead of its *",
            ),
        )
    return names


def _complete(cte: exp.CTE, own: list[Name]) -> None:
    """``cte``'s own list, shorter than its columns ``own``, with the names of the others added;
    refused where two columns would have one name, which ClickHouse reads as one column."""
    listed = cte.args["alias"].args["columns"]
    rest = [n if isinstance(n, str) else column_name(n) for n in own[len(listed) :]]
    called = [*(folded_identifier(name) for name in listed), *rest]
    twice = next((name for name in rest if called.count(name) > 1), None)
    if twice is not None:
        raise RowRefused(
            cte.alias,
            "clickhouse",
            Refusal(
                "0A000",
                f"the column list of {cte.alias!r} leaves it two columns named {twice!r}, which "
                "ClickHouse reads as one. Name every column of it in the list",
            ),
        )
    for name in rest:
        cte.args["alias"].append("columns", exp.to_identifier(name, quoted=True))


def placed(tree: exp.Expr) -> exp.Expr:  # REQ-913
    """``tree`` with each CTE it reads through a column alias list, and each derived table read
    through one shorter than its columns, read as :func:`_placed` reads it, in place; and a CTE's
    own shorter list completed by the names of its other columns."""
    # Counted before any is rewritten.
    counted: list[tuple[exp.Table | exp.Subquery, exp.TableAlias, list[Name]]] = []
    completed: list[tuple[exp.CTE, list[Name]]] = []
    for relation in tree.find_all(exp.Table, exp.Subquery, exp.CTE):
        alias = relation.args.get("alias")
        if not (isinstance(alias, exp.TableAlias) and alias.args.get("columns")):
            continue
        if isinstance(relation, exp.Table):
            if names_a_cte_in_scope(relation):
                counted.append((relation, alias, _columns_of(relation)))
        elif isinstance(relation, (exp.Subquery, exp.CTE)):
            own = _short(relation)
            if own is None:
                continue
            if isinstance(relation, exp.CTE):
                completed.append((relation, own))
            else:
                counted.append((relation, alias, own))
    for cte, own in completed:
        _complete(cte, own)
    # Innermost first: a table hung on another (``a JOIN b AS t(x) ON ..``) moves with it.
    for table, alias, own in reversed(counted):
        table.replace(_placed(table, alias, own))
    return tree


def _qualified(select: exp.Select, item: exp.Expr) -> list[exp.Expr]:
    """``item`` of ``select`` as the columns it reads of the one relation it names, where the
    statement says them: a star of it each column; any other item as it is."""
    if not (isinstance(item, exp.Column) and isinstance(item.this, exp.Star)):
        return [item]
    # Of the relations of its own FROM: ClickHouse shows a SELECT one a SEMI or ANTI join joins.
    source = select.args.get("from_")
    relations = [part.this for part in (source, *(select.args.get("joins") or [])) if part]
    named = [r for r in relations if relation_name(r) == folded_identifier(item.args["table"])]
    names = _names(named[0]) if len(named) == 1 and not any(item.this.args.values()) else None
    if names is None:
        return [item]
    columns: list[exp.Expr] = []
    for name in names:
        if not isinstance(name, str):
            return [item]
        column = item.copy()
        column.set("this", exp.to_identifier(name, quoted=True))
        columns.append(column)
    return columns


def outputs_named(tree: exp.Expr) -> exp.Expr:  # REQ-913
    """``tree`` with each column of a relation that a derived table or a CTE over a join gives under
    the column's own name, in place. A name two of its outputs have is left, for nothing can read
    it; and one an outer join by name merges and the SELECT reads merged, which the output is
    not."""
    for derived in tree.find_all(exp.Subquery, exp.CTE):
        select = first_select(derived.this)
        if select is None or not select.args.get("joins"):
            continue
        merged = {
            folded_identifier(name)
            for join in select.args["joins"]
            if join.side
            for name in join.args.get("using") or []
        } & {folded_identifier(c.this) for c in select.find_all(exp.Column) if not c.table}
        items = [one for item in select.expressions for one in _qualified(select, item)]
        names = [_output(item) for item in items]
        select.set(
            "expressions",
            [
                exp.Alias(this=item, alias=item.this.copy())
                if isinstance(item, exp.Column)
                and item.table
                and not isinstance(item.this, exp.Star)
                and names.count(name) == 1
                and name not in merged
                else item
                for item, name in zip(items, names, strict=True)
            ],
        )
    return tree
