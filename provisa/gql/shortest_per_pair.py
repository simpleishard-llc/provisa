# Copyright (c) 2026 Kenneth Stott
# Canary: e35a2c30-66eb-413f-b469-373de8b73231
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""shortestPath and allShortestPaths over a recursive walk: the walk's rows, the shortest chosen for
each pair of ends (REQ-348, REQ-603, issue 448).

The walk answers every path within its bound. Here each pair of its ends keeps the one of fewest
hops, or every one of that many, before the statement's own ORDER BY and LIMIT read a row. A
condition on the path is met first: the shortest path that meets it is chosen, not the shortest path
and then the condition. A search with a hop limit and a narrowed end needs no walk
(shortest_by_length).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa.gql.expr_ast import (
    CypherExpr,
    ListComprehension,
    MapProjection,
    PatternComprehension,
    Quantifier,
    Reduce,
    Variable,
    walk,
)
from provisa.gql.ir import MatchStep

if TYPE_CHECKING:
    from provisa.gql.ir import MatchClause, RelPattern


def free_names(expression: CypherExpr) -> set[str]:
    """The variables ``expression`` reads. A name a comprehension, quantifier, reduce or pattern
    comprehension binds is its own, not read."""
    read: set[str] = set()
    bound: set[str] = set()
    for node in walk(expression):
        if isinstance(node, Variable):
            read.add(node.name)
        elif isinstance(node, MapProjection):
            read.add(node.var)
        elif isinstance(node, (ListComprehension, Quantifier)):
            bound.add(node.var)
        elif isinstance(node, Reduce):
            bound.update((node.var, node.accumulator))
        elif isinstance(node, PatternComprehension):
            pattern = node.pattern
            bound.update(p.variable for p in [*pattern.nodes, *pattern.rels] if p.variable)
            if node.path_var:
                bound.add(node.path_var)
    return read - bound


def _of_path(translator: Any, clause: MatchClause, of_path: set[str]) -> list[CypherExpr]:
    """The conditions ``clause`` is matched under that read its path or its relationships: an
    OPTIONAL MATCH's are its own WHERE's, any other's the statement's required ones."""
    from provisa.gql.path_functions import _conjuncts

    if clause.optional:
        wheres = [
            step.where
            for step in translator._ast.pipeline
            if isinstance(step, MatchStep)
            and any(m.optional and m.variable == clause.variable for m in step.matches)
        ]
    else:
        wheres = [translator._stage_where]
    return [
        conjunct
        for where in wheres
        if where is not None
        for conjunct in _conjuncts(where.expression)
        if free_names(conjunct) & of_path
    ]


def nearest(
    translator: Any,
    clause: MatchClause,
    rel: RelPattern | None,
    cte: str,
    alias: str,
    *,
    every: bool,
    columns: tuple[str, ...],
    pair: tuple[str, ...],
    least: int,
    loop: exp.Expression | None,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ends: dict[str, list[tuple[Any, Any]]],
) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The rows of the walk ``cte``, read under ``alias``, that are shortest paths of their
    ``pair``: ``every`` one, or one of them.

    ``columns``: the walk's. ``least``: the fewest hops the pattern takes. ``loop``: whether a row
    is back at its start, which has no shortest path to itself; None where the pattern names one
    node as both ends. ``ends``: each end's variable, and the joins (table, on) to the walk's rows
    that read it, for a condition that reads the end beside the path.

    Refused by name where a condition on the path reads a variable that is no end of it: the
    walk's rows are chosen before the statement joins that variable's."""
    from provisa.gql.translator_types import CypherTranslateError

    of_path = {n for n in (clause.variable, rel.variable if rel is not None else None) if n}
    conditions = _of_path(translator, clause, of_path)
    names = set().union(*(free_names(c) for c in conditions)) - of_path
    if others := sorted(names - set(ends)):
        raise CypherTranslateError(
            f"A condition on the path of shortestPath or allShortestPaths reads "
            f"{', '.join(others)}: it may read the path, its relationships and its two ends. "
            "A WITH that carries both may compare them after it, of the path chosen"
        )

    def col(name: str, table: str) -> exp.Column:
        return exp.Column(
            this=exp.Identifier(this=name, quoted=name in ("nodes", "rels")),
            table=exp.Identifier(this=table),
        )

    hops = col("hops", alias)
    over = {"partition_by": [col(c, alias) for c in pair]}
    chosen: exp.Expression  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    if every:
        fewest = exp.Window(this=exp.Min(this=hops.copy()), **over)
        chosen = exp.EQ(this=col("hops", "_w"), expression=col("_n", "_w"))
    else:
        by = [exp.Ordered(this=hops.copy()), exp.Ordered(this=col("trail", alias))]
        fewest = exp.Window(this=exp.RowNumber(), order=exp.Order(expressions=by), **over)
        chosen = exp.EQ(this=col("_n", "_w"), expression=exp.Literal.number(1))
    rows = exp.select(*(col(c, alias) for c in columns), exp.alias_(fewest, "_n")).from_(
        exp.alias_(exp.Table(this=exp.Identifier(this=cte)), alias, table=True)
    )
    joined: list[Any] = []
    for name in sorted(names):
        for table, on in ends[name]:
            if not any(table is held for held in joined):
                joined.append(table)
                rows = rows.join(table.copy(), on=on.copy(), join_type="INNER")
    if least > 1:
        rows = rows.where(exp.GTE(this=hops.copy(), expression=exp.Literal.number(least)))
    if loop is not None:
        away: Any = exp.not_(loop.copy())
        if least == 0:
            away = exp.or_(exp.EQ(this=hops.copy(), expression=exp.Literal.number(0)), away)
        rows = rows.where(away)
    for condition in conditions:
        rows = rows.where(translator._lower_expr(condition))
    return exp.Subquery(
        this=exp.select(*(col(c, "_w") for c in columns))
        .from_(exp.alias_(exp.Subquery(this=rows), "_w", table=True))
        .where(chosen)
    )
