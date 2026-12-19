# Copyright (c) 2026 Kenneth Stott
# Canary: c0079709-3205-4b8f-a8c3-d4b5724aad56
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A driver's read of its source's own catalog, authored once and lowered (REQ-913).

A catalog listing, an information_schema read or a dictionary-view read is authored once in
PostgreSQL SQL (its values ``$1`` ... ``$N``) or built as a tree, lowered for the source's
dialect through the one render, and written for the driver's bind style with its values. Its
names are the engine's dictionary names, written as authored (``transpile.Lowered.dictionary``).
"""

# Requirements: REQ-913

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

import sqlglot.expressions as exp

from provisa.transpiler.bind_style import BindStyle, BoundStatement
from provisa.transpiler.catalog_writers import UNLOWERED

if TYPE_CHECKING:
    from provisa.executor.pool import SourceHandles


def catalog_statement(
    pg_sql: str | exp.Expr,
    dialect: str,
    style: BindStyle,
    values: Sequence[object] = (),  # object-ok: the statement's bound values
) -> BoundStatement:
    """``pg_sql``, a catalog read authored in PostgreSQL SQL (a tree is this call's), lowered for
    ``dialect`` and written for a driver of ``style`` with ``values``."""
    from provisa.transpiler.transpile import Lowered, lowered_statement

    if isinstance(pg_sql, UNLOWERED):
        # A statement PostgreSQL has no form of (a SHOW, a Snowflake object operation:
        # ``catalog_writers``) holds nothing to lower: the one render writes its node as built.
        lowered = Lowered(pg_sql, dialect, dictionary=True)
    else:
        lowered = lowered_statement(pg_sql, dialect, generated=False, dictionary=True)
    return lowered.bound(style, values)


def catalog_read(
    pool: SourceHandles,
    source_id: str,
    pg_sql: str | exp.Expr,
    values: Sequence[object] = (),  # object-ok: the statement's bound values
) -> BoundStatement:
    """:func:`catalog_statement` for the source's pooled driver: its dialect and bind style."""
    dialect = pool.dialect_for(source_id)
    if dialect is None:
        raise KeyError(f"source {source_id!r} has no driver in the pool")
    return catalog_statement(pg_sql, dialect, pool.bind_style(source_id), values)


__all__ = ["catalog_read", "catalog_statement"]
