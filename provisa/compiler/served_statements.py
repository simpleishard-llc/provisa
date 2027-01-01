# Copyright (c) 2026 Kenneth Stott
# Canary: 8e41b6d3-0c7f-4a92-b5d8-61f3a9c2e704
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which statements are served: a query and a data write (REQ-264, REQ-266).

Governance reads a statement's tables and columns off its tree. A statement that is neither a query
nor a write -- a SET, a PRAGMA, a CALL, a DESCRIBE, a COPY to a file -- holds none it reads, or holds
them in words the parser keeps as text, so it would reach the engine as the client wrote it, and a
setting it changes is every role's. The rule is a list of what is served; a statement not on it is
refused with one message.

It is decided where a definition is (``provisa.compiler.definitions``): in the one pipeline, once a
statement is read and before it is governed or routed, so every surface gives the same answer. What
a surface answers without the pipeline never comes here: pgwire's session statements (SET, SHOW,
BEGIN ...), a registered command's CALL, and a session's own temporary table, whose rows are read by
a query that does (``provisa.compiler.temp_tables``)."""

# Requirements: REQ-264, REQ-266

from __future__ import annotations

from typing import Any

import sqlglot.expressions as exp

from provisa.compiler.definitions import NotAvailableHere
from provisa.compiler.write_admission import WRITES, refuse_reads_uncarried, refuse_uncarried

NOT_SERVED = (
    "this statement is not served: Provisa runs a query, a data write (INSERT, UPDATE, DELETE, "
    "MERGE or TRUNCATE) and a session's own temporary tables, and sends no other statement to an "
    "engine or a source"
)

#: A statement served, by its root. ``VALUES`` alone is a query sqlglot holds as no ``Query``.
_SERVED = (exp.Query, exp.Values, *WRITES)

#: What the parser reads in a query's place that is none: its reader of a query
#: (``Parser._parse_select_query``) also reads DESCRIBE, SUMMARIZE, a multi-table insert and, led by
#: WITH, a CREATE; and its reader of a relation in parentheses, a PIVOT statement (``_is_statement``).
#: A common table expression, read as any statement is, is held to ``_SERVED``.
_IN_A_QUERYS_PLACE = (exp.Describe, exp.Summarize, exp.MultitableInserts, exp.DDL)


def _is_statement(node: exp.Pivot) -> bool:
    """Whether a PIVOT or UNPIVOT stands as a statement (``PIVOT t ON c USING ...``), which names
    its table in words no read of a relation covers, and not after the relation it turns
    (``FROM t PIVOT (...)``)."""
    return node.arg_key != "pivots"


def _is_word_table(named: Any) -> bool:
    """Whether ``named`` is the word TABLE, which PostgreSQL reserves: a name is written quoted."""
    return isinstance(named, exp.Identifier) and not named.quoted and named.name.upper() == "TABLE"


def _is_table_command(node: exp.Expr) -> bool:
    """Whether ``node`` is PostgreSQL's ``TABLE t``, every column of ``t``, where a query stands.
    In parentheses the parser reads it as a relation, or a column, named TABLE under the alias
    ``t``; after INSERT, as the table whose rows are inserted or, in parentheses, as the target's
    column list, which leaves the INSERT no rows. A MERGE's own INSERT is no statement."""
    if isinstance(node, exp.Insert):
        if isinstance(node.parent, exp.When):
            return False
        return isinstance(node.args.get("source"), exp.Table) or not (
            node.expression or node.args.get("default")
        )
    if isinstance(node, exp.Table):
        return isinstance(node.parent, exp.Subquery) and not node.db and _is_word_table(node.this)
    if isinstance(node, exp.Paren) and isinstance(node.this, exp.Alias):
        column = node.this.this
        return isinstance(column, exp.Column) and _is_word_table(column.this)
    return False


class StatementNotServed(NotAvailableHere):
    """A statement that is neither a query nor a data write, or that holds one which is not."""

    def __init__(self) -> None:
        super().__init__(NOT_SERVED)


def refuse_standing_pivots(view_sql: str) -> None:
    """Raise :class:`StatementNotServed` where the view definition ``view_sql`` holds a PIVOT or an
    UNPIVOT standing as a statement, as a statement holding one is refused: a view is read into
    its reader's statement."""
    if "PIVOT" not in view_sql.upper():  # REQ-913: walk-test, decides only the walk
        return
    from provisa.compiler.view_expand import parsed_view

    if any(_is_statement(node) for node in parsed_view(view_sql).find_all(exp.Pivot)):
        raise StatementNotServed


#: What the parser reads in a statement's place when it reads no statement: an expression
#: (``wat``, ``1``, ``wat foo``, ``(1)``, ``*``).
_AN_EXPRESSION = (exp.Condition, exp.Alias, exp.Star, exp.Tuple)


class ExpressionNotStatement(StatementNotServed):
    """An expression standing where a statement stands. The surface asks PostgreSQL's grammar of
    the text: one it does not read is a syntax error, answered as PostgreSQL answers it (42601,
    ``syntax error at or near "wat"``); one it reads (DuckDB's ``CHECKPOINT``, ``INSTALL json``,
    which the parser reads as a name) is not served."""


def refuse_unserved(tree: Any) -> None:
    """Raise :class:`StatementNotServed` unless ``tree`` is a query or a data write, and holds no
    other statement. ``SELECT ... INTO`` is refused: it makes a table. So is an UPDATE or DELETE
    holding a part its source would not be sent (``write_admission.refuse_uncarried``)."""
    if isinstance(tree, exp.Block):
        # One statement and the comment after its semicolon; several are split before they are read.
        said = [part for part in tree.expressions if not isinstance(part, exp.Semicolon)]
        if len(said) != 1:
            raise StatementNotServed
        (root,) = said
    else:
        root = tree
    if isinstance(root, _AN_EXPRESSION):
        raise ExpressionNotStatement
    if not isinstance(root, _SERVED):
        raise StatementNotServed
    for node in root.walk():
        refuse_uncarried(node)
        if isinstance(node, exp.CTE):
            if not isinstance(node.this, _SERVED):
                raise StatementNotServed
        elif isinstance(node, exp.Into) or (isinstance(node, exp.Pivot) and _is_statement(node)):
            raise StatementNotServed
        elif _is_table_command(node):
            raise StatementNotServed
        elif isinstance(node, _IN_A_QUERYS_PLACE) and not isinstance(node, _SERVED):
            raise StatementNotServed
    refuse_reads_uncarried(root)
