# Copyright (c) 2026 Kenneth Stott
# Canary: 8d3f1a6e-5c27-4b94-a0e8-2f71c9b4d563
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The statements an MV's housekeeping runs on its store, built as SQLGlot trees (REQ-913).

Every name from configuration (catalog, schema, table) is a quoted identifier node, so no
configured name is spliced into SQL text; each statement is written in the dialect of the engine
or store that runs it, once, where it is run."""

# Requirements: REQ-913

from __future__ import annotations

from collections.abc import Callable

import sqlglot.expressions as exp


def store_table(catalog: str, schema: str, table: str, *, catalog_qualified: bool) -> exp.Table:
    """A view's stored table as an engine names it: catalog, schema and table, or, on an engine
    with no catalog in its SQL (REQ-1730), schema and table in its own database."""
    return exp.table_(table, db=schema, catalog=catalog if catalog_qualified else None, quoted=True)


def create_schema(catalog: str, schema: str, *, catalog_qualified: bool) -> exp.Create:
    """``CREATE SCHEMA IF NOT EXISTS`` the store schema ``schema``: qualified with its catalog,
    except on an engine whose SQL names no catalog (REQ-1730)."""
    name = exp.Table(
        db=exp.to_identifier(schema, quoted=True),
        catalog=exp.to_identifier(catalog, quoted=True) if catalog_qualified else None,
    )
    return exp.Create(this=name, kind="SCHEMA", exists=True)


def drop_table(table: exp.Table, *, if_exists: bool = False) -> exp.Drop:
    return exp.Drop(tables=[table.copy()], kind="TABLE", exists=if_exists)


def delete_all(table: exp.Table) -> exp.Delete:
    return exp.Delete(this=table.copy())


def select_all(table: exp.Table) -> exp.Select:
    return exp.select(exp.Star()).from_(table.copy())


def count_rows(table: exp.Table) -> exp.Select:
    return exp.select(exp.Count(this=exp.Star())).from_(table.copy())


def max_of(table: exp.Table, column: str) -> exp.Select:
    """The largest value of ``table``'s column ``column``."""
    return exp.select(exp.Max(this=exp.column(column, quoted=True))).from_(table.copy())


def create_as(table: exp.Table, query: exp.Expr) -> exp.Create:
    return exp.Create(this=table.copy(), kind="TABLE", expression=query.copy())


def insert_select(
    table: exp.Table, query: exp.Expr, columns: list[str] | None = None
) -> exp.Insert:
    """``INSERT INTO table [(columns)] query``."""
    into: exp.Expr = table.copy()
    if columns is not None:
        into = exp.Schema(
            this=into, expressions=[exp.to_identifier(c, quoted=True) for c in columns]
        )
    return exp.Insert(this=into, expression=query.copy())


def overwrite_select(table: exp.Table, query: exp.Expr) -> exp.Insert:
    """``INSERT OVERWRITE INTO table query``: the table's whole content replaced in one statement,
    so a warehouse that keeps versions keeps one of it (REQ-844)."""
    return exp.Insert(this=table.copy(), expression=query.copy(), overwrite=True)


def replace_with(table: exp.Table, other: exp.Table) -> exp.Create:
    """``CREATE OR REPLACE TABLE table CLONE other``: ``table`` made anew as ``other`` is, its rows,
    columns and keys, in one statement; its earlier versions go with the table replaced
    (REQ-844)."""
    return exp.Create(
        this=table.copy(), kind="TABLE", replace=True, clone=exp.Clone(this=other.copy())
    )


def beneath_head(physical: exp.Expr, wrap: Callable[[exp.Expr], exp.Expr]) -> exp.Expr:
    """``wrap`` of a copy of the physical statement ``physical`` (``EngineRuntime.physical_tree``):
    where its root is a routines head (a Trino statement written after the routine definitions it
    calls), the wrapping goes beneath the head, which is computed from its subtree when it is
    written, so it defines every routine the wrapped statement calls (REQ-913, REQ-2171). The
    caller's tree is never changed: a writer embeds a copy, as a statement may embed it twice."""
    from provisa.transpiler.pg_forms_geometric import RoutinesHead

    if isinstance(physical, RoutinesHead):
        return RoutinesHead(this=wrap(physical.this.copy()))
    return wrap(physical.copy())
