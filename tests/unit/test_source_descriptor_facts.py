# Copyright (c) 2026 Kenneth Stott
# Canary: e9b8d7c5-50ec-4306-8e8b-56e53f065c06
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2251: the facts each descriptor declares -- its dialect, how it is reached (its driver, its
adapter or loader), how it lands, what it can write and what its configuration takes -- hold the
value each hand-kept set they replaced had. Each expected value below is that set, taken when the
descriptors were first proved equal to it."""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest

from provisa.core import source_type_descriptor as std
from provisa.executor.drivers import source_descriptor as sql_sources
from provisa.executor.drivers.base import DirectDriver

BOOLEAN_FACTS = {
    "lake": frozenset({"delta_lake", "hive", "hive_s3", "iceberg"}),
    "time_travel": frozenset({"delta_lake", "iceberg"}),
    "live_only": frozenset({"qdrant", "traces"}),
    "direct_block_sample": frozenset({"duckdb", "postgresql"}),
    "direct_key_range": frozenset(
        {
            "cockroachdb",
            "mariadb",
            "mysql",
            "oracle",
            "postgresql",
            "sqlserver",
            "tidb",
            "yugabytedb",
        }
    ),
    "adapter_fetch": frozenset(
        {
            "airport",
            "cosmosdb",
            "data_profiler",
            "firebird",
            "google_sheets",
            "google_workspace",
            "graphql_remote",
            "great_expectations",
            "grpc_remote",
            "ingest",
            "logs",
            "microsoft_365",
            "neo4j",
            "node",
            "odata",
            "openapi",
            "powerbi",
            "prometheus",
            "python",
            "quickbooks",
            "rss",
            "soda",
            "sparql",
            "sqlite",
            "websocket",
        }
    ),
    "materialize_only": frozenset(
        {
            "airport",
            "cassandra",
            "cloudops",
            "cosmosdb",
            "data_profiler",
            "dbt",
            "druid",
            "elasticsearch",
            "firebird",
            "go",
            "google_sheets",
            "google_workspace",
            "govdata",
            "graphql_remote",
            "great_expectations",
            "grpc_remote",
            "hive_s3",
            "ingest",
            "jira",
            "kafka",
            "logs",
            "microsoft_365",
            "mongodb",
            "motherduck",
            "neo4j",
            "node",
            "odata",
            "openapi",
            "powerbi",
            "pinot",
            "prometheus",
            "python",
            "quickbooks",
            "redis",
            "rss",
            "rust",
            "salesforce",
            "servicenow",
            "sharepoint",
            "soda",
            "sparql",
            "splunk",
            "sqlite",
            "websocket",
        }
    ),
    "pgwire_replica": frozenset(
        {"cloudops", "files", "govdata", "jira", "salesforce", "servicenow", "sharepoint", "splunk"}
    ),
    "row_fetch_by_keys_per_table": frozenset({"graphql_remote", "grpc_remote", "openapi"}),
    "pgwire_server_written": frozenset({"jira", "salesforce", "servicenow", "sharepoint"}),
    "pgwire_server_returns_rows": frozenset({"jira", "servicenow"}),
    "api_written": frozenset({"google_workspace", "microsoft_365"}),
    "write_returns_no_rows": frozenset({"athena", "qdrant", "spark"}),
    "runs_with_write": frozenset({"cockroachdb", "postgresql", "yugabytedb"}),
    "query_template_required": frozenset({"neo4j", "sparql"}),
    "takes_arguments": frozenset({"graphql_remote", "jira", "openapi"}),
}
VALUED_FACTS = {
    "write_row_bounds": {
        "cockroachdb": {"limit", "order"},
        "mariadb": {"limit", "order"},
        "mysql": {"limit", "order"},
        "singlestore": {"limit"},
        "tidb": {"limit", "order"},
    },
    "dialect": {
        "athena": "athena",
        "bigquery": "bigquery",
        "clickhouse": "clickhouse",
        "cockroachdb": "postgres",
        "databricks": "databricks",
        "druid": "druid",
        "duckdb": "duckdb",
        "exasol": "exasol",
        "fabric": "tsql",
        "go": "duckdb",
        "google_workspace": "postgres",
        "greenplum": "postgres",
        "hive": "hive",
        "hiveserver2": "hive",
        "mariadb": "mysql",
        "microsoft_365": "postgres",
        "mysql": "mysql",
        "node": "duckdb",
        "odata": "duckdb",
        "powerbi": "duckdb",
        "oracle": "oracle",
        "postgresql": "postgres",
        "python": "duckdb",
        "qdrant": "qdrant",
        "redshift": "redshift",
        "rust": "duckdb",
        "salesforce": "postgres",
        "sharepoint": "postgres",
        "singlestore": "singlestore",
        "snowflake": "snowflake",
        "spark": "spark",
        "sqlite": "sqlite",
        "sqlserver": "tsql",
        "synapse": "tsql",
        "tidb": "mysql",
        "yugabytedb": "postgres",
    },
    "driver": {
        "athena": "provisa.executor.drivers.athena:AthenaDriver",
        "bigquery": "provisa.executor.drivers.bigquery:BigQueryDriver",
        "clickhouse": "provisa.executor.drivers.clickhouse:ClickHouseDriver",
        "cockroachdb": "provisa.executor.drivers.postgresql:PostgreSQLDriver",
        "databricks": "provisa.executor.drivers.databricks:DatabricksDriver",
        "duckdb": "provisa.executor.drivers.duckdb_driver:DuckDBDriver",
        "exasol": "provisa.executor.drivers.exasol:ExasolDriver",
        "fabric": "provisa.executor.drivers.mssql_warehouse:MssqlWarehouseDriver",
        "greenplum": "provisa.executor.drivers.postgresql:PostgreSQLDriver",
        "hiveserver2": "provisa.executor.drivers.hive:HiveDriver",
        "jdbc": "provisa.executor.drivers.jdbc_source:JdbcSourceDriver",
        "mariadb": "provisa.executor.drivers.mysql_rust:MySQLRustDriver",
        "mysql": "provisa.executor.drivers.mysql_rust:MySQLRustDriver",
        "neo4j": "provisa.executor.drivers.neo4j:Neo4jDriver",
        "node": "provisa.codesource.direct:CodeDriver",
        "oracle": "provisa.executor.drivers.oracle:OracleDriver",
        "postgresql": "provisa.executor.drivers.postgresql:PostgreSQLDriver",
        "python": "provisa.codesource.direct:CodeDriver",
        "qdrant": "provisa.qdrant.direct:QdrantDriver",
        "singlestore": "provisa.executor.drivers.mysql_rust:singlestore_rust_driver",
        "snowflake": "provisa.executor.drivers.snowflake:SnowflakeDriver",
        "spark": "provisa.executor.drivers.spark_connect:SparkConnectDriver",
        "sqlserver": "provisa.executor.drivers.sqlserver:SQLServerDriver",
        "synapse": "provisa.executor.drivers.mssql_warehouse:MssqlWarehouseDriver",
        "tidb": "provisa.executor.drivers.mysql:MySQLDriver",
        "trino": "provisa.executor.drivers.sqlalchemy_driver:trino_driver",
        "yugabytedb": "provisa.executor.drivers.postgresql:PostgreSQLDriver",
    },
    "sqlalchemy_driver": {
        "redshift": "redshift+psycopg2",
        "saphana": "hana+hdbcli",
        "sqlite": "sqlite",
    },
    "adapter": {
        "cassandra": "provisa.cassandra.source",
        "csv": "provisa.file_source.source",
        "druid": "provisa.druid.source",
        "elasticsearch": "provisa.elasticsearch.source",
        "hive_s3": "provisa.hive.source",
        "kafka": "provisa.kafka.source",
        "mongodb": "provisa.mongodb.source",
        "parquet": "provisa.file_source.source",
        "pinot": "provisa.pinot.source",
        "prometheus": "provisa.prometheus.source",
        "redis": "provisa.redis.source",
        "sqlite": "provisa.file_source.source",
    },
    "path_columns": {
        "athena": "extracted",
        "bigquery": "extracted",
        "clickhouse": "extracted",
        "cockroachdb": "extracted",
        "cosmosdb": "resolved",
        "csv": "extracted",
        "databricks": "extracted",
        "delta_lake": "extracted",
        "druid": "extracted",
        "duckdb": "extracted",
        "elasticsearch": "resolved",
        "exasol": "extracted",
        "fabric": "extracted",
        "firebird": "extracted",
        "go": "resolved",
        "graphql_remote": "resolved",
        "greenplum": "extracted",
        "grpc_remote": "resolved",
        "hive": "extracted",
        "hive_s3": "extracted",
        "hiveserver2": "extracted",
        "iceberg": "extracted",
        "ingest": "resolved",
        "jdbc": "extracted",
        "jira": "resolved",
        "mariadb": "extracted",
        "mongodb": "resolved",
        "motherduck": "extracted",
        "mysql": "extracted",
        "node": "resolved",
        "odata": "resolved",
        "openapi": "resolved",
        "powerbi": "resolved",
        "oracle": "extracted",
        "parquet": "extracted",
        "pinot": "extracted",
        "postgresql": "extracted",
        "python": "resolved",
        "qdrant": "resolved",
        "quickbooks": "resolved",
        "redshift": "extracted",
        "rust": "resolved",
        "saphana": "extracted",
        "singlestore": "extracted",
        "snowflake": "extracted",
        "spark": "extracted",
        "sqlite": "extracted",
        "sqlserver": "extracted",
        "synapse": "extracted",
        "tidb": "extracted",
        "trino": "extracted",
        "yugabytedb": "extracted",
    },
    "row_fetch_by_keys": {
        "athena": "provisa.events.source_loader:make_direct_keyed_loader",
        "bigquery": "provisa.events.source_loader:make_direct_keyed_loader",
        "cassandra": "provisa.events.source_loader:make_cassandra_keyed_loader",
        "clickhouse": "provisa.events.source_loader:make_clickhouse_keyed_loader",
        "cloudops": "provisa.federation.pgwire_replica:make_pgwire_keyed_loader",
        "cockroachdb": "provisa.events.source_loader:make_direct_keyed_loader",
        "cosmosdb": "provisa.cosmosdb.loader:make_cosmosdb_keyed_loader",
        "databricks": "provisa.events.source_loader:make_direct_keyed_loader",
        "delta_lake": "provisa.events.source_loader:SourceRowLoader.load_keys",
        "druid": "provisa.events.source_loader:make_druid_keyed_loader",
        "duckdb": "provisa.events.source_loader:make_direct_keyed_loader",
        "elasticsearch": "provisa.events.source_loader:make_elasticsearch_keyed_loader",
        "exasol": "provisa.events.source_loader:make_direct_keyed_loader",
        "fabric": "provisa.events.source_loader:make_direct_keyed_loader",
        "files": "provisa.federation.pgwire_replica:make_pgwire_keyed_loader",
        "govdata": "provisa.federation.pgwire_replica:make_pgwire_keyed_loader",
        "graphql_remote": "provisa.events.source_loader:make_graphql_remote_keyed_loader",
        "grpc_remote": "provisa.events.source_loader:make_grpc_remote_keyed_loader",
        "greenplum": "provisa.events.source_loader:make_direct_keyed_loader",
        "hive": "provisa.events.source_loader:SourceRowLoader.load_keys",
        "hive_s3": "provisa.events.source_loader:make_hive_s3_keyed_loader",
        "hiveserver2": "provisa.events.source_loader:make_direct_keyed_loader",
        "iceberg": "provisa.events.source_loader:SourceRowLoader.load_keys",
        "jira": "provisa.federation.pgwire_replica:make_pgwire_keyed_loader",
        "kafka": "provisa.events.source_loader:make_kafka_keyed_loader",
        "mariadb": "provisa.events.source_loader:make_direct_keyed_loader",
        "mongodb": "provisa.events.source_loader:make_mongodb_keyed_loader",
        "mysql": "provisa.events.source_loader:make_direct_keyed_loader",
        "neo4j": "provisa.events.source_loader:make_neo4j_keyed_loader",
        "openapi": "provisa.events.source_loader:make_openapi_keyed_loader",
        "oracle": "provisa.events.source_loader:make_direct_keyed_loader",
        "pinot": "provisa.events.source_loader:make_pinot_keyed_loader",
        "postgresql": "provisa.events.source_loader:make_direct_keyed_loader",
        "redis": "provisa.events.source_loader:make_redis_keyed_loader",
        "redshift": "provisa.events.source_loader:make_direct_keyed_loader",
        "salesforce": "provisa.federation.pgwire_replica:make_pgwire_keyed_loader",
        "saphana": "provisa.events.source_loader:make_direct_keyed_loader",
        "servicenow": "provisa.federation.pgwire_replica:make_pgwire_keyed_loader",
        "sharepoint": "provisa.federation.pgwire_replica:make_pgwire_keyed_loader",
        "singlestore": "provisa.events.source_loader:make_direct_keyed_loader",
        "snowflake": "provisa.events.source_loader:make_direct_keyed_loader",
        "spark": "provisa.events.source_loader:make_direct_keyed_loader",
        "splunk": "provisa.federation.pgwire_replica:make_pgwire_keyed_loader",
        "sqlserver": "provisa.events.source_loader:make_direct_keyed_loader",
        "synapse": "provisa.events.source_loader:make_direct_keyed_loader",
        "tidb": "provisa.events.source_loader:make_direct_keyed_loader",
        "trino": "provisa.events.source_loader:make_direct_keyed_loader",
        "yugabytedb": "provisa.events.source_loader:make_direct_keyed_loader",
    },
    "row_materialize_refused": {
        "govdata": "a govdata source is read live on every request and is never replicated",
    },
    "write_refused_forms": {
        "athena": frozenset({"delete_using", "on_conflict", "truncate", "update_from"}),
        "qdrant": frozenset({"delete_using", "merge", "truncate", "update_from"}),
        "spark": frozenset({"delete_using", "on_conflict", "truncate", "update_from"}),
    },
    "new_table_types": {
        "cockroachdb": sql_sources._POSTGRES_COLUMNS,
        "greenplum": sql_sources._POSTGRES_COLUMNS,
        "mariadb": sql_sources._MYSQL_COLUMNS,
        "mysql": sql_sources._MYSQL_COLUMNS,
        "postgresql": sql_sources._POSTGRES_COLUMNS,
        "sqlserver": sql_sources._SQLSERVER_COLUMNS,
        "tidb": sql_sources._MYSQL_COLUMNS,
        "yugabytedb": sql_sources._POSTGRES_COLUMNS,
    },
    "live_strategies": {
        "kafka": frozenset({"kafka"}),
        "mariadb": frozenset({"debezium", "kafka", "poll"}),
        "mongodb": frozenset({"native", "poll"}),
        "mysql": frozenset({"debezium", "kafka", "poll"}),
        "oracle": frozenset({"debezium", "kafka", "poll"}),
        "postgresql": frozenset({"debezium", "kafka", "native", "poll"}),
        "sqlserver": frozenset({"debezium", "kafka", "poll"}),
    },
}
LAKE_ONLY = frozenset({"delta_lake", "hive_s3", "iceberg"})
CDC_DEBEZIUM = frozenset({"mariadb", "mysql", "oracle", "sqlserver"})
CDC_BLOCK_ALLOWED = frozenset({"mariadb", "mysql", "oracle", "postgresql", "sqlserver"})


@pytest.mark.parametrize("fact", sorted(BOOLEAN_FACTS))
def test_boolean_fact(fact):
    assert std.types_with(fact) == BOOLEAN_FACTS[fact]


@pytest.mark.parametrize("fact", sorted(VALUED_FACTS))
def test_valued_fact(fact):
    declared = dict(std.declared(fact))
    if fact == "live_strategies":
        # Every type may poll (the field's default); the hand-kept matrix named only the rest.
        declared = {n: s for n, s in declared.items() if s != {"poll"}}
    assert declared == VALUED_FACTS[fact]


def test_lake_only_is_a_lake_with_no_dialect():
    assert {n for n in std.types_with("lake") if n not in std.dialects()} == LAKE_ONLY


def test_cdc_sets_follow_the_live_strategies():
    strategies = std.declared("live_strategies")
    debezium = {n for n, s in strategies.items() if "debezium" in s}
    assert debezium == CDC_BLOCK_ALLOWED
    assert {n for n in debezium if "native" not in strategies[n]} == CDC_DEBEZIUM


def _defines(spec: str) -> bool:
    """Whether the module ``spec`` names defines its attribute's first part, read from the
    module's source without importing it (a driver's optional dependency may be absent here)."""
    module_name, _, attribute = spec.partition(":")
    origin = importlib.util.find_spec(module_name).origin
    tree = ast.parse(Path(origin).read_text(encoding="utf-8"))
    head = attribute.split(".")[0]
    return any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        and node.name == head
        for node in tree.body
    )


@pytest.mark.parametrize("fact", ["driver", "row_fetch_by_keys"])
def test_each_named_callable_is_defined(fact):
    missing = {t: spec for t, spec in std.declared(fact).items() if not _defines(spec)}
    assert missing == {}


def test_each_adapter_module_exists():
    missing = {
        t: m for t, m in std.declared("adapter").items() if importlib.util.find_spec(m) is None
    }
    assert missing == {}


def test_a_driver_builds_a_direct_driver():
    driver = std.resolve(std.declared("driver")["postgresql"])()
    assert isinstance(driver, DirectDriver)


def test_singlestore_driver_requires_tls():
    driver = std.resolve(std.declared("driver")["singlestore"])()
    assert driver._require_ssl is True


def test_trino_driver_is_the_sqlalchemy_trino_dialect():
    driver = std.resolve(std.declared("driver")["trino"])()
    assert driver._drivername == "trino"


def test_an_unknown_valued_fact_is_refused():
    with pytest.raises(ValueError, match="'no_such_fact' is not a valued fact"):
        std.declared("no_such_fact")


def test_a_boolean_fact_is_not_valued():
    with pytest.raises(ValueError, match="'lake' is not a valued fact"):
        std.declared("lake")
