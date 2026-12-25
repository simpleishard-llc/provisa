# Copyright (c) 2026 Kenneth Stott
# Canary: 5b8e1c70-93d4-4f2a-8c61-7a0e24742474
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PIVOT and UNPIVOT in semantic SQL (REQ-2474): the plain SQL each stands for.

PostgreSQL has neither. Provisa reads them in the form T-SQL has them, a name in double quotes
where T-SQL writes brackets::

    FROM source PIVOT (aggregate(value) FOR column IN ("email", "phone")) AS name
    FROM source UNPIVOT (value FOR column IN ("email", "phone")) AS name

A PIVOT is a GROUP BY of the source's columns it does not name, with the aggregate taken over the
rows of each listed name. An UNPIVOT is one row for each listed column of each row, NULL left out.
Each is replaced by the derived table a person could have written, before the statement is governed
(:func:`rewrite`), so it is governed, routed and run as that is, and no engine is sent either. What
cannot be replaced is refused naming the clause (:class:`PivotRefused`), never dropped.

A view's definition is replaced the same when it is saved (:func:`plain_definition`), as a call of
``metric()`` in one is (REQ-1318), so every reader of the definition reads plain SQL.
"""

# Requirements: REQ-2474

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Iterator, Mapping
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

import sqlglot
import sqlglot.expressions as exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.annotate_types import annotate_types

from provisa.compiler.cte_utils import (
    cte_in_scope,
    folded,
    folded_identifier,
    relation_named,
    relations_starred,
)
from provisa.compiler.definitions import NotAvailableHere
from provisa.compiler.relation_columns import (
    Columns,
    RegisteredColumns,
    columns_given,
    model_columns,
)

if TYPE_CHECKING:
    from provisa.compiler.stage2 import GovernanceContext


class PivotRefused(NotAvailableHere):
    """A PIVOT or UNPIVOT that names no plain SQL, refused by name."""


class _Served(str):
    """The name a star gives a table's column by, among the names the column answers to, with the
    type it is registered with."""

    type: str | None

    @classmethod
    def of(cls, name: str, data_type: str | None) -> _Served:
        served = cls(name)
        served.type = data_type
        return served


def mentions(text: str) -> bool:
    """Whether ``text`` may hold a PIVOT or an UNPIVOT."""
    return "pivot" in text.lower()


def refuse_left(tree: exp.Expr) -> None:
    """Refuse ``tree`` where a PIVOT or UNPIVOT is still in it: every writer but DuckDB's leaves one
    out of its text, and the statement would answer for the rows as they are."""
    left = tree.find(exp.Pivot)
    if left is not None:
        raise _refused(
            left, f"write it on an item of FROM: FROM source {_word(left)} (...) AS name"
        )


def served_columns(gov_ctx: GovernanceContext) -> RegisteredColumns:
    """``relation_columns.model_columns`` of the role, each column with the name a star gives it by
    and its type (:class:`_Served`)."""
    from provisa.compiler.naming import table_id_of
    from provisa.compiler.stage2 import exposed_names

    given = model_columns(gov_ctx)

    def of(table: exp.Table) -> Columns | None:
        columns = given(table)
        table_id = table_id_of(table, gov_ctx.table_map)
        if columns is None or table_id is None:
            return None
        visible = gov_ctx.visible_columns.get(table_id)
        exposed = exposed_names(gov_ctx, table_id)
        served = [
            _Served.of(exposed[physical], kind)
            for physical, kind in gov_ctx.all_columns[table_id]
            if visible is None or physical in visible
        ]
        return _with_served(columns, served)

    return of


def _with_served(columns: Columns, served: list[_Served]) -> Columns:
    """``columns`` as a star gives them, in its order: a name published for no registered column
    (``model_columns`` puts those last) has no place in one."""
    # The first of two equal members is the one a set holds.
    named = tuple(frozenset((s, *names)) for s, names in zip(served, columns.named))
    other = columns.other.union(*columns.named[len(served) :])
    return dataclasses.replace(columns, named=named, other=other)


def registered_columns(tables: Iterable[Mapping[str, Any]]) -> RegisteredColumns:
    """The columns of each registered table of ``tables`` (its rows, with ``columns``), by any name
    a view's definition may give the table (``table_spellings.row_spellings``). None for a name no
    table has, or several."""
    from provisa.compiler.naming import apply_sql_name, unique_names
    from provisa.compiler.table_spellings import row_spellings

    by_name: dict[tuple[str, ...], list[Mapping[str, Any]]] = {}
    for row in tables:
        for said in {tuple(map(folded, parts)) for parts in row_spellings(dict(row), None)}:
            by_name.setdefault(said, []).append(row)

    def of(table: exp.Table) -> Columns | None:
        said = tuple(folded(p) for p in (table.catalog, table.db, table.name) if p)
        found = by_name.get(said, [])
        if len(found) != 1 or not found[0]["columns"]:
            return None
        columns = found[0]["columns"]
        exposed = unique_names(
            {c["column_name"]: c.get("alias") or apply_sql_name(c["column_name"]) for c in columns}
        )
        # A name a column is exposed or stored under is that column's, whatever another's is by
        # the convention.
        held = {*exposed, *exposed.values()}
        named = []
        for column in columns:
            name = column["column_name"]
            served = _Served.of(exposed[name], column.get("data_type"))
            by_convention = {apply_sql_name(name)} - held
            named.append(frozenset((served, name, *by_convention)))
        return Columns(tuple(named), whole=True)

    return of


def plain_definition(sql: str, tables: Iterable[Mapping[str, Any]]) -> str:
    """A view's definition with each PIVOT and UNPIVOT in it as the SQL it stands for; ``sql`` as it
    is where it holds none. ``tables``: the registered tables it may read."""
    if not mentions(sql):
        return sql
    # REQ-913: admin-rule -- a view's definition is the administrator's, read once where it is saved.
    tree = sqlglot.parse_one(sql, read="postgres")
    return tree.sql(dialect="postgres") if rewrite(tree, registered_columns(tables)) else sql


def rewrite(tree: exp.Expr, registered: RegisteredColumns) -> bool:
    """Replace each PIVOT and UNPIVOT of ``tree`` by the derived table it stands for, in place;
    whether there was any. ``registered``: the columns of a table, as whoever reads it is served
    them, which is what a PIVOT groups by."""
    changed = False
    for item in _items(tree):
        pivots = item.args.get("pivots")
        if not pivots:
            continue
        if not isinstance(item, (exp.Table, exp.Subquery, exp.Values)):
            raise _refused(
                pivots[0], "it stands on a join; put the join in a subquery that names its columns"
            )
        item.set("pivots", None)
        hung = {part: item.args.get(part) for part in ("joins", "laterals")}
        for part in hung:
            item.set(part, None)
        # Held where the item stood, so that a CTE it reads is found from inside it.
        holder = exp.Subquery()
        item.replace(holder)
        relation: exp.Expr = item
        for pivot in pivots:
            holder.set("this", exp.select("*", copy=False).from_(relation, copy=False))
            made = _unpivoted if pivot.args.get("unpivot") else _pivoted
            relation = made(pivot, relation, registered)
        for part, value in hung.items():
            if value:
                relation.set(part, value)
        holder.replace(relation)
        changed = True
    refuse_left(tree)
    return changed


def _items(node: exp.Expr) -> Iterator[exp.Expr]:
    """Each node of ``node`` that holds a PIVOT, one it reads before it: what is inside it, and
    the CTEs of a statement before the statement."""
    with_ = node.args.get("with_")
    if with_ is not None:
        yield from _items(with_)
    for child in list(node.iter_expressions()):
        if child is not with_:
            yield from _items(child)
    if node.args.get("pivots"):
        yield node


def _word(pivot: exp.Pivot) -> str:
    return "UNPIVOT" if pivot.args.get("unpivot") else "PIVOT"


def _refused(pivot: exp.Pivot, why: str) -> PivotRefused:
    return PivotRefused(f"{_word(pivot)}: {why}")


def _listed(pivot: exp.Pivot) -> tuple[exp.Expr, list[str]]:
    """What stands after FOR, and the names listed after IN."""
    fields = pivot.args.get("fields") or []
    if pivot.args.get("this") is not None or len(fields) != 1 or not isinstance(fields[0], exp.In):
        raise _refused(
            pivot, "write it as FROM source " + _word(pivot) + " (... FOR column IN (...)) AS name"
        )
    if pivot.args.get("group") or pivot.args.get("default_on_null"):
        raise _refused(pivot, "it takes nothing after its list of names")
    if pivot.args.get("alias") is None:
        raise _refused(pivot, "name its result: ... ) AS name")
    field = fields[0]
    names: list[str] = []
    for said in field.expressions:
        if isinstance(said, (exp.PivotAny, exp.Query)):
            raise _refused(
                pivot,
                "the values must be listed, since the columns of an answer are known before it "
                'runs: FOR column IN ("email", "phone")',
            )
        if isinstance(said, exp.PivotAlias):
            raise _refused(
                pivot, "a listed name takes no AS; name the column otherwise in the SELECT list"
            )
        name = said.this if isinstance(said, exp.Column) and not said.table else said
        if not isinstance(name, exp.Identifier):
            raise _refused(
                pivot,
                f"write each listed name as a name, in double quotes, not {said.sql('postgres')}",
            )
        names.append(folded_identifier(name))
    if not names:
        raise _refused(pivot, "the values must be listed")
    return field.this, names


def _grouped(pivot: exp.Pivot, relation: exp.Expr, given: Columns, named: list[str]) -> list[str]:
    """The columns of ``relation`` the clause does not name, by the name a star gives each by."""
    kept: list[str] = []
    if not given.whole or not all(given.named):
        raise _refused(
            pivot,
            f"the columns of {_said(relation)} are not known here; name them in a subquery: "
            f"FROM (SELECT ... FROM ...) AS source {_word(pivot)} (...)",
        )
    for names in given.named:
        if names.isdisjoint(named):
            kept.append(_given_name(names))
    return kept


def _served_among(names: frozenset[str]) -> _Served:
    """The name a star gives a registered table's column by, among those it answers to."""
    return next(n for n in names if isinstance(n, _Served))


