# Copyright (c) 2026 Kenneth Stott
# Canary: 20b2a197-003a-4947-8487-abe7ae4c8eb3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The statements a control-plane engine keeps compiled, those of one schema left out (REQ-2149).

An org's tables are declared once, without a schema, and reached through ``search_path``: every
org runs the same statement, compiled once. What works on a named org environment's schema (an
environment's copy, its projection, a sandbox's clone) addresses the tables there instead
(:func:`addressed`), and its statement is that schema's alone. Kept, some 170 statements of each
sandbox opened stayed after its org was deleted, each with its tables, until as many of the
statements every org runs had been put out for them."""

# Requirements: REQ-2149

from __future__ import annotations

from typing import Any

from sqlalchemy import MetaData, Table
from sqlalchemy.sql.visitors import iterate
from sqlalchemy.util import LRUCache

#: How many statements an engine keeps: SQLAlchemy's own default (``query_cache_size``).
_CAPACITY = 500

#: What :func:`addressed` marks a table with.
_ADDRESSED = "provisa_addressed_in_one_schema"


def addressed(table: Table, schema: str, metadata: MetaData | None = None) -> Table:
    """``table`` addressed in ``schema`` by name, in ``metadata`` (none: one of its own)."""
    there = table.to_metadata(MetaData() if metadata is None else metadata, schema=schema)
    there.info[_ADDRESSED] = True
    # The copy's columns share the declared ones' defaults, and a default names the column it was
    # given to last: the declared table would hold this one, and its schema's others with it.
    for column in table.columns:
        for shared in (
            column.default,
            column.onupdate,
            column.server_default,
            column.server_onupdate,
        ):
            if shared is not None:
                shared.column = column
    return there


class StatementCache(LRUCache[Any, Any]):
    """An engine's compiled statements, by their shape. Asked to keep one that names an
    :func:`addressed` table, it does not: the statement runs as compiled, and is let go."""

    def __init__(self) -> None:
        super().__init__(_CAPACITY)

    def __setitem__(self, key: Any, compiled: Any) -> None:
        if not _names_one_schema(compiled.statement):
            super().__setitem__(key, compiled)


def _names_one_schema(statement: Any) -> bool:
    return any(isinstance(e, Table) and _ADDRESSED in e.info for e in iterate(statement))
