# Copyright (c) 2026 Kenneth Stott
# Canary: 5b8c2e1a-4f70-4d93-a2c6-0e9b7f1d3a58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Per-source input-version signal gathering for MV refresh (REQ-862).

At refresh time each source table is asked for the strongest point-in-time signal
it can offer, so the lineage trace records the actual data version consumed rather
than always degrading to the refresh wall-clock:

- Iceberg sources expose ``<table>$snapshots`` — the latest committed snapshot id is
  a precise, monotonic version (``iceberg_snapshot``).
- RDB sources declaring a ``watermark_column`` (REQ-260, discovered from
  ``provisa_admin.public.registered_tables``) yield ``MAX(<col>)`` (``watermark``).

Both are queried through the same the engine connection the refresh already uses (the
config DB is the ``provisa_admin`` catalog, the Iceberg store is its own catalog),
so gathering needs no extra plumbing. A source that is neither Iceberg nor watermarked
contributes nothing. A declared watermark that cannot be read raises: a watermark read that
silently gave nothing would degrade the input to no signal and rebuild it on every refresh.
A view input's watermark is read through its definition (``mv.view_read.answered_views``, by
way of ``EngineRuntime.engine_physical``), since a view has no engine address (REQ-135).
``resolve_input_version`` then picks the strongest signal, or the refresh epoch when there
are none.
"""

from __future__ import annotations

import logging

import sqlglot.expressions as exp

from provisa.core.models import DERIVED_SOURCE_ID
from provisa.federation.execution_auth import system_auth

from typing import TYPE_CHECKING

from provisa.lineage import InputVersion

if TYPE_CHECKING:
    from provisa.mv.models import TableIdentity

log = logging.getLogger(__name__)

# Registry of source-table watermark columns (REQ-260) lives in the config DB, which
# the engine exposes as the provisa_admin catalog.
_WATERMARK_LOOKUP_SQL = (
    "SELECT source_id, schema_name, table_name, watermark_column "
    "FROM provisa_admin.public.registered_tables "
    "WHERE watermark_column IS NOT NULL"
)


async def _watermark_columns(engine) -> dict[tuple[str, str, str], str]:
    """Map each registered table's identity ``(source_id, schema, table)`` to its watermark
    column, from the config registry. {} on failure.

    A read of the control plane's own registry through the engine's ``provisa_admin`` catalog,
    by design: it is not a source table, it has no replica, and it is not addressed (REQ-1912)."""
    try:
        rows = (
            await engine.execute_engine(
                engine.authored(_WATERMARK_LOOKUP_SQL),
                authorization=system_auth("view input signal"),
            )
        ).rows
        return {(row[0], row[1], row[2]): row[3] for row in rows if row[2] and row[3]}
    except Exception as exc:  # noqa: BLE001 — best-effort; missing registry is not fatal
        log.debug("watermark-column lookup unavailable: %s", exc)
        return {}


async def _iceberg_snapshot(engine, table: "TableIdentity") -> str | None:
    """Latest committed Iceberg snapshot id for ``table``, or None if not Iceberg.

    ``table`` is a registered table; the snapshot list is the SOURCE's own metadata table
    (``<table>$snapshots``), so it is read at the table's registered address on the engine, by
    design, never at a replica (a replica has no snapshots). A table served from its replica has
    no live attach to read it through and contributes no snapshot signal."""
    try:
        catalog, schema, name = await engine.registered_key(table)
        snapshots = exp.table_(name + "$snapshots", db=schema, catalog=catalog, quoted=True)
        latest = (
            exp.select(exp.column("snapshot_id"))
            .from_(snapshots)
            .order_by(exp.Ordered(this=exp.column("committed_at"), desc=True))
            .limit(1)
        )
        rows = (
            await engine.execute_engine(
                latest,
                authorization=system_auth("view input signal"),
            )
        ).rows
        row = rows[0] if rows else None
    except Exception as exc:  # noqa: BLE001 — non-Iceberg tables have no $snapshots
        log.debug("no iceberg snapshot for %s: %s", table.label, exc)
        return None
    return str(row[0]) if row and row[0] is not None else None


class WatermarkReadError(RuntimeError):
    """A declared watermark column (REQ-260) of an input could not be read."""


async def _table_watermark(engine, table: "TableIdentity", column: str) -> str | None:
    """``MAX(column)`` for ``table`` as an RDB watermark value; None when the table holds no
    value in it (``MAX`` over no rows is NULL).

    ``table`` is a registered table, read where the engine reads it (REQ-1912): the view
    built from it reads that same address, so this is the version of what the view will read.
    A view input is named by :meth:`EngineRuntime.read_table` under the derived catalog and
    answered by its definition in :meth:`EngineRuntime.engine_physical` (REQ-135). A read that
    fails raises :class:`WatermarkReadError` naming the table and column."""
    read = exp.select(exp.Max(this=exp.column(column, quoted=True))).from_(
        await engine.read_table(table)
    )
    physical = engine.engine_physical(read)
    try:
        rows = (
            await engine.execute_engine(physical, authorization=system_auth("view input signal"))
        ).rows
    except Exception as exc:
        raise WatermarkReadError(
            f"watermark {table.label}.{column} could not be read: {exc}"
        ) from exc
    row = rows[0] if rows else None
    return str(row[0]) if row and row[0] is not None else None


def input_token(signals: list[InputVersion], source_tables: list) -> str | None:
    """A stable per-MV change token from per-source signals, or None (REQ-881).

    Usable ONLY when EVERY source produced a signal (len == len(source_tables)); a partial
    signal set returns None so the caller degrades to TTL and never skips a rebuild on
    incomplete change information (REQ-855 None-degrades-to-TTL).
    """
    if not source_tables or len(signals) != len(source_tables):
        return None
    return ";".join(sorted(f"{s.kind}:{s.value}" for s in signals))


async def gather_input_signals(engine, source_tables: list["TableIdentity"]) -> list[InputVersion]:
    """Gather the strongest available input-version signal per source table (REQ-862).

    Prefers an Iceberg snapshot id; falls back to an RDB watermark when the source
    declares a watermark column. Sources offering neither contribute nothing. A declared
    watermark that cannot be read raises :class:`WatermarkReadError`. Pass the result to
    ``resolve_input_version``. Reads via the engine terminal.
    """
    watermarks = await _watermark_columns(engine)
    signals: list[InputVersion] = []
    for table in source_tables:
        # REQ-1328, REQ-135: a derived relation (a view, entity, fact or metric view) has no
        # engine address and no Iceberg snapshot list of its own -- its rows derive from its
        # definition -- so it offers no snapshot by design; only a declared watermark.
        if table.source_id != DERIVED_SOURCE_ID:
            snapshot = await _iceberg_snapshot(engine, table)
            if snapshot is not None:
                signals.append(InputVersion(snapshot, "iceberg_snapshot"))
                continue
        column = watermarks.get((table.source_id, table.schema_name, table.table_name))
        if column:
            value = await _table_watermark(engine, table, column)
            if value is not None:
                signals.append(InputVersion(value, "watermark"))
    return signals
