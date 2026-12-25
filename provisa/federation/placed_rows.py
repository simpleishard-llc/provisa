# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0c7f42-93de-4a18-b6c1-0e8d2a7f4b95
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A table's rows of one key value replaced in one step (REQ-2281): written aside first, then put
in place so that a reader sees the rows before or the rows after, and a failure leaves the ones
before.

How the step is taken is the store's (``EngineBackend.place_rows``):

* a transactional store -- the rows deleted and the new ones inserted in one transaction, every
  table of the step in the same one;
* a warehouse whose statement is its unit (Snowflake, BigQuery, Databricks) -- one ``MERGE`` a
  table;
* ClickHouse -- one ``REPLACE PARTITION`` a table, the table partitioned by the key
  (:func:`partitioned_by`)."""

# Requirements: REQ-2281, REQ-913, REQ-039

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import sqlglot.expressions as exp

from provisa.core.domain_policy import trusted_mark

#: The column of a merge's source saying which rows it removes: the key value on the one row that
#: marks them, NULL on each new row.
_REPLACED = "replaced_key"

#: Where a ``CREATE TABLE`` tree names the column its rows are replaced by (``Expr.meta``): read
#: by a store that lays the table out by it (ClickHouse), and written by no other. The column is
#: the table's own, the same for every role and session.
_REPLACED_BY = trusted_mark("provisa_rows_replaced_by")  # REQ-039: keyed


@dataclass(frozen=True)
class PlacedRows:
    """The rows of ``table`` whose ``key`` is ``value``, to be replaced by ``rows`` (a query of
    ``columns`` (name, PostgreSQL type), in order, over tables of the same store), or removed when ``rows`` is None. Its
    trees are PostgreSQL's, as every statement handed to the engine seam (REQ-913)."""

    table: exp.Table
    columns: tuple[tuple[str, str], ...]
    key: str
    value: str
    rows: exp.Query | None

    def _names(self) -> list[exp.Identifier]:
        return [exp.to_identifier(name) for name, _ in self.columns]

    def removed(self) -> exp.Delete:
        """``DELETE FROM table WHERE key = value``."""
        held = exp.column(self.key).eq(exp.Literal.string(self.value))
        return exp.Delete(this=self.table.copy(), where=exp.Where(this=held))

    def added_to(self, table: exp.Table) -> exp.Insert:
        """``INSERT INTO table (columns) rows``."""
        assert self.rows is not None, "rows only removed are never added"
        into = exp.Schema(this=table.copy(), expressions=self._names())
        return exp.Insert(this=into, expression=self.rows.copy())

    def statements(self) -> list[exp.Expr]:
        """The delete and the insert, for a store that commits the two together."""
        return [self.removed(), *([] if self.rows is None else [self.added_to(self.table)])]

    def merge(self) -> exp.Expr:
        """The one statement removing the rows and adding the new ones. The merge's source holds
        each new row, its :data:`_REPLACED` NULL and so matching nothing, and one row more naming
        the key value, which matches (once) each row to remove."""
        if self.rows is None:
            return self.removed()
        fresh = exp.select(
            _typed(exp.null(), "TEXT", _REPLACED),
            *(exp.column(n, table="n") for n in self._names()),
        ).from_(exp.Subquery(this=self.rows.copy(), alias=exp.TableAlias(this=_id("n"))))
        marked = exp.select(
            _typed(exp.Literal.string(self.value), "TEXT", _REPLACED),
            *(_typed(exp.null(), kind, name) for name, kind in self.columns),
        )
        source = exp.Union(this=fresh, expression=marked, distinct=False)
        added = exp.Insert(
            this=exp.Tuple(expressions=[exp.column(n) for n in self._names()]),
            expression=exp.Tuple(expressions=[exp.column(n, table="s") for n in self._names()]),
        )
        return exp.Merge(
            this=exp.alias_(self.table.copy(), "t", table=True),
            using=exp.Subquery(this=source, alias=exp.TableAlias(this=_id("s"))),
            on=exp.column(self.key, table="t").eq(exp.column(_REPLACED, table="s")),
            whens=exp.Whens(
                expressions=[
                    exp.When(matched=True, then=exp.var("DELETE")),
                    exp.When(
                        matched=False,
                        condition=exp.Is(
                            this=exp.column(_REPLACED, table="s"), expression=exp.null()
                        ),
                        then=added,
                    ),
                ]
            ),
        )


def _id(name: str) -> exp.Identifier:
    return exp.to_identifier(name)


def _typed(value: exp.Expr, kind: str, name: str) -> exp.Alias:
    """``CAST(value AS kind) AS name``."""
    return exp.Alias(
        this=exp.Cast(this=value, to=exp.DataType.build(kind, dialect="postgres")),
        alias=_id(name),
    )


def rows_replaced_by(create: exp.Create, column: str) -> exp.Create:
    """``create`` said to make a table whose rows are replaced by ``column`` (PlacedRows)."""
    create.meta[_REPLACED_BY] = column
    return create


def _partition_key(column: str) -> exp.Expr:
    """``COALESCE(column, '')``: ClickHouse partitions by no nullable value."""
    return exp.Coalesce(this=exp.column(column), expressions=[exp.Literal.string("")])


def partitioned_by(statement: exp.Expr) -> exp.Expr:
    """``statement``, a ``CREATE TABLE`` that names the column its rows are replaced by
    partitioned by it; any other statement as it is."""
    column = statement.meta.get(_REPLACED_BY) if isinstance(statement, exp.Create) else None
    if column is not None:
        layout = exp.PartitionedByProperty(this=_partition_key(column))
        statement.set("properties", exp.Properties(expressions=[layout]))
    return statement


def in_store(statement: exp.Expr) -> exp.Expr:
    """``statement`` as the store itself names its tables: without the catalog an engine reads
    the store under, on a table or on a column named by its table."""
    for named in statement.find_all(exp.Table, exp.Column):
        named.set("catalog", None)
    return statement


def commit_together(sa_engine: Any, statements: Sequence[str]) -> None:
    """Run ``statements``, written for the store of ``sa_engine``, in one transaction on a
    connection of their own: every one is committed or none is. Blocking: called off the event
    loop."""
    from provisa.federation.sqlalchemy_runtime import _exec_driver_sql

    with sa_engine.begin() as conn:
        for statement in statements:
            _exec_driver_sql(conn, statement, None)


def commit_in_store(
    dsn: str, placed: Sequence[PlacedRows], statements: Sequence[exp.Expr] = ()
) -> None:
    """``statements``, which name the store's tables alone, run and ``placed`` put in place in one
    transaction of the relational store ``dsn``, whichever engine reads it. Blocking: called off
    the event loop."""
    from provisa.core.database import create_engine_from_url
    from provisa.core.source_registry import engine_dialect
    from provisa.transpiler.transpile import transpile

    sa_engine = create_engine_from_url(dsn, pool_size=1)
    try:
        dialect = engine_dialect(sa_engine.dialect.name)
        if dialect is None:
            raise ValueError(f"the store {sa_engine.dialect.name!r} has no SQLGlot dialect")
        commit_together(
            sa_engine,
            [
                transpile(in_store(s), dialect, generated=False)
                for s in (
                    *(statement.copy() for statement in statements),
                    *(s for p in placed for s in p.statements()),
                )
            ],
        )
    finally:
        sa_engine.dispose()