def _given_name(names: frozenset[str]) -> str:
    if len(names) == 1:
        return next(iter(names))  # what a statement names has one name
    return _served_among(names)


def _said(relation: exp.Expr) -> str:
    return f'"{relation.alias_or_name}"' if relation.alias_or_name else "its source"


def _no_two(pivot: exp.Pivot, names: list[str]) -> None:
    twice = next((n for i, n in enumerate(names) if n in names[:i]), None)
    if twice is not None:
        raise _refused(pivot, f'its result would have two columns named "{twice}"')


def _aliased(relation: exp.Expr) -> exp.Identifier:
    """The name ``relation`` is read by; one is given to a derived table that has none."""
    alias = relation.args.get("alias")
    if alias is not None and alias.this is not None:
        return alias.this
    if isinstance(relation, exp.Table) and isinstance(relation.this, exp.Identifier):
        return relation.this
    given = exp.to_identifier("source", quoted=True)
    relation.set("alias", exp.TableAlias(this=given))
    return given


def _column(name: str, relation: exp.Identifier) -> exp.Column:
    return exp.Column(this=exp.to_identifier(name, quoted=True), table=relation.copy())


def _derived(query: exp.Select, alias: exp.Expr) -> exp.Subquery:
    return exp.Subquery(this=query, alias=alias)


