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

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor("postgresql", "postgres", change_feed=True, distinct_on=True),
    SourceDescriptor("mysql", "mysql"),
    SourceDescriptor("singlestore", "singlestore"),
    SourceDescriptor("mariadb", "mysql"),
    SourceDescriptor("sqlserver", "tsql"),
    SourceDescriptor("oracle", "oracle"),
    SourceDescriptor("duckdb", "duckdb"),
    SourceDescriptor("cockroachdb", "postgres"),
    SourceDescriptor("yugabytedb", "postgres"),
    SourceDescriptor("greenplum", "postgres"),
    SourceDescriptor("tidb", "mysql"),
    SourceDescriptor("snowflake", "snowflake"),
    SourceDescriptor("bigquery", "bigquery"),
    SourceDescriptor("databricks", "databricks"),
    SourceDescriptor("fabric", "tsql"),
    SourceDescriptor("synapse", "tsql"),
    SourceDescriptor("athena", "athena"),
    SourceDescriptor("clickhouse", "clickhouse"),
    SourceDescriptor("exasol", "exasol"),
    SourceDescriptor("trino", None),
    SourceDescriptor("hiveserver2", "hive"),
)
