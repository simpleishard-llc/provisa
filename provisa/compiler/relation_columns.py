# Copyright (c) 2026 Kenneth Stott
# Canary: a7df75fb-7e89-4eea-acc1-c5b975ec8ec7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The columns a relation of a statement gives, in order, as far as the statement and the model
say (REQ-2204): a registered table's, a derived table's or CTE's outputs, VALUES' ``column1..N``,
a table function's, each under the names an alias's column list puts over its first ones."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from itertools import chain
from typing import TYPE_CHECKING

import sqlglot.expressions as exp

from provisa.compiler import temp_tables
from provisa.compiler.cte_utils import (
    cte_in_scope,
    folded,
    folded_identifier,
    relation_named,
    relations_starred,
)
from provisa.compiler.naming import table_id_of
from provisa.mv.item_columns import gives_one_column
from provisa.transpiler.node_names import pg_call_name

if TYPE_CHECKING:
    from provisa.compiler.stage2 import GovernanceContext

#: Table functions that return a record, with the columns PostgreSQL names them by. Any other
#: function in FROM is read as returning one value, its column named by the FROM item's alias.
RECORD_FUNCTION_COLUMNS: dict[str, tuple[str, ...]] = {
    "json_each": ("key", "value"),
    "jsonb_each": ("key", "value"),
    "json_each_text": ("key", "value"),
    "jsonb_each_text": ("key", "value"),
}

#: The columns PostgreSQL gives every table, which no model registers.
_SYSTEM = frozenset({"ctid", "xmin", "xmax", "cmin", "cmax", "tableoid"})


@dataclass(frozen=True)
class Columns:
    """A relation's columns in order, each by every name it answers to: none for one whose name
    nothing says. ``whole``: whether these are all of them. ``other``: names it may answer to that
    have no place in the order (a column not served, judged by its own rule). ``several``: the
    aliases of its select items that may be several columns, which an engine may name otherwise:
    whether it has a column of one is not known."""

    named: tuple[frozenset[str], ...] = ()
    whole: bool = False
    other: frozenset[str] = frozenset()
    several: frozenset[str] = frozenset()

    def under(self, listed: list[str], *, whole: bool = False) -> Columns:
        """These, the first of them under the names ``listed``; ``whole``: with no other."""
        if not listed:
            return self
        renamed, kept = self.named[: len(listed)], self.named[len(listed) :]
        gone = frozenset[str]().union(*renamed) - frozenset[str]().union(*kept)
        several = self.several - gone
        named = (*(frozenset({n}) for n in listed), *kept)
        return Columns(named, self.whole or whole, self.other, several)

    def has(self, column: exp.Column, *, any_case: bool = False) -> bool | None:
        """Whether one is called what ``column`` is; None where nothing says. ``any_case``: in any
        letter case, as an engine that compares names without it (DuckDB) reads it."""
        if isinstance(column.this, exp.Star):
            return True
        return self.has_name(folded_identifier(column.this), any_case=any_case)

    def has_name(self, name: str, *, any_case: bool = False) -> bool | None:
        """:meth:`has`, of the folded ``name``."""
        key = folded(name)
        held = [n for n in self.named if name in n or (any_case and key in map(folded, n))]
        if held:
            return None if any(n <= self.several for n in held) else True
        known = self.whole and all(self.named) and key not in self.other and key not in _SYSTEM
        return False if known else None


#: The columns the model registers for a table, or None where it holds none of its name.
RegisteredColumns = Callable[[exp.Table], Columns | None]

UNKNOWN = Columns()


def model_columns(gov_ctx: GovernanceContext) -> RegisteredColumns:  # REQ-2204
    """The columns of each table a statement names, as the role is served them: under their
    physical and published names, in order. A column not served, one served with every table, and a
    parameter (an argument of the read, REQ-2099) has no place among them; its own rule judges
    it. None for a name of no registered table."""
    from provisa.compiler.sql_where import SERVED_WITH_EVERY_TABLE  # sql_where reads this module
    from provisa.compiler.stage2 import exposed_names  # stage2 reads this module

    held: dict[int, Columns] = {}

    def of(table: exp.Table) -> Columns | None:
        table_id = table_id_of(table, gov_ctx.table_map)
        if table_id is None or table_id not in gov_ctx.all_columns:
            return None
        if not table.db and table.name in temp_tables.names():
            return None  # the session's own table, not the model's of its name
        if table_id not in held:
            visible = gov_ctx.visible_columns.get(table_id)
            names = {column: {column} for column, _ in gov_ctx.all_columns[table_id]}
            for physical, exposed in exposed_names(gov_ctx, table_id).items():
                names.setdefault(physical, {physical}).update((exposed, folded(exposed)))
            hidden = {c for c in names if visible is not None and c not in visible}
            held[table_id] = Columns(
                tuple(frozenset(n) for c, n in names.items() if c not in hidden),
                whole=True,
                other=frozenset(
                    folded(n)
                    for n in (
                        *SERVED_WITH_EVERY_TABLE,
                        *(name for name, _ in gov_ctx.parameter_columns.get(table_id, [])),
                        *chain.from_iterable(names[c] for c in hidden),
                    )
                ),
            )
        return held[table_id]

    return of


