# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 5c1e7a90-2d4b-4f86-b3e1-9a07c6d2f418
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Whether a reader is shown a view's definition (REQ-2426, amended 2026-12-20, A VIEW'S SQL NEVER
LEAKS WHAT THE READER CANNOT READ).

A view's SQL is shown to a reader only when they can read every table it references and every
column of those tables it names; otherwise it is withheld whole, never redacted or rewritten, with
:data:`WITHHELD_REASON`. This module is the one decision: every surface that answers a definition
asks it (the admin table read, the meta catalog's ``registered_tables.view_sql`` on every protocol,
the model workbook), and ``tests/unit/test_view_definition_guard.py`` holds every response path to
it.

What a definition references is read from its tree, parsed once and kept by its text
(:func:`provisa.compiler.view_expand.parsed_view`), and each table reference is resolved against
the registered model by the spellings :func:`provisa.compiler.table_spellings.row_spellings` gives, as a
view's inputs are. It fails closed: a definition that does not parse, a reference no registered
table answers to, and a call (whose inputs its command names, not the definition) all withhold it.
A reference several tables answer to is read as each of them. A column is named when its name, as
registered or as the model spells it, is a column reference anywhere in the definition (its
projection, a filter, a join's ON or USING, a grouping); a ``*`` in a projection names every column of every
table the view reads.
"""

# Requirements: REQ-2426

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

import sqlglot.errors
import sqlglot.expressions as exp

#: What a reader is told in place of a definition it is not shown. It names nothing the view reads.
WITHHELD_REASON = "This view reads data outside your access, so its definition is not shown to you."

#: A reader's columns of one table: the names it is served, or None for every column.
Served = Callable[[int], "Iterable[str] | None"]


@dataclass(frozen=True)
class Shown:
    """A view's definition as one reader is answered it: ``sql`` when shown, else ``withheld``
    (:data:`WITHHELD_REASON`). A table that is not a view has neither."""

    sql: str | None
    withheld: str | None


def _star_projected(tree: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether a projection of ``tree`` is ``*`` or ``t.*`` (``COUNT(*)`` names no column)."""
    for star in tree.find_all(exp.Star):
        parent = star.parent
        if isinstance(parent, exp.Column):
            parent = parent.parent
        if isinstance(parent, exp.Select):
            return True
    return False


class DefinitionJudge:
    """Decides, per reader, whether a view's definition is shown. Built once over the registered
    tables (``tables``: rows with ``id``, ``table_name``, ``schema_name``, ``domain_id``,
    ``source_id``, optional ``alias`` and ``columns`` of ``column_name``); asked per view."""

    def __init__(self, tables: Iterable[dict], metas: Iterable[Any] = ()) -> None:
        """``metas``: compiled tables (``TableMeta``) whose physical and semantic names a lowered
        definition may use, as :class:`provisa.mv.view_inputs.ModelIndex` reads them."""
        from provisa.compiler.naming import apply_sql_name, domain_to_sql_name
        from provisa.compiler.sql_rewrite import semantic_table_name
        from provisa.compiler.table_spellings import row_spellings

        self._names: dict[str, set[int]] = {}
        self._columns: dict[int, dict[str, str]] = {}
        for row in tables:
            table_id = int(row["id"])
            # A view's own source (``__derived__``) has no engine catalog: its spellings are its
            # domain's and its schema's.
            for parts in row_spellings(row, None):
                self._add(parts, table_id)
            spelled: dict[str, str] = {}
            for column in row.get("columns") or []:
                name = column["column_name"]
                spelled[name.lower()] = name
                spelled[apply_sql_name(name).lower()] = name
            self._columns[table_id] = spelled
        for meta in metas:
            semantic = semantic_table_name(meta)
            self._add((semantic,), meta.table_id)
            self._add((domain_to_sql_name(meta.domain_id), semantic), meta.table_id)
            self._add((meta.catalog_name, meta.schema_name, meta.table_name), meta.table_id)

    def _add(self, parts: tuple[str, ...], table_id: int) -> None:
        if all(parts):
            self._names.setdefault(".".join(p.lower() for p in parts), set()).add(int(table_id))

    def references(self, view_sql: str) -> dict[int, frozenset[str]] | None:
        """Each registered table ``view_sql`` reads, with the columns of it the definition names
        (as registered). None when what it reads cannot be told: it does not parse, it calls a
        command, or one of its references names no registered table."""
        from provisa.compiler.cte_utils import physical_tables
        from provisa.compiler.view_expand import parsed_view

        try:
            tree = parsed_view(view_sql)
        except sqlglot.errors.SqlglotError:
            return None
        read: set[int] = set()
        for table in physical_tables(tree):
            if not isinstance(table.this, exp.Identifier):
                return None  # a call: what it reads is its command's, not the definition's
            parts = [
                p.name
                for p in (table.args.get("catalog"), table.args.get("db"), table.this)
                if p is not None and p.name
            ]
            found = self._names.get(".".join(p.lower() for p in parts))
            if not found:
                return None
            read |= found
        named = {
            column.name.lower()
            for column in tree.find_all(exp.Column)
            if not isinstance(column.this, exp.Star)
        }
        # A join's USING names its columns as identifiers, not column references.
        for join in tree.find_all(exp.Join):
            named |= {ident.name.lower() for ident in join.args.get("using") or []}
        every = _star_projected(tree)
        return {
            table_id: frozenset(
                registered
                for spelling, registered in self._columns.get(table_id, {}).items()
                if every or spelling in named
            )
            for table_id in read
        }

    def withheld(self, view_sql: str, served: Served) -> str | None:
        """:data:`WITHHELD_REASON` when the reader whose columns ``served`` gives may not be shown
        ``view_sql``, else None. ``served(table_id)``: the columns of that table the reader is
        served, None for every one; a table the reader reads nothing of is served no column."""
        references = self.references(view_sql)
        if references is None:
            return WITHHELD_REASON
        for table_id, columns in references.items():
            mine = served(table_id)
            if mine is None:
                continue
            mine = set(mine)
            if not mine or not columns <= mine:
                return WITHHELD_REASON
        return None

    def shown(self, view_sql: str | None, served: Served) -> Shown:
        """``view_sql`` as the reader is answered it (:class:`Shown`)."""
        if view_sql is None:
            return Shown(None, None)
        reason = self.withheld(view_sql, served)
        return Shown(None, reason) if reason is not None else Shown(view_sql, None)
