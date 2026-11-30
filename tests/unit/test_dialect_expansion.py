# Copyright (c) 2026 Kenneth Stott
# Canary: e3b7a912-d05c-4f8a-9b3e-7c1d5e2f0a84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Unit tests for direct-route dialect expansion (Phase AA1, REQ-229).

Verifies that all expanded source types have correct SQLGlot dialect mappings
and that transpile() produces valid output for each.
"""

import pytest

from provisa.core.source_type_descriptor import dialects, types_with
from provisa.core.models import SourceType
from provisa.federation.trino_connectors import TRINO_CONNECTORS, trino_connector_name
from provisa.transpiler.router import VIRTUAL_SOURCES
from provisa.transpiler.transpile import transpile

# The eight new dialects added in Phase AA1 (REQ-229)
_NEW_DIALECTS = {
    "clickhouse",
    "mariadb",
    "redshift",
    "databricks",
    "hive",
    "druid",
    "exasol",
    "singlestore",
}

_SIMPLE_SELECT = 'SELECT "id", "amount" FROM "public"."orders"'
_WHERE_SELECT = 'SELECT "id" FROM "public"."orders" WHERE "region" = \'us-east\''
_LIMIT_SELECT = 'SELECT "id" FROM "public"."orders" LIMIT 100 OFFSET 0'


class TestSourceToDialectMapping:
    def test_all_new_source_types_have_dialect(self):
        """Every Phase AA1 source type must be in dialects()."""
        for src_type in _NEW_DIALECTS:
            assert src_type in dialects(), f"Source type {src_type!r} missing from dialects()"

    def test_clickhouse_dialect(self):
        assert dialects()["clickhouse"] == "clickhouse"

    def test_mariadb_maps_to_mysql_dialect(self):
        # MariaDB is MySQL wire-compatible; SQLGlot uses mysql dialect
        assert dialects()["mariadb"] == "mysql"

    def test_redshift_dialect(self):
        assert dialects()["redshift"] == "redshift"

    def test_databricks_dialect(self):
        assert dialects()["databricks"] == "databricks"

    def test_hive_dialect(self):
        assert dialects()["hive"] == "hive"

    def test_druid_dialect(self):
        assert dialects()["druid"] == "druid"

    def test_exasol_dialect(self):
        assert dialects()["exasol"] == "exasol"

    def test_singlestore_dialect(self):
        assert dialects()["singlestore"] in ("singlestore", "mysql")

    def test_existing_dialects_unchanged(self):
        """Phase AA1 must not break existing dialect mappings."""
        assert dialects()["postgresql"] == "postgres"
        assert dialects()["mysql"] == "mysql"
        assert dialects()["snowflake"] == "snowflake"
        assert dialects()["bigquery"] == "bigquery"
        assert dialects()["duckdb"] == "duckdb"

    def test_source_type_enum_covers_new_types(self):
        """SourceType enum must include all new dialect source types."""
        enum_values = {m.value for m in SourceType}
        for src in _NEW_DIALECTS:
            assert src in enum_values, f"SourceType enum missing {src!r}"


class TestTranspileClickhouse:
    def test_simple_select(self):
        sql = transpile(_SIMPLE_SELECT, "clickhouse", generated=False)
        assert "SELECT" in sql
        assert "orders" in sql

    def test_where_clause(self):
        sql = transpile(_WHERE_SELECT, "clickhouse", generated=False)
        assert "WHERE" in sql
        assert "region" in sql.lower() or "region" in sql

    def test_limit_offset(self):
        sql = transpile(_LIMIT_SELECT, "clickhouse", generated=False)
        assert "LIMIT" in sql


class TestTranspileMariaDB:
    def test_simple_select(self):
        sql = transpile(_SIMPLE_SELECT, dialects()["mariadb"], generated=False)
        assert "SELECT" in sql
        assert "orders" in sql

    def test_where_clause(self):
        sql = transpile(_WHERE_SELECT, dialects()["mariadb"], generated=False)
        assert "WHERE" in sql


class TestTranspileRedshift:
    def test_simple_select(self):
        sql = transpile(_SIMPLE_SELECT, "redshift", generated=False)
        assert "SELECT" in sql

    def test_limit_offset(self):
        sql = transpile(_LIMIT_SELECT, "redshift", generated=False)
        assert "LIMIT" in sql


class TestTranspileDatabricks:
    def test_simple_select(self):
        sql = transpile(_SIMPLE_SELECT, "databricks", generated=False)
        assert "SELECT" in sql
        assert "orders" in sql

    def test_where_clause(self):
        sql = transpile(_WHERE_SELECT, "databricks", generated=False)
        assert "WHERE" in sql


class TestTranspileHive:
    def test_simple_select(self):
        sql = transpile(_SIMPLE_SELECT, "hive", generated=False)
        assert "SELECT" in sql

    def test_limit(self):
        sql = transpile(_LIMIT_SELECT, "hive", generated=False)
        assert "LIMIT" in sql


class TestTranspileDruid:
    def test_simple_select(self):
        sql = transpile(_SIMPLE_SELECT, "druid", generated=False)
        assert "SELECT" in sql

    def test_where_clause(self):
        sql = transpile(_WHERE_SELECT, "druid", generated=False)
        assert "WHERE" in sql


class TestTranspileExasol:
    def test_simple_select(self):
        sql = transpile(_SIMPLE_SELECT, "exasol", generated=False)
        assert "SELECT" in sql

    def test_where_clause(self):
        sql = transpile(_WHERE_SELECT, "exasol", generated=False)
        assert "WHERE" in sql

    def test_inner_table_columns_are_uppercased_when_outer_subquery_shares_the_alias(self):
        """REQ-1731: a subquery alias in the outer SELECT must not suppress uppercasing of
        same-named real-table columns in the inner SELECT.

        Before the fix, the global ``derived`` set included ``"widgets"`` (from the outer
        subquery), so ``"widgets"."id"`` in the inner SELECT was treated as derived and its
        column name was left as the lowercase ``"id"`` — causing Exasol to reject the query
        because the stored column name is ``ID``."""
        sql = transpile(
            'SELECT "id", "name"'
            ' FROM (SELECT "widgets"."id" AS "id", "widgets"."name" AS "name"'
            '       FROM "provisa"."widgets" AS "widgets") AS "widgets"'
            ' ORDER BY "id"',
            "exasol",
            generated=False,
        )
        # Inner column names from the real table must arrive in uppercase.
        assert '"ID"' in sql, sql
        assert '"NAME"' in sql, sql
        # Outer read of the derived subquery's output stays lowercase-quoted so the row
        # columns resolve correctly against the alias that the inner SELECT produced.
        assert '"id"' in sql, sql


class TestTranspileSinglestore:
    def test_simple_select(self):
        dialect = dialects()["singlestore"]
        sql = transpile(_SIMPLE_SELECT, dialect, generated=False)
        assert "SELECT" in sql

    def test_where_clause(self):
        dialect = dialects()["singlestore"]
        sql = transpile(_WHERE_SELECT, dialect, generated=False)
        assert "WHERE" in sql


class TestTranspileAllNewDialects:
    """Parametric smoke test — each new dialect must produce non-empty output."""

    @pytest.mark.parametrize("source_type", sorted(_NEW_DIALECTS))
    def test_select_produces_output(self, source_type):
        dialect = dialects()[source_type]
        sql = transpile(_SIMPLE_SELECT, dialect, generated=False)
        assert sql.strip(), f"transpile produced empty output for {source_type!r}"

    @pytest.mark.parametrize("source_type", sorted(_NEW_DIALECTS))
    def test_where_produces_output(self, source_type):
        dialect = dialects()[source_type]
        sql = transpile(_WHERE_SELECT, dialect, generated=False)
        assert "WHERE" in sql

    @pytest.mark.parametrize("source_type", sorted(_NEW_DIALECTS))
    def test_limit_produces_output(self, source_type):
        dialect = dialects()[source_type]
        sql = transpile(_LIMIT_SELECT, dialect, generated=False)
        assert "LIMIT" in sql


# --- TRINO_ONLY lake/file sources (REQ-229 extension) ---

_TRINO_ONLY = {"iceberg", "hive_s3", "delta_lake"}


class TestTrinoOnlySources:
    """iceberg, hive_s3, delta_lake: connector entry required, no dialect entry (REQ-229)."""

    @pytest.mark.parametrize("source_type", sorted(_TRINO_ONLY))
    def test_has_connector_entry(self, source_type):
        assert source_type in TRINO_CONNECTORS, f"{source_type!r} missing from TRINO_CONNECTORS"

    @pytest.mark.parametrize("source_type", sorted(_TRINO_ONLY))
    def test_no_dialect_entry(self, source_type):
        assert source_type not in dialects(), (
            f"{source_type!r} must not have a dialects() entry (TRINO_ONLY)"
        )

    @pytest.mark.parametrize("source_type", sorted(_TRINO_ONLY))
    def test_in_virtual_sources(self, source_type):
        assert source_type in VIRTUAL_SOURCES, (
            f"{source_type!r} must be in VIRTUAL_SOURCES so it always routes to Trino"
        )

    @pytest.mark.parametrize("source_type", sorted(_TRINO_ONLY))
    def test_in_trino_only_sources_set(self, source_type):
        assert source_type in types_with("lake") and source_type not in dialects()

    @pytest.mark.parametrize("source_type", sorted(_TRINO_ONLY))
    def test_source_type_enum_covers_trino_only(self, source_type):
        enum_values = {m.value for m in SourceType}
        assert source_type in enum_values, f"SourceType enum missing {source_type!r}"

    def test_iceberg_connector(self):
        assert trino_connector_name("iceberg") == "iceberg"

    def test_hive_s3_uses_hive_connector(self):
        assert trino_connector_name("hive_s3") == "hive"

    def test_delta_lake_connector(self):
        assert trino_connector_name("delta_lake") == "delta_lake"
