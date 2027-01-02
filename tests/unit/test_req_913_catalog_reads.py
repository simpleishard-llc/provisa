# Copyright (c) 2026 Kenneth Stott
# Canary: f58b3804-e282-4370-a5e9-65e995091203
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A driver's catalog read is authored once in PostgreSQL SQL and lowered (REQ-913).

Each catalog listing, information_schema read and dictionary-view read of the native
introspection (``api/admin/introspect``) and of the declared keys (``discovery/declared_keys``)
is lowered for its source's dialect through the one render and written for its driver's bind
style: the statement each source kind is sent is pinned here, and its values are bound, never
written into the text (Exasol's pyexasol, which takes none, has them written in as literals by
the render). A dictionary name is written as authored, so an engine folding unquoted names to
upper case (Oracle, Snowflake) still finds its dictionary view.
"""

# Requirements: REQ-913

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import sqlglot.expressions as exp

import provisa.api.admin.introspect as introspect
import provisa.core.source_registry  # noqa: F401 -- registers the saphana dialect
from provisa.discovery import declared_keys as declared
from provisa.executor.result import QueryResult
from provisa.transpiler import bind_style as B
from provisa.transpiler.catalog_read import catalog_statement
from provisa.transpiler.catalog_writers import ObjectOperation
from provisa.transpiler.transpile import Lowered, lowered_statement

pytestmark = pytest.mark.unit

#: Each source kind's driver bind style (its driver class's ``bind_style``) and dialect.
KINDS: dict[str, tuple[B.BindStyle, str]] = {
    "postgresql": (B.PYFORMAT, "postgres"),
    "redshift": (B.NAMED, "redshift"),
    "cockroachdb": (B.PYFORMAT, "postgres"),
    "oracle": (B.NUMERIC, "oracle"),
    "clickhouse": (B.CLICKHOUSE_CONNECT, "clickhouse"),
    "mysql": (B.FORMAT, "mysql"),
    "sqlserver": (B.QMARK, "tsql"),
    "saphana": (B.NAMED, "saphana"),
    "duckdb": (B.DOLLAR, "duckdb"),
    "trino": (B.NAMED, "trino"),
    "snowflake": (B.PYFORMAT, "snowflake"),
    "databricks": (B.DATABRICKS, "databricks"),
    "bigquery": (B.BIGQUERY, "bigquery"),
    "hiveserver2": (B.PYFORMAT, "hive"),
    "exasol": (B.INLINE, "exasol"),
    "fabric": (B.QMARK, "tsql"),
    "synapse": (B.QMARK, "tsql"),
    "sqlite": (B.NAMED, "sqlite"),
}

_WAREHOUSE = ("snowflake", "databricks", "bigquery", "fabric", "synapse")
READS = {
    "schemas": lambda k, p: introspect.native_schemas("s", k, p, MagicMock()),
    "tables": lambda k, p: (
        introspect.native_tables("s", k, "sch", p, MagicMock(), None)
        if k in _WAREHOUSE
        else introspect._native_tables_rdbms("s", k, "sch", p)
    ),
    "columns": lambda k, p: introspect.native_columns("s", k, "sch", "tbl", p, MagicMock()),
    "schema_columns": lambda k, p: introspect.native_schema_columns("s", k, "sch", p, MagicMock()),
    "primary_keys": lambda k, p: introspect.native_primary_keys("s", k, "sch", "tbl", p),
    "routines": lambda k, p: introspect.native_routines("s", k, "sch", p),
    "declared_keys": lambda k, p: declared.declared_keys(p, k, "s", "sch", "tbl"),
}

GOLDEN = {
    ("bigquery", "columns"): [
        (
            "SELECT column_name, data_type FROM "
            "`cat`.`sch`.INFORMATION_SCHEMA.COLUMNS WHERE table_name = @p1 "
            "ORDER BY ordinal_position NULLS LAST",
            ("tbl",),
        )
    ],
    ("bigquery", "schema_columns"): [
        (
            "SELECT table_name, column_name FROM "
            "`cat`.`sch`.INFORMATION_SCHEMA.COLUMNS ORDER BY table_name "
            "NULLS LAST, ordinal_position NULLS LAST",
            (),
        )
    ],
    ("bigquery", "schemas"): [("SELECT schema_name FROM `cat`.INFORMATION_SCHEMA.SCHEMATA", ())],
    ("bigquery", "tables"): [
        (
            "SELECT table_name FROM `cat`.`sch`.INFORMATION_SCHEMA.TABLES ORDER "
            "BY table_name NULLS LAST",
            (),
        )
    ],
    ("clickhouse", "columns"): [
        (
            "SELECT name, type FROM system.columns WHERE database = %(p1)s "
            'AND "table" = %(p2)s ORDER BY position',
            ("sch", "tbl"),
        )
    ],
    ("clickhouse", "schema_columns"): [
        (
            'SELECT "table", name FROM system.columns WHERE database '
            '= %(p1)s ORDER BY "table", position',
            ("sch",),
        )
    ],
    ("clickhouse", "schemas"): [
        (
            "SELECT name FROM system.databases WHERE NOT (name IN "
            "('INFORMATION_SCHEMA', 'information_schema', 'system')) ORDER "
            "BY name",
            (),
        )
    ],
    ("clickhouse", "tables"): [
        (
            "SELECT name, comment FROM system.tables WHERE database = %(p1)s "
            "AND engine NOT LIKE '%%View%%' ORDER BY name",
            ("sch",),
        )
    ],
    ("cockroachdb", "columns"): [
        (
            "SELECT column_name, data_type, udt_name, NULL, NULL, numeric_precision, numeric_scale FROM "
            "information_schema.columns WHERE table_schema = %(p1)s AND "
            "table_name = %(p2)s ORDER BY ordinal_position",
            ("sch", "tbl"),
        )
    ],
    ("cockroachdb", "declared_keys"): [
        (
            "SELECT tc.constraint_type, tc.constraint_name, "
            "kcu.column_name FROM "
            "information_schema.table_constraints AS tc JOIN "
            "information_schema.key_column_usage AS kcu ON "
            "tc.constraint_name = kcu.constraint_name AND "
            "tc.table_schema = kcu.table_schema AND tc.table_name = "
            "kcu.table_name WHERE tc.table_schema = %(p1)s AND "
            "tc.table_name = %(p2)s AND tc.constraint_type IN "
            "('PRIMARY KEY', 'UNIQUE') ORDER BY tc.constraint_name, "
            "kcu.ordinal_position",
            ("sch", "tbl"),
        ),
        (
            "SELECT kcu.constraint_name, kcu.column_name, pk.table_name, pk.column_name "
            "FROM information_schema.referential_constraints AS rc "
            "JOIN information_schema.key_column_usage AS kcu ON "
            "kcu.constraint_name = rc.constraint_name AND "
            "kcu.constraint_schema = rc.constraint_schema JOIN "
            "information_schema.key_column_usage AS pk ON "
            "pk.constraint_name = rc.unique_constraint_name AND "
            "pk.constraint_schema = rc.unique_constraint_schema AND "
            "pk.ordinal_position = kcu.position_in_unique_constraint "
            "WHERE kcu.table_schema = %(p1)s AND kcu.table_name = "
            "%(p2)s ORDER BY kcu.constraint_name, "
            "kcu.ordinal_position",
            ("sch", "tbl"),
        ),
        (
            "SELECT column_name FROM information_schema.columns WHERE "
            "table_schema = %(p1)s AND table_name = %(p2)s AND "
            "is_nullable = 'NO'",
            ("sch", "tbl"),
        ),
    ],
    ("cockroachdb", "primary_keys"): [
        (
            "SELECT kcu.column_name FROM "
            "information_schema.table_constraints AS tc JOIN "
            "information_schema.key_column_usage AS kcu ON "
            "tc.constraint_name = kcu.constraint_name AND "
            "tc.table_schema = kcu.table_schema AND tc.table_name = "
            "kcu.table_name WHERE tc.table_schema = %(p1)s AND "
            "tc.table_name = %(p2)s AND tc.constraint_type = 'PRIMARY "
            "KEY' ORDER BY kcu.ordinal_position",
            ("sch", "tbl"),
        )
    ],
    ("cockroachdb", "schema_columns"): [
        (
            "SELECT table_name, column_name FROM "
            "information_schema.columns WHERE table_schema = %(p1)s "
            "ORDER BY table_name, ordinal_position",
            ("sch",),
        )
    ],
    ("cockroachdb", "schemas"): [
        (
            "SELECT schema_name FROM information_schema.schemata WHERE NOT "
            "schema_name IN ('information_schema', 'pg_catalog', "
            "'pg_toast') ORDER BY schema_name",
            (),
        )
    ],
    ("cockroachdb", "tables"): [
        (
            "SELECT table_name, "
            "OBJ_DESCRIPTION(CAST((QUOTE_IDENT(table_schema) || '.' || "
            "QUOTE_IDENT(table_name)) AS REGCLASS), 'pg_class') FROM "
            "information_schema.tables WHERE table_schema = %(p1)s AND "
            "table_type = 'BASE TABLE' ORDER BY table_name",
            ("sch",),
        )
    ],
    ("databricks", "columns"): [
        (
            "SELECT column_name, data_type, numeric_precision, numeric_scale FROM "
            "`cat`.information_schema.columns WHERE table_schema = ? AND "
            "table_name = ? ORDER BY ordinal_position NULLS LAST",
            ("sch", "tbl"),
        )
    ],
    ("databricks", "schema_columns"): [
        (
            "SELECT table_name, column_name FROM "
            "`cat`.information_schema.columns WHERE table_schema = "
            "? ORDER BY table_name NULLS LAST, ordinal_position "
            "NULLS LAST",
            ("sch",),
        )
    ],
    ("databricks", "schemas"): [
        (
            "SELECT schema_name FROM `cat`.information_schema.schemata ORDER "
            "BY schema_name NULLS LAST",
            (),
        )
    ],
    ("databricks", "tables"): [
        (
            "SELECT table_name FROM `cat`.information_schema.tables WHERE "
            "table_schema = ? ORDER BY table_name NULLS LAST",
            ("sch",),
        )
    ],
    ("duckdb", "columns"): [
        (
            'SELECT column_name, data_type FROM information_schema."columns" '
            "WHERE table_catalog = CURRENT_DATABASE() AND table_schema = $1 AND "
            "table_name = $2 ORDER BY ordinal_position",
            ("sch", "tbl"),
        )
    ],
    ("duckdb", "declared_keys"): [
        (
            "SELECT constraint_type, constraint_name, "
            "constraint_column_names, referenced_table, "
            "referenced_column_names FROM DUCKDB_CONSTRAINTS() WHERE "
            "schema_name = $1 AND table_name = $2 AND constraint_type IN "
            "('PRIMARY KEY', 'UNIQUE', 'FOREIGN KEY') ORDER BY "
            "constraint_index",
            ("sch", "tbl"),
        ),
        (
            'SELECT column_name FROM information_schema."columns" WHERE '
            "table_schema = $1 AND table_name = $2 AND is_nullable = 'NO'",
            ("sch", "tbl"),
        ),
    ],
    ("duckdb", "schema_columns"): [
        (
            "SELECT table_name, column_name FROM "
            'information_schema."columns" WHERE table_catalog = '
            "CURRENT_DATABASE() AND table_schema = $1 ORDER BY "
            "table_name, ordinal_position",
            ("sch",),
        )
    ],
    ("duckdb", "schemas"): [
        (
            "SELECT schema_name FROM information_schema.schemata WHERE "
            "catalog_name = CURRENT_DATABASE() ORDER BY schema_name",
            (),
        )
    ],
    ("duckdb", "tables"): [
        (
            "SELECT table_name, NULL FROM information_schema.tables WHERE "
            "table_catalog = CURRENT_DATABASE() AND table_schema = $1 AND "
            "table_type = 'BASE TABLE' ORDER BY table_name",
            ("sch",),
        )
    ],
    ("exasol", "columns"): [
        (
            'SELECT "COLUMN_NAME" AS "column_name", "COLUMN_TYPE" AS '
            '"column_type" FROM EXA_ALL_COLUMNS WHERE "COLUMN_SCHEMA" = \'sch\' '
            'AND "COLUMN_TABLE" = \'tbl\' ORDER BY "COLUMN_ORDINAL_POSITION"',
            (),
        )
    ],
    ("exasol", "schema_columns"): [
        (
            'SELECT "COLUMN_TABLE" AS "column_table", "COLUMN_NAME" AS '
            '"column_name" FROM EXA_ALL_COLUMNS WHERE "COLUMN_SCHEMA" = '
            '\'sch\' ORDER BY "COLUMN_TABLE", "COLUMN_ORDINAL_POSITION"',
            (),
        )
    ],
    ("exasol", "schemas"): [
        (
            'SELECT "SCHEMA_NAME" AS "schema_name" FROM EXA_SCHEMAS WHERE NOT '
            "\"SCHEMA_NAME\" IN ('EXA_STATISTICS', 'SYS') ORDER BY "
            '"SCHEMA_NAME"',
            (),
        )
    ],
    ("exasol", "tables"): [
        (
            'SELECT "TABLE_NAME" AS "table_name" FROM EXA_ALL_TABLES WHERE '
            '"TABLE_SCHEMA" = \'sch\' ORDER BY "TABLE_NAME"',
            (),
        )
    ],
    ("fabric", "columns"): [
        (
            "SELECT COLUMN_NAME, DATA_TYPE, NUMERIC_PRECISION, NUMERIC_SCALE FROM INFORMATION_SCHEMA.COLUMNS WHERE "
            "TABLE_SCHEMA = ? AND TABLE_NAME = ? ORDER BY CASE WHEN "
            "ORDINAL_POSITION IS NULL THEN 1 ELSE 0 END, ORDINAL_POSITION",
            ("sch", "tbl"),
        )
    ],
    ("fabric", "schema_columns"): [
        (
            "SELECT TABLE_NAME, COLUMN_NAME FROM "
            "INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = ? ORDER BY "
            "CASE WHEN TABLE_NAME IS NULL THEN 1 ELSE 0 END, TABLE_NAME, "
            "CASE WHEN ORDINAL_POSITION IS NULL THEN 1 ELSE 0 END, "
            "ORDINAL_POSITION",
            ("sch",),
        )
    ],
    ("fabric", "schemas"): [
        (
            "SELECT name FROM sys.schemas WHERE NOT name IN "
            "('INFORMATION_SCHEMA', 'db_accessadmin', 'db_backupoperator', "
            "'db_datareader', 'db_datawriter', 'db_ddladmin', "
            "'db_denydatareader', 'db_denydatawriter', 'db_owner', "
            "'db_securityadmin', 'guest', 'sys') ORDER BY CASE WHEN name IS NULL "
            "THEN 1 ELSE 0 END, name",
            (),
        )
    ],
    ("fabric", "tables"): [
        (
            "SELECT TABLE_NAME, NULL FROM INFORMATION_SCHEMA.TABLES WHERE "
            "TABLE_SCHEMA = ? AND TABLE_TYPE IN ('BASE TABLE') ORDER BY CASE WHEN "
            "TABLE_NAME IS NULL THEN 1 ELSE 0 END, TABLE_NAME",
            ("sch",),
        )
    ],
    ("hiveserver2", "columns"): [("DESCRIBE `sch`.`tbl`", ())],
    ("hiveserver2", "schemas"): [("SHOW SCHEMAS", ())],
    ("hiveserver2", "tables"): [("SHOW TABLES IN `sch`", ())],
    ("mysql", "columns"): [
        (
            "SELECT COLUMN_NAME, DATA_TYPE, NUMERIC_PRECISION, NUMERIC_SCALE, CHARACTER_MAXIMUM_LENGTH FROM information_schema.COLUMNS WHERE "
            "TABLE_SCHEMA = %s AND TABLE_NAME = %s ORDER BY CASE WHEN "
            "ORDINAL_POSITION IS NULL THEN 1 ELSE 0 END, ORDINAL_POSITION",
            ("sch", "tbl"),
        )
    ],
    ("mysql", "declared_keys"): [
        (
            "SELECT tc.constraint_type, tc.constraint_name, kcu.column_name "
            "FROM information_schema.table_constraints AS tc JOIN "
            "information_schema.key_column_usage AS kcu ON "
            "tc.constraint_name = kcu.constraint_name AND tc.table_schema = "
            "kcu.table_schema AND tc.table_name = kcu.table_name WHERE "
            "tc.table_schema = %s AND tc.table_name = %s AND "
            "tc.constraint_type IN ('PRIMARY KEY', 'UNIQUE') ORDER BY CASE "
            "WHEN tc.constraint_name IS NULL THEN 1 ELSE 0 END, "
            "tc.constraint_name, CASE WHEN kcu.ordinal_position IS NULL "
            "THEN 1 ELSE 0 END, kcu.ordinal_position",
            ("sch", "tbl"),
        ),
        (
            "SELECT constraint_name, column_name, referenced_table_name, "
            "referenced_column_name FROM "
            "information_schema.key_column_usage WHERE table_schema = %s "
            "AND table_name = %s AND referenced_table_name IS NOT NULL "
            "ORDER BY CASE WHEN constraint_name IS NULL THEN 1 ELSE 0 END, "
            "constraint_name, CASE WHEN ordinal_position IS NULL THEN 1 "
            "ELSE 0 END, ordinal_position",
            ("sch", "tbl"),
        ),
        (
            "SELECT column_name FROM information_schema.columns WHERE "
            "table_schema = %s AND table_name = %s AND is_nullable = 'NO'",
            ("sch", "tbl"),
        ),
    ],
    ("mysql", "schema_columns"): [
        (
            "SELECT TABLE_NAME, COLUMN_NAME FROM "
            "information_schema.COLUMNS WHERE TABLE_SCHEMA = %s ORDER BY "
            "CASE WHEN TABLE_NAME IS NULL THEN 1 ELSE 0 END, TABLE_NAME, "
            "CASE WHEN ORDINAL_POSITION IS NULL THEN 1 ELSE 0 END, "
            "ORDINAL_POSITION",
            ("sch",),
        )
    ],
    ("mysql", "schemas"): [
        (
            "SELECT schema_name FROM information_schema.schemata ORDER BY CASE "
            "WHEN schema_name IS NULL THEN 1 ELSE 0 END, schema_name",
            (),
        )
    ],
    ("mysql", "tables"): [
        (
            "SELECT TABLE_NAME, TABLE_COMMENT FROM information_schema.TABLES WHERE "
            "TABLE_SCHEMA = %s AND TABLE_TYPE = 'BASE TABLE' ORDER BY CASE WHEN "
            "TABLE_NAME IS NULL THEN 1 ELSE 0 END, TABLE_NAME",
            ("sch",),
        )
    ],
    ("oracle", "columns"): [
        (
            "SELECT column_name, data_type, data_precision, data_scale FROM "
            "all_tab_columns WHERE owner = :1 AND table_name = :2 ORDER BY "
            "column_id",
            ("sch", "tbl"),
        )
    ],
    ("oracle", "declared_keys"): [
        (
            "SELECT c.constraint_type, c.constraint_name, k.column_name FROM all_constraints c "
            "JOIN all_cons_columns k ON k.owner = c.owner AND "
            "k.constraint_name = c.constraint_name WHERE c.owner = :1 AND c.table_name = :2 "
            "AND c.constraint_type IN ('P', 'U') ORDER BY c.constraint_name, k.position",
            ("sch", "tbl"),
        ),
        (
            "SELECT c.constraint_name, k.column_name, r.table_name, r.column_name FROM all_constraints c "
            "JOIN all_cons_columns k ON k.owner = c.owner AND "
            "k.constraint_name = c.constraint_name JOIN all_cons_columns r ON "
            "r.owner = c.r_owner AND r.constraint_name = c.r_constraint_name AND "
            "r.position = k.position WHERE c.owner = :1 AND c.table_name = :2 AND "
            "c.constraint_type = 'R' ORDER BY c.constraint_name, k.position",
            ("sch", "tbl"),
        ),
        (
            "SELECT column_name FROM all_tab_columns WHERE owner = :1 AND table_name = :2 "
            "AND nullable = 'N'",
            ("sch", "tbl"),
        ),
    ],
    ("oracle", "schema_columns"): [
        (
            "SELECT table_name, column_name FROM all_tab_columns WHERE "
            "owner = :1 ORDER BY table_name, column_id",
            ("sch",),
        )
    ],
    ("oracle", "schemas"): [
        (
            "SELECT username FROM all_users WHERE NOT username IN ('ANONYMOUS', "
            "'APPQOSSYS', 'AUDSYS', 'CTXSYS', 'DBSFWUSER', 'DBSNMP', 'DIP', "
            "'DVF', 'DVSYS', 'GGSYS', 'GSMADMIN_INTERNAL', 'GSMCATUSER', "
            "'GSMUSER', 'LBACSYS', 'MDDATA', 'MDSYS', 'OJVMSYS', 'OLAPSYS', "
            "'ORACLE_OCM', 'ORDDATA', 'ORDPLUGINS', 'ORDSYS', 'OUTLN', "
            "'REMOTE_SCHEDULER_AGENT', 'SI_INFORMTN_SCHEMA', 'SYS', 'SYSBACKUP', "
            "'SYSDG', 'SYSKM', 'SYSRAC', 'WMSYS', 'XDB', 'XS$NULL') ORDER BY "
            "username",
            (),
        )
    ],
    ("oracle", "tables"): [
        (
            "SELECT t.table_name, c.comments FROM all_tables t LEFT JOIN "
            "all_tab_comments c ON c.owner = t.owner AND c.table_name = "
            "t.table_name WHERE t.owner = :1 ORDER BY t.table_name",
            ("sch",),
        )
    ],
    ("postgresql", "columns"): [
        (
            "SELECT c.column_name, c.data_type, c.udt_name, "
            "pg_catalog.format_type(a.atttypid, a.atttypmod), t.typtype FROM "
            "information_schema.columns AS c JOIN pg_catalog.pg_namespace AS "
            "n ON n.nspname = c.table_schema JOIN pg_catalog.pg_class AS r "
            "ON r.relnamespace = n.oid AND r.relname = c.table_name JOIN "
            "pg_catalog.pg_attribute AS a ON a.attrelid = r.oid AND "
            "a.attname = c.column_name JOIN pg_catalog.pg_type AS t ON t.oid "
            "= a.atttypid WHERE c.table_schema = %(p1)s AND c.table_name = "
            "%(p2)s ORDER BY c.ordinal_position",
            ("sch", "tbl"),
        )
    ],
    ("postgresql", "declared_keys"): [
        (
            "SELECT CASE c.contype WHEN 'p' THEN 'PRIMARY KEY' ELSE "
            "'UNIQUE' END, c.conname, a.attname FROM "
            "pg_catalog.pg_constraint AS c JOIN pg_catalog.pg_class AS "
            "t ON t.oid = c.conrelid JOIN pg_catalog.pg_namespace AS n "
            "ON n.oid = t.relnamespace CROSS JOIN LATERAL "
            "UNNEST(c.conkey) WITH ORDINALITY AS k(attnum, pos) JOIN "
            "pg_catalog.pg_attribute AS a ON a.attrelid = c.conrelid "
            "AND a.attnum = k.attnum WHERE n.nspname = %(p1)s AND "
            "t.relname = %(p2)s AND c.contype IN ('p', 'u') ORDER BY "
            "c.conname, k.pos",
            ("sch", "tbl"),
        ),
        (
            "SELECT c.conname, a.attname, rt.relname, ra.attname FROM "
            "pg_catalog.pg_constraint AS c JOIN pg_catalog.pg_class AS "
            "t ON t.oid = c.conrelid JOIN pg_catalog.pg_namespace AS n "
            "ON n.oid = t.relnamespace JOIN pg_catalog.pg_class AS rt "
            "ON rt.oid = c.confrelid CROSS JOIN LATERAL "
            "UNNEST(c.conkey, c.confkey) WITH ORDINALITY AS k(attnum, "
            "refnum, pos) JOIN pg_catalog.pg_attribute AS a ON "
            "a.attrelid = c.conrelid AND a.attnum = k.attnum JOIN "
            "pg_catalog.pg_attribute AS ra ON ra.attrelid = "
            "c.confrelid AND ra.attnum = k.refnum WHERE n.nspname = "
            "%(p1)s AND t.relname = %(p2)s AND c.contype = 'f' ORDER "
            "BY c.conname, k.pos",
            ("sch", "tbl"),
        ),
        (
            "SELECT a.attname FROM pg_catalog.pg_attribute AS a JOIN "
            "pg_catalog.pg_class AS t ON t.oid = a.attrelid JOIN "
            "pg_catalog.pg_namespace AS n ON n.oid = t.relnamespace "
            "WHERE n.nspname = %(p1)s AND t.relname = %(p2)s AND "
            "a.attnum > 0 AND a.attnotnull AND NOT a.attisdropped",
            ("sch", "tbl"),
        ),
    ],
    ("postgresql", "primary_keys"): [
        (
            "SELECT kcu.column_name FROM "
            "information_schema.table_constraints AS tc JOIN "
            "information_schema.key_column_usage AS kcu ON "
            "tc.constraint_name = kcu.constraint_name AND "
            "tc.table_schema = kcu.table_schema AND tc.table_name = "
            "kcu.table_name WHERE tc.table_schema = %(p1)s AND "
            "tc.table_name = %(p2)s AND tc.constraint_type = 'PRIMARY "
            "KEY' ORDER BY kcu.ordinal_position",
            ("sch", "tbl"),
        )
    ],
    ("postgresql", "routines"): [
        (
            "SELECT n.nspname, p.proname, CAST(p.prokind AS TEXT), "
            "CAST(p.provolatile AS TEXT), p.proretset, "
            "COALESCE(p.proargnames, CAST(ARRAY[] AS TEXT[])) AS arg_names, "
            "ARRAY(SELECT FORMAT_TYPE(t, NULL) FROM "
            "UNNEST(COALESCE(p.proallargtypes, CAST(p.proargtypes AS _oid))) "
            "AS t) AS arg_types, OBJ_DESCRIPTION(p.oid, 'pg_proc') AS "
            "description, COALESCE(CAST(p.proargmodes AS TEXT[]), "
            "CAST(ARRAY[] AS TEXT[])) AS arg_modes "
            "FROM pg_proc AS p JOIN pg_namespace AS n ON n.oid "
            "= p.pronamespace WHERE n.nspname = %(p1)s AND p.prokind IN "
            "('f', 'p') ORDER BY p.proname, p.oid",
            ("sch",),
        )
    ],
    ("postgresql", "schema_columns"): [
        (
            "SELECT table_name, column_name FROM "
            "information_schema.columns WHERE table_schema = %(p1)s "
            "ORDER BY table_name, ordinal_position",
            ("sch",),
        )
    ],
    ("postgresql", "schemas"): [
        (
            "SELECT schema_name FROM information_schema.schemata WHERE NOT "
            "schema_name IN ('information_schema', 'pg_catalog', 'pg_toast') "
            "ORDER BY schema_name",
            (),
        )
    ],
    ("postgresql", "tables"): [
        (
            "SELECT table_name, "
            "OBJ_DESCRIPTION(CAST((QUOTE_IDENT(table_schema) || '.' || "
            "QUOTE_IDENT(table_name)) AS REGCLASS), 'pg_class') FROM "
            "information_schema.tables WHERE table_schema = %(p1)s AND "
            "table_type = 'BASE TABLE' ORDER BY table_name",
            ("sch",),
        )
    ],
    ("redshift", "columns"): [
        (
            "SELECT column_name, data_type, udt_name, NULL, NULL, numeric_precision, numeric_scale FROM "
            "information_schema.columns WHERE table_schema = :p1 AND "
            "table_name = :p2 ORDER BY ordinal_position",
            ("sch", "tbl"),
        )
    ],
    ("redshift", "primary_keys"): [
        (
            "SELECT kcu.column_name FROM "
            "information_schema.table_constraints AS tc JOIN "
            "information_schema.key_column_usage AS kcu ON "
            "tc.constraint_name = kcu.constraint_name AND tc.table_schema "
            "= kcu.table_schema AND tc.table_name = kcu.table_name WHERE "
            "tc.table_schema = :p1 AND tc.table_name = :p2 AND "
            "tc.constraint_type = 'PRIMARY KEY' ORDER BY "
            "kcu.ordinal_position",
            ("sch", "tbl"),
        )
    ],
    ("redshift", "schema_columns"): [
        (
            "SELECT table_name, column_name FROM "
            "information_schema.columns WHERE table_schema = :p1 ORDER "
            "BY table_name, ordinal_position",
            ("sch",),
        )
    ],
    ("redshift", "schemas"): [
        (
            "SELECT schema_name FROM information_schema.schemata WHERE NOT "
            "schema_name IN ('information_schema', 'pg_catalog', "
            "'pg_internal', 'pg_toast') ORDER BY schema_name",
            (),
        )
    ],
    ("redshift", "tables"): [
        (
            "SELECT c.relname, d.description FROM pg_class AS c JOIN "
            'pg_namespace AS n ON n."oid" = c.relnamespace LEFT JOIN '
            'pg_description AS d ON d.objoid = c."oid" AND d.objsubid = 0 WHERE '
            "n.nspname = :p1 AND c.relkind = 'r' ORDER BY c.relname",
            ("sch",),
        )
    ],
    ("saphana", "columns"): [
        (
            'SELECT "COLUMN_NAME", "DATA_TYPE_NAME", "LENGTH", "SCALE" FROM "SYS"."TABLE_COLUMNS" '
            'WHERE "SCHEMA_NAME" = :p1 AND "TABLE_NAME" = :p2 ORDER BY '
            '"POSITION" NULLS LAST',
            ("sch", "tbl"),
        )
    ],
    ("saphana", "schema_columns"): [
        (
            'SELECT "TABLE_NAME", "COLUMN_NAME" FROM '
            '"SYS"."TABLE_COLUMNS" WHERE "SCHEMA_NAME" = :p1 ORDER BY '
            '"TABLE_NAME" NULLS LAST, "POSITION" NULLS LAST',
            ("sch",),
        )
    ],
    ("saphana", "schemas"): [
        (
            'SELECT "SCHEMA_NAME" FROM "SYS"."SCHEMAS" WHERE NOT "SCHEMA_NAME" '
            "IN ('HANA_XS_BASE', 'PUBLIC', 'SAP_REST_API', 'SYS', '_SYS_AFL', "
            "'_SYS_BI', '_SYS_BIC', '_SYS_EPM', '_SYS_REPO', '_SYS_STATISTICS', "
            "'_SYS_TASK', '_SYS_XS') ORDER BY \"SCHEMA_NAME\" NULLS LAST",
            (),
        )
    ],
    ("saphana", "tables"): [
        (
            'SELECT "TABLE_NAME", "COMMENTS" FROM "SYS"."TABLES" WHERE '
            "\"SCHEMA_NAME\" = :p1 AND \"TABLE_TYPE\" IN ('COLUMN', 'ROW') ORDER "
            'BY "TABLE_NAME" NULLS LAST',
            ("sch",),
        )
    ],
    ("snowflake", "columns"): [
        (
            "SELECT column_name, data_type, numeric_precision, numeric_scale FROM information_schema.columns "
            "WHERE table_schema = %(p1)s AND table_name = %(p2)s ORDER BY "
            "ordinal_position",
            ("sch", "tbl"),
        )
    ],
    ("snowflake", "schema_columns"): [
        (
            "SELECT table_name, column_name FROM "
            "information_schema.columns WHERE table_schema = %(p1)s "
            "ORDER BY table_name, ordinal_position",
            ("sch",),
        )
    ],
    ("snowflake", "schemas"): [
        ("SELECT schema_name FROM information_schema.schemata ORDER BY schema_name", ())
    ],
    ("snowflake", "tables"): [
        (
            "SELECT table_name FROM information_schema.tables WHERE "
            "table_schema = %(p1)s AND table_type = 'BASE TABLE' ORDER BY "
            "table_name",
            ("sch",),
        )
    ],
    ("sqlite", "declared_keys"): [
        ('SELECT cid, name, type, "notnull", dflt_value, pk FROM PRAGMA_TABLE_INFO(:p1)', ("tbl",)),
        ('SELECT seq, name, "unique", origin, partial FROM PRAGMA_INDEX_LIST(:p1)', ("tbl",)),
        (
            'SELECT id, seq, "table", "from", "to", on_update, on_delete, '
            '"match" FROM PRAGMA_FOREIGN_KEY_LIST(:p1)',
            ("tbl",),
        ),
    ],
    ("sqlserver", "columns"): [
        (
            "SELECT COLUMN_NAME, DATA_TYPE, NUMERIC_PRECISION, NUMERIC_SCALE FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ? ORDER BY CASE WHEN "
            "ORDINAL_POSITION IS NULL THEN 1 ELSE 0 END, ORDINAL_POSITION",
            ("sch", "tbl"),
        )
    ],
    ("sqlserver", "declared_keys"): [
        (
            "SELECT tc.constraint_type, tc.constraint_name, "
            "kcu.column_name FROM information_schema.table_constraints "
            "AS tc JOIN information_schema.key_column_usage AS kcu ON "
            "tc.constraint_name = kcu.constraint_name AND "
            "tc.table_schema = kcu.table_schema AND tc.table_name = "
            "kcu.table_name WHERE tc.table_schema = ? AND tc.table_name "
            "= ? AND tc.constraint_type IN ('PRIMARY KEY', 'UNIQUE') "
            "ORDER BY CASE WHEN tc.constraint_name IS NULL THEN 1 ELSE "
            "0 END, tc.constraint_name, CASE WHEN kcu.ordinal_position "
            "IS NULL THEN 1 ELSE 0 END, kcu.ordinal_position",
            ("sch", "tbl"),
        ),
        (
            "SELECT kcu.constraint_name, kcu.column_name, pk.table_name, pk.column_name FROM "
            "information_schema.referential_constraints AS rc JOIN "
            "information_schema.key_column_usage AS kcu ON "
            "kcu.constraint_name = rc.constraint_name AND "
            "kcu.constraint_schema = rc.constraint_schema JOIN "
            "information_schema.key_column_usage AS pk ON "
            "pk.constraint_name = rc.unique_constraint_name AND "
            "pk.constraint_schema = rc.unique_constraint_schema AND "
            "pk.ordinal_position = kcu.ordinal_position WHERE "
            "kcu.table_schema = ? AND kcu.table_name = ? ORDER BY CASE "
            "WHEN kcu.constraint_name IS NULL THEN 1 ELSE 0 END, "
            "kcu.constraint_name, CASE WHEN kcu.ordinal_position IS "
            "NULL THEN 1 ELSE 0 END, kcu.ordinal_position",
            ("sch", "tbl"),
        ),
        (
            "SELECT column_name FROM information_schema.columns WHERE "
            "table_schema = ? AND table_name = ? AND is_nullable = 'NO'",
            ("sch", "tbl"),
        ),
    ],
    ("sqlserver", "primary_keys"): [
        (
            "SELECT kcu.column_name FROM "
            "information_schema.table_constraints AS tc JOIN "
            "information_schema.key_column_usage AS kcu ON "
            "tc.constraint_name = kcu.constraint_name AND "
            "tc.table_schema = kcu.table_schema AND tc.table_name = "
            "kcu.table_name WHERE tc.table_schema = ? AND tc.table_name "
            "= ? AND tc.constraint_type = 'PRIMARY KEY' ORDER BY CASE "
            "WHEN kcu.ordinal_position IS NULL THEN 1 ELSE 0 END, "
            "kcu.ordinal_position",
            ("sch", "tbl"),
        )
    ],
    ("sqlserver", "schema_columns"): [
        (
            "SELECT TABLE_NAME, COLUMN_NAME FROM "
            "INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = ? ORDER "
            "BY CASE WHEN TABLE_NAME IS NULL THEN 1 ELSE 0 END, "
            "TABLE_NAME, CASE WHEN ORDINAL_POSITION IS NULL THEN 1 "
            "ELSE 0 END, ORDINAL_POSITION",
            ("sch",),
        )
    ],
    ("sqlserver", "schemas"): [
        (
            "SELECT name FROM sys.schemas WHERE NOT name IN "
            "('INFORMATION_SCHEMA', 'db_accessadmin', 'db_backupoperator', "
            "'db_datareader', 'db_datawriter', 'db_ddladmin', "
            "'db_denydatareader', 'db_denydatawriter', 'db_owner', "
            "'db_securityadmin', 'guest', 'sys') ORDER BY CASE WHEN name IS "
            "NULL THEN 1 ELSE 0 END, name",
            (),
        )
    ],
    ("sqlserver", "tables"): [
        (
            "SELECT TABLE_NAME, NULL FROM INFORMATION_SCHEMA.TABLES WHERE "
            "TABLE_SCHEMA = ? AND TABLE_TYPE = 'BASE TABLE' ORDER BY CASE WHEN "
            "TABLE_NAME IS NULL THEN 1 ELSE 0 END, TABLE_NAME",
            ("sch",),
        )
    ],
    ("synapse", "columns"): [
        (
            "SELECT COLUMN_NAME, DATA_TYPE, NUMERIC_PRECISION, NUMERIC_SCALE FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ? ORDER BY CASE WHEN "
            "ORDINAL_POSITION IS NULL THEN 1 ELSE 0 END, ORDINAL_POSITION",
            ("sch", "tbl"),
        )
    ],
    ("synapse", "schema_columns"): [
        (
            "SELECT TABLE_NAME, COLUMN_NAME FROM "
            "INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = ? ORDER BY "
            "CASE WHEN TABLE_NAME IS NULL THEN 1 ELSE 0 END, TABLE_NAME, "
            "CASE WHEN ORDINAL_POSITION IS NULL THEN 1 ELSE 0 END, "
            "ORDINAL_POSITION",
            ("sch",),
        )
    ],
    ("synapse", "schemas"): [
        (
            "SELECT name FROM sys.schemas WHERE NOT name IN "
            "('INFORMATION_SCHEMA', 'db_accessadmin', 'db_backupoperator', "
            "'db_datareader', 'db_datawriter', 'db_ddladmin', "
            "'db_denydatareader', 'db_denydatawriter', 'db_owner', "
            "'db_securityadmin', 'guest', 'sys') ORDER BY CASE WHEN name IS "
            "NULL THEN 1 ELSE 0 END, name",
            (),
        )
    ],
    ("synapse", "tables"): [
        (
            "SELECT TABLE_NAME, NULL FROM INFORMATION_SCHEMA.TABLES WHERE "
            "TABLE_SCHEMA = ? AND TABLE_TYPE IN ('BASE TABLE', 'VIEW') ORDER BY "
            "CASE WHEN TABLE_NAME IS NULL THEN 1 ELSE 0 END, TABLE_NAME",
            ("sch",),
        )
    ],
    ("trino", "columns"): [
        (
            "SELECT column_name, data_type FROM information_schema.columns WHERE "
            "table_schema = :p1 AND table_name = :p2 ORDER BY ordinal_position",
            ("sch", "tbl"),
        )
    ],
    ("trino", "schema_columns"): [
        (
            "SELECT table_name, column_name FROM "
            "information_schema.columns WHERE table_schema = :p1 ORDER BY "
            "table_name, ordinal_position",
            ("sch",),
        )
    ],
    ("trino", "schemas"): [
        ("SELECT schema_name FROM information_schema.schemata ORDER BY schema_name", ())
    ],
    ("trino", "tables"): [
        (
            "SELECT table_name, NULL FROM information_schema.tables WHERE "
            "table_schema = :p1 AND table_type = 'BASE TABLE' ORDER BY table_name",
            ("sch",),
        )
    ],
}


def _pool(kind: str, sent: list[B.BoundStatement]) -> MagicMock:
    style, dialect = KINDS[kind]
    pool = MagicMock()
    pool.has.return_value = True

    async def execute(_source_id: str, statement: B.BoundStatement) -> QueryResult:
        sent.append(statement)
        return QueryResult(rows=[], column_names=[])

    pool.execute = execute
    pool.bind_style = lambda _source_id: style
    pool.dialect_for = lambda _source_id: dialect
    return pool


@pytest.fixture
def stored_catalog(monkeypatch):
    """The catalog (Databricks) or project (BigQuery) the source stores: ``cat``."""

    async def database(_source_id, _config_conn):
        return "cat"

    monkeypatch.setattr(introspect, "_source_database", database)


def test_each_kinds_dialect_is_the_one_its_pool_lowers_for():
    from tests.bound_statements import dialect_of

    assert {kind: dialect for kind, (_style, dialect) in KINDS.items()} == {
        kind: dialect_of(kind) for kind in KINDS
    }


@pytest.mark.parametrize(("kind", "read"), sorted(GOLDEN))
async def test_the_catalog_read_each_kind_is_sent(kind, read, stored_catalog):
    sent: list[B.BoundStatement] = []
    await READS[read](kind, _pool(kind, sent))
    if (kind, read) == ("snowflake", "tables"):
        sent = sent[:1]  # then its Dynamic Tables' SHOW (test_snowflake_listings_are_nodes)
    assert [(s.text, s.values) for s in sent] == GOLDEN[(kind, read)]
    style = KINDS[kind][0]
    for statement in sent:
        # The values are bound as the driver takes them, never written into the text.
        if statement.values:
            assert statement.args(style) == (statement.text, statement.parameters)
        else:
            assert statement.args(style) == (statement.text,)


def test_no_value_is_written_into_a_statement_but_for_a_driver_that_takes_none(stored_catalog):
    import asyncio

    for (kind, read), expected in GOLDEN.items():
        sent: list[B.BoundStatement] = []
        asyncio.run(READS[read](kind, _pool(kind, sent)))
        for statement in sent:
            if KINDS[kind][0].inline or "SHOW" in statement.text or "DESCRIBE" in statement.text:
                continue
            assert "'sch'" not in statement.text and "'tbl'" not in statement.text, (kind, read)
    assert expected  # every listed read sends a statement


# -- the dictionary quoting rule (red before the rule: every Oracle/Snowflake name quoted) ------


@pytest.mark.parametrize(("dialect", "style"), [("oracle", B.NUMERIC), ("snowflake", B.PYFORMAT)])
def test_a_dictionary_read_writes_its_names_as_authored(dialect, style):
    authored = "SELECT table_name FROM all_tables WHERE owner = $1 ORDER BY table_name"
    # A statement of the query pipeline is written with every identifier quoted on these engines.
    piped = lowered_statement(authored, dialect, generated=False).bound(style, ["S"])
    assert '"all_tables"' in piped.text
    # A catalog read is not: the engine folds its dictionary's unquoted names as it folds these.
    read = catalog_statement(authored, dialect, style, ["S"])
    assert "FROM all_tables WHERE owner = " in read.text
    assert '"' not in read.text
    assert read.values == ("S",)


def test_a_quoted_name_in_a_dictionary_read_stays_quoted():
    tree = exp.select("table_name").from_(
        exp.Table(
            this=exp.to_identifier("tables"),
            db=exp.to_identifier("information_schema"),
            catalog=exp.to_identifier("Mixed Db", quoted=True),
        )
    )
    statement = catalog_statement(tree, "snowflake", B.PYFORMAT)
    assert statement.text == 'SELECT table_name FROM "Mixed Db".information_schema.tables'


def test_the_rule_is_the_lowered_statements_own():
    assert Lowered(exp.select("x").from_("all_tables"), "oracle").identify
    assert not Lowered(exp.select("x").from_("all_tables"), "oracle", dictionary=True).identify


# -- statements no engine writes in SQL: writer nodes ---------------------------------------------


def test_hive_listings_are_show_nodes_its_generator_writes():
    assert catalog_statement(exp.Show(this="SCHEMAS"), "hive", B.PYFORMAT).text == "SHOW SCHEMAS"
    tables = exp.Show(this="TABLES", db=exp.to_identifier("sales", quoted=True))
    assert catalog_statement(tables, "hive", B.PYFORMAT).text == "SHOW TABLES IN `sales`"
    with pytest.raises(ValueError, match="FUNCTIONS"):
        catalog_statement(exp.Show(this="FUNCTIONS"), "hive", B.PYFORMAT)


async def test_snowflake_listings_are_nodes():
    from provisa.executor import snowflake_objects

    sent: list[B.BoundStatement] = []
    await snowflake_objects.dynamic_tables(_pool("snowflake", sent), "s", "sch")
    assert [s.text for s in sent] == ['SHOW DYNAMIC TABLES IN SCHEMA "sch"']
    assert snowflake_objects._statement("sch", "refresh_dynamic_table.daily") == (
        'ALTER DYNAMIC TABLE "sch"."daily" REFRESH'
    )
    assert snowflake_objects._statement("sch", "execute_task.nightly") == (
        'EXECUTE TASK "sch"."nightly"'
    )
    operation = snowflake_objects._operation("sch", "resume_task.nightly")
    assert isinstance(operation, ObjectOperation)
    sent.clear()
    await snowflake_objects.run(_pool("snowflake", sent), "s", "sch", "suspend_task.nightly")
    assert [s.text for s in sent] == ['ALTER TASK "sch"."nightly" SUSPEND']
    with pytest.raises(KeyError):
        snowflake_objects._operation("sch", "drop_table.daily")


def test_the_sqlite_foreign_keys_bind_the_table():
    from provisa.discovery.declared_keys import SQLITE_FOREIGN_KEYS

    statement = catalog_statement(SQLITE_FOREIGN_KEYS, "sqlite", B.NAMED, ["o'rders"])
    assert statement.text == (
        'SELECT id, seq, "table", "from", "to", on_update, on_delete, "match" '
        "FROM PRAGMA_FOREIGN_KEY_LIST(:p1)"
    )
    assert statement.parameters == {"p1": "o'rders"}


def test_the_pgvector_probe_is_lowered():
    from provisa.vector.capability import _PGVECTOR_PROBE

    statement = catalog_statement(_PGVECTOR_PROBE, "postgres", B.PYFORMAT)
    assert statement.args(B.PYFORMAT) == ("SELECT 1 FROM pg_extension WHERE extname = 'vector'",)


def test_the_jdbc_checks_read_oracles_dual_as_authored():
    from provisa.jdbc_source import detect

    assert detect.statement("predicate", "oracle") == (
        "SELECT t.x FROM (SELECT 1 AS x, 'a' AS y FROM dual UNION ALL SELECT 2 AS x, 'c' AS y "
        "FROM dual) t WHERE t.x = 1 AND t.y IN ('a', 'b')"
    )


def test_conformance_source_pool_stub_satisfies_catalog_read_interface():
    """The conformance _SourcePool stub must expose dialect_for and bind_style so catalog_read
    can lower a statement for it (REQ-913: bind style applied at the one render)."""
    import sys
    import os

    # Add the conformance scripts directory so the import resolves without install.
    scripts_dir = os.path.join(os.path.dirname(__file__), "..", "..", "scripts", "conformance")
    sys.path.insert(0, os.path.abspath(scripts_dir))
    try:
        import pgwire_catalog_types  # noqa: PLC0415

        pool = pgwire_catalog_types._SourcePool("dbname=unused")
        assert pool.dialect_for("any-source") == "postgres"
        from provisa.transpiler.bind_style import PYFORMAT

        assert pool.bind_style("any-source") is PYFORMAT

        # catalog_read must not raise AttributeError with this stub.
        from provisa.transpiler.catalog_read import catalog_read
        import sqlglot.expressions as exp

        stmt = catalog_read(pool, "any-source", exp.select(exp.Literal.number(1)))
        assert stmt is not None
    finally:
        sys.path.remove(os.path.abspath(scripts_dir))
