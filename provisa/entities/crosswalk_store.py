# Copyright (c) 2026 Kenneth Stott
# Canary: 9cc56681-a583-4947-a582-68017f0cfa84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.


"""REQ-2281 (amended 2026-12-24, ONE CANONICAL MDM TABLE, AND EVERY EXTERNAL MDM IS MAPPED INTO IT):
the tables and views marked as MDM mappings (``registered_tables.mdm_mapping``), the mark's check
and what a build reads of them (:mod:`provisa.entities.crosswalk`).

The mark is one setting of a table or view, set on the Tables page, in ``config.yaml``
(``mdm_mapping: true``) or by an agent, and every one of those saves makes the one check here
(:func:`check_mapping`): a marked table serves each column of the canonical MDM crosswalk table.
An entity is not told of it: every entity in service reads the rows that name it."""

# Requirements: REQ-2281

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlglot import exp
from sqlglot.errors import ParseError

from provisa.compiler.naming import apply_sql_name, table_sql_address
from provisa.core.schema_org import registered_tables, table_columns
from provisa.entities.crosswalk import COLUMNS, Crosswalk, MappedTable
from provisa.entities.model import EntityRefused

if TYPE_CHECKING:
    from provisa.core.database import Connection

__all__ = [
    "CrosswalkTable",
    "Marked",
    "check_mapping",
    "crosswalks_of",
    "is_text",
    "kind_of",
    "mapped_tables",
    "marked_tables",
]


def _built(data_type: str | None) -> exp.DataType | None:
    if data_type is None:
        return None
    try:
        return exp.DataType.build(data_type, dialect="postgres")
    except ParseError:  # a type name no dialect parses is of no kind known here
        return None


def is_text(data_type: str | None) -> bool:
    """Whether ``data_type`` is a text type."""
    built = _built(data_type)
    return built is not None and built.is_type(*exp.DataType.TEXT_TYPES)


def kind_of(data_type: str | None) -> str:
    """How a key value is compared with a column of ``data_type`` (``crosswalk.KINDS``): a type
    with no comparison of its own is compared as its text."""
    built = _built(data_type)
    if built is None:
        return "text"
    if built.is_type(*exp.DataType.INTEGER_TYPES):
        return "integer"
    if built.is_type(*exp.DataType.REAL_TYPES):
        return "number"
    if built.is_type(exp.DType.BOOLEAN):
        return "boolean"
    if built.is_type(exp.DType.UUID):
        return "uuid"
    if built.is_type(exp.DType.TIMESTAMP, exp.DType.TIMESTAMPTZ, exp.DType.DATETIME):
        return "timestamp"
    return "text"


def check_mapping(label: str, columns: Iterable[tuple[str, str | None, bool]]) -> tuple[str, ...]:
    """The registered name of each column of the canonical MDM crosswalk table, in
    ``crosswalk.COLUMNS``' order, of a table marked as an MDM mapping. ``label`` names the table;
    each of ``columns`` is a column's registered name, its alias and whether it is a parameter.
    Refused by name: a table without one of the columns, naming those missing, and one that needs
    a parameter, which no build can read whole."""
    listed = list(columns)
    parameters = [alias or name for name, alias, parameter in listed if parameter]
    if parameters:
        raise EntityRefused(
            f"{label} cannot be an MDM mapping: it needs {', '.join(parameters)} given to be read",
            "entity.mdm_mapping_parameterized",
            table=label,
            parameters=", ".join(parameters),
        )
    served = {alias or apply_sql_name(name): name for name, alias, _ in listed}
    missing = [c for c in COLUMNS if c not in served]
    if missing:
        raise EntityRefused(
            f"{label} cannot be an MDM mapping: it has no column {', '.join(missing)}. The "
            f"canonical MDM crosswalk table has the columns {', '.join(COLUMNS)}",
            "entity.mdm_mapping_missing_column",
            table=label,
            missing=", ".join(missing),
            columns=", ".join(COLUMNS),
        )
    return tuple(served[c] for c in COLUMNS)


@dataclass(frozen=True)
class Marked:
    """A table marked as an MDM mapping, in service: its registration and the registered name of
    each canonical column, in ``crosswalk.COLUMNS``' order."""

    table_id: int
    source_id: str
    schema_name: str
    table_name: str
    domain_id: str
    columns: tuple[str, ...]


async def _columns(conn: "Connection", ids: Iterable[int]) -> dict[int, list[Any]]:
    c = table_columns.c
    out: dict[int, list[Any]] = {i: [] for i in ids}
    rows = await conn.execute_core(
        select(c.table_id, c.column_name, c.alias, c.data_type, c.native_filter_type)
        .where(c.table_id.in_(sorted(out)), c.retired.is_(False))
        .order_by(c.table_id, c.column_name)
    )
    for r in rows.fetchall():
        out[r.table_id].append(r)
    return out


