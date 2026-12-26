# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 7d3aa274-0d86-4936-8f2e-1f3947b72179
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-12, A DATABASE'S PROSE COLUMNS ARE TICKED AT REGISTRATION): the one
read of a table being registered that its prose is found from.

The table is in no role's schema yet, so it is read as registration reads its columns and keys:
from its source, as the system, for a caller who may register tables. One statement for the whole
table takes every column asked for from its first rows in whatever order the source gives them,
each text cut short at the source. What is read is judged and dropped: no value leaves here for a
client, a log or the store.

The read goes, first that can:

1. to the source's own driver;
2. through an attach of the source by the bound DuckDB engine, for a file or a source no driver
   reads (the attach registration lists its columns through);
3. through the catalog of a federating engine;
4. off the cursor of the source's own reader (a document store, a topic), closed after the rows.

A source none of them reads is not sampled: :func:`read_sample` answers None.

ESTIMATE (amended 2026-12-12): the texts a table's columns would have embedded are counted by one
statement of the same reads (:func:`count_texts`), bounded at :data:`COUNT_BOUND` rows; a table
with more is sized by its source's own statistic (:func:`row_statistic`), since counting it would
itself be slow. A reader that only lands a whole table, a cursor's, counts nothing.
"""

# Requirements: REQ-2282

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from contextlib import aclosing
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa.core.models import Column, Table
from provisa.entities.prose import SAMPLE_CHARS, SAMPLE_ROWS, SampledColumn
from provisa.security.masking import is_text_type
from provisa.security.sandbox_egress import pinned_source

if TYPE_CHECKING:
    from provisa.executor.pool import SourceHandles

Sample = dict[str, list[object]]


#: The source kinds whose listing names a text type without the length it declares, each with the
#: catalog read that states it: the column and its length in characters, for a schema and a table.
_INFO_SCHEMA_LENGTHS = (
    "SELECT column_name, character_maximum_length FROM information_schema.columns "
    "WHERE table_schema = $1 AND table_name = $2 AND character_maximum_length > 0"
)
#: Spelled in upper case, as their listing spells it: a Fabric warehouse's collation is case
#: sensitive.
_INFO_SCHEMA_LENGTHS_UPPER = (
    "SELECT COLUMN_NAME, CHARACTER_MAXIMUM_LENGTH FROM INFORMATION_SCHEMA.COLUMNS "
    "WHERE TABLE_SCHEMA = $1 AND TABLE_NAME = $2 AND CHARACTER_MAXIMUM_LENGTH > 0"
)
_LENGTHS: dict[str, str] = {
    # A type that declares no length (SQL Server's and Fabric's MAX) is -1; Snowflake's TEXT states
    # its largest, 16,777,216.
    **{
        kind: _INFO_SCHEMA_LENGTHS
        for kind in ("mysql", "mariadb", "tidb", "singlestore", "sqlserver", "snowflake")
    },
    **{kind: _INFO_SCHEMA_LENGTHS_UPPER for kind in ("fabric", "synapse")},
    # CHAR_LENGTH is 0 for a type that declares none (a CLOB).
    "oracle": (
        "SELECT column_name, char_length FROM all_tab_columns "
        "WHERE owner = $1 AND table_name = $2 AND char_length > 0"
    ),
    # LENGTH is stated for every type (a number's precision): only a character type's is a length.
    # A CLOB or NCLOB declares none.
    "saphana": (
        "SELECT COLUMN_NAME, LENGTH FROM SYS.TABLE_COLUMNS "
        "WHERE SCHEMA_NAME = $1 AND TABLE_NAME = $2 "
        "AND DATA_TYPE_NAME IN ('VARCHAR', 'NVARCHAR', 'CHAR', 'NCHAR', 'ALPHANUM', 'SHORTTEXT')"
    ),
}


#: REQ-2282 (ESTIMATE): the most rows an estimate counts itself. A table with more is sized by its
#: source's own statistic: counting it would itself be slow.
COUNT_BOUND = 100_000

#: Each source kind's own estimate of a table's rows, from its catalog, for a schema and a table.
#: None, or below zero (a PostgreSQL table never analyzed), states none.
_ROW_STATISTICS: dict[str, str] = {
    **{
        kind: (
            "SELECT c.reltuples FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n "
            "ON n.oid = c.relnamespace WHERE n.nspname = $1 AND c.relname = $2"
        )
        for kind in ("postgresql", "yugabytedb")
    },
    **{
        kind: (
            "SELECT table_rows FROM information_schema.tables "
            "WHERE table_schema = $1 AND table_name = $2"
        )
        for kind in ("mysql", "mariadb", "tidb", "singlestore")
    },
    "sqlserver": (
        "SELECT SUM(p.rows) FROM sys.partitions p JOIN sys.tables t ON t.object_id = p.object_id "
        "JOIN sys.schemas s ON s.schema_id = t.schema_id "
        "WHERE s.name = $1 AND t.name = $2 AND p.index_id IN (0, 1)"
    ),
    "oracle": "SELECT num_rows FROM all_tables WHERE owner = $1 AND table_name = $2",
    "snowflake": (
        "SELECT row_count FROM information_schema.tables "
        "WHERE table_schema = $1 AND table_name = $2"
    ),
    "duckdb": (
        "SELECT estimated_size FROM duckdb_tables() WHERE schema_name = $1 AND table_name = $2"
    ),
}


async def catalog_lengths(
    pools: SourceHandles, source_type: str, source_id: str, schema_name: str, table_name: str
) -> dict[str, int]:
    """The declared length of each text column, where the source's listing leaves it out of the
    type (:data:`_LENGTHS`); empty for a source whose listing carries it, or with no driver."""
    read = _LENGTHS.get(source_type)
    if read is None or not pools.has(source_id):
        return {}
    from provisa.transpiler.catalog_read import catalog_read

    result = await pools.execute(
        source_id, catalog_read(pools, source_id, read, (schema_name, table_name))
    )
    return {row[0]: int(row[1]) for row in result.rows}


def statement(
    columns: Sequence[SampledColumn],
) -> Callable[[exp.Table], exp.Select]:
    """The one read, of the relation it is given: the first rows of ``columns``, each text cut."""

    def _item(column: SampledColumn) -> exp.Expr:
        value: exp.Expr = exp.column(column.name, quoted=True)
        if is_text_type(column.data_type):
            value = exp.Substring(
                this=value, start=exp.Literal.number(1), length=exp.Literal.number(SAMPLE_CHARS)
            )
        return exp.alias_(value, column.name, quoted=True)

    def _read(relation: exp.Table) -> exp.Select:
        return exp.select(*(_item(c) for c in columns)).from_(relation).limit(SAMPLE_ROWS)

    return _read


def _by_column(columns: Sequence[SampledColumn], rows: Sequence[Sequence[object]]) -> Sample:
    """``rows`` (in the statement's column order) as each column's values."""
    return {c.name: [row[i] for row in rows] for i, c in enumerate(columns)}


def _driven(pools: "SourceHandles", source_id: str) -> bool:
    """Whether the source's own driver reads it."""
    from provisa.transpiler.bind_style import TREE

    return pools.has(source_id) and pools.bind_style(source_id) is not TREE


async def _read_rows(
    state: Any,
    source: Any,
    schema_name: str,
    table_name: str,
    read: Callable[[exp.Table], exp.Select],
    pools: "SourceHandles",
    why: str,
) -> list[tuple] | None:
    """The rows ``read`` takes of the table through the first of the source's driver (of
    ``pools``), an attach of it and a federating engine's catalog that reads it (``source``
    already pinned), the last read as the system for ``why``; None when none does."""
    engine = state.federation_engine
    if _driven(pools, source.id):
        from provisa.events.source_loader import direct_statement

        relation = (
            exp.table_(table_name, quoted=True)  # a SQLite file has one schema
            if pools.dialect_for(source.id) == "sqlite"
            else exp.table_(table_name, db=schema_name, quoted=True)
        )
        result = await engine.execute_native(
            pools, source.id, direct_statement(pools, source.id, read(relation))
        )
        return list(result.rows)
    rows = await asyncio.to_thread(engine.sample_attached, source, schema_name, table_name, read)
    if rows is not None:
        return rows
    from provisa.federation.replica_routing import has_live_attach

    if engine.engine.native_store is None and has_live_attach(source, engine.engine):
        from provisa.federation.execution_auth import run_as_system

        relation = exp.table_(
            table_name, db=schema_name, catalog=state.catalog_for(source.id), quoted=True
        )
        return list((await run_as_system(engine, read(relation), why)).rows)
    return None


async def read_sample(
    state: Any, source: Any, schema_name: str, table_name: str, columns: Sequence[SampledColumn]
) -> Sample | None:
    """The sampled values of each of ``columns`` of one table of ``source`` (a registered Source),
    in row order; None when no reader takes a sample of it."""
    if not columns:
        return {}
    # REQ-2006: a sandbox org's source is read at the address its check resolved.
    source = pinned_source(source)
    rows = await _read_rows(
        state,
        source,
        schema_name,
        table_name,
        statement(columns),
        state.source_pools.now("registration samples a text column"),
        "registration text sample",
    )
    if rows is not None:
        return _by_column(columns, rows)
    return await _off_cursor(state, source, schema_name, table_name, columns)


# -- ESTIMATE: how many texts the table's columns hold ---------------------------------------------


@dataclass(frozen=True)
class Counted:  # REQ-2282
    """What one bounded count of a table found: the ``rows`` read, at most :data:`COUNT_BOUND`
    and one more; and, of each column counted, the ``texts`` that hold a character (those a
    refresh embeds, ``vector.text_rows``) and their ``characters`` all told."""

    rows: int
    texts: dict[str, int]
    characters: dict[str, int]

    @property
    def bounded(self) -> bool:
        """Whether the table holds more rows than were counted."""
        return self.rows > COUNT_BOUND


def counting(columns: Sequence[str]) -> Callable[[exp.Table], exp.Select]:
    """The one count, of the relation it is given: over its first :data:`COUNT_BOUND` rows and one
    more, the rows, and each column's texts that hold a character and their characters."""

    def _read(relation: exp.Table) -> exp.Select:
        first = (
            exp.select(*(exp.column(c, quoted=True) for c in columns))
            .from_(relation)
            .limit(COUNT_BOUND + 1)
        )
        items: list[exp.Expr] = [exp.alias_(exp.Count(this=exp.Star()), "n")]
        for i, name in enumerate(columns):
            length = exp.Length(this=exp.column(name, quoted=True))
            held = exp.GT(this=length, expression=exp.Literal.number(0))
            one = exp.Case(ifs=[exp.If(this=held, true=exp.Literal.number(1))])
            chars = exp.Case(ifs=[exp.If(this=held.copy(), true=length.copy())])
            items.append(exp.alias_(exp.Count(this=one), f"t{i}"))
            items.append(
                exp.alias_(
                    exp.Sum(this=exp.Cast(this=chars, to=exp.DataType.build("bigint"))), f"c{i}"
                )
            )
        return exp.select(*items).from_(first.subquery("counted"))

    return _read


async def count_texts(
    state: Any, source: Any, schema_name: str, table_name: str, columns: Sequence[str]
) -> Counted | None:
    """The texts of ``columns`` of one table of ``source``, counted over its first rows; None when
    no reader counts it (a source read only off its own reader's cursor)."""
    source = pinned_source(source)
    rows = await _read_rows(
        state,
        source,
        schema_name,
        table_name,
        counting(columns),
        state.source_pools.now("registration counts texts"),
        "registration counts texts",
    )
    if rows is None:
        return None
    ((n, *sums),) = rows
    return Counted(
        rows=int(n),
        texts={c: int(sums[2 * i] or 0) for i, c in enumerate(columns)},
        characters={c: int(sums[2 * i + 1] or 0) for i, c in enumerate(columns)},
    )


async def row_statistic(state: Any, source: Any, schema_name: str, table_name: str) -> int | None:
    """The source's own estimate of the table's rows, from its catalog through its driver; None
    where its kind keeps none (:data:`_ROW_STATISTICS`), no driver reads it, or the table has none
    recorded."""
    read = _ROW_STATISTICS.get(source.type.value)
    pools = state.source_pools.now("registration reads a row statistic")
    if read is None or not _driven(pools, source.id):
        return None
    from provisa.transpiler.catalog_read import catalog_read

    result = await pools.execute(
        source.id, catalog_read(pools, source.id, read, (schema_name, table_name))
    )
    values = [row[0] for row in result.rows if row[0] is not None]
    if not values or float(values[0]) < 0:
        return None
    return int(values[0])


async def _off_cursor(
    state: Any, source: Any, schema_name: str, table_name: str, columns: Sequence[SampledColumn]
) -> Sample | None:
    """The first rows off the cursor the source's own reader lands its tables through, which is
    then closed. None: the type has no such reader, or one that holds a whole table at once."""
    from provisa.core.ir_types import to_ir
    from provisa.events.app_wiring import build_adapter_loaders

    loader = build_adapter_loaders(state, state.federation_engine).get(source.type.value)
    open_cursor = getattr(loader, "sample_source", None) or getattr(loader, "replica_source", None)
    if open_cursor is None:
        return None
    table = Table(
        source_id=source.id,
        domain_id="",
        schema_name=schema_name,
        table_name=table_name,
        columns=[
            Column(name=c.name, data_type=c.data_type, path=c.path, visible_to=[]) for c in columns
        ],
    )
    cursor = open_cursor(source, table, [(c.name, to_ir(c.data_type)) for c in columns])
    sample: Sample = {c.name: [] for c in columns}
    held = 0
    async with aclosing(cursor.batches(SAMPLE_ROWS)) as batches:
        async for batch in batches:
            for row in batch.slice(0, SAMPLE_ROWS - held).to_pylist():
                for c in columns:
                    value = row[c.name]
                    sample[c.name].append(value[:SAMPLE_CHARS] if isinstance(value, str) else value)
                held += 1
            if held >= SAMPLE_ROWS:
                break
    return sample
