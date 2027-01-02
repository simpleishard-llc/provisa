# Copyright (c) 2026 Kenneth Stott
# Canary: 5f0c7b1e-8a64-4d2b-9c3f-e17a60d4b925
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A table that does not exist for a role is a name no table has (REQ-2153).

Governance resolves every registered table, since a view's SQL and a row rule read tables their
reader may not, so a statement naming one of another domain was refused for its columns where one
naming nothing was refused for its name: the refusal told that the table exists. Such a name is
marked here in the statement the role wrote, before any rule reads it. No table, view or rule has
the marked name, so every later stage answers as it does a name nobody registered, and the mark is
taken off what the refusal says (``view_expand.without_marks``). The audit still records the table
(:func:`hidden_table`).

A mark stays in the pipeline: a command in the statement is given its arguments without them, and
governs a query among them itself. A metric is read by its own name whatever table has it too
(``metric_expand``), as no metric is a table.
"""

# Requirements: REQ-039, REQ-2153, REQ-1386

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import sqlglot.expressions as exp

from provisa.compiler.view_expand import VIEW_MARK
from provisa.core.domain_policy import trusted_mark

if TYPE_CHECKING:
    from provisa.compiler.stage2 import GovernanceContext

_HIDDEN = trusted_mark("provisa_hidden_table")  # REQ-039: keyed, as every trusted mark is


def hidden_table(table: exp.Table) -> int | None:
    """The registered table ``table`` was written to name, where the role is not told of it."""
    return table.meta.get(_HIDDEN)


def hides_untold(tree: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether :func:`hide_untold` marked a name of ``tree``."""
    return any(hidden_table(table) is not None for table in tree.find_all(exp.Table))


def hide_untold(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    governance: Callable[[], GovernanceContext],
    database: str,
) -> None:
    """Mark, in place, the schema of each relation of ``tree`` naming a table untold to the role
    (``GovernanceContext.untold``), and of each column qualified by that schema. ``governance``
    gives the role's governance, asked only where ``tree`` holds a name it may hide: a physical
    name is refused before the role's governance is built (REQ-1386). ``database``: the served
    database's name, which a reference may be qualified by.

    The schema and not the name: a column is qualified by its relation's bare name, which still
    names it. Only a qualified name reaches such a table: a bare one names a served table."""
    from provisa.compiler.name_binding import travels
    from provisa.compiler.naming import registered_name

    named = [t for t in tree.find_all(exp.Table) if t.db and t.catalog in ("", database)]
    if not named:
        return
    rights = governance()
    if not rights.untold:
        return
    marked: set[tuple[str, str]] = set()
    for table in named:
        # A table read at a time is written as a call, whose name is the table's (REQ-1163).
        name = table.this.name if travels(table) else table.name
        table_id = registered_name(f"{table.db}.{name}", rights.table_map)
        if table_id not in rights.untold:
            continue
        marked.add((table.db.lower(), name.lower()))
        _mark(table.args["db"])
        table.meta[_HIDDEN] = table_id
    for column in tree.find_all(exp.Column) if marked else ():
        if (column.db.lower(), column.table.lower()) in marked:
            _mark(column.args["db"])


def _mark(schema: exp.Identifier) -> None:
    schema.set("this", f"{schema.this}{VIEW_MARK}")
