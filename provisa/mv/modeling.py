# Copyright (c) 2026 Kenneth Stott
# Canary: 6a305cc3-59af-4fa6-b3f6-9d2e29a396b9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Declarative `entity` / `fact` sugar that LOWERS to MV primitives (REQ-1164).

Star schemas and Data Vaults are compositions of a tiny primitive set. Rather than a monolithic
"build me a star schema" macro, Provisa offers the two primitives both patterns are built from and
lowers them to the existing materialized-view / bitemporal / relationship machinery:

- ``Entity`` — a keyed, deduplicated, optionally-historized projection of a source. Lowers to a
  materialized view; when history is requested (history="scd2" or "snapshot") it declares the
  entity key as its business key with its valid-time and recorded-time columns (REQ-2109), and so
  keeps every version (REQ-1162). Serves a star DIMENSION
  (SCD1/SCD2) and a Data Vault HUB + SATELLITE.
- ``Fact`` — a join to entity keys, reduced to a declared grain, with aggregated measures. Lowers to
  a materialized view (grain + dimension FK columns + aggregated measures, GROUP BY grain+FKs) plus
  registered relationships to the entities. Serves a star FACT and a Data Vault LINK.

The lowering is PURE: a spec becomes exactly the registration a user would otherwise hand-write, so
the model GENERATES the star/vault while staying methodology-neutral — grain, conformance, and SCD
choice remain the modeler's. The generated definitions are IR, so the warehouse retargets across
engines without remodeling.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlglot import exp

from provisa.compiler.naming import suggest_metric_name

HISTORY_NONE = "none"
HISTORY_SCD2 = "scd2"
HISTORY_SNAPSHOT = "snapshot"
_HISTORY = frozenset({HISTORY_NONE, HISTORY_SCD2, HISTORY_SNAPSHOT})
_AGGS = frozenset({"sum", "avg", "min", "max", "count"})


_AGG_NODES: dict[str, type[exp.AggFunc]] = {
    "sum": exp.Sum,
    "avg": exp.Avg,
    "min": exp.Min,
    "max": exp.Max,
    "count": exp.Count,
}


def _col(ident: str) -> exp.Column:
    return exp.column(exp.to_identifier(ident, quoted=True))


def _dedup(seq) -> list[str]:
    """Order-preserving de-duplication."""
    return list(dict.fromkeys(seq))


@dataclass(frozen=True)
class Entity:
    """A dimension / hub+satellite: a keyed projection of ``source``, optionally historized."""

    name: str
    source: str  # source relation the projection reads from
    key: tuple[str, ...]
    attributes: tuple[str, ...] = ()
    history: str = HISTORY_NONE
    # REQ-2109: a historized entity's valid-time and recorded-time columns, declared with its key.
    valid_time: str | None = None
    recorded_time: str | None = None

    def __post_init__(self) -> None:
        if not self.key:
            raise ValueError(f"entity {self.name!r} must declare an entity key")

        if self.history not in _HISTORY:
            raise ValueError(
                f"entity {self.name!r} history {self.history!r} must be one of {sorted(_HISTORY)}"
            )
        if self.history != HISTORY_NONE:
            missing = [
                name
                for name, col in (
                    ("valid_time", self.valid_time),
                    ("recorded_time", self.recorded_time),
                )
                if not col
            ]
            if missing:
                raise ValueError(
                    f"entity {self.name!r}: a historized entity declares valid_time and "
                    f"recorded_time; missing {', '.join(missing)}"
                )


@dataclass(frozen=True)
class Measure:
    column: str
    agg: str = "sum"

    def __post_init__(self) -> None:
        if self.agg not in _AGGS:
            raise ValueError(
                f"measure {self.column!r} agg {self.agg!r} must be one of {sorted(_AGGS)}"
            )


@dataclass(frozen=True)
class DimRef:
    """A fact's reference to a dimension entity via a foreign-key column on the fact source."""

    entity: str  # the referenced Entity's name
    via: str  # the FK column on the fact source


@dataclass(frozen=True)
class Fact:
    """A star fact / DV link: join to entity keys, reduce to ``grain``, aggregate ``measures``."""

    name: str
    source: str
    grain: tuple[str, ...]
    measures: tuple[Measure, ...] = ()
    dimensions: tuple[DimRef, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not self.grain:
            raise ValueError(f"fact {self.name!r} must declare a grain")


def entity_registration(e: Entity) -> dict:
    """Lower an entity to a table-registration dict (the same shape a hand-written view would use)."""
    times = [c for c in (e.valid_time, e.recorded_time) if c]
    cols = _dedup([*e.key, *e.attributes, *times])
    view_sql = exp.select(*(_col(c) for c in cols)).from_(_qualify(e.source)).sql("postgres")
    reg: dict = {
        "table_name": e.name,
        "view_sql": view_sql,
        "materialize": True,
        "columns": cols,
        # REQ-1320: retain the modeling role — metadata alongside the lowering; never
        # changes the generated view_sql/columns.
        "modeling_role": "dimension",
    }
    if e.history != HISTORY_NONE:
        # Historized entity → a bitemporal MV keyed on the entity key (REQ-1162, REQ-2109).
        reg["business_key"] = list(e.key)
        reg["valid_time"] = e.valid_time
        reg["recorded_time"] = e.recorded_time
        reg["modeling_history"] = e.history  # REQ-1320: scd2 | snapshot
    return reg


def fact_registration(f: Fact) -> dict:
    """Lower a fact to a table-registration dict plus relationships to its dimension entities."""
    dim_cols = [d.via for d in f.dimensions]
    group_cols = _dedup([*f.grain, *dim_cols])
    measures = [
        exp.alias_(_AGG_NODES[m.agg](this=_col(m.column)), exp.to_identifier(m.column, quoted=True))
        for m in f.measures
    ]
    select = exp.select(*(_col(c) for c in group_cols), *measures).from_(_qualify(f.source))
    if f.measures:  # aggregate to the grain; a measureless fact is a pure key-set (DV link)
        select = select.group_by(*(_col(c) for c in group_cols))
    view_sql = select.sql("postgres")
    return {
        "table_name": f.name,
        "view_sql": view_sql,
        "materialize": True,
        "columns": _dedup([*group_cols, *(m.column for m in f.measures)]),
        # Each dimension FK is a registered relationship to the entity — the only legal join path.
        "relationships": [{"source_column": d.via, "target_table": d.entity} for d in f.dimensions],
        # REQ-1320: retain the modeling role — metadata alongside the lowering; never
        # changes the generated view_sql/columns.
        "modeling_role": "fact",
        # REQ-1320: each measure auto-registers as a governed metric (semantic ref =
        # the fact's registered table name).
        "metrics": [
            {
                # REQ-2361, REQ-194: the metric name the naming authority suggests.
                "name": suggest_metric_name(f.name, m.column, m.agg),
                "expression": f"{m.agg.upper()}({f.name}.{m.column})",
                "datatype": None,
                "from_fact": f.name,
            }
            for m in f.measures
        ],
    }


def _qualify(source: str) -> exp.Table:
    """A possibly-dotted source relation as a table node, each part quoted: ``schema.table`` is
    ``"schema"."table"``. An already-quoted ref keeps its parts as written."""
    if '"' in source:
        return exp.to_table(source, dialect="postgres")
    *qualifiers, name = source.split(".")
    parts = [exp.to_identifier(p, quoted=True) for p in qualifiers]
    return exp.Table(
        this=exp.to_identifier(name, quoted=True),
        db=parts[-1] if parts else None,
        catalog=parts[-2] if len(parts) > 1 else None,
    )
