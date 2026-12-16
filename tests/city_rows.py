# Copyright (c) 2026 Kenneth Stott
# Canary: cb2b8ee2-096f-46c8-8b86-69af8b6ab236
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A city's zones, trips, signs, drivers and stops, with rows equal in every column but their id
and rows equal in every column: the tables the tests of REQ-2405 read. None has a primary key."""

# Requirements: REQ-2405, REQ-2404

from __future__ import annotations

import sqlglot
import sqlglot.expressions as exp
from graphql import GraphQLSchema

from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_types import CompilationContext
from provisa.core.source_indexes import ColumnType, IndexedColumn, Indexes, TableIndexes
from provisa.transpiler.nested_reads import mark_indexes
from provisa.transpiler.transpile import transpile, transpile_to_duckdb

TABLES = {
    "zones": ["id", "kind", "area"],
    "trips": ["id", "zone_id", "fare", "driver_id"],
    "signs": ["zone_id", "colour"],
    "drivers": ["id", "grade"],
    "stops": ["trip_id", "place"],
}
ROWS = {
    # Zones 1 and 2 are equal in every column but their id; zone 3 has no trip.
    "zones": [(1, 132, 82), (2, 132, 82), (3, 5, 6)],
    # Zone 1: two trips of one fare, one of no fare. Zone 2: one of the same fare.
    "trips": [(10, 1, 7, 1), (11, 1, 7, 2), (12, 1, None, None), (13, 2, 7, 1)],
    "signs": [(1, 4), (1, 4), (2, 4)],
    "drivers": [(1, 9), (2, 9)],
    "stops": [(10, 3), (10, 3), (11, 3)],
}
RELATIONSHIPS = [
    ("zones", "id", "trips", "zone_id", "one-to-many", "trips"),
    ("zones", "id", "signs", "zone_id", "one-to-many", "signs"),
    ("trips", "driver_id", "drivers", "id", "many-to-one", "driver"),
    ("trips", "zone_id", "zones", "id", "many-to-one", "zone"),
    ("trips", "id", "stops", "trip_id", "one-to-many", "stops"),
]


def schema_and_context() -> tuple[GraphQLSchema, CompilationContext]:
    """The GraphQL schema of the tables and its compilation context."""
    ids = {name: i for i, name in enumerate(TABLES, 1)}
    si = SchemaInput(
        tables=[
            {
                "id": ids[name],
                "source_id": "pg",
                "domain_id": "city",
                "schema_name": "public",
                "table_name": name,
                "enable_aggregates": True,
                "enable_group_by": True,
                "columns": [{"column_name": c, "visible_to": ["admin"]} for c in cols],
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
            for name, cols in TABLES.items()
        ],
        relationships=[
            {
                "id": f"{st}-{field}",
                "source_table_id": ids[st],
                "target_table_id": ids[tt],
                "source_column": sc,
                "target_column": tc,
                "cardinality": card,
                "alias": field,
                "graphql_alias": field,
            }
            for (st, sc, tt, tc, card, field) in RELATIONSHIPS
        ],
        column_types={
            ids[name]: [
                ColumnMetadata(column_name=c, data_type="integer", is_nullable=True) for c in cols
            ]
            for name, cols in TABLES.items()
        },
        naming_rules=[],
        role={"id": "admin", "capabilities": ["query_development"], "domain_access": ["*"]},
        domains=[{"id": "city", "description": "City"}],
        source_types={"pg": "postgresql"},
    )
    return generate_schema(si), build_context(si)


_INTEGER = ColumnType("23", 0)


def of_integers(columns: list[str], *indexes: tuple[str, ...]) -> TableIndexes:
    """What a source tells of a table of integers that has ``indexes``."""
    found_by = frozenset({"20", "21", "23"})
    return TableIndexes(
        tuple(tuple(IndexedColumn(c, found_by, 0) for c in index) for index in indexes),
        dict.fromkeys(columns, _INTEGER),
    )


#: An index on the key of each relationship, by the table it is of.
INDEXED = {
    ("city", table): of_integers(
        columns, *sorted({(r[3],) for r in RELATIONSHIPS if r[2] == table})
    )
    for table, columns in TABLES.items()
}


def on_postgres(tree: exp.Expr, indexes: Indexes = INDEXED, product: str | None = None) -> str:
    """A compiled statement as a PostgreSQL source (or ``product``) is sent it, whose tables have
    ``indexes``: each nested read is stated by them (REQ-2404)."""
    told = mark_indexes(sqlglot.parse_one(tree.sql("postgres"), read="postgres"), indexes)
    return transpile(told, "postgres", generated=True, json_build_object=True, engine_kind=product)


def unindexed(tree: exp.Expr) -> str:
    """As :func:`on_postgres`, of tables with no index."""
    return on_postgres(tree, {})


def on_duckdb(tree: exp.Expr) -> str:
    """A compiled statement as the DuckDB engine is sent it."""
    return transpile_to_duckdb(tree.sql("postgres"), generated=True)
