# Copyright (c) 2026 Kenneth Stott
# Canary: 78ac9b97-0091-437a-898b-127164527956
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PostgreSQL 17's catalog relations as DuckDB tables (REQ-532, REQ-2167).

A host creates each relation it serves from its PostgreSQL 17 shape (:data:`pg17.RELATIONS`), in
PostgreSQL 17's column order, each column typed as the DuckDB type its PostgreSQL type is held in,
and fills it with its own objects.
"""

# Requirements: REQ-532, REQ-2167
from __future__ import annotations

import functools
from typing import Any

import sqlglot.expressions as exp

from provisa.pgcatalog_core.pg17 import RELATIONS

# A PG 17 column type, as a catalog DuckDB stores it.
_DUCKDB_TYPES: dict[str, str] = {
    "bigint": "BIGINT",
    "integer": "INTEGER",
    "smallint": "SMALLINT",
    "boolean": "BOOLEAN",
    "real": "FLOAT",
    "double precision": "DOUBLE",
    "numeric": "DECIMAL(38,9)",
    "oid": "INTEGER",
    "regproc": "INTEGER",
    "regtype": "INTEGER",
    "xid": "UINTEGER",
    "int2vector": "SMALLINT[]",
    "oidvector": "INTEGER[]",
    "name": "VARCHAR",
    "text": "VARCHAR",
    '"char"': "VARCHAR",
    "pg_node_tree": "VARCHAR",
    "pg_lsn": "VARCHAR",
    "inet": "VARCHAR",
    "aclitem": "VARCHAR",
    "information_schema.sql_identifier": "VARCHAR",
    "information_schema.character_data": "VARCHAR",
    "information_schema.yes_or_no": "VARCHAR",
    "information_schema.cardinal_number": "INTEGER",
    "information_schema.time_stamp": "TIMESTAMPTZ",
    "timestamp with time zone": "TIMESTAMPTZ",
    "interval": "INTERVAL",
    "bytea": "BLOB",
    # Only the always-empty statistics relations have these: no value of one is ever served, so
    # each is held as text (an array of them as a text list).
    "anyarray": "VARCHAR",
    "pg_ndistinct": "VARCHAR",
    "pg_dependencies": "VARCHAR",
    "pg_mcv_list": "VARCHAR",
    "pg_statistic[]": "VARCHAR[]",
}


def duckdb_type(pg_type: str) -> str:
    if pg_type in _DUCKDB_TYPES:
        return _DUCKDB_TYPES[pg_type]
    if pg_type.endswith("[]"):
        return f"{duckdb_type(pg_type[:-2])}[]"
    return _DUCKDB_TYPES[pg_type]


def create_relation(db: Any, schema: str, name: str, table: str) -> None:
    """``schema.name`` as DuckDB table ``table``, empty, with PG 17's columns in PG 17's order."""
    columns = ", ".join(f'"{col}" {duckdb_type(t)}' for col, t, _ in RELATIONS[(schema, name)])
    db.execute(f"CREATE TABLE {table} ({columns})")


@functools.lru_cache(maxsize=256)
def insert_rows(
    table: str, width: int, count: int = 1, columns: tuple[str, ...] | None = None
) -> str:
    """``INSERT INTO table VALUES (?, ...)``: ``count`` rows of ``width`` parameters each, into
    ``columns`` where given (a column not named is NULL)."""
    row = exp.Tuple(expressions=[exp.Placeholder() for _ in range(width)])
    values = exp.Values(expressions=[row.copy() for _ in range(count)])
    named = None if columns is None else [exp.to_identifier(c, quoted=True) for c in columns]
    return exp.insert(values, exp.to_table(table), columns=named).sql(dialect="duckdb")


#: The most rows one statement inserts: a few statement shapes, each built once.
_BATCH = 64


def insert_all(
    db: Any, table: str, rows: list[tuple], columns: tuple[str, ...] | None = None
) -> None:
    """``rows`` into ``table`` (into ``columns`` where given), a batch of them per statement:
    DuckDB runs one statement of many rows far faster than one statement per row."""
    for start in range(0, len(rows), _BATCH):
        batch = rows[start : start + _BATCH]
        width = len(batch[0])
        db.execute(
            insert_rows(table, width, len(batch), columns), [v for row in batch for v in row]
        )


def insert_named(db: Any, table: str, rows: list[dict[str, Any]]) -> None:
    """``rows`` into ``table``, each a row's values by column name; a column a row does not name
    is NULL. Every row names the columns the first does."""
    if not rows:
        return
    names = tuple(rows[0])
    insert_all(db, table, [tuple(row[name] for name in names) for row in rows], names)