def _known(pivot: exp.Pivot, relation: exp.Expr, given: Columns, name: str) -> None:
    if given.has_name(name) is False:
        raise _refused(pivot, f'{_said(relation)} has no column "{name}"')


# --- PIVOT ---------------------------------------------------------------------------------------

#: The aggregates that leave NULL out of what they take, whose rows are chosen in their argument
#: (``max(CASE WHEN ... THEN value END)``): the form every engine has. Any other is given its rows
#: by FILTER, since a NULL it is handed for each row left out would be in its answer.
_LEAVE_NULL_OUT = (
    exp.Max,
    exp.Min,
    exp.Sum,
    exp.Avg,
    exp.Count,
    exp.Stddev,
    exp.StddevPop,
    exp.StddevSamp,
    exp.Variance,
    exp.VariancePop,
    exp.LogicalAnd,
    exp.LogicalOr,
)


def _pivoted(pivot: exp.Pivot, relation: exp.Expr, registered: RegisteredColumns) -> exp.Subquery:
    column, names = _listed(pivot)
    aggregates = pivot.expressions
    if len(aggregates) != 1:
        raise _refused(pivot, "it takes one aggregate")
    aggregate = aggregates[0]
    if isinstance(aggregate, exp.Alias):
        raise _refused(
            pivot, "its aggregate takes no AS; the columns made are named by the listed names"
        )
    if not isinstance(aggregate, (exp.AggFunc, exp.Anonymous)) or aggregate.find(exp.Query):
        raise _refused(pivot, "write one aggregate of a column: MAX(value)")
    if not isinstance(column, exp.Column):
        raise _refused(pivot, "FOR takes a column of its source")

    given = columns_given(relation, registered)
    read = [column, *aggregate.find_all(exp.Column)]
    named = [folded_identifier(c.this) for c in read if not isinstance(c.this, exp.Star)]
    for name in named:
        _known(pivot, relation, given, name)
    grouped = _grouped(pivot, relation, given, named)
    _no_two(pivot, [*grouped, *names])

    source = _aliased(relation)
    for c in read:
        if c.args.get("table") is None:
            c.set("table", source.copy())
    kind = _type_named(relation, named[0], registered)
    made = [
        exp.alias_(
            _over_rows(aggregate, exp.EQ(this=column.copy(), expression=_value(pivot, name, kind))),
            name,
            quoted=True,
        )
        for name in names
    ]
    query = exp.select(*(_column(n, source) for n in grouped), *made, copy=False)
    query.from_(relation, copy=False)
    if grouped:
        query.group_by(*(_column(n, source) for n in grouped), copy=False)
    return _derived(query, pivot.args["alias"])


