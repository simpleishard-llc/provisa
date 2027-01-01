# Copyright (c) 2026 Kenneth Stott
# Canary: ba9d2a31-5ad9-4283-990e-cc4eda672f80
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The source types the direct drivers reach that have no package of their own (REQ-2251)."""

# Requirements: REQ-2251
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

# REQ-1926: the columns of a table Provisa creates in each family, every one holding its type's
# values whole: a date and time keeps its microseconds, a text its length.
_POSTGRES_COLUMNS = {
    "smallint": "SMALLINT",
    "integer": "INTEGER",
    "bigint": "BIGINT",
    "float": "DOUBLE PRECISION",
    "double": "DOUBLE PRECISION",
    "numeric": "NUMERIC",
    "text": "TEXT",
    "boolean": "BOOLEAN",
    "date": "DATE",
    "time": "TIME",
    "timestamp": "TIMESTAMP",
    "timestamptz": "TIMESTAMPTZ",
    "interval": "INTERVAL",
    "uuid": "UUID",
    "bytea": "BYTEA",
    "json": "JSONB",
}
_MYSQL_COLUMNS = {
    "smallint": "SMALLINT",
    "integer": "INT",
    "bigint": "BIGINT",
    "float": "DOUBLE",
    "double": "DOUBLE",
    "text": "LONGTEXT",
    "boolean": "BOOLEAN",
    "date": "DATE",
    "time": "TIME(6)",
    "timestamp": "DATETIME(6)",
    "timestamptz": "TIMESTAMP(6)",
    "uuid": "VARCHAR(36)",
    "bytea": "LONGBLOB",
    "json": "JSON",
}
_SQLSERVER_COLUMNS = {
    "smallint": "SMALLINT",
    "integer": "INTEGER",
    "bigint": "BIGINT",
    "float": "FLOAT",
    "double": "FLOAT",
    "text": "NVARCHAR(MAX)",
    "boolean": "BIT",
    "date": "DATE",
    "time": "TIME(6)",
    "timestamp": "DATETIME2(6)",
    "timestamptz": "DATETIMEOFFSET(6)",
    "uuid": "UNIQUEIDENTIFIER",
    "bytea": "VARBINARY(MAX)",
    "json": "NVARCHAR(MAX)",
}

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "postgresql",
        "postgres",
        change_feed=True,
        distinct_on=True,
        driver="provisa.executor.drivers.postgresql:PostgreSQLDriver",
        direct_block_sample=True,
        direct_key_range=True,
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
        runs_with_write=True,
        live_strategies=frozenset({"debezium", "kafka", "native", "poll"}),
        new_table_types=_POSTGRES_COLUMNS,
    ),
    SourceDescriptor(
        "mysql",
        "mysql",
        # REQ-2415: the Rust driver, its answers the PyMySQL driver's byte for byte.
        driver="provisa.executor.drivers.mysql_rust:MySQLRustDriver",
        direct_key_range=True,
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
        write_row_bounds=frozenset({"limit", "order"}),
        live_strategies=frozenset({"debezium", "kafka", "poll"}),
        new_table_types=_MYSQL_COLUMNS,
    ),
    SourceDescriptor(
        "singlestore",
        "singlestore",
        driver="provisa.executor.drivers.mysql_rust:singlestore_rust_driver",
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
        write_row_bounds=frozenset({"limit"}),
    ),
    SourceDescriptor(
        "mariadb",
        "mysql",
        driver="provisa.executor.drivers.mysql_rust:MySQLRustDriver",
        direct_key_range=True,
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
        write_row_bounds=frozenset({"limit", "order"}),
        live_strategies=frozenset({"debezium", "kafka", "poll"}),
        new_table_types=_MYSQL_COLUMNS,
    ),
    SourceDescriptor(
        "sqlserver",
        "tsql",
        driver="provisa.executor.drivers.sqlserver:SQLServerDriver",
        direct_key_range=True,
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
        live_strategies=frozenset({"debezium", "kafka", "poll"}),
        new_table_types=_SQLSERVER_COLUMNS,
    ),
    SourceDescriptor(
        "oracle",
        "oracle",
        driver="provisa.executor.drivers.oracle:OracleDriver",
        direct_key_range=True,
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
        live_strategies=frozenset({"debezium", "kafka", "poll"}),
    ),
    SourceDescriptor(
        "duckdb",
        "duckdb",
        driver="provisa.executor.drivers.duckdb_driver:DuckDBDriver",
        direct_block_sample=True,
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
    ),
    SourceDescriptor(
        "cockroachdb",
        "postgres",
        driver="provisa.executor.drivers.postgresql:PostgreSQLDriver",
        direct_key_range=True,
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
        write_row_bounds=frozenset({"limit", "order"}),
        runs_with_write=True,
        new_table_types=_POSTGRES_COLUMNS,
    ),
    SourceDescriptor(
        "yugabytedb",
        "postgres",
        driver="provisa.executor.drivers.postgresql:PostgreSQLDriver",
        direct_key_range=True,
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
        runs_with_write=True,
        new_table_types=_POSTGRES_COLUMNS,
    ),
    SourceDescriptor(
        "greenplum",
        "postgres",
        driver="provisa.executor.drivers.postgresql:PostgreSQLDriver",
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
        new_table_types=_POSTGRES_COLUMNS,
    ),
    SourceDescriptor(
        "tidb",
        "mysql",
        driver="provisa.executor.drivers.mysql:MySQLDriver",
        direct_key_range=True,
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
        write_row_bounds=frozenset({"limit", "order"}),
        new_table_types=_MYSQL_COLUMNS,
    ),
    SourceDescriptor(
        "snowflake",
        "snowflake",
        driver="provisa.executor.drivers.snowflake:SnowflakeDriver",
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
    ),
    SourceDescriptor(
        "bigquery",
        "bigquery",
        driver="provisa.executor.drivers.bigquery:BigQueryDriver",
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
    ),
    SourceDescriptor(
        "databricks",
        "databricks",
        driver="provisa.executor.drivers.databricks:DatabricksDriver",
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
    ),
    SourceDescriptor(
        "fabric",
        "tsql",
        driver="provisa.executor.drivers.mssql_warehouse:MssqlWarehouseDriver",
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
    ),
    SourceDescriptor(
        "synapse",
        "tsql",
        driver="provisa.executor.drivers.mssql_warehouse:MssqlWarehouseDriver",
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
    ),
    SourceDescriptor(
        "athena",
        "athena",
        driver="provisa.executor.drivers.athena:AthenaDriver",
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
        write_returns_no_rows=True,
        write_refused_forms=frozenset({"delete_using", "on_conflict", "truncate", "update_from"}),
    ),
    SourceDescriptor(
        "clickhouse",
        "clickhouse",
        driver="provisa.executor.drivers.clickhouse:ClickHouseDriver",
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_clickhouse_keyed_loader",
    ),
    SourceDescriptor(
        "exasol",
        "exasol",
        driver="provisa.executor.drivers.exasol:ExasolDriver",
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
    ),
    SourceDescriptor(
        "hiveserver2",
        "hive",
        driver="provisa.executor.drivers.hive:HiveDriver",
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
    ),
    # REQ-2272: a Spark cluster's catalog over Spark Connect, read and written in Spark SQL.
    SourceDescriptor(
        "spark",
        "spark",
        driver="provisa.executor.drivers.spark_connect:SparkConnectDriver",
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
        write_returns_no_rows=True,
        write_refused_forms=frozenset({"delete_using", "on_conflict", "truncate", "update_from"}),
    ),
)
