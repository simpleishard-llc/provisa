# Copyright (c) 2026 Kenneth Stott
# Canary: 4c10b01f-4173-4f03-8537-f0afba76df50
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Residency landing arguments (REQ-825 stage-4b, REQ-932): what one MATERIALIZED table lands
as -- its IR-typed columns, key, change signal, watermark and probe type -- resolved from config.
The whole-table build itself is ``replica_builds.build_replica`` (REQ-1915; a read asks for it through ``query_residency.ensure_resident``, REQ-1661) and the
event loop's source nodes (boot-create and refresh), both through the engine's landing address and
store write face.
"""

from __future__ import annotations


from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from provisa.core.change_signal import resolve_effective

if TYPE_CHECKING:
    from provisa.core.models import Source, Table


@dataclass(frozen=True)
class LandingArgs:  # REQ-932
    """The replication arguments resolved from a (source, table) config."""

    columns: list[tuple[str, str]]
    change_signal: str
    watermark_column: str | None
    pk_columns: list[str]
    probe_type: str = (
        "none"  # REQ-982: resolved input-probe method (drives the injected event shape)
    )
    # REQ-2062: the table's landing filter, a predicate its replica's rows pass; None = all rows.
    landing_filter: str | None = None


#: Engines whose replica of a table with an embedding column holds it as an indexed vector
#: (REQ-424): each reads replicas from a store whose own SQL searches the index.
EMBEDDING_INDEX_PLATFORMS = frozenset({"duckdb", "postgres"})


def data_columns(table: Table) -> list[Any]:
    """The columns of ``table`` its replica holds. Native-filter columns (REST/GraphQL query/path
    params) are synthetic query-arg inputs, never part of the landed replica: they carry no
    data_type."""
    return [c for c in table.columns if getattr(c, "native_filter_type", None) is None]


def landed_type(
    data_type: str, platform: str | None, *, native_type: str | None, embedding: bool
) -> str:
    """The IR type a data column of the resolved type ``data_type`` lands with on ``platform``: the
    one answer for the build, which records it, and for convergence and the reads, which compare
    the record with the model (a type two of them named differently would be rebuilt for ever).
    REQ-2171/REQ-2337: landing is total -- every column lands, a subtyped one in its own form
    or, where its reader has none, as its text (``ir_types.landing_form``)."""
    from provisa.core.ir_types import landing_type

    if embedding:
        # REQ-424: an embedding column lands as a vector where the engine indexes its replica.
        # Elsewhere it lands as it did before REQ-1965 (text, the lowering casting it to the
        # engine's array): never as JSON, which REQ-1965 is for the rest.
        return "vector" if platform in EMBEDDING_INDEX_PLATFORMS else "text"
    return landing_type(data_type, platform, native_type)


def _landed(column: Any, platform: str | None) -> str:
    """:func:`landed_type` of a registered column as the model holds it."""
    return landed_type(
        column.data_type,
        platform,
        native_type=getattr(column, "native_type", None),
        embedding=column.embedding,
    )


def declared_columns(table: Table, platform: str | None) -> list[tuple[str, str]] | None:
    """The columns a build of ``table``'s replica would land and record now, as
    :func:`resolve_landing_args` gives them; None while a column's type is not resolved, when no
    build of it can be made."""
    columns = data_columns(table)
    if any(c.data_type is None for c in columns):
        return None
    return [(c.name, _landed(c, platform)) for c in columns]


def resolve_landing_args(
    source: Source, table: Table, *, platform: str | None = None
) -> LandingArgs:
    """Resolve the landing arguments for one MATERIALIZED table (REQ-932/846).

    change_signal: table override → the signal implied by live.strategy → source default (``resolve_effective``).
    watermark_column: the table's, else its live config. pk_columns: the user-designated
    primary key columns. columns: (name, IR data_type) — each column's stored native (engine-
    normalized) type is translated to a canonical IR name via ``to_ir(native, platform)`` so the
    landed table's DDL is engine-independent (the store write face maps IR → SQLAlchemy). ``platform``
    is the federation engine's dialect (its stored types are engine-normalized, e.g. Trino
    ``varbinary``/``row(...)`` that the generic aliases don't cover). A column with no resolved type
    is an error (introspection fills it at startup). REQ-2171: a type that fits no IR type lands
    as text."""
    live = table.live
    sig = resolve_effective(
        table.change_signal,
        source.change_signal,
        live.strategy if live is not None else None,
    )
    watermark = table.watermark_column or (live.watermark_column if live is not None else None)
    data_cols = data_columns(table)
    pk_columns = [c.name for c in data_cols if c.is_primary_key]
    # REQ-1908: an epoch-stored temporal column is translated only on live reads (the compiler's
    # physical rewrite). Landing would copy the stored numbers into a temporal-typed replica column
    # with no conversion, so the land is refused here — every landing path resolves through this
    # function — naming the column, rather than failing on a type mismatch or landing raw numbers.
    epoch_stored = [c.name for c in data_cols if getattr(c, "epoch_unit", None)]
    if epoch_stored:
        raise ValueError(
            f"cannot land {table.schema_name}.{table.table_name}: column(s) {epoch_stored} are "
            "epoch-stored temporals (epoch_unit), which are supported on live reads only — this "
            "engine would land the table"
        )
    columns: list[tuple[str, str]] = []
    for c in data_cols:
        if c.data_type is None:
            raise ValueError(
                f"cannot land {table.schema_name}.{table.table_name}: column {c.name!r} has no "
                f"resolved data_type (startup introspection must fill it before materialization)"
            )
        columns.append((c.name, _landed(c, platform)))
    # REQ-982: resolve the effective probe_type (validated against the source's capability class;
    # ttl forces none; unset under a probing cadence defaults per class).
    from provisa.events.probes import resolve_probe_type

    source_type = source.type.value if hasattr(source.type, "value") else str(source.type)
    probe_type = resolve_probe_type(
        getattr(table, "probe_type", None),
        source_type=source_type,
        change_signal=sig,
        has_watermark=watermark is not None,
    )
    return LandingArgs(columns, sig, watermark, pk_columns, probe_type, table.landing_filter)