def _over_rows(aggregate: exp.Expr, rows: exp.Expr) -> exp.Expr:
    """``aggregate`` over the rows ``rows`` holds of."""
    made = aggregate.copy()
    taken = made.this
    by_argument = type(made) in _LEAVE_NULL_OUT and not made.expressions
    if not by_argument or not isinstance(taken, exp.Expr) or isinstance(taken, exp.Order):
        return exp.Filter(this=made, expression=exp.Where(this=rows))
    if isinstance(taken, exp.Distinct):
        if len(taken.expressions) != 1 or taken.args.get("on"):
            return exp.Filter(this=made, expression=exp.Where(this=rows))
        taken = taken.expressions[0]
    value = exp.Literal.number(1) if isinstance(taken, exp.Star) else taken.copy()
    taken.replace(exp.Case(ifs=[exp.If(this=rows, true=value)]))
    return made


def _value(pivot: exp.Pivot, name: str, kind: exp.DataType | None) -> exp.Expr:
    """The listed ``name`` as a value of the column's type ``kind``. Where the type is not known it
    is text, as PostgreSQL reads a quoted value until what it is compared with types it."""
    text = exp.Literal.string(name)
    if kind is None or kind.this in exp.DataType.TEXT_TYPES:
        return text
    if kind.this in exp.DataType.NUMERIC_TYPES:
        try:
            number = Decimal(name)
        except InvalidOperation:
            number = None
        if number is None or not number.is_finite():
            raise _refused(pivot, f'"{name}" is no value of a column of type {kind.sql()}')
        return exp.Literal.number(name)
    return exp.Cast(this=text, to=kind.copy())


# --- UNPIVOT -------------------------------------------------------------------------------------


def _unpivoted(pivot: exp.Pivot, relation: exp.Expr, registered: RegisteredColumns) -> exp.Subquery:
    said, names = _listed(pivot)
    values = pivot.expressions
    if len(values) != 1 or not all(isinstance(n, exp.Identifier) for n in (said, *values)):
        raise _refused(
            pivot, 'write it as UNPIVOT (value FOR column IN ("email", "phone")) AS name'
        )
    if pivot.args.get("include_nulls"):
        raise _refused(pivot, "it leaves NULL out; INCLUDE NULLS is not available")
    value, label = folded_identifier(values[0]), folded_identifier(said)

    given = columns_given(relation, registered)
    for name in names:
        _known(pivot, relation, given, name)
    _no_two(pivot, names)
    kept = _grouped(pivot, relation, given, names)
    _no_two(pivot, [*kept, value, label])
    _one_type(pivot, {n: _type_named(relation, n, registered) for n in names})

    # One read of the source, each of its rows beside each listed name: a union of one SELECT for
    # each column gives the same rows and reads the source once for each.
    source = _aliased(relation)
    beside = exp.to_identifier(
        next(n for n in ("listed", "listed_names") if n != folded_identifier(source)), quoted=True
    )
    listed: exp.Query = exp.select(exp.alias_(exp.Literal.string(names[0]), label, quoted=True))
    for name in names[1:]:
        listed = exp.Union(
            this=listed,
            expression=exp.select(exp.alias_(exp.Literal.string(name), label, quoted=True)),
            distinct=False,
        )
    chosen = exp.Case(
        ifs=[
            exp.If(
                this=exp.EQ(this=_column(label, beside), expression=exp.Literal.string(name)),
                true=_column(name, source),
            )
            for name in names
        ]
    )
    every = exp.select(
        *(_column(n, source) for n in kept),
        exp.alias_(chosen, value, quoted=True),
        _column(label, beside),
        copy=False,
    ).from_(relation, copy=False)
    every.append(
        "joins",
        exp.Join(this=_derived(listed, exp.TableAlias(this=beside.copy())), kind="CROSS"),  # pyright: ignore[reportArgumentType]
    )
    rows = exp.to_identifier("each_listed", quoted=True)
    query = exp.select(*(_column(n, rows) for n in (*kept, value, label)), copy=False)
    query.from_(_derived(every, exp.TableAlias(this=rows.copy())), copy=False)
    query.where(exp.Not(this=exp.Is(this=_column(value, rows), expression=exp.Null())), copy=False)
    return _derived(query, pivot.args["alias"])