async def marked_tables(conn: "Connection") -> list[Marked]:
    """Every table marked as an MDM mapping and not retired. Refused by name, so no build goes on
    without one unsaid: one that is withdrawn, or no longer has the canonical shape
    (:func:`check_mapping`)."""
    t = registered_tables.c
    rows = (
        await conn.execute_core(
            select(
                t.id, t.source_id, t.schema_name, t.table_name, t.alias, t.domain_id, t.withdrawn
            )
            .where(t.mdm_mapping.is_(True), t.retired.is_(False))
            .order_by(t.domain_id, t.table_name, t.id)
        )
    ).fetchall()
    held = await _columns(conn, [r.id for r in rows])
    out: list[Marked] = []
    for r in rows:
        label = f"{r.domain_id}.{r.alias or r.table_name}"
        if r.withdrawn:
            raise EntityRefused(
                f"{label} is marked as an MDM mapping and is withdrawn, so no build can read it; "
                "take the mark off",
                "entity.mdm_mapping_withdrawn",
                table=label,
            )
        columns = check_mapping(
            label,
            [(c.column_name, c.alias, c.native_filter_type is not None) for c in held[r.id]],
        )
        out.append(Marked(r.id, r.source_id, r.schema_name, r.table_name, r.domain_id, columns))
    return out


@dataclass(frozen=True)
class CrosswalkTable:
    """A table a crosswalk's observations in one domain (``domain_id``) are read from: the
    crosswalk table, in its own domain and in each it names rows of, and each table feeding the
    entity, in the crosswalk table's domain, whose refusals say which keys it does not hold. A
    change to it rebuilds that domain's observations."""

    table_id: int
    source_id: str
    schema_name: str
    table_name: str
    domain_id: str


async def mapped_tables(
    conn: "Connection", sources: Iterable[dict], table_node: Callable[[dict], Awaitable[exp.Table]]
) -> dict[int, MappedTable]:
    """Each table of ``sources`` (rows of ``groundings.entity_sources``), by id, as a crosswalk
    row may name it: by the names SQL serves it and its columns by."""
    from provisa.core.repositories.table import naming_rules

    by_id = {s["table_id"]: s for s in sources}
    if not by_id:
        return {}
    rules = await naming_rules(conn)
    held = await _columns(conn, by_id)
    t = registered_tables.c
    rows = await conn.execute_core(
        select(t.id, t.alias, t.gql_naming_convention).where(t.id.in_(sorted(by_id)))
    )
    out: dict[int, MappedTable] = {}
    for r in rows.fetchall():
        s = by_id[r.id]
        out[r.id] = MappedTable(
            source_id=s["source_id"],
            name=table_sql_address(s["table_name"], r.alias, rules, r.gql_naming_convention),
            domain_id=s["domain_id"],
            table_name=s["table_name"],
            table_ref=await table_node(s),
            key_columns=tuple(s["key_columns"]),
            columns=tuple(
                (c.alias or apply_sql_name(c.column_name), c.column_name, kind_of(c.data_type))
                for c in held[r.id]
            ),
        )
    return out


async def crosswalks_of(
    marked: Iterable[Marked],
    sources: Iterable[dict],
    mapped: dict[int, MappedTable],
    table_node: Callable[[dict], Awaitable[exp.Table]],
    entities: tuple[str, ...] | None,
) -> tuple[tuple[Crosswalk, ...], tuple[CrosswalkTable, ...]]:
    """The ``marked`` tables as the build of the entity fed by ``sources`` reads them (``mapped``:
    :func:`mapped_tables` of every source), and the tables each domain's observations are read
    from. A table built from the entities themselves is never one of its sources, so a crosswalk
    row never names one. ``entities``: every entity in service where this build lists the rows
    naming none of them (``Crosswalk.entities``), else None."""
    mine = {s["table_id"]: s for s in sources}
    tables = tuple(mapped[i] for i in sorted(mine))
    walks: list[Crosswalk] = []
    fed: dict[CrosswalkTable, None] = {}
    for m in marked:
        walk = Crosswalk(
            domain_id=m.domain_id,
            table_name=m.table_name,
            table_ref=await table_node(
                {
                    "source_id": m.source_id,
                    "schema_name": m.schema_name,
                    "table_name": m.table_name,
                }
            ),
            columns=m.columns,
            tables=tables,
            entities=entities,
        )
        walks.append(walk)
        for domain in sorted(walk.domains):
            fed[CrosswalkTable(m.table_id, m.source_id, m.schema_name, m.table_name, domain)] = None
        for table_id, s in sorted(mine.items()):
            fed[
                CrosswalkTable(
                    table_id, s["source_id"], s["schema_name"], s["table_name"], m.domain_id
                )
            ] = None
    return tuple(walks), tuple(fed)
