# Copyright (c) 2026 Kenneth Stott
# Canary: 1321a676-513a-43bb-b17e-528ad66ea902
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Whether a materialized view's copy holds what a statement reads exactly (REQ-826: a view that
stands in for a statement follows the same exactness rule as a replica).

A replica answers every read of its table, so one column the engine does not hold exactly keeps
the whole table live (``federation.replica_hot``). A view is chosen for one statement at a time
(``mv.view_reinject``), so it is judged by the columns that statement reads: it stands in for one
that reads none of those, and any other is answered by the tables themselves. A float column is
judged by its values, as a replica's is: the view's stored rows are asked once for each refresh."""

# Requirements: REQ-826, REQ-849, REQ-882

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from provisa.compiler.sql_types import CompilationContext
    from provisa.mv.view_reinject import Reinjected

Relation = tuple[str, str, str]  # (catalog, schema, table), lowercased


@dataclass(frozen=True)
class ColumnsHeld:
    """How the engine holds a registered table's columns, by name, lowercased: ``inexact``, those
    whose type it does not hold exactly, and ``floats``, those that are exact unless a value is
    NaN or an infinity."""

    inexact: frozenset[str] = frozenset()
    floats: frozenset[str] = frozenset()


def held_on(state: Any, ctx: CompilationContext) -> Callable[[Relation], ColumnsHeld | None]:
    """How the bound engine holds the columns of a table a lowered statement names, by the one
    rule a replica is judged by (``cache.values_cte.inexact_columns``). None for a relation that is
    no registered table of ``ctx``: nothing says what its columns are, so no view stands in."""
    from provisa.cache.values_cte import inexact_columns, value_judged_columns

    def held(relation: Relation) -> ColumnsHeld | None:
        ids = {
            m.table_id
            for m in ctx.tables.values()
            if (m.catalog_name.lower(), m.schema_name.lower(), m.table_name.lower()) == relation
        }
        registered = next((t for t in state.tables if t["id"] in ids), None)
        if registered is None:
            return None
        columns, dialect = registered["columns"], state.federation_engine.dialect
        return ColumnsHeld(
            frozenset(c.lower() for c in inexact_columns(columns, [], dialect)),
            frozenset(c.lower() for c in value_judged_columns(columns, dialect)),
        )

    return held


async def holds_special(hit: Reinjected, state: Any) -> bool:
    """Whether a float column of the view ``hit`` reads holds NaN or an infinity in the rows its
    last refresh stored. Read from the store once per column and refresh, and kept on the view."""
    import sqlglot.expressions as exp

    from provisa.federation.execution_auth import run_as_system
    from provisa.federation.replica_hot import special_value

    if not hit.floats:
        return False
    mv = hit.mv
    refreshed = mv.last_refresh_at
    kept = mv.special_floats
    known = dict(kept[1]) if kept is not None and kept[0] == refreshed else {}
    asked = sorted(hit.floats - known.keys())
    if asked:
        counted = exp.select(*(exp.Count(this=special_value(name)) for name in asked))
        result = await run_as_system(
            state.federation_engine, counted.from_(mv.stored_table()), "view float check"
        )
        known.update({n: bool(c) for n, c in zip(asked, result.rows[0], strict=True)})
        mv.special_floats = (refreshed, known)
    return any(known[name] for name in hit.floats)
