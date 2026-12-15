# Copyright (c) 2026 Kenneth Stott
# Canary: 1c40c7ee-4576-4db1-8637-7d3fbfae9bd8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Where a computed column is computed (REQ-2378): on its source, when the source's dialect has
an exact form of everything in its expression (the polyfill grid, REQ-2236), otherwise by the
engine, from the input columns it reads.

Governance expands each computed column a statement reads into its table's governed relation
(compiler/stage2), and marks the expansion with a comment naming the table and the column, as a
rendered SQL expression function is marked (core/sql_expression.MARKER). The router reads the marks
to send a statement to the engine where its source cannot compute one exactly; an EXPLAIN reads
them to say, per computed column, where it was computed."""

# Requirements: REQ-2378, REQ-2236, REQ-863, REQ-913

from __future__ import annotations

from dataclasses import dataclass

import sqlglot.expressions as exp
from sqlglot.errors import ErrorLevel, SqlglotError

from provisa.core.domain_policy import KEY_MARK

#: The comment an expanded computed column carries: ``provisa:computed <key mark><table id>
#: <column>``. It holds this process's key mark (REQ-039), which no statement a client writes can
#: name and every text that leaves the server is read without (``domain_policy.without_key_marks``):
#: a comment a client writes in its place is no mark, and an EXPLAIN shows the mark without it.
MARKER = f"provisa:computed {KEY_MARK}"


@dataclass(frozen=True)
class ComputedRead:
    """A computed column a statement reads: its table's id, its name and its expansion."""

    table_id: int
    name: str
    expression: exp.Expr


def mark(expression: exp.Expr, table_id: int, name: str) -> exp.Paren:
    """``expression``, computed column ``name`` of table ``table_id``, parenthesised and marked."""
    marked = exp.Paren(this=expression)
    marked.add_comments([f"{MARKER}{table_id} {name}"])
    return marked


def _marked_as(node: exp.Expr) -> tuple[int, str] | None:
    for comment in node.comments or ():
        text = comment.strip()
        if text.startswith(MARKER):
            table_id, name = text[len(MARKER) :].split(" ", 1)
            return int(table_id), name
    return None


def computed_reads(statement: str, tree: exp.Expr) -> list[ComputedRead]:
    """The computed columns governance expanded in ``tree`` (``statement`` its text, read only to
    know whether it holds a mark), in the order the tree holds them. The tree is read, never
    changed (REQ-913)."""
    if MARKER not in statement:  # REQ-913: walk-test, decides only whether the tree is walked
        return []
    found: list[ComputedRead] = []
    for node in tree.walk():
        marked = _marked_as(node)
        if marked is None:
            continue
        # Written and read back, the comment may sit on the alias the expansion is projected as.
        expression = node.this if isinstance(node, exp.Alias) else node
        found.append(ComputedRead(marked[0], marked[1], expression))
    return found


def inexact(expression: exp.Expr, dialect: str) -> str | None:
    """Why a source of ``dialect`` cannot compute ``expression`` with PostgreSQL's answer, naming
    the first part of it the polyfill grid refuses there, states a difference for (other than a
    float's last digits, REQ-2236), or gives no form of; None when it can."""
    from provisa.transpiler.function_macros import FunctionRefused
    from provisa.transpiler.polyfill import GRID
    from provisa.transpiler.polyfill.grid import NATIVE, column_of
    from provisa.transpiler.polyfill.notation import Refusal, Refused

    if dialect in NATIVE:
        return None
    column = column_of(dialect)
    for node in expression.walk():
        said = node.sql(dialect="postgres", comments=False)
        try:
            applied = GRID.read(node, dialect)
        except Refused as refused:  # a rewrite function refusing the call there
            return f"{said}: {refused}"
        if applied is None:
            continue
        if column is None:
            if not applied.rule.unlisted_keep:
                return f"{said} has no form on {dialect}"
            continue
        if isinstance(applied.form, Refusal):
            return f"{said}: {applied.form.message}"
        differs = [
            limitation
            for limitation in applied.feature.read.limitations.get(column, ())
            if not limitation.last_digits
        ]
        if differs:
            return f"{said} differs on {dialect}: {differs[0].text}"
    try:
        expression.sql(dialect=dialect, unsupported_level=ErrorLevel.RAISE)
    except (SqlglotError, FunctionRefused) as exc:  # an exact-or-refused dialect's refusal
        return (
            f"{dialect} cannot write {expression.sql(dialect='postgres', comments=False)} ({exc})"
        )
    return None
