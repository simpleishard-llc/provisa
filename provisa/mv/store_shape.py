# Copyright (c) 2026 Kenneth Stott
# Canary: 0b670fb8-680b-4fe7-b1ff-96b3e934b363
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The shape of a materialized view's store table (REQ-970): its key and its typed output
columns, read the same way by the event loop's reconcile and by a refresh's first build, so the two
never disagree about the table -- a disagreement drops the built rows."""

# Requirements: REQ-826, REQ-970

from __future__ import annotations

from typing import Any

import sqlglot.expressions as exp

from provisa.mv.store_sql import beneath_head


def shape_probe(select: exp.Expr, alias: str = "_shape") -> exp.Expr:
    """A zero-row read of the physical statement ``select``: its columns alone. A geometric
    form's routines are kept ahead of the read (REQ-2171, ``store_sql.beneath_head``).

    The condition no row meets keeps PostgreSQL from opening the source: given the limit alone,
    postgres_fdw sends it on as ``LIMIT 0::bigint``, which the file adapter's server does not
    parse (REQ-788)."""
    return beneath_head(
        select,
        lambda s: (
            exp.select(exp.Star())
            .from_(exp.Subquery(this=s, alias=exp.TableAlias(this=exp.to_identifier(alias))))
            .where(exp.false())
            .limit(0)
        ),
    )


def view_key(mv: Any) -> list[str]:
    """The view's store-table key: the operator-declared ``primary_key``, else inferred from an
    unambiguous GROUP BY; ``[]`` when neither."""
    from provisa.events.lineage import infer_pk

    declared = list(getattr(mv, "primary_key", []) or [])
    if declared:
        return declared
    return infer_pk(mv.sql) if getattr(mv, "sql", None) else []


async def output_columns(
    engine: Any, select: exp.Expr, *, reason: str
) -> list[tuple[str, str]] | None:
    """The typed output columns of the physical statement ``select`` (name, landing type), read by a
    zero-row probe through the engine, the system's own work for ``reason`` (REQ-2302); None when
    the engine returns no column types. A decimal keeps the size the engine gives it, as a replica's
    does (REQ-826)."""
    from provisa.core.ir_types import landing_type
    from provisa.federation.execution_auth import run_as_system

    probe = await run_as_system(
        engine,
        # Its columns alone: never its rows, a column transform's among them.
        shape_probe(select, "_mv_probe"),
        reason,
    )
    if probe.column_types is None:
        return None
    dialect = engine.engine.dialect
    return [(n, landing_type(t, dialect)) for n, t in zip(probe.column_names, probe.column_types)]