def columns_given(
    relation: exp.Expr, registered: RegisteredColumns, read: frozenset[int] = frozenset()
) -> Columns:
    """The columns ``relation`` -- an item of FROM, a write's target, a CTE -- gives. ``read``
    holds the CTEs already being read, so that a recursive one is read once."""
    alias = relation.args.get("alias")
    listed = [
        folded_identifier(c.this if isinstance(c, exp.ColumnDef) else c)
        for c in (alias.args.get("columns") or [] if isinstance(alias, exp.TableAlias) else [])
    ]
    if isinstance(relation, exp.Table) and isinstance(relation.this, exp.Identifier):
        cte = cte_in_scope(relation)
        if cte is None:
            return (registered(relation) or UNKNOWN).under(listed)
        if id(cte) in read:
            return UNKNOWN.under(listed)
        return columns_given(cte, registered, read | {id(cte)}).under(listed)
    if isinstance(relation, (exp.Subquery, exp.CTE)) or (
        isinstance(relation, exp.Lateral) and isinstance(relation.this, exp.Subquery)
    ):
        return _outputs(relation.this, registered, read).under(listed)
    if isinstance(relation, exp.Values):
        return _value_columns(relation).under(listed)
    # A function whose columns nothing says is read as having those its alias lists.
    return _function_columns(relation).under(listed, whole=True)


def _outputs(query: exp.Expr, registered: RegisteredColumns, read: frozenset[int]) -> Columns:
    """The outputs of ``query``: of a set operation, its first branch's."""
    while isinstance(query, (exp.SetOperation, exp.Subquery)):
        if isinstance(query, exp.Subquery) and (query.args.get("alias") or query.args.get("joins")):
            return UNKNOWN  # a join in parentheses
        query = query.this
    if isinstance(query, exp.Values):
        return _value_columns(query)
    if not isinstance(query, exp.Select):
        return UNKNOWN
    named: list[frozenset[str]] = []
    whole, other, several = True, frozenset[str](), frozenset[str]()
    for projection in query.expressions:
        if isinstance(projection, exp.Alias):
            alias = frozenset({folded_identifier(projection.args["alias"])})
            named.append(alias)
            if not gives_one_column(projection.this):
                several |= alias
        elif isinstance(projection, exp.Dot) and projection.is_star:
            whole = False  # the fields of a value, ``(x).*``: nothing says which
        elif isinstance(projection, exp.Star) or (
            isinstance(projection, exp.Column) and projection.is_star
        ):
            star = projection.this if isinstance(projection, exp.Column) else projection
            whole = whole and not any(star.args.values())  # ``* EXCLUDE`` and the like
            if star.args.get("ilike"):
                continue  # those a pattern picks: nothing says which
            stood_for = (
                [_row_starred(projection, query, registered, read)]
                if isinstance(projection, exp.Column)
                else relations_starred(query)
            )
            for relation in stood_for:
                given = UNKNOWN if relation is None else columns_given(relation, registered, read)
                kept = [n for n in given.named if not _left_out(star, n)]
                named += kept
                whole, other = whole and given.whole, other | given.other
                several |= {n for n in given.several if not _left_out(star, frozenset({n}))}
                several |= {n for names in kept for n in names if folded(n) in _spread(star)}
        else:
            column = isinstance(projection, exp.Column)
            named.append(frozenset({folded_identifier(projection.this)} if column else ()))
    return Columns(tuple(named), whole, other, several)


def _row_starred(
    star: exp.Column, query: exp.Select, registered: RegisteredColumns, read: frozenset[int]
) -> exp.Expr | None:
    """The relation ``star`` (``x.*``) of ``query`` gives the columns of. None where nothing says:
    no relation goes by the name, or only one of a statement around ``query`` does and one of its
    own may have a column of that name, whose fields the star then is."""
    one = relation_named(star)
    own = relations_starred(query)
    if one is None or any(one is relation for relation in own):
        return one
    name = folded_identifier(star.args["table"])
    fields = any(columns_given(r, registered, read).has_name(name) is not False for r in own)
    return None if fields else one


def _spread(star: exp.Expr) -> frozenset[str]:
    """The columns ``* REPLACE (item AS c)`` gives an item for that may be several columns, none of
    them called ``c``; without letter case, as DuckDB compares them."""
    return frozenset(
        folded(item.alias)
        for item in star.args.get("replace") or []
        if not gives_one_column(item.this)
    )


def _left_out(star: exp.Expr, names: frozenset[str]) -> bool:
    """Whether ``star`` leaves out the column of ``names``: ``* EXCLUDE (c)``, or its name alone,
    ``* RENAME (c AS d)``, compared without letter case, as DuckDB reads them."""
    said = [*(star.args.get("except_") or []), *(star.args.get("rename") or [])]
    left = {folded((s.this if isinstance(s, exp.Alias) else s).name) for s in said}
    return any(folded(n) in left for n in names)


def _value_columns(values: exp.Values) -> Columns:
    first = values.expressions[0]
    width = len(first.expressions) if isinstance(first, exp.Tuple) else 1
    return Columns(tuple(frozenset({f"column{i}"}) for i in range(1, width + 1)), True)


def _function_columns(relation: exp.Expr) -> Columns:
    body = relation.this if isinstance(relation, (exp.Table, exp.Lateral)) else relation
    alias = relation.args.get("alias")
    said = alias.this if isinstance(alias, exp.TableAlias) else alias
    own = folded_identifier(said) if isinstance(said, exp.Identifier) else ""
    if isinstance(body, exp.Unnest):
        if len(body.expressions) != 1:
            return UNKNOWN
        named = [frozenset({own or "unnest"})]
    elif isinstance(body, exp.GenerateSeries):  # ExplodingGenerateSeries is one
        named = [frozenset({own or "generate_series"})]
    elif isinstance(body, (exp.Func, exp.Anonymous)):
        record = RECORD_FUNCTION_COLUMNS.get(pg_call_name(body))
        if record is None:
            return UNKNOWN
        named = [frozenset({name}) for name in record]
    else:
        return UNKNOWN
    if body.args.get("offset") or relation.args.get("ordinality"):
        named.append(frozenset({"ordinality"}))
    return Columns(tuple(named), True)
