# Copyright (c) 2026 Kenneth Stott
# Canary: 70ad4d3a-a904-4980-ade0-1d71d7f6ea2c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The served columns an NL answer leaves out (REQ-2427, THE COLUMNS OF AN ANSWER).

Worked out from the statement that ran, the role's catalog and the question's own words, never by
the model: each column the statement's result carries is traced through derived tables, CTEs, set
operations and nested rows to the table it is of. An aggregate or a grouping leaves out nothing,
and neither does an answer whose columns the question named.
"""

# Requirements: REQ-2427

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import sqlglot.expressions as exp
from sqlglot.optimizer.scope import Scope, build_scope

#: A column of a registered table: the table's id, and the column as the model's SQL names it.
Column = tuple[int, str]

#: Aggregates that carry the rows they read, as a nested list does, rather than compute a value.
_COLLECTING = (exp.ArrayAgg, exp.JSONArrayAgg, exp.JSONObjectAgg, exp.JSONBObjectAgg)


def _query_of(scope: Scope) -> Any:
    """The query ``scope`` is of: a LATERAL wraps its own."""
    query: Any = scope.expression
    while isinstance(query, (exp.Lateral, exp.Subquery)):
        query = query.this
    return query


def _computes(node: exp.Expr) -> bool:
    """Whether ``node`` gives a value computed over rows, not a column of one."""
    return isinstance(node, exp.Window) or (
        isinstance(node, exp.AggFunc) and not isinstance(node, _COLLECTING)
    )


@dataclass
class Shown:
    """What a statement's result shows. ``columns``: the served columns in it; ``conditions``: the
    names of those the statement filters or orders by; ``grouped``: it is an aggregate or a
    grouping."""

    grouped: bool = False
    columns: set[Column] = field(default_factory=set)
    conditions: set[str] = field(default_factory=set)

    def add(self, more: Shown) -> None:
        self.grouped = self.grouped or more.grouped
        self.columns |= more.columns
        self.conditions |= more.conditions


class _Trace:
    """One statement's columns, traced to the tables they are of. ``served``: each table's columns
    by its id, each under every name a statement calls it by (casefolded)."""

    def __init__(
        self,
        table_id: Callable[[exp.Table], int | None],
        served: Mapping[int, Mapping[str, str]],
    ) -> None:
        self._table_id = table_id
        self._served = served
        self._outputs: dict[int, list[tuple[str, set[Column]]]] = {}

    def grouped(self, scope: Scope) -> bool:
        """Whether ``scope``'s rows are groups: it groups or aggregates, or reads rows that are."""
        if scope.set_operation_scopes:
            return any(self.grouped(branch) for branch in scope.set_operation_scopes)
        query = _query_of(scope)
        if not isinstance(query, exp.Select):
            return False
        if query.args.get("group") or any(self._aggregates(item) for item in query.selects):
            return True
        read = query.args.get("from_")
        if read is None:
            return False
        if read.this.args.get("pivots"):
            return True
        source = scope.sources.get(read.this.alias_or_name)
        return isinstance(source, Scope) and self.grouped(source)

    def _aggregates(self, item: exp.Expr) -> bool:
        if isinstance(item, (exp.Query, exp.Window)):
            return False
        return _computes(item) or any(self._aggregates(n) for n in item.iter_expressions())

    def outputs(self, scope: Scope) -> list[tuple[str, set[Column]]]:
        """Each column ``scope`` gives, by its name, with the served columns it carries."""
        if id(scope) not in self._outputs:
            given = self._given(scope)
            if scope.outer_columns:  # WITH t(a, b) AS ..., (SELECT ...) AS t(a, b)
                names = [*scope.outer_columns, *(n for n, _ in given[len(scope.outer_columns) :])]
                given = [(name, held) for name, (_, held) in zip(names, given)]
            self._outputs[id(scope)] = given
        return self._outputs[id(scope)]

    def _given(self, scope: Scope) -> list[tuple[str, set[Column]]]:
        if scope.set_operation_scopes:
            # The first branch names the columns, and every branch fills them by position.
            first, *others = [self.outputs(branch) for branch in scope.set_operation_scopes]
            return [
                (name, held.union(*(o[i][1] for o in others if i < len(o))))
                for i, (name, held) in enumerate(first)
            ]
        query = _query_of(scope)
        if not isinstance(query, exp.Select):
            return []
        out: list[tuple[str, set[Column]]] = []
        for item in query.selects:
            if isinstance(item, exp.Star):
                for name in self._own(scope):
                    out += self._all_of(scope.sources.get(name))
            elif isinstance(item, exp.Column) and isinstance(item.this, exp.Star):
                out += self._all_of(self._source(scope, item.table))
            else:
                out.append((item.alias_or_name, self._reads(item, scope)))
        return out

    @staticmethod
    def _own(scope: Scope) -> list[str]:
        """The names ``scope``'s own FROM and joins read by, without those of a query around it."""
        query = _query_of(scope)
        read = [query.args.get("from_"), *(query.args.get("joins") or [])]
        return [r.this.alias_or_name for r in read if r is not None]

    @staticmethod
    def _source(scope: Scope, name: str) -> Any:
        return next((s for n, s in scope.sources.items() if n.casefold() == name.casefold()), None)

    def _all_of(self, source: Any) -> list[tuple[str, set[Column]]]:
        if isinstance(source, Scope):
            return self.outputs(source)
        table_id = self._table_id(source) if isinstance(source, exp.Table) else None
        if table_id is None:
            return []
        names = dict.fromkeys(self._served.get(table_id, {}).values())
        return [(name, {(table_id, name)}) for name in names]

    def _named(self, source: Any, name: str) -> set[Column] | None:
        """The served columns ``source``'s column ``name`` carries; None: it gives no such one."""
        if isinstance(source, exp.Table):
            table_id = self._table_id(source)
            if table_id is None:
                return None
            column = self._served.get(table_id, {}).get(name.casefold())
            return None if column is None else {(table_id, column)}
        found = [held for n, held in self._all_of(source) if n.casefold() == name.casefold()]
        return set().union(*found) if found else None

    def _reads(self, node: exp.Expr, scope: Scope) -> set[Column]:
        """The served columns the value ``node`` of ``scope``'s select list carries."""
        if _computes(node):
            return set()
        if isinstance(node, exp.Column):
            return self._column(node, scope)
        if isinstance(node, exp.Query) and not isinstance(node, exp.Subquery):
            nested = next((s for s in scope.subquery_scopes if s.expression is node), None)
            if nested is None:
                return set()
            return set().union(*(held for _, held in self.outputs(nested)))
        return set().union(*(self._reads(n, scope) for n in node.iter_expressions()))

    def _column(self, column: exp.Column, scope: Scope) -> set[Column]:
        *qualifiers, name = [part.name for part in column.parts]
        if qualifiers:
            source = self._source(scope, qualifiers[-1])
            if source is not None:
                return self._named(source, name) or set()
            # No table is called that: a nested record's field, read by the record's own column.
            name = qualifiers[-1]
        own = self._own(scope)
        for reads in (*own, *(n for n in scope.sources if n not in own)):
            held = self._named(scope.sources.get(reads), name)
            if held is not None:
                return held
        # A table named as a value is its whole row.
        return set().union(*(held for _, held in self._all_of(self._source(scope, name))))


