# Copyright (c) 2026 Kenneth Stott
# Canary: fe8b901d-978d-4115-8eac-765cec9206d8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A shortest path search by length, for an engine that computes a CTE at each read of it.

The search (``gql.shortest_by_length``) is a CTE a step, and a step leaves out every node an
earlier one reached: it reads all the earlier ones. PostgreSQL, DuckDB and SQLite compute each once.
Trino writes a CTE's query wherever it is read, so there a search of 5 hops is 400 reads of its
tables and one of 10 is 50,000, past the stages it runs.

Here each step reads the one before it alone. It keeps every node that many hops away, one reached
sooner too, and the search takes each pair of ends at its fewest hops over the steps together. The
fewest are the same, and a way of that many hops passes no node twice, so the paths are the same;
the reads are a search's hops squared, not doubled by each. The earlier steps said besides that no
path ends where it starts, which the search then says itself."""

# Requirements: REQ-603, REQ-348

from __future__ import annotations

import re
from typing import Any

import sqlglot.expressions as exp

from provisa.transpiler.nested_reads import COMPUTES_ONCE

#: What gql.shortest_by_length names a step out from an end, and the pairs met at a length: of a
#: walk (_t, _t2), a number of hops and, where a step is at several labels, which.
_STEP = re.compile(r"_(?:near|far|met)_t\d*_(\d+)(?:_\d+)?")

#: What it names what a step and those before it reached (gql.shortest_by_length.REACHED).
_REACHED = re.compile(rf"{_STEP.pattern}_all")

#: What it names a step's columns of a JSON object: the node the step is at and the one its last hop
#: left, and that hop's properties (gql.shortest_by_length: AT_NODE, LEFT_NODE, taken).
STEP_OBJECTS = frozenset({"_at_node", "_left_node", "_edge_properties"})


def holds_step_object(value: exp.Expr) -> bool:
    """Whether ``value`` is a JSON object as a step holds it, or one of two by a condition."""
    if isinstance(value, exp.Case):
        given = [*(branch.args["true"] for branch in value.args["ifs"]), value.args.get("default")]
        return all(one is not None and holds_step_object(one) for one in given)
    return isinstance(value, exp.Column) and value.name in STEP_OBJECTS


def _step_read(select: exp.Expr) -> str | None:
    """The step, or the steps reached, ``select`` reads, where it reads one and nothing else."""
    source = select.args.get("from_")
    if source is None or select.args.get("joins") or not isinstance(source.this, exp.Table):
        return None
    name = source.this.name
    return name if _STEP.fullmatch(name) or _REACHED.fullmatch(name) else None


def _left_out(condition: exp.Expr) -> str | None:
    """The earlier step, or steps reached, ``condition`` leaves the nodes, or the pairs, of out."""
    if isinstance(condition, exp.Not) and isinstance(condition.this, exp.Exists):
        return _step_read(condition.this.this)
    return None


def _conjuncts(condition: exp.Expr) -> list[exp.Expr]:
    condition = condition.unnest()
    if isinstance(condition, exp.And):
        return [*_conjuncts(condition.this), *_conjuncts(condition.expression)]
    return [condition]


def _without_earlier(query: exp.Expr) -> set[str]:
    """Take what leaves an earlier step out of ``query``'s conditions, and say which steps."""
    earlier: set[str] = set()
    for where in list(query.find_all(exp.Where)):
        held = _conjuncts(where.this)
        kept = [c for c in held if _left_out(c) is None]
        if len(kept) == len(held):
            continue
        earlier.update(name for c in held if (name := _left_out(c)) is not None)
        if kept:
            where.set("this", exp.and_(*kept, copy=False))
        else:
            where.pop()
    return earlier


def _members(query: exp.Expr) -> list[exp.Expr]:
    if isinstance(query, exp.Union):
        return [*_members(query.this), *_members(query.expression)]
    return [query]


def _each_step(held: exp.With) -> dict[str, set[str]]:
    """Take the CTEs of what several steps reached off ``held``, and say which steps each was of:
    a step's own name says itself."""
    of: dict[str, set[str]] = {}
    kept: list[exp.Expr] = []
    for cte in held.expressions:
        if _REACHED.fullmatch(cte.alias):
            read = [str(_step_read(member)) for member in _members(cte.this)]
            of[cte.alias] = set().union(*(of[name] for name in read))
            continue
        if _STEP.fullmatch(cte.alias):
            of[cte.alias] = {cte.alias}
        kept.append(cte)
    held.set("expressions", kept)
    return of


def _fewest(answers: exp.Expr, to_itself: bool) -> exp.Select:
    """``answers``, the paths of every length, each pair of ends' at its fewest hops."""

    def col(name: str, table: str) -> exp.Column:
        return exp.column(exp.to_identifier(name), table=table)

    first = _members(answers)[0]
    columns = [e.args["alias"] if isinstance(e, exp.Alias) else e.this for e in first.expressions]
    fewest = exp.Window(
        this=exp.Min(this=col("hops", "_e")),
        partition_by=[col("src_id", "_e"), col("cur_id", "_e")],
    )
    every = exp.select(
        *(exp.column(c.copy(), table="_e") for c in columns), exp.alias_(fewest, "_least")
    ).from_(exp.alias_(exp.Subquery(this=answers), "_e", table=True))
    if to_itself:
        every = every.where(
            exp.or_(
                exp.EQ(this=col("hops", "_e"), expression=exp.Literal.number(0)),
                exp.NEQ(this=col("src_id", "_e"), expression=col("cur_id", "_e")),
            )
        )
    return (
        exp.select(*(exp.column(c.copy(), table="_f") for c in columns))
        .from_(exp.alias_(exp.Subquery(this=every), "_f", table=True))
        .where(exp.EQ(this=col("hops", "_f"), expression=col("_least", "_f")))
    )


def each_step_read_once(said: str, tree: Any, target_dialect: str) -> Any:
    """``tree`` with each shortest path search by length in the form above, in place; as it is
    for a dialect whose engine computes a CTE once. ``said``: the statement's text."""
    if target_dialect == "postgres" or target_dialect in COMPUTES_ONCE:
        return tree
    if "_near_t" not in said and "_far_t" not in said:
        return tree
    for held in list(tree.find_all(exp.With)):
        steps = {c.alias: c for c in held.expressions if _STEP.fullmatch(c.alias)}
        if not steps:
            continue
        of = _each_step(held)
        earlier = {
            name: {step for read in _without_earlier(cte.this) for step in of[read]}
            for name, cte in steps.items()
        }
        for cte in held.expressions:
            read = [_step_read(member) for member in _members(cte.this)]
            if cte.alias in steps or not all(name in steps for name in read):
                continue
            if not any(earlier[str(step)] for step in read):
                # Its steps left nothing out: a search held to a condition on its path, which a
                # longer way alone may meet. It takes the fewest hops of those that meet it itself.
                continue
            # A step that left the start out ends at the start's own label.
            starts = {
                name
                for step in read
                for name in earlier[str(step)]
                if (told := _STEP.fullmatch(name)) is not None and told[1] == "0"
            }
            cte.set("this", _fewest(cte.this, bool(starts)))
    return tree