def _one_type(pivot: exp.Pivot, kinds: Mapping[str, exp.DataType | None]) -> None:
    """Refuse listed columns whose known types have no common one."""
    seen: dict[object, tuple[str, exp.DataType]] = {}
    for name, kind in kinds.items():
        if kind is not None:
            seen.setdefault(_family(kind), (name, kind))
    if len(seen) > 1:
        (one, a), (other, b), *_ = seen.values()
        raise _refused(
            pivot,
            f'its columns have no common type: "{one}" is {a.sql()} and "{other}" is {b.sql()}; '
            "cast them to one in a subquery",
        )


#: The types a date and a timestamp have in common; a time of day has none with them.
_INSTANTS = exp.DataType.TEMPORAL_TYPES - {exp.DataType.Type.TIME, exp.DataType.Type.TIMETZ}


def _family(kind: exp.DataType) -> object:
    for family in ("TEXT_TYPES", "NUMERIC_TYPES"):
        if kind.this in getattr(exp.DataType, family):
            return family
    return "instants" if kind.this in _INSTANTS else kind


# --- types ---------------------------------------------------------------------------------------


def _type_named(
    relation: exp.Expr,
    name: str,
    registered: RegisteredColumns,
    read: frozenset[int] = frozenset(),
) -> exp.DataType | None:
    """The type of the column ``name`` of ``relation``: a table's as registered, a query's where
    it passes one on or its expression says. None where nothing says."""
    given = columns_given(relation, registered)
    at = next((i for i, names in enumerate(given.named) if name in names), None)
    if at is None:
        return None
    if isinstance(relation, exp.Table):
        table = registered(relation)
        if table is not None:  # by its place: an alias may name the columns otherwise
            return _data_type(_served_among(table.named[at]).type)
        cte = cte_in_scope(relation) if isinstance(relation.this, exp.Identifier) else None
        if cte is None or id(cte) in read:
            return None
        return _output_type(cte.this, at, registered, read | {id(cte)})
    if isinstance(relation, exp.Subquery):
        return _output_type(relation.this, at, registered, read)
    return None


def _output_type(
    query: exp.Expr, at: int, registered: RegisteredColumns, read: frozenset[int]
) -> exp.DataType | None:
    """The type of the output ``at`` of ``query``, from a select list that holds no star."""
    while isinstance(query, exp.SetOperation) or (
        isinstance(query, exp.Subquery) and not query.args.get("alias")
    ):
        query = query.this
    if not isinstance(query, exp.Select) or any(p.is_star for p in query.expressions[: at + 1]):
        return None
    said = query.expressions[at].unalias()
    if not isinstance(said, exp.Column):
        kind = annotate_types(said.copy(), dialect="postgres").type
        unknown = (exp.DataType.Type.UNKNOWN, exp.DataType.Type.NULL)
        return None if kind is None or kind.this in unknown else kind
    name = folded_identifier(said.this)
    if said.args.get("table") is not None:
        holder = relation_named(said)
        return None if holder is None else _type_named(holder, name, registered, read)
    holders = [
        r
        for r in relations_starred(query)
        if columns_given(r, registered).has_name(name) is not False
    ]
    return _type_named(holders[0], name, registered, read) if len(holders) == 1 else None


def _data_type(registered: str | None) -> exp.DataType | None:
    """A registered type as SQLGlot holds it; None for one PostgreSQL's reader does not know."""
    if registered is None:
        return None
    try:
        return exp.DataType.build(registered, dialect="postgres")
    except (SqlglotError, ValueError):
        return None