def shown(
    statement: exp.Expr,
    table_id: Callable[[exp.Table], int | None],
    served: Mapping[int, Mapping[str, str]],
) -> Shown:
    """What ``statement``'s result shows (:class:`_Trace` states the arguments)."""
    query = statement.unnest() if isinstance(statement, exp.Subquery) else statement
    scope = build_scope(query)
    if scope is None:
        return Shown()
    trace = _Trace(table_id, served)
    if trace.grouped(scope):
        return Shown(grouped=True)
    return Shown(
        columns=set().union(*(held for _, held in trace.outputs(scope))),
        conditions={
            column.name.casefold()
            for clause in query.find_all(exp.Where, exp.Order)
            for column in clause.find_all(exp.Column)
        },
    )


def _words(text: str) -> list[str]:
    """``text``'s words, abbreviations written out and plurals made singular. Each is taken by
    itself: a whole name's term drops its last words (employee_id's is "employee"), and a question
    about employees does not name that column."""
    from provisa.core.glossary import normalize_term, raw_words
    from provisa.core.inflection import singular

    each = [normalize_term(singular(token)).split() for token in raw_words(text)]
    return [singular(word) for words in each for word in words]


def _asks_for(question: list[str], column: str, table: str) -> bool:
    """Whether ``question`` names ``column``: by its whole name, or by the last word of it
    ("names" for first_name). The words that name its table name no column."""
    words = _words(column)
    of_table = _words(table)
    return any(
        not set(said) <= set(of_table)
        and any(question[i : i + len(said)] == said for i in range(len(question)))
        for said in (words, words[-1:])
        if said
    )


def left_out(
    result: Shown,
    question: str,
    tables: Mapping[int, str],
    served: Mapping[int, Iterable[str]],
) -> list[dict]:
    """The columns of ``served`` that ``result`` leaves out, by table: of each of ``tables`` (its
    name by its id) the answer shows a column of. Empty for a grouping, and where ``question``
    names a column shown: it is answered with those. A column the statement only filters or orders
    by is named as a condition, not as one asked for."""
    if result.grouped:
        return []
    asked = _words(question.lower())  # "IDs" is a word, not a camelCase name
    if any(
        _asks_for(asked, column, tables[table_id])
        for table_id, column in result.columns
        if table_id in tables and column.casefold() not in result.conditions
    ):
        return []
    showing = {table_id for table_id, _ in result.columns}
    out = []
    for table_id, name in tables.items():
        if table_id not in showing:
            continue
        columns = [c for c in served[table_id] if (table_id, c) not in result.columns]
        if columns:
            out.append({"table": name, "columns": columns})
    return out
