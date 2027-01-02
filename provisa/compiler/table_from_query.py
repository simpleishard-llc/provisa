# Copyright (c) 2026 Kenneth Stott
# Canary: 9f2a3ab3-cd45-4cda-92cc-9f74340491f6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``CREATE TABLE target AS SELECT ...`` from a client (REQ-1926): read here.

A definition a client may send, as a temporary table's or a property graph's is. It is done in three
steps: the query is governed, routed and run as any read of the person's, over any number of
sources; the table is created in a source that takes writes and filled with the rows; and it is
registered in the model as a table created by hand is. This module reads the statement.
:mod:`provisa.pgwire.table_from_query` does it.

A surface says that its statements may create a table (``may_create`` of the pipeline): SQL over
HTTP, pgwire and Flight SQL do. Everywhere else the statement meets the refusal of every other
definition (:mod:`provisa.compiler.definitions`)."""

# Requirements: REQ-1926

from __future__ import annotations

import re
from dataclasses import dataclass

import sqlglot
import sqlglot.expressions as exp
from sqlglot.errors import ParseError

from provisa.compiler.definitions import _LEADING_COMMENTS_RE, NotAvailableHere
from provisa.compiler.write_admission import the_write
from provisa.core.domain_policy import refuse_reserved_name

_OPENS_TABLE_RE = re.compile(r"CREATE\s+(?:OR\s+REPLACE\s+)?(?:UNLOGGED\s+)?TABLE\b", re.IGNORECASE)
_FORM = "CREATE TABLE domain.table AS SELECT ..."


@dataclass(frozen=True)
class TableFromQuery:
    """A ``CREATE TABLE ... AS SELECT``: the table it names and the query that fills it."""

    table: str
    domain: str  # the domain's name in SQL, as written
    source: str | None  # the source it names before the domain; None: told by the domain
    select: str

    @property
    def named(self) -> str:
        return f"{self.domain}.{self.table}"


def opens_as_table(sql: str) -> bool:
    """Whether ``sql`` opens as a CREATE TABLE that is no temporary table's: told before anything
    is parsed, since every statement is asked."""
    # REQ-913: walk-test -- the opening words, past leading comments, decide whether to parse.
    return _OPENS_TABLE_RE.match(_LEADING_COMMENTS_RE.sub("", sql, count=1)) is not None


def _folded(identifier: exp.Expr) -> str:
    """An identifier's name as PostgreSQL reads it: lower case unless it is quoted."""
    return identifier.name if identifier.args.get("quoted") else identifier.name.lower()


def table_from_query(sql: str) -> TableFromQuery | None:
    """``sql`` as a ``CREATE TABLE ... AS SELECT``, or None when it is any other statement -- then
    a definition among them is refused. A part of it that would not be done is refused by name,
    never dropped."""
    if not opens_as_table(sql):
        return None
    try:
        # REQ-913: client-statement -- the client's statement, read once; its plan is the governed
        # SELECT taken from this tree.
        tree = sqlglot.parse_one(sql, read="postgres")
    except ParseError:
        return None  # the pipeline's own parse says what is wrong with it
    if isinstance(tree, exp.Block):
        # A batch, read whole to tell its language (Flight): each statement is read again alone.
        tree = tree.expressions[0]
    if not isinstance(tree, exp.Create) or not isinstance(tree.expression, exp.Query):
        return None
    _refuse_undone(tree)
    target = tree.this
    if not target.db:
        raise NotAvailableHere(
            f"CREATE TABLE {target.name} AS SELECT: name the domain the table is registered in, "
            f"as {_FORM}"
        )
    query = tree.expression
    assert isinstance(query, exp.Expression)  # every node is one; the stubs say so of none
    if the_write(query) is not None:
        raise NotAvailableHere("CREATE TABLE ... AS SELECT: its query reads and writes nothing")
    table = _folded(target.this)
    refuse_reserved_name("Table", table)
    catalog = target.args.get("catalog")
    return TableFromQuery(
        table=table,
        domain=_folded(target.args["db"]),
        source=None if catalog is None else _folded(catalog),
        select=query.sql(dialect="postgres"),
    )


def _refuse_undone(tree: exp.Create) -> None:
    """Refuse a part of the statement beyond its table and its query."""
    target = tree.this
    if isinstance(target, exp.Schema):
        raise NotAvailableHere(
            "CREATE TABLE ... AS SELECT takes its columns from the query: name them there, "
            "with AS, and give no column list"
        )
    given = {part for part, value in tree.args.items() if value} - {"this", "kind", "expression"}
    given |= {part for part, value in target.args.items() if value} - {"this", "db", "catalog"}
    if given:
        raise NotAvailableHere(
            f"CREATE TABLE ... AS SELECT is taken as {_FORM} alone: no OR REPLACE, IF NOT "
            "EXISTS, UNLOGGED, storage option or WITH [NO] DATA"
        )
