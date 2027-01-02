# Copyright (c) 2026 Kenneth Stott
# Canary: 9f1a2b3c-4d5e-6f7a-8b9c-0d1e2f3a4b5c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Native source introspection helpers for available_schemas / available_tables.

Returns None when no native path exists — caller falls back to the engine.
"""

# Requirements: REQ-012, REQ-250, REQ-252, REQ-295, REQ-307, REQ-314, REQ-322, REQ-147, REQ-887
# complexity-gate: allow-ble=5 reason="best-effort source-schema introspection: GraphQL SDL parse, protobuf descriptor parse, and pg_proc routine-catalog read each return empty/None on any failure over an external/pluggable source, so a source that cannot be introspected yields no discovered schema rather than aborting source registration"

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any


import json
from collections.abc import Collection, Iterator

import sqlglot
import sqlglot.expressions as exp
from sqlalchemy import select

from provisa.codesource.languages import CODE_SOURCE_TYPES
from provisa.core.procedure import IN, INOUT, OUT, ProcedureParameter, is_the_databases_own
from provisa.transpiler.catalog_read import catalog_read
from provisa.transpiler.procedure_call import DIALECTS
from provisa.core.org_settings import graphql_remote_max_rows
from provisa.core.schema_org import kafka_topics, sources

if TYPE_CHECKING:
    from provisa.cassandra.fetch import CassandraConnection
    from provisa.core.ir_types import ColumnTyping
    from provisa.elasticsearch.fetch import ESConnection
    from provisa.prometheus.fetch import PrometheusConnection
    from provisa.redis.fetch import RedisConnection
    from provisa.api.admin.types import AvailableTableType
    from provisa.core.database import Connection
    from provisa.executor.pool import SourceHandles


async def _source_database(source_id: str, config_conn: "Connection") -> str:
    """The source's stored ``database`` field — Databricks (Unity Catalog name) and BigQuery
    (project) need it to qualify ``information_schema``; unlike postgresql/trino, their connection
    has no single ambient default catalog the way a plain ``information_schema.schemata`` query
    could rely on."""
    result = await config_conn.execute_core(
        select(sources.c.database).where(sources.c.id == source_id)
    )
    row = result.fetchone()
    return row[0] if row and row[0] else ""


_MYSQL_SYSTEM_DBS = {"information_schema", "mysql", "performance_schema", "sys"}
_SQLSERVER_SYSTEM_SCHEMAS = {
    "sys",
    "INFORMATION_SCHEMA",
    "guest",
    "db_owner",
    "db_accessadmin",
    "db_securityadmin",
    "db_ddladmin",
    "db_backupoperator",
    "db_datareader",
    "db_datawriter",
    "db_denydatareader",
    "db_denydatawriter",
}
_PG_SYSTEM_SCHEMAS = {"information_schema", "pg_catalog", "pg_toast"}
# The source types that speak PostgreSQL's wire protocol and expose its information_schema shape.
_POSTGRES_WIRE = ("postgresql", "cockroachdb", "yugabytedb", "greenplum", "redshift")
# information_schema.columns.data_type values that are markers, not type names: an array, and an
# enum, a domain or a composite.
_PG_ARRAY = "ARRAY"
_PG_USER_DEFINED = "USER-DEFINED"
# The PostgreSQL forks, whose pg_catalog states what information_schema's markers hide (REQ-1965):
# the element type of an array (format_type) and whether a user-defined type is a composite.
_PG_CATALOG_KINDS = ("postgresql", "greenplum", "yugabytedb")
#: REQ-913: its two values are the schema ($1) and the table ($2).
_PG_COLUMN_TYPES_SQL = (
    "SELECT c.column_name, c.data_type, c.udt_name, "
    "pg_catalog.format_type(a.atttypid, a.atttypmod), t.typtype "
    "FROM information_schema.columns c "
    "JOIN pg_catalog.pg_namespace n ON n.nspname = c.table_schema "
    "JOIN pg_catalog.pg_class r ON r.relnamespace = n.oid AND r.relname = c.table_name "
    "JOIN pg_catalog.pg_attribute a ON a.attrelid = r.oid AND a.attname = c.column_name "
    "JOIN pg_catalog.pg_type t ON t.oid = a.atttypid "
    "WHERE c.table_schema = $1 AND c.table_name = $2 ORDER BY c.ordinal_position"
)
# What each domain column of a table is underneath, in the same columns: its base type, through a
# domain over a domain, with the size the innermost declares (REQ-826: a domain is judged by its
# base type). The markers are information_schema's: an array, and a type of no pg_catalog name.
_PG_DOMAIN_BASES_SQL = (
    "WITH RECURSIVE base AS ("
    "SELECT a.attname AS column_name, t.typbasetype AS typid, t.typtypmod AS typmod "
    "FROM pg_catalog.pg_attribute a "
    "JOIN pg_catalog.pg_class r ON r.oid = a.attrelid "
    "JOIN pg_catalog.pg_namespace n ON n.oid = r.relnamespace "
    "JOIN pg_catalog.pg_type t ON t.oid = a.atttypid "
    "WHERE n.nspname = $1 AND r.relname = $2 AND a.attnum > 0 AND NOT a.attisdropped "
    "AND t.typtype = 'd' "
    "UNION ALL SELECT b.column_name, t.typbasetype, t.typtypmod "
    "FROM base b JOIN pg_catalog.pg_type t ON t.oid = b.typid WHERE t.typtype = 'd') "
    "SELECT b.column_name, "
    "CASE WHEN t.typelem <> 0 AND t.typlen = -1 THEN 'ARRAY' "
    "WHEN n.nspname = 'pg_catalog' THEN pg_catalog.format_type(t.oid, NULL) "
    "ELSE 'USER-DEFINED' END, "
    "t.typname, pg_catalog.format_type(t.oid, b.typmod), t.typtype "
    "FROM base b JOIN pg_catalog.pg_type t ON t.oid = b.typid "
    "JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace WHERE t.typtype <> 'd'"
)
_PG_DOMAIN = "d"  # pg_type.typtype of a domain
# The other kinds that speak the wire protocol list only information_schema's own columns; an
# array's element is read from udt_name (``_int4``).
_PG_WIRE_COLUMN_TYPES_SQL = (
    "SELECT column_name, data_type, udt_name, NULL, NULL, numeric_precision, numeric_scale "
    "FROM information_schema.columns "
    "WHERE table_schema = $1 AND table_name = $2 ORDER BY ordinal_position"
)
# Redshift is a Postgres 8.0 fork — same wire protocol and catalog shape as _PG_SYSTEM_SCHEMAS,
# plus its own pg_internal schema (holds temp tables), which upstream Postgres doesn't have.
_REDSHIFT_SYSTEM_SCHEMAS = _PG_SYSTEM_SCHEMAS | {"pg_internal"}
# REQ-1768: "public" was excluded here (2026-06-07) to hide Provisa's own control-plane schema when
# its backing Postgres was registered as a "postgresql"-type data source. That rationale is now
# stale: the 2026-06-26 multi-tenancy migration moved Provisa's own tables into "platform"/"audit"
# and per-org "org_<id>" schemas, and is_provisa_internal() (below) already excludes those from
# every native_schemas caller (schema_query.py). Excluding "public" unconditionally instead hid the
# default schema of every genuine external PostgreSQL source — the schema real Postgres data lives
# in for the overwhelming majority of installations — leaving the schema picker permanently empty
# for any newly-registered postgresql source. Never caught before REQ-1768 added the first e2e test
# that actually registers a plain postgresql source through the UI.
_TRINO_SYSTEM_SCHEMAS = {"information_schema"}
# REQ-1753: HANA's own catalog schemas (SYS.SCHEMAS), never a user's data. "SYSTEM" is
# deliberately NOT here — it is the SYSTEM user's own default schema, exactly where an operator's
# tables typically live (verified live this session), not a HANA-internal one.
_SAPHANA_SYSTEM_SCHEMAS = {
    "SYS",
    "PUBLIC",
    "_SYS_BI",
    "_SYS_BIC",
    "_SYS_REPO",
    "_SYS_STATISTICS",
    "_SYS_TASK",
    "_SYS_XS",
    "_SYS_AFL",
    "_SYS_EPM",
    "HANA_XS_BASE",
    "SAP_REST_API",
}

# Oracle's built-in accounts (a schema IS a user in Oracle). SYSTEM is deliberately NOT in this
# set even though it's one of Oracle's own accounts: demo/sources/oracle/prime.py creates
# widgets(id, name) directly under SYSTEM (matching source-to-query-generic-rdbms.spec.ts's own
# REQ-1744 precedent, schema "SYSTEM"/table "WIDGETS") rather than a dedicated application user —
# excluding it here would make the demo fixture's own table permanently unreachable through the
# picker. A real deployment should still use its own dedicated user, but the picker has no way to
# tell "SYSTEM used deliberately" from "SYSTEM used by convention" apart from this fixture's own
# choice, so it stays visible. Non-exhaustive by design (an on-prem Oracle install accumulates
# more of these via optional components) but covers every OTHER account a stock
# gvenzl/oracle-free image ships.
_ORACLE_SYSTEM_SCHEMAS = {
    "SYS",
    "OUTLN",
    "XDB",
    "ANONYMOUS",
    "APPQOSSYS",
    "AUDSYS",
    "CTXSYS",
    "DBSNMP",
    "DBSFWUSER",
    "DIP",
    "DVSYS",
    "DVF",
    "GGSYS",
    "GSMADMIN_INTERNAL",
    "GSMCATUSER",
    "GSMUSER",
    "LBACSYS",
    "MDDATA",
    "MDSYS",
    "OJVMSYS",
    "OLAPSYS",
    "ORACLE_OCM",
    "ORDDATA",
    "ORDPLUGINS",
    "ORDSYS",
    "REMOTE_SCHEDULER_AGENT",
    "SI_INFORMTN_SCHEMA",
    "SYSBACKUP",
    "SYSDG",
    "SYSKM",
    "SYSRAC",
    "WMSYS",
    "XS$NULL",
}

# -- catalog reads (REQ-913) ---------------------------------------------------------------------
#
# Each catalog read is authored once in PostgreSQL SQL, its values $1 ... $N, and lowered for the
# source's dialect through the one render (``catalog_read``): its dictionary names are written as
# authored, and its values are bound by the driver, never written into the text.


def _names_except(column: str, relation: str, excluded: Collection[str]) -> exp.Select:
    """``SELECT column FROM relation`` without the ``excluded`` names, in order of the name."""
    return (
        exp.select(column, dialect="postgres")
        .from_(relation, dialect="postgres")
        .where(exp.column(column).isin(*sorted(excluded)).not_())
        .order_by(column, dialect="postgres")
    )


def _qualified(pg_sql: str, *qualifiers: str) -> exp.Expr:
    """``pg_sql``, whose one relation is a catalog view, with that relation qualified by the
    names ``qualifiers`` (outermost first: a Databricks catalog, a BigQuery project and dataset),
    each a quoted identifier."""
    # REQ-913: the author's statement, read once where it is authored.
    tree = sqlglot.parse_one(pg_sql, read="postgres")
    table = tree.find(exp.Table)
    if table is None:
        raise ValueError(f"no relation to qualify in {pg_sql!r}")
    parts: list[exp.Expr] = [exp.to_identifier(q, quoted=True) for q in qualifiers]
    parts += [part.copy() for part in table.parts]
    if len(parts) > 3:
        # A name of more than three parts (BigQuery's project.dataset.INFORMATION_SCHEMA.VIEW)
        # keeps its tail as one dotted relation, as SQLGlot reads it.
        parts = [parts[0], parts[1], exp.Dot.build(parts[2:])]
    table.set("this", parts[-1])
    table.set("db", parts[-2] if len(parts) > 1 else None)
    table.set("catalog", parts[-3] if len(parts) > 2 else None)
    return tree


def _relation(*names: str) -> exp.Table:
    """The relation ``names`` (outermost first), each a quoted identifier."""
    *outer, name = names
    return exp.Table(
        this=exp.to_identifier(name, quoted=True),
        db=exp.to_identifier(outer[-1], quoted=True) if outer else None,
        catalog=exp.to_identifier(outer[-2], quoted=True) if len(outer) > 1 else None,
    )


PROVISA_INTERNAL_SCHEMAS: frozenset[str] = frozenset(
    {
        "platform",
        "audit",
    }
)


def _jdbc_source_driver(pool: "SourceHandles", source_id: str):  # REQ-2191
    """A JDBC source's driver, which lists what its database holds through its dialect."""
    from provisa.executor.drivers.jdbc_source import JdbcSourceDriver

    driver = pool.get(source_id)
    if not isinstance(driver, JdbcSourceDriver):
        raise TypeError(f"source {source_id!r} is not served by the JDBC driver")
    return driver


def is_provisa_internal(schema: str) -> bool:
    """True for any provisa-managed schema that should be hidden from users."""
    return schema in PROVISA_INTERNAL_SCHEMAS or schema.startswith("org_")


PROVISA_INTERNAL_TABLES: frozenset[str] = frozenset(
    {
        "sources",
        "domains",
        "naming_rules",
        "registered_tables",
        "table_columns",
        "relationships",
        "roles",
        "rls_rules",
        "materialized_views",
        "mv_build_state",
        "mv_refresh_log",
        "relationship_candidates",
        "kafka_sources",
        "kafka_topics",
        "api_sources",
        "api_endpoints",
        "live_query_state",
        "tracked_functions",
        "tracked_webhooks",
        "table_meta_links",
        "file_source_mtimes",
        "orgs",
        "user_profiles",
        "user_org_memberships",
        "local_users",
        "user_role_assignments",
        "org_invites",
        "query_audit_log",
        "query_audit_start",
        "query_audit_gap",
        "tenants",
        "tenant_config",
        "source_catalog_cache",
        "iceberg_tables",
        "iceberg_namespace_properties",
    }
)


async def native_schemas(  # REQ-012, REQ-250, REQ-252
    source_id: str,
    source_type: str,
    pool: "SourceHandles",
    config_conn: "Connection",
) -> list[str] | None:
    """Return schema list via native introspection or None to fall back to the engine."""
    t = source_type.lower()
    if t == "athena":
        return await _native_schemas_athena(source_id)

    if t in ("graphql", "graphql_remote"):
        return ["graphql"]

    if t in ("grpc", "grpc_remote"):
        # The schema a gRPC source's tables are registered under, so a table picked here is
        # registered where its readers look for it.
        return ["grpc_remote"]

    if t == "kafka":
        # REQ-147's kafka_topics/kafka_sources catalog is populated ONLY by _process_kafka_sources
        # (app_loaders.py) at boot from static config — never by the dynamic Sources-form/
        # Register-Table-form UI flow REQ-1739/1745 added for rss/websocket/ingest. A kafka source
        # created through that UI flow has zero kafka_topics rows: this is a DATA state, not a
        # different engine or a different source type — a source is engine-agnostic regardless of
        # how it was provisioned, so the dispatch here reads that state instead of assuming every
        # kafka source is config-declared. Pre-declared topics keep the "kafka" schema (unchanged,
        # REQ-147); a source with none falls through to the same "default" placeholder pattern
        # rss/websocket/ingest use (REQ-1766) — the picker isn't permanently empty either way.
        has_topics = await config_conn.execute_core(
            select(kafka_topics.c.id).where(kafka_topics.c.source_id == source_id).limit(1)
        )
        return ["kafka"] if has_topics.fetchone() else ["default"]

    if t == "neo4j":
        return ["neo4j"]

    if t == "sparql":
        return ["sparql"]

    if t == "quickbooks":
        return ["default"]  # REQ-2197: one schema; an entity is the table

    if t == "elasticsearch":
        return ["default"]  # REQ-1672: one schema; the index is the table

    if t in CODE_SOURCE_TYPES:
        return ["default"]  # REQ-1984, REQ-1993: one schema; a @table function is the table

    if t == "cosmosdb":  # REQ-1982: the source's database; a container is the table
        from provisa.api.app import state as _state
        from provisa.cosmosdb import introspect as _cosmos

        return await _cosmos.schemas(_state, source_id)

    if t == "mongodb":  # REQ-1730: the source's database; a collection is the table
        from provisa.api.app import state as _state
        from provisa.mongodb import introspect as _mongo

        return await _mongo.schemas(_state, source_id)

    if t == "qdrant":  # REQ-1983: one schema; a collection is the table
        from provisa.api.app import state as _state
        from provisa.qdrant import introspect as _qdrant

        return await _qdrant.schemas(_state, source_id)

    if t == "redis":
        return ["default"]  # REQ-1675: one schema; a key prefix is the table

    if t == "cassandra":
        return await _native_schemas_cassandra(source_id, config_conn)  # REQ-1676: keyspaces

    if t == "prometheus":
        return ["default"]  # REQ-1689: the connector's fixed schema; a metric is the table

    if t == "pinot":
        return ["default"]  # REQ-1730: Pinot tables live in Trino's implicit "default" schema too

    if t == "druid":
        return ["druid"]  # REQ-1730: Druid's own fixed INFORMATION_SCHEMA.TABLES schema name

    if t == "hive_s3":
        row = await _es_source_row(source_id, config_conn)
        if row is None:
            return None
        import asyncio as _asyncio

        from provisa.hive.fetch import HiveS3Connection, list_schemas

        conn = HiveS3Connection.build(row.get("database"), row.get("mapping") or {})
        return await _asyncio.to_thread(list_schemas, conn)

    if t == "openapi":
        return ["openapi"]

    if t == "dbt":  # REQ-2228: the schemas its models are built in
        from provisa.api.admin._dbt_table_registration import offered_schemas

        return await offered_schemas(source_id, config_conn)

    if t == "sqlite":
        return ["main"]

    # REQ-1732: csv/parquet (the standalone SourceType, distinct from the `files` directory
    # crawler above) map to exactly ONE DuckDB view per source (DuckDBCsvConnector/
    # DuckDBParquetConnector's "view_ddl", never an "attach" — duckdb_runtime.py's
    # _attached_alias deliberately returns None for it, since there's no nested database to list
    # schemas/tables from). "main" is a fixed placeholder schema, matching sqlite's single-
    # namespace convention, so the picker has something to select rather than showing empty.
    # REQ-1743: delta_lake/iceberg (DuckDBDeltaConnector/DuckDBIcebergConnector) are SCAN-mechanism
    # connectors exactly like csv/parquet above — one view_ddl per source, no ATTACH. The REQ-1673
    # seam (duckdb_runtime._attached_alias) deliberately returns None for a view_ddl source since
    # there is no attached database to list schemas/tables from, so introspect_schemas/
    # introspect_tables come back `[]` (not None) and available_schemas/available_tables would
    # short-circuit on that empty list before ever reaching the engine-catalog fallback — the
    # schema/table pickers would stay permanently empty and Register Table could never complete
    # for these two types. Same fix as REQ-1732: a fixed "main" placeholder schema.
    if t in ("csv", "parquet", "delta_lake", "iceberg"):
        return ["main"]

    # REQ-1742: google_sheets (DuckDBGsheetsConnector, connector_duckdb.py) is a SCAN-mechanism
    # source exactly like csv/parquet above — one DuckDB view per source
    # (``CREATE VIEW "<id>" AS SELECT * FROM read_gsheet(...)``), never an "attach", so
    # duckdb_runtime.py's ``_attached_alias`` returns None for it and the REQ-1673 introspection
    # seam has no database to list schemas/tables from. Before this branch existed, google_sheets
    # fell all the way through to the RDBMS dispatch below, which requires a `pool.has(source_id)`
    # driver pool entry google_sheets never has, returning None — the Register Table form's schema
    # picker was empty for every google_sheets source, with no way to ever register a table on one
    # through the UI. "main" matches csv/parquet's fixed placeholder-schema convention.
    if t == "google_sheets":
        return ["main"]

    # REQ-1745: rss/websocket/ingest (REQ-1739's UI-newly-reachable streaming types) are
    # MATERIALIZE_ONLY with no live-scannable relation — like elasticsearch/redis/prometheus above,
    # a fixed "default" schema gives the Register Table picker something to select. Without this
    # branch, available_schemas fell through to the introspect_schemas seam, which returns [] for a
    # source with no ATTACH/view_ddl connector detail — the picker never populated and no table
    # could ever be registered against these types at all.
    # kafka deliberately excluded: it already has its own dispatch above this function's `t ==
    # "kafka"` branch (REQ-147, backed by the kafka_topics/kafka_sources catalog tables) — a
    # SEPARATE, Trino-connector-backed mechanism that always intercepts kafka regardless of engine.
    if t in ("rss", "websocket", "ingest", "logs"):  # REQ-1996: a log has no schema of its own
        return ["default"]

    # REQ-1923: a mailbox has no schema of its own; its canonical tables are listed under one.
    if t == "google_workspace":
        from provisa.google_workspace.loader import SCHEMA

        return [SCHEMA]
    if t == "microsoft_365":
        from provisa.microsoft365.loader import SCHEMA

        return [SCHEMA]

    if t in ("files", "servicenow", "jira"):
        # Schema is always the sql-normalised source-id (matches pgwire_replica.schema_name())
        return [source_id.replace("-", "_")]

    if t == "govdata":
        # AskAmerica: the schemas the source lists (``federation.askamerica.schemas``), each a
        # schema of its adapter's one database.
        result = await config_conn.execute_core(
            select(sources.c.database).where(sources.c.id == source_id)
        )
        row = result.fetchone()
        if row and row[0]:
            return [s.strip().lower() for s in row[0].split(",") if s.strip()]
        return []

    # RDBMS — requires a live driver in source_pools
    if not pool.has(source_id):
        return None

    # Let introspection errors propagate — swallowing them here masks a real
    # source failure as an empty schema list.
    if t in ("postgresql", "cockroachdb", "yugabytedb", "greenplum"):
        # cockroachdb/yugabytedb/greenplum speak the identical Postgres wire protocol (same
        # grouping trino_connectors.py's _TRINO_JDBC_TYPES already uses for their Trino catalog) —
        # were missing from this tuple, so each fell through to `return None`, then
        # available_schemas' engine-catalog fallback silently returned [] (the catalog does not
        # exist pre-registration, discovery_fallback swallows the failure) — the schema picker was
        # permanently empty and Register Table could never complete for any of the three.
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                _names_except("schema_name", "information_schema.schemata", _PG_SYSTEM_SCHEMAS),
            ),
        )
        return [row[0] for row in result.rows]

    if t == "redshift":
        # Same fell-through-to-None gap as saphana/trino above — redshift's DIRECT driver is the
        # generic SQLAlchemyDriver (its descriptor's sqlalchemy_driver), so it never had a
        # dispatch branch here at all and the Register Table schema picker was permanently empty
        # under any engine other than Trino (verified live). Separate branch from the postgres-
        # wire group above because Redshift's own pg_internal schema (temp tables) isn't a
        # upstream-Postgres concept, so it needs its own exclude set.
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                _names_except(
                    "schema_name", "information_schema.schemata", _REDSHIFT_SYSTEM_SCHEMAS
                ),
            ),
        )
        return [row[0] for row in result.rows]

    if t == "oracle":
        # Oracle has no information_schema; ALL_USERS is the schema-equivalent catalog (a schema
        # IS a user in Oracle). Same fell-through-to-None gap as the postgres-wire group above —
        # missing here left the Register Table schema picker permanently empty for oracle.
        result = await pool.execute(
            source_id,
            catalog_read(
                pool, source_id, _names_except("username", "all_users", _ORACLE_SYSTEM_SCHEMAS)
            ),
        )
        return [row[0] for row in result.rows]

    if t == "clickhouse":
        # ClickHouse has no DuckDB ATTACH connector (connector_duckdb.py has none) and no
        # information_schema-based path — system.databases is its own catalog (a "database" is a
        # schema). Same fell-through-to-None gap as the postgres-wire/oracle groups above.
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                _names_except(
                    "name",
                    "system.databases",
                    ("system", "INFORMATION_SCHEMA", "information_schema"),
                ),
            ),
        )
        return [row[0] for row in result.rows]

    if t in ("mysql", "mariadb", "tidb", "singlestore"):
        # tidb speaks the identical MySQL wire protocol (REQ-950) — was missing from this tuple,
        # so a tidb source fell through to `return None` below, then available_schemas' engine-
        # catalog fallback silently returned [] (the catalog does not exist pre-registration,
        # discovery_fallback swallows the failure) — the schema picker was permanently empty.
        # REQ-913: information_schema.schemata lists what SHOW DATABASES lists, in SQL.
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT schema_name FROM information_schema.schemata ORDER BY schema_name",
            ),
        )
        return [row[0] for row in result.rows if row[0] not in _MYSQL_SYSTEM_DBS]

    if t == "sqlserver":
        result = await pool.execute(
            source_id,
            catalog_read(
                pool, source_id, _names_except("name", "sys.schemas", _SQLSERVER_SYSTEM_SCHEMAS)
            ),
        )
        return [row[0] for row in result.rows]

    if t == "jdbc":
        # REQ-2191: listed by the source's own SQLAlchemy dialect, which knows its catalog.
        if not pool.has(source_id):
            return None
        return await _jdbc_source_driver(pool, source_id).schema_names()

    if t == "saphana":
        # REQ-1753: saphana's direct driver is the generic SQLAlchemyDriver (its descriptor's
        # sqlalchemy_driver), same as trino's — $1, not ? or %s. SYS.SCHEMAS is HANA's own
        # catalog view (there is no information_schema); this branch was the missing piece that
        # made a saphana source connectable at all (REQ-1753's registry.py fix) but its schema
        # picker still empty without it.
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                _names_except("SCHEMA_NAME", "SYS.SCHEMAS", _SAPHANA_SYSTEM_SCHEMAS),
            ),
        )
        return [row[0] for row in result.rows]

    if t == "duckdb":
        # REQ-1746: DuckDBDriver.connect() (source_pools) opens the attached .duckdb file
        # DIRECTLY, so this connection always carries "system"/"temp" alongside the file's own
        # catalog (named after the file, e.g. "widgets") — every one of them has its own "main"
        # schema. An unfiltered information_schema.schemata scan returns "main" once per catalog
        # (verified live: 3x for a fresh file), which the Register Table schema picker then
        # renders as duplicate <option value="main"> entries (React key collision). Scope to the
        # file's own catalog — current_database() is the connection's default/current one, i.e.
        # the attached file itself, matching what native_tables' "duckdb" branch below then reads.
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT schema_name FROM information_schema.schemata "
                "WHERE catalog_name = current_database() ORDER BY schema_name",
            ),
        )
        return [row[0] for row in result.rows]

    # REQ-1732: trino-as-a-SOURCE (a remote coordinator Provisa reads directly and lands, distinct
    # from trino-as-ENGINE) has a real DIRECT driver (executor/drivers/registry.py's `_make_trino`,
    # SQLAlchemyDriver) and so a live SourcePool entry, but was missing from this dispatch — every
    # branch above it falls through to `return None`, and the generic engine-catalog fallback in
    # available_schemas queries the ACTIVE ENGINE's catalog for this source, which does not exist
    # until a table on it is registered (REQ-1673's "seam" only covers ATTACH-mechanism sources on
    # a native engine) — so a trino source's schema picker was empty before any table could ever be
    # registered on it. Trino's information_schema is ANSI-standard, same shape as postgresql's.
    if t == "trino":
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT schema_name FROM information_schema.schemata ORDER BY schema_name",
            ),
        )
        return [row[0] for row in result.rows if row[0] not in _TRINO_SYSTEM_SCHEMAS]

    # Same "no catalog exists pre-registration" gap as trino above, for the warehouse DIRECT
    # drivers (executor/drivers/snowflake.py, databricks.py, bigquery.py, mssql_warehouse.py —
    # REQ-987/988): on an engine that has no live ATTACH connector for these (e.g. DuckDB, which
    # only ever lands them via WarehouseNativeConnector), the REQ-1673 seam's _attached_alias has
    # no "attach" details to key off and always returns [] — so these 4 source types' Register
    # Table schema picker never showed anything until a table was registered by some other means.
    if t == "snowflake":
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT schema_name FROM information_schema.schemata ORDER BY schema_name",
            ),
        )
        return [row[0] for row in result.rows if row[0] != "INFORMATION_SCHEMA"]

    if t == "databricks":
        # Unity Catalog information_schema is catalog-qualified; the connection carries no default
        # catalog (databricks.py's DatabricksDriver.connect ignores `database`), so the source's
        # stored catalog name has to be read back to qualify the query.
        catalog = await _source_database(source_id, config_conn)
        if not catalog:
            return None
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                _qualified(
                    "SELECT schema_name FROM information_schema.schemata ORDER BY schema_name",
                    catalog,
                ),
            ),
        )
        return [row[0] for row in result.rows if row[0] != "information_schema"]

    if t == "bigquery":
        # BigQuery's project-level INFORMATION_SCHEMA.SCHEMATA lists every dataset in the project
        # (bigquery.py's BigQueryDriver.connect scopes the client to the source's project).
        project = await _source_database(source_id, config_conn)
        if not project:
            return None
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                _qualified("SELECT schema_name FROM INFORMATION_SCHEMA.SCHEMATA", project),
            ),
        )
        return sorted(row[0] for row in result.rows)

    if t == "hiveserver2":
        # REQ-1731 gap: hiveserver2 (executor/drivers/hive.py's HiveDriver) is a real DIRECT
        # driver, so it lives in source_pools like postgresql/mysql above, but had no dispatch
        # branch here — every RDBMS branch above it is an explicit `if t == ...`, so it fell to
        # `return None` and the generic engine-catalog fallback in available_schemas, which has no
        # ATTACH for hiveserver2 on a plain DuckDB core-lane engine. The Register Table schema
        # picker stayed permanently empty pre-registration — same class of gap already fixed above
        # for trino/snowflake/databricks/bigquery/saphana. Verified live against a stock HS2
        # (apache/hive:4.0.0): `SHOW SCHEMAS` returns one `database_name` column, same rows as
        # `SHOW DATABASES` (HS2 treats them as synonyms), no system schemas to exclude.
        # REQ-913: HS2 has no information_schema; its SHOW is SQLGlot's Show node (catalog_writers).
        result = await pool.execute(
            source_id, catalog_read(pool, source_id, exp.Show(this="SCHEMAS"))
        )
        return [row[0] for row in result.rows]

    if t == "spark":
        # REQ-2272: a Spark cluster's catalog has no information_schema; its databases are listed
        # by SHOW SCHEMAS (one namespace column), written for Spark as Hive's is (catalog_writers).
        result = await pool.execute(
            source_id, catalog_read(pool, source_id, exp.Show(this="SCHEMAS"))
        )
        return [row[0] for row in result.rows]

    if t == "exasol":
        # REQ-1731 gap: same missing-dispatch-branch symptom as hiveserver2 above — ExasolDriver
        # (executor/drivers/exasol.py, via pyexasol) is a real DIRECT driver with a source_pools
        # entry, but no branch here at all. EXA_SCHEMAS is Exasol's own system-catalog view for
        # schemas (the same one pyexasol's own ext.py list_schemas() helper reads); EXASOL_SYSTEM
        # schemas (SYS/EXA_STATISTICS) are excluded the same way the postgresql/sqlserver branches
        # above exclude their own catalog schemas.
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                _names_except("schema_name", "EXA_SCHEMAS", ("SYS", "EXA_STATISTICS")),
            ),
        )
        return [row[0] for row in result.rows]

    if t in ("fabric", "synapse"):
        # T-SQL, same shape as the sqlserver branch above — the connection is already scoped to
        # the source's one warehouse database (mssql_warehouse.py's MssqlWarehouseDriver.connect).
        result = await pool.execute(
            source_id,
            catalog_read(
                pool, source_id, _names_except("name", "sys.schemas", _SQLSERVER_SYSTEM_SCHEMAS)
            ),
        )
        return [row[0] for row in result.rows]

    return None


def _openapi_is_table(query) -> bool:
    """Return True if this OpenAPI GET operation is a table candidate.

    All GET operations with non-null responses qualify: the execution layer
    auto-wraps single-object responses as [item] so every GET can be queried
    as a table. One that declares no response schema qualifies too, its columns declared by the
    steward who registers it (REQ-1924).
    """
    return query.response_schema is not None or query.columns_declared


def openapi_parameter_columns(query) -> list[dict]:  # REQ-1986
    """An OpenAPI operation's native-filter columns: one per path parameter, which the
    operation always requires, then one per query parameter, required where the spec says."""
    from provisa.openapi.register import _openapi_to_provisa_type

    return [
        {
            "name": f"_nf_{p['name']}",
            # A parameter's type is the spec's (array, object); a column's is one the engine
            # has, as the response's columns are typed.
            "type": _openapi_to_provisa_type(p.get("type")),
            "native_filter_type": kind,
            "native_filter_required": True if kind == "path_param" else p["required"],
        }
        for kind, params in (("path_param", query.path_params), ("query_param", query.query_params))
        for p in params
    ]


def _unwrap_gql_type(type_node: dict) -> dict:
    """Unwrap NON_NULL wrappers to get the inner type node."""
    while type_node and type_node.get("kind") == "NON_NULL":
        type_node = type_node.get("ofType") or {}
    return type_node


def _gql_field_returns_list(field: dict) -> bool:
    """Return True if a GraphQL query field's return type is LIST (after unwrapping NON_NULL)."""
    type_node = _unwrap_gql_type(field.get("type") or {})
    return type_node.get("kind") == "LIST"


async def _native_tables_openapi(  # REQ-314, REQ-316
    source_id: str,
    schema_name: str,
    state,
) -> "list[AvailableTableType] | None":
    from provisa.api.admin.types import AvailableTableType

    if schema_name != "openapi":
        return []
    spec_info = getattr(state, "openapi_specs", {}).get(source_id)
    if spec_info is None:
        return None
    from provisa.openapi.mapper import parse_spec

    queries, _ = parse_spec(spec_info["spec"])
    from provisa.api.admin._table_paging import paging_type
    from provisa.core.paging import ENDPOINT, paging_row
    from provisa.core.parameters import required_parameters

    return [
        AvailableTableType(
            name=q.operation_id,
            comment=q.summary,
            paging_kind=ENDPOINT,  # REQ-318: with the paging the operation suggests
            pagination=paging_type(paging_row(q.pagination)),
            columns_declared=q.columns_declared,  # REQ-1924
            required_parameters=required_parameters(openapi_parameter_columns(q)),  # REQ-1986
        )
        for q in queries
        if _openapi_is_table(q)
    ]


async def _native_tables_graphql(  # REQ-307, REQ-308, REQ-1923
    source_id: str,
    schema_name: str,
    config_conn: "Connection",
    state,
) -> "list[AvailableTableType] | None":
    """Every table a remote GraphQL source offers, registered or not: adding the source
    registers none, and this list is what the steward registers from."""
    from provisa.api.admin._graphql_table_registration import offered_tables, source_offer
    from provisa.api.admin.types import AvailableTableType

    if schema_name != "graphql":
        return []
    offered = await source_offer(state, source_id)
    if offered is None:
        return []
    return [
        AvailableTableType(
            name=t["name"],
            comment=t["description"],
            # REQ-318: a connection table may set its own row bound when it is registered.
            paging_kind="connection" if t["connection"] else None,
            paging_ceiling_rows=(
                graphql_remote_max_rows(state.config.graphql_remote.max_rows)
                if t["connection"]
                else None
            ),
            required_parameters=t["required_parameters"],  # REQ-1986
        )
        for t in offered_tables(*offered)
    ]


async def _native_tables_grpc(  # REQ-322, REQ-323, REQ-325
    source_id: str,
    schema_name: str,
    state,
) -> "list[AvailableTableType] | None":
    """Every table a gRPC source offers -- one per query method of its proto -- under the name
    it registers with. Adding the source registers none of them (REQ-322)."""
    from provisa.grpc_remote.mapper import query_table_name
    from provisa.api.admin.types import AvailableTableType

    if schema_name != "grpc_remote":
        return []
    reg = getattr(state, "grpc_remote_sources", {}).get(source_id)
    if reg is None:
        return None
    return [
        AvailableTableType(name=query_table_name(reg.get("namespace", ""), q), comment=None)
        for q in reg.get("queries") or []
    ]


async def specification_columns(  # REQ-464
    source_id: str, source_type: str, schema_name: str, state
) -> "dict[str, list[str]] | None":
    """``{table: [field, ...]}`` for a source registered from a specification — an OpenAPI
    document's operations, a gRPC proto's query methods, a GraphQL schema's tables — read from
    the specification the source was registered with, each table under the name
    ``native_tables`` lists it by. The source itself is never called: None when this process
    does not hold the specification (a plain GraphQL source whose schema has not been read
    yet is one), and for any other kind.

    The fields are the ones a registration of the table would offer: its response columns and
    its native-filter columns (``_nf_<parameter>``)."""
    t = source_type.lower()
    if t == "openapi":
        spec_info = getattr(state, "openapi_specs", {}).get(source_id)
        if spec_info is None or schema_name != "openapi":
            return None
        from provisa.openapi.mapper import parse_spec
        from provisa.openapi.register import _schema_to_columns

        queries, _ = parse_spec(spec_info["spec"])
        return {
            q.operation_id: [
                *(c["name"] for c in _schema_to_columns(q.response_schema)),
                *(c["name"] for c in openapi_parameter_columns(q)),
            ]
            for q in queries
            if _openapi_is_table(q)
        }
    if t in ("grpc", "grpc_remote"):
        reg = getattr(state, "grpc_remote_sources", {}).get(source_id)
        if reg is None or schema_name != "grpc_remote":
            return None
        from provisa.grpc_remote.mapper import query_table_name

        return {
            query_table_name(reg.get("namespace", ""), q): [
                *(c.name for c in q.columns),
                *(f"_nf_{c.name}" for c in q.input_fields),
            ]
            for q in reg.get("queries") or []
        }
    if t in ("graphql", "graphql_remote"):
        reg = getattr(state, "graphql_remote_sources", {}).get(source_id)
        if reg is None or schema_name != "graphql":
            return None
        if not reg.get("brand") and reg.get("schema") is None:
            return None  # its schema has not been read from its endpoint yet: no call here
        from provisa.api.admin._graphql_table_registration import (
            offered_columns_of_every_table,
            source_offer,
        )

        offered = await source_offer(state, source_id)
        if offered is None:
            return None
        return {
            table: [name for name, _type, _comment in columns]
            for table, columns in offered_columns_of_every_table(*offered).items()
        }
    return None


async def _native_tables_kafka(  # REQ-147
    source_id: str,
    schema_name: str,
    config_conn: "Connection",
) -> "list[AvailableTableType] | None":
    from provisa.api.admin.types import AvailableTableType

    # REQ-1766: native_schemas only ever returns "default" for THIS source when it has no
    # kafka_topics rows (see that function's own comment) — mirror rss/websocket/ingest's
    # one-table-per-source placeholder rather than an empty list for that data state.
    if schema_name == "default":
        return [AvailableTableType(name=source_id, comment=None)]
    if schema_name != "kafka":
        return []
    try:
        result = await config_conn.execute_core(
            select(kafka_topics.c.topic).where(kafka_topics.c.source_id == source_id)
        )
        return [AvailableTableType(name=row[0], comment=None) for row in result.fetchall()]
    except Exception:
        return None


async def _native_tables_sqlite(
    source_id: str,
    schema_name: str,
    config_conn: "Connection",
) -> "list[AvailableTableType] | None":
    from provisa.api.admin.types import AvailableTableType
    from provisa.federation import connector_sqlite

    if schema_name != "main":
        return []
    result = await config_conn.execute_core(select(sources.c.path).where(sources.c.id == source_id))
    row = result.fetchone()
    if not row or not row[0]:
        return None
    from provisa.core.org_files import resolve_path
    from provisa.core.secrets import resolve_secrets

    # REQ-1919: the store keeps the path as written; it is resolved here, at use (REQ-1997: a
    # {files}/... path is read where it resolves).
    names = connector_sqlite.table_names(resolve_path(resolve_secrets(row[0])))
    return [AvailableTableType(name=n, comment=None) for n in names]


def _es_connection_for(row: dict, state) -> "ESConnection":  # REQ-1672
    """The HTTP connection for an elasticsearch source row. The password is a secret reference on
    the config Source (the sources table carries none), resolved when the config declares it."""
    from provisa.core.secrets import resolve_secrets
    from provisa.elasticsearch.fetch import ESConnection

    mapping = row.get("mapping") or {}
    if isinstance(mapping, str):
        mapping = json.loads(mapping)
    cfg_src = next(
        (
            s
            for s in getattr(getattr(state, "config", None), "sources", []) or []
            if s.id == row["id"]
        ),
        None,
    )
    password = (
        resolve_secrets(getattr(cfg_src, "password", "") or "", credential=True) if cfg_src else ""
    )
    return ESConnection.build(
        resolve_secrets(row.get("host") or "localhost"),
        int(row.get("port") or 9200),
        tls=bool(mapping.get("tls", False)),
        username=row.get("username") or None,
        password=password or None,
    )


async def _es_source_row(source_id: str, config_conn: "Connection") -> dict | None:
    result = await config_conn.execute_core(
        select(
            sources.c.id,
            sources.c.host,
            sources.c.port,
            sources.c.username,
            sources.c.database,
            sources.c.mapping,
            sources.c.federation_hints,
        ).where(sources.c.id == source_id)
    )
    row = result.fetchone()
    return dict(row._mapping) if row is not None else None


def _declared_and_live(mapping: dict, live: list[str]) -> list[str]:  # REQ-2234
    """The tables a source's mapping declares, then those its server lists under other names: a
    table defined in Register tables joins the list, and hides none of it."""
    declared = [t["name"] for t in mapping.get("tables", []) if t.get("name")]
    return declared + [name for name in live if name not in declared]


async def _native_tables_elasticsearch(  # REQ-1672
    source_id: str, schema_name: str, config_conn: "Connection", state
) -> "list[AvailableTableType] | None":
    """The mapping DSL's tables the source declares, then the live indices."""
    import asyncio as _asyncio

    from provisa.api.admin.types import AvailableTableType
    from provisa.elasticsearch.fetch import list_indices

    if schema_name != "default":
        return []
    row = await _es_source_row(source_id, config_conn)
    if row is None:
        return None
    mapping = row.get("mapping") or {}
    if isinstance(mapping, str):
        mapping = json.loads(mapping)
    live = await _asyncio.to_thread(list_indices, _es_connection_for(row, state))
    return [AvailableTableType(name=n, comment=None) for n in _declared_and_live(mapping, live)]


async def _native_tables_pinot(  # REQ-1730
    source_id: str, schema_name: str, config_conn: "Connection"
) -> "list[AvailableTableType] | None":
    """Every table the controller knows — Pinot has one flat table namespace (no keyspace/index
    grouping), so `schema_name` must be the fixed "default" `native_schemas` above returns."""
    import asyncio as _asyncio

    from provisa.api.admin.types import AvailableTableType
    from provisa.pinot.fetch import PinotConnection, list_tables

    if schema_name != "default":
        return []
    row = await _es_source_row(source_id, config_conn)
    if row is None:
        return None
    conn = PinotConnection.build(
        row.get("host"),
        row.get("port"),
        (row.get("federation_hints") or {}).get("pinot_broker_url"),
    )
    names = await _asyncio.to_thread(list_tables, conn)
    return [AvailableTableType(name=n, comment=None) for n in names]


async def _native_tables_druid(  # REQ-1730
    source_id: str, schema_name: str, config_conn: "Connection"
) -> "list[AvailableTableType] | None":
    """Every datasource in Druid's fixed "druid" schema."""
    import asyncio as _asyncio

    from provisa.api.admin.types import AvailableTableType
    from provisa.druid.fetch import DruidConnection, list_tables

    if schema_name != "druid":
        return []
    row = await _es_source_row(source_id, config_conn)
    if row is None:
        return None
    conn = DruidConnection.build(row.get("host"), row.get("port"))
    names = await _asyncio.to_thread(list_tables, conn)
    return [AvailableTableType(name=n, comment=None) for n in names]


async def _native_tables_hive_s3(  # REQ-1730
    source_id: str, schema_name: str, config_conn: "Connection"
) -> "list[AvailableTableType] | None":
    """Every "<table>" directory under the schema's warehouse prefix."""
    import asyncio as _asyncio

    from provisa.api.admin.types import AvailableTableType
    from provisa.hive.fetch import HiveS3Connection, list_tables

    row = await _es_source_row(source_id, config_conn)
    if row is None:
        return None
    conn = HiveS3Connection.build(row.get("database"), row.get("mapping") or {})
    names = await _asyncio.to_thread(list_tables, conn, schema_name)
    return [AvailableTableType(name=n, comment=None) for n in names]


def _redis_connection_for(row: dict, state) -> "RedisConnection":  # REQ-1675
    """The redis-py connection for a redis source row; the password is the config Source's secret
    reference (the sources table carries none)."""
    from provisa.core.secrets import resolve_secrets
    from provisa.redis.fetch import RedisConnection

    cfg_src = next(
        (
            s
            for s in getattr(getattr(state, "config", None), "sources", []) or []
            if s.id == row["id"]
        ),
        None,
    )
    password = (
        resolve_secrets(getattr(cfg_src, "password", "") or "", credential=True) if cfg_src else ""
    )
    return RedisConnection(
        host=resolve_secrets(row.get("host") or "localhost"),
        port=int(row.get("port") or 6379),
        password=password or None,
    )


async def _native_tables_redis(  # REQ-1675
    source_id: str, schema_name: str, config_conn: "Connection", state
) -> "list[AvailableTableType] | None":
    """The mapping DSL's tables the source declares, then the key prefixes present."""
    import asyncio as _asyncio

    from provisa.api.admin.types import AvailableTableType
    from provisa.redis.fetch import list_prefixes

    if schema_name != "default":
        return []
    row = await _es_source_row(source_id, config_conn)  # the same columns a redis row needs
    if row is None:
        return None
    mapping = row.get("mapping") or {}
    if isinstance(mapping, str):
        mapping = json.loads(mapping)
    live = await _asyncio.to_thread(list_prefixes, _redis_connection_for(row, state))
    return [AvailableTableType(name=n, comment=None) for n in _declared_and_live(mapping, live)]


def _cassandra_connection_for(row: dict, state) -> "CassandraConnection":  # REQ-1676
    """The CQL connection for a cassandra source row; the password is the config Source's secret
    reference (the sources table carries none)."""
    from provisa.cassandra.fetch import CassandraConnection
    from provisa.core.secrets import resolve_secrets

    cfg_src = next(
        (
            s
            for s in getattr(getattr(state, "config", None), "sources", []) or []
            if s.id == row["id"]
        ),
        None,
    )
    password = (
        resolve_secrets(getattr(cfg_src, "password", "") or "", credential=True) if cfg_src else ""
    )
    return CassandraConnection.build(
        resolve_secrets(row.get("host") or "localhost"),
        int(row.get("port") or 9042),
        username=row.get("username") or None,
        password=password or None,
    )


async def _native_schemas_cassandra(source_id: str, config_conn: "Connection") -> list[str] | None:
    import asyncio as _asyncio

    from provisa.api.app import state
    from provisa.cassandra.fetch import list_keyspaces

    row = await _es_source_row(source_id, config_conn)
    if row is None:
        return None
    return await _asyncio.to_thread(list_keyspaces, _cassandra_connection_for(row, state))


async def _native_tables_cassandra(  # REQ-1676
    source_id: str, schema_name: str, config_conn: "Connection", state
) -> "list[AvailableTableType] | None":
    import asyncio as _asyncio

    from provisa.api.admin.types import AvailableTableType
    from provisa.cassandra.fetch import list_tables

    row = await _es_source_row(source_id, config_conn)
    if row is None:
        return None
    names = await _asyncio.to_thread(
        list_tables, _cassandra_connection_for(row, state), schema_name
    )
    return [AvailableTableType(name=n, comment=None) for n in names]


def _prometheus_connection_for(row: dict, state) -> "PrometheusConnection":  # REQ-1689
    """The HTTP connection for a prometheus source row; a bearer token is the config Source's
    password secret reference (the sources table carries none)."""
    from provisa.core.secrets import resolve_secrets
    from provisa.prometheus.fetch import PrometheusConnection
    from provisa.prometheus.source import endpoint_url

    mapping = row.get("mapping") or {}
    if isinstance(mapping, str):
        mapping = json.loads(mapping)
    cfg_src = next(
        (
            s
            for s in getattr(getattr(state, "config", None), "sources", []) or []
            if s.id == row["id"]
        ),
        None,
    )
    token = (
        resolve_secrets(getattr(cfg_src, "password", "") or "", credential=True) if cfg_src else ""
    )
    return PrometheusConnection.build(
        resolve_secrets(endpoint_url(row.get("host"), row.get("port"), mapping)),
        token=token or None,
    )


async def _native_tables_prometheus(  # REQ-1689
    source_id: str, schema_name: str, config_conn: "Connection", state
) -> "list[AvailableTableType] | None":
    """The mapping DSL's tables the source declares, then the metric names."""
    import asyncio as _asyncio

    from provisa.api.admin.types import AvailableTableType
    from provisa.prometheus.fetch import list_metrics

    if schema_name != "default":
        return []
    row = await _es_source_row(source_id, config_conn)
    if row is None:
        return None
    mapping = row.get("mapping") or {}
    if isinstance(mapping, str):
        mapping = json.loads(mapping)
    live = await _asyncio.to_thread(list_metrics, _prometheus_connection_for(row, state))
    return [AvailableTableType(name=n, comment=None) for n in _declared_and_live(mapping, live)]


async def _native_tables_rdbms(  # REQ-012, REQ-252
    source_id: str,
    source_type: str,
    schema_name: str,
    pool: "SourceHandles",
) -> "list[AvailableTableType] | None":
    from provisa.api.admin.types import AvailableTableType

    if not pool.has(source_id):
        return None

    t = source_type.lower()
    if t == "redshift":
        # Redshift has no text-to-regclass cast ("cannot cast type text to regclass"), so the
        # postgres-wire listing below failed and the Register Table picker stayed empty. Its
        # tables and their comments are read from the pg_catalog it keeps.
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT c.relname, d.description FROM pg_class c JOIN pg_namespace n ON "
                "n.oid = c.relnamespace LEFT JOIN pg_description d ON d.objoid = c.oid "
                "AND d.objsubid = 0 WHERE n.nspname = $1 AND c.relkind = 'r' ORDER BY "
                "c.relname",
                [schema_name],
            ),
        )
        return [AvailableTableType(name=row[0], comment=row[1]) for row in result.rows]

    if t in ("postgresql", "cockroachdb", "yugabytedb", "greenplum"):
        # cockroachdb/yugabytedb/greenplum: same wire-compatible grouping as native_schemas's
        # postgres-wire branch — were missing from this tuple, so each fell through to the
        # generic engine-catalog fallback (empty pre-registration), leaving the Register Table
        # TABLE picker permanently empty even once the schema picker itself worked (verified
        # live: cockroachdb's schema list resolves fine, but "widgets" never appeared in the
        # table select without this).
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT table_name, "
                "obj_description((quote_ident(table_schema)||'.'||quote_ident(table_name))::regclass, "
                "'pg_class') FROM information_schema.tables WHERE table_schema = $1 AND "
                "table_type = 'BASE TABLE' ORDER BY table_name",
                [schema_name],
            ),
        )
        return [AvailableTableType(name=row[0], comment=row[1]) for row in result.rows]

    if t == "oracle":
        # Oracle has no per-table comment catalog as cheap as postgres's obj_description;
        # ALL_TAB_COMMENTS carries it. Same fell-through-to-None gap as the postgres-wire
        # group above.
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT t.table_name, c.comments FROM all_tables t LEFT JOIN "
                "all_tab_comments c ON c.owner = t.owner AND c.table_name = "
                "t.table_name WHERE t.owner = $1 ORDER BY t.table_name",
                [schema_name],
            ),
        )
        return [AvailableTableType(name=row[0], comment=row[1]) for row in result.rows]

    if t == "clickhouse":
        # Same fell-through-to-None gap as native_schemas's clickhouse branch — system.tables
        # is ClickHouse's own catalog.
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT name, comment FROM system.tables "
                "WHERE database = $1 AND engine NOT LIKE '%View%' ORDER BY name",
                [schema_name],
            ),
        )
        return [AvailableTableType(name=row[0], comment=row[1] or None) for row in result.rows]

    if t in ("mysql", "mariadb", "tidb", "singlestore"):
        # REQ-1732: `$1` — MySQLDriver.execute binds `$N` as PyMySQL's `%s` and escapes every
        # literal `%` first, so a `%s` written here is a literal and the binding fails. tidb
        # speaks the same wire protocol.
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT TABLE_NAME, TABLE_COMMENT FROM information_schema.TABLES WHERE "
                "TABLE_SCHEMA = $1 AND TABLE_TYPE = 'BASE TABLE' ORDER BY TABLE_NAME",
                [schema_name],
            ),
        )
        return [AvailableTableType(name=row[0], comment=row[1] or None) for row in result.rows]

    if t == "sqlserver":
        # `$1`: SQLServerDriver writes the canonical $N placeholders in its QMARK style; a `?`
        # written here bound no value, and SQL Server refused it (07002 COUNT field incorrect).
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT TABLE_NAME, NULL FROM INFORMATION_SCHEMA.TABLES WHERE "
                "TABLE_SCHEMA = $1 AND TABLE_TYPE = 'BASE TABLE' ORDER BY TABLE_NAME",
                [schema_name],
            ),
        )
        return [AvailableTableType(name=row[0], comment=None) for row in result.rows]

    if t == "jdbc":  # REQ-2191: as its dialect lists them
        listed = await _jdbc_source_driver(pool, source_id).table_names(schema_name)
        return [AvailableTableType(name=name, comment=comment) for name, comment in listed]

    if t == "saphana":
        # SYS.TABLES is HANA's own catalog view; TABLE_TYPE excludes views (COLUMN/ROW covers
        # both HANA storage engines — a view's TABLE_TYPE is neither).
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT TABLE_NAME, COMMENTS FROM SYS.TABLES WHERE SCHEMA_NAME = $1 AND "
                "TABLE_TYPE IN ('COLUMN', 'ROW') ORDER BY TABLE_NAME",
                [schema_name],
            ),
        )
        return [AvailableTableType(name=row[0], comment=row[1] or None) for row in result.rows]

    if t == "duckdb":
        # REQ-1746: scoped to the attached file's own catalog for the same reason
        # native_schemas' "duckdb" branch is above — a DIRECT connection to the file also
        # carries "system"/"temp" catalogs alongside it.
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT table_name, NULL FROM information_schema.tables WHERE "
                "table_catalog = current_database() AND table_schema = $1 AND "
                "table_type = 'BASE TABLE' ORDER BY table_name",
                [schema_name],
            ),
        )
        return [AvailableTableType(name=row[0], comment=None) for row in result.rows]

    # REQ-1732: see native_schemas's trino branch — same "no catalog exists pre-registration"
    # gap, for tables.
    if t == "trino":
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT table_name, NULL FROM information_schema.tables WHERE "
                "table_schema = $1 AND table_type = 'BASE TABLE' ORDER BY table_name",
                [schema_name],
            ),
        )
        return [AvailableTableType(name=row[0], comment=None) for row in result.rows]

    # REQ-1731 gap: see native_schemas's hiveserver2 branch — same missing-dispatch-branch
    # symptom, for tables. Verified live against a stock HS2: Hive has no information_schema
    # (`SELECT ... FROM INFORMATION_SCHEMA.TABLES` raises "Table not found 'TABLES'"), so this
    # uses `SHOW TABLES IN <schema>`, the schema an identifier node (REQ-913: catalog_writers).
    if t == "hiveserver2":
        listing = exp.Show(this="TABLES", db=exp.to_identifier(schema_name, quoted=True))
        result = await pool.execute(source_id, catalog_read(pool, source_id, listing))
        return [AvailableTableType(name=row[0], comment=None) for row in result.rows]

    # REQ-2272: a Spark database's tables and views, by SHOW TABLES IN <schema>: its rows are
    # (namespace, tableName, isTemporary); a session's temporary view is no object of the catalog.
    if t == "spark":
        listing = exp.Show(this="TABLES", db=exp.to_identifier(schema_name, quoted=True))
        result = await pool.execute(source_id, catalog_read(pool, source_id, listing))
        return [AvailableTableType(name=row[1], comment=None) for row in result.rows if not row[2]]

    # REQ-1731 gap: see native_schemas's exasol branch — same missing-dispatch-branch symptom,
    # for tables. EXA_ALL_TABLES is Exasol's own system-catalog view (pyexasol's own ext.py
    # list_tables() helper reads it the same way). pyexasol sends no values beside a statement,
    # so its bind style writes the schema in as a literal at the one render (bind_style.INLINE).
    if t == "exasol":
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT table_name FROM EXA_ALL_TABLES WHERE table_schema = $1 ORDER BY table_name",
                [schema_name],
            ),
        )
        return [AvailableTableType(name=row[0], comment=None) for row in result.rows]

    return None


#: The org-vault binding a read of a source's adapter runs inside (the source's key is a
#: reference into the org's vault).
from provisa.core.secrets_store import bound_to_request_org as _adapter_bound  # noqa: E402


async def _adapter_source(source_id: str):
    """The registered Source whose adapter is read, or a named refusal."""
    from provisa.api.admin.schema_query import _source_for_introspection

    source = await _source_for_introspection(source_id)
    if source is None:
        raise LookupError(f"source {source_id!r} is not registered")
    return source


async def _native_columns_govdata(
    source_id: str, schema_name: str, table_name: str
) -> list[tuple[str, str]]:
    """One table's columns from the adapter's information_schema (see native_tables), for a
    schema the source was given; a schema outside its list is refused by name."""
    from provisa.federation.askamerica import require_schema_served
    from provisa.federation.pgwire_replica import adapter_columns

    source = await _adapter_source(source_id)
    require_schema_served(source, schema_name)
    schema = schema_name.strip().lower()
    async with _adapter_bound():
        columns = await adapter_columns(source, schema, table_name)
    return columns.get(table_name, [])


async def _native_schemas_athena(source_id: str) -> list[str]:
    """REQ-1981: an Athena source's databases, from Athena's metadata API."""
    import asyncio

    from provisa.federation.athena import databases

    source = await _adapter_source(source_id)
    async with _adapter_bound():
        return await asyncio.to_thread(databases, source)


async def _native_tables_athena(source_id: str, schema_name: str) -> "list[AvailableTableType]":
    """REQ-1981: one database's tables with their comments, from Athena's metadata API."""
    import asyncio

    from provisa.api.admin.types import AvailableTableType
    from provisa.federation.athena import tables

    source = await _adapter_source(source_id)
    async with _adapter_bound():
        found = await asyncio.to_thread(tables, source, schema_name)
    return [AvailableTableType(name=t.name, comment=t.comment) for t in found]


async def athena_table_format(source_id: str, schema_name: str, table_name: str) -> str:
    """REQ-1981: an Athena table's format ("iceberg" or "hive"), from Athena's metadata API."""
    import asyncio

    from provisa.federation.athena import table_format, table_metadata

    source = await _adapter_source(source_id)
    async with _adapter_bound():
        meta = await asyncio.to_thread(table_metadata, source, schema_name, table_name)
    return table_format(meta.get("Parameters") or {})


def _spark_columns(rows: list[tuple]) -> Iterator[tuple[str, str]]:
    """REQ-2272: a Spark DESCRIBE's column rows, up to its first section row (``# ...``) or the
    blank row before it."""
    for row in rows:
        name = row[0] or ""
        if not name.strip() or name.startswith("#"):
            return
        yield name, row[1]


def spark_described_format(rows: list[tuple]) -> str:
    """REQ-2272: a Spark table's format from its DESCRIBE TABLE EXTENDED rows: ``view`` for a
    view, else its ``Provider`` lower case (delta, iceberg, hudi, parquet, hive and the like).
    Refused by name when the answer names neither."""
    detail = {(row[0] or "").strip(): (row[1] or "").strip() for row in rows}
    if detail.get("Type", "").upper() == "VIEW":
        return "view"
    provider = detail.get("Provider")
    if not provider:
        raise ValueError("the Spark catalog's DESCRIBE TABLE EXTENDED names no Provider or Type")
    return provider.lower()


async def spark_table_format(source_id: str, schema_name: str, table_name: str) -> str:
    """REQ-2272: a Spark table's format, read from the cluster's catalog."""
    from provisa.api.app import state

    pool = state.source_pools.now("registration reads the table's format")
    described = exp.Describe(this=_relation(schema_name, table_name), style="EXTENDED")
    result = await pool.execute(source_id, catalog_read(pool, source_id, described))
    return spark_described_format(result.rows)


async def record_table_format(model: Any, source_type: str | None) -> None:
    """REQ-1981, REQ-2272: record on ``model`` the format its source reports for it (an Athena
    table's, a Spark table's), which decides the writes the table takes; a table of any other
    source has none."""
    if source_type == "athena":
        model.table_format = await athena_table_format(
            model.source_id, model.schema_name, model.table_name
        )
    elif source_type == "spark":
        model.table_format = await spark_table_format(
            model.source_id, model.schema_name, model.table_name
        )


async def record_source_definition(model: Any, source_type: str | None) -> None:
    """REQ-2230: record on ``model`` the statement that defines it, where its source reports one
    (a Snowflake Dynamic Table's), which contributes its lineage. Read and none reported is "";
    None is not read, which leaves what is held (``repositories.table``)."""
    if source_type != "snowflake":
        return
    from provisa.api.app import state
    from provisa.executor.snowflake_objects import dynamic_tables

    if not state.source_pools.has(model.source_id):
        return
    found = await dynamic_tables(
        state.source_pools.now("registration reads the table's definition"),
        model.source_id,
        model.schema_name,
    )
    model.source_definition = next(
        (t.definition or "" for t in found if t.name == model.table_name), ""
    )


async def _native_columns_athena(
    source_id: str, schema_name: str, table_name: str
) -> list[tuple[str, str]]:
    """REQ-1981: one table's columns, read when it is selected, from Athena's metadata API."""
    import asyncio

    from provisa.federation.athena import columns

    source = await _adapter_source(source_id)
    async with _adapter_bound():
        return await asyncio.to_thread(columns, source, schema_name, table_name)


async def jira_form(source: Any, schema: str, name: str) -> tuple[str, str]:
    """``(project_key, issue_type)`` of the form a Jira source's account offers under ``name``
    (REQ-2069), from its form list; a name it offers no form under is refused by name."""
    from provisa.federation.pgwire_replica import jira_form_list

    for project_key, issue_type, form_name in await jira_form_list(source, schema):
        if form_name == name:
            return project_key, issue_type
    raise ValueError(f"jira source {source.id!r} offers no form named {name!r}")


#: REQ-2069: how a Jira column Jira writes itself is marked, in its description.
READ_ONLY_NOTE = "Read only: Jira sets it"


async def complete_jira_form(model: Any) -> None:
    """Fill in what a Jira table registered from the admin leaves to its source (REQ-2069): its
    form's project and issue type (its ``arguments``), found by the table's name in the account's
    form list, and the field each chosen column reads (its ``path``), from that form's fields. A
    table that already states them keeps them. A column Jira writes itself (a fixed column but
    summary and status, a read-only field) is marked so in its description where it has none; the
    server refuses a write that sets one. A column no field of the form is named for is refused by
    name."""
    from provisa.federation.jira import form_columns
    from provisa.federation.pgwire_replica import jira_fields

    source = await _adapter_source(model.source_id)
    schema = model.schema_name.strip().lower()
    async with _adapter_bound():
        if not model.arguments:
            project_key, issue_type = await jira_form(source, schema, model.table_name)
            model.arguments = {"project": project_key, "issue_type": issue_type}
        fields = await jira_fields(
            source, schema, model.arguments["project"], model.arguments["issue_type"]
        )
    listed = {
        name: (field_id, read_only) for name, _type, field_id, read_only in form_columns(fields)
    }
    for column in model.columns:
        if column.name not in listed and not column.path:
            raise ValueError(
                f"jira table {model.table_name!r}: no field of its form is column {column.name!r}"
            )
        field_id, read_only = listed.get(column.name, (column.path, False))
        if not column.path and field_id is not None:
            column.path = field_id
        if read_only and not column.description:
            column.description = READ_ONLY_NOTE


async def jira_form_columns(
    source_id: str, schema_name: str, table_name: str
) -> list[tuple[str, str, str | None, bool]]:
    """One Jira form's columns (REQ-2069), each ``(column, data_type, field_id, read_only)``: its
    fixed columns, then a column per field Jira reports for its project and issue type, read only
    when the steward selects the form."""
    from provisa.federation.jira import form_columns
    from provisa.federation.pgwire_replica import jira_fields

    source = await _adapter_source(source_id)
    schema = schema_name.strip().lower()
    async with _adapter_bound():
        project_key, issue_type = await jira_form(source, schema, table_name)
        fields = await jira_fields(source, schema, project_key, issue_type)
    return form_columns(fields)


async def _native_columns_jira(
    source_id: str, schema_name: str, table_name: str
) -> list[tuple[str, str]]:
    """One Jira form's columns by name and type (:func:`jira_form_columns`)."""
    listed = await jira_form_columns(source_id, schema_name, table_name)
    return [(name, data_type) for name, data_type, _field, _read_only in listed]


async def _native_columns_servicenow(
    source_id: str, schema_name: str, table_name: str
) -> list[tuple[str, str]]:
    """One ServiceNow table's columns from the adapter's column list (REQ-1954): read only
    when the steward selects the table, and for that table alone."""
    from provisa.federation.pgwire_replica import servicenow_columns

    source = await _adapter_source(source_id)
    async with _adapter_bound():
        return await servicenow_columns(source, schema_name.strip().lower(), table_name)


def _pg_column_typing(
    kind: str, data_type: str, udt_name: str, formatted: str | None, typtype: str | None
) -> "ColumnTyping":
    """What one PostgreSQL-wire column registers as, from its catalog row. information_schema
    reports ANSI spellings ("character varying", "timestamp without time zone") that the IR table
    (the one native→canonical authority) resolves — an unknown type raises there rather than
    registering an unmappable column. Its two markers are resolved here: ``ARRAY`` from the
    array type's own spelling, and ``USER-DEFINED`` as a composite (JSON, REQ-1965) or as an enum
    (text). A domain's row is its base type's (``_PG_DOMAIN_BASES_SQL``)."""
    from provisa.core.ir_types import (
        ColumnTyping,
        character_typing,
        column_typing,
        composite_typing,
        subtype_of,
        to_ir,
    )
    from provisa.core.temporal_type import sized_time, sized_timestamp

    if data_type == _PG_ARRAY:
        return column_typing(formatted or udt_name, kind)
    if data_type == _PG_USER_DEFINED:
        if typtype == "c":
            return composite_typing(formatted or udt_name, kind)
        # REQ-2171: an extension's type that is a subtype (PostGIS geometry and geography).
        return ColumnTyping(subtype_of(udt_name, kind) or "text")
    if data_type == "numeric" and formatted and formatted != "numeric":
        return ColumnTyping(formatted)  # a sized decimal keeps its size (REQ-1961)
    sized = (sized_timestamp(formatted) or sized_time(formatted)) if formatted else None
    if sized is not None:
        return ColumnTyping(sized)  # a timestamp or time keeps its declared precision (REQ-1961)
    subtype = subtype_of(data_type, kind)
    if subtype is not None:
        return ColumnTyping(subtype)  # REQ-2171: registration records the subtype
    character = character_typing(formatted or udt_name, kind)
    if character is not None:
        return character  # text, keeping its native type and length (REQ-1961)
    return ColumnTyping(to_ir(data_type))


def _pg_wire_column_typing(
    kind: str,
    data_type: str,
    udt_name: str,
    formatted: str | None,
    typtype: str | None,
    precision: int | None,
    scale: int | None,
) -> "ColumnTyping":
    """What a column of a kind listed by information_schema alone registers as: its numeric's size
    is beside its type (REQ-826: a size the source declares is never lost)."""
    sized = sized_decimal(data_type, precision, scale)
    return _pg_column_typing(
        kind, data_type, udt_name, formatted if sized == data_type else sized, typtype
    )


# REQ-2167: an unsized PostgreSQL numeric registers with a precision of 38 -- the widest every
# engine holds exactly -- and the largest scale its values have, read from at most this many rows.
_NUMERIC_PRECISION = 38
_NUMERIC_SCALE_SAMPLE_ROWS = 100_000
# The scale an unsized numeric registers with when its table has no value to read it from.
_NUMERIC_SCALE_WITHOUT_VALUES = 10


async def _sized_numeric(
    pool: "SourceHandles",
    source_id: str,
    schema_name: str,
    table_name: str,
    column: str,
    *,
    platform: str,
) -> "ColumnTyping":
    """An unsized numeric column as ``numeric(38,s)``: ``s`` the largest scale among its values
    (a bounded sample), so an engine that cannot hold an unbounded numeric (DuckDB reads one as
    a double) reads it exactly at the source instead. Its native type, the bare ``numeric`` the
    source (of kind ``platform``) declares, records that the size was measured and not declared
    (REQ-826, ``ir_types.size_measured``)."""
    from provisa.core.ir_types import ColumnTyping

    sampled = (
        exp.select(exp.column(column, quoted=True))
        .from_(_relation(schema_name, table_name))
        .limit(_NUMERIC_SCALE_SAMPLE_ROWS)
        .subquery("sampled")
    )
    largest = exp.Max(this=exp.func("scale", exp.column(column, quoted=True), dialect="postgres"))
    result = await pool.execute(
        source_id, catalog_read(pool, source_id, exp.select(largest).from_(sampled))
    )
    scale = result.rows[0][0] if result.rows else None
    if scale is None:
        scale = _NUMERIC_SCALE_WITHOUT_VALUES
    return ColumnTyping(
        f"numeric({_NUMERIC_PRECISION},{min(int(scale), _NUMERIC_PRECISION)})",
        native_type="numeric",
        native_platform=platform,
    )


async def _domain_bases(
    pool: "SourceHandles", source_id: str, schema_name: str, table_name: str, kind: str
) -> "dict[str, ColumnTyping]":
    """What each domain column of a PostgreSQL table registers as: what a column of its base type
    does. A sized numeric records its base as its native type too: an engine does not read a
    domain as the numeric under it, so the read casts it at the source (``exact_numeric``)."""
    from dataclasses import replace

    from provisa.core.numeric_type import numeric_size

    result = await pool.execute(
        source_id, catalog_read(pool, source_id, _PG_DOMAIN_BASES_SQL, [schema_name, table_name])
    )
    bases: dict[str, ColumnTyping] = {}
    for row in result.rows:
        typing = _pg_column_typing(kind, *row[1:5])
        if numeric_size(typing.data_type) is not None:
            typing = replace(typing, native_type=typing.data_type, native_platform=kind)
        bases[row[0]] = typing
    return bases


async def native_column_typings(  # REQ-1965
    source_id: str,
    source_type: str,
    schema_name: str,
    table_name: str,
    pool: "SourceHandles",
    config_conn: "Connection | None" = None,
) -> "list[tuple[str, ColumnTyping]] | None":
    """``[(column_name, what it registers as)]`` via native introspection, or None to fall back
    to the engine: ``native_columns`` with each type decided by ``column_typing``. The
    PostgreSQL-wire kinds are typed from their catalog rows, which say more than a spelling."""
    from provisa.core.ir_types import column_typing

    kind = source_type.lower()
    if kind in _POSTGRES_WIRE and pool.has(source_id):
        pieces = _PG_COLUMN_TYPES_SQL if kind in _PG_CATALOG_KINDS else _PG_WIRE_COLUMN_TYPES_SQL
        result = await pool.execute(
            source_id, catalog_read(pool, source_id, pieces, [schema_name, table_name])
        )
        typings = [
            (row[0], _pg_column_typing(kind, *row[1:5]))
            if kind in _PG_CATALOG_KINDS
            else (row[0], _pg_wire_column_typing(kind, *row[1:7]))
            for row in result.rows
        ]
        if kind in _PG_CATALOG_KINDS and any(row[4] == _PG_DOMAIN for row in result.rows):
            bases = await _domain_bases(pool, source_id, schema_name, table_name, kind)
            typings = [(name, bases.get(name, typing)) for name, typing in typings]
        return [
            (
                name,
                await _sized_numeric(pool, source_id, schema_name, table_name, name, platform=kind),
            )
            if typing.data_type == "numeric"
            else (name, typing)
            for name, typing in typings
        ]
    listed = await native_columns(
        source_id, source_type, schema_name, table_name, pool, config_conn
    )
    if listed is None:
        return None
    return [(name, column_typing(native, kind)) for name, native in listed]


def sized_decimal(data_type: str, precision: int | None, scale: int | None) -> str:
    """A column's type as one spelling where its catalog reports a decimal's size beside its name
    (REQ-826: a size the source declares is never lost on the way to registration). One reported
    with no scale declares no size: SAP HANA's DECIMAL with neither is floating, its LENGTH 34."""
    from provisa.core.numeric_type import DECIMAL_NAMES

    if data_type.lower() not in DECIMAL_NAMES or precision is None or scale is None:
        return data_type
    return f"{data_type}({precision},{scale})"


def mysql_spelling(
    data_type: str, precision: int | None, scale: int | None, length: int | None
) -> str:
    """A MySQL-family column's type as one spelling: a decimal with its size, and a CHAR with its
    length (REQ-1961), which information_schema reports beside the name. A char with no length
    is one character to PostgreSQL, so a length left out would cut the value."""
    if data_type.lower() == "char":
        return f"{data_type}({length})"
    return sized_decimal(data_type, precision, scale)


def _bigquery_spelling(data_type: str) -> str:
    """A BigQuery column's type with the size it declares: a NUMERIC with no parameters IS
    NUMERIC(38, 9), and a sized BIGNUMERIC is a decimal of that size. A BIGNUMERIC with no
    parameters holds part of a 77th digit, which no decimal declares, so it stays unsized."""
    if data_type == "NUMERIC":
        return "NUMERIC(38, 9)"
    return data_type.removeprefix("BIG") if data_type.startswith("BIGNUMERIC(") else data_type


def _oracle_spelling(data_type: str, precision: float | None, scale: float | None) -> str:
    """An Oracle column's type as one spelling: ALL_TAB_COLUMNS reports a NUMBER's size beside its
    name, not in it (REQ-1961). A NUMBER with a scale of 0 and no precision is an INTEGER
    (NUMBER(*,0): 38 digits); one with neither is unsized. The view's own size columns are unsized
    NUMBERs, which the driver reads as floats (REQ-2194): each is the whole number it is."""
    if data_type.upper() != "NUMBER" or (precision is None and scale is None):
        return data_type
    digits = 38 if precision is None else int(precision)
    return f"NUMBER({digits},{0 if scale is None else int(scale)})"


async def native_columns(  # REQ-1732
    source_id: str,
    source_type: str,
    schema_name: str,
    table_name: str,
    pool: "SourceHandles",
    config_conn: "Connection | None" = None,
) -> "list[tuple[str, str]] | None":
    """``[(column_name, data_type)]`` via native introspection, or None to fall back to the engine.

    postgresql/sqlserver: an engine that attaches them live has a catalog to list, but a source
    the operator floors has NO live attach on any engine (REQ-1912) — on Trino no catalog is
    registered for it — so its columns are listed here, through the source's own driver.
    trino/mysql/mariadb/tidb (REQ-1732/1749): trino-as-a-
    SOURCE has no engine that attaches it live except another Trino, and mysql/mariadb/tidb have no
    DuckDB ATTACH connector at all (verified: connector_duckdb.py has none) — this is the only path
    when the active engine doesn't natively attach the type (e.g. mysql/trino under DuckDB).
    duckdb (REQ-1749) DOES have a DuckDB ATTACH connector (DuckDBDuckdbConnector), but the ATTACH
    only happens once a table on it is registered (REQ-1673) — pre-registration, this is the only
    path there too.

    snowflake/databricks/bigquery/fabric/synapse: same gap as native_schemas — these DIRECT
    warehouse drivers have no ATTACH-mechanism seam under an engine (e.g. DuckDB) that only lands
    them, so this is the only path there too. ``config_conn`` is required for databricks/bigquery,
    which need the source's stored catalog/project to qualify information_schema."""
    t = source_type.lower()
    if t == "athena":
        return await _native_columns_athena(source_id, schema_name, table_name)
    if t == "govdata":
        return await _native_columns_govdata(source_id, schema_name, table_name)
    if t == "servicenow":
        return await _native_columns_servicenow(source_id, schema_name, table_name)
    if t == "jira":
        return await _native_columns_jira(source_id, schema_name, table_name)
    if not pool.has(source_id):
        return None
    if t == "trino":
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT column_name, data_type FROM information_schema.columns WHERE "
                "table_schema = $1 AND table_name = $2 ORDER BY ordinal_position",
                [schema_name, table_name],
            ),
        )
        return [(row[0], row[1]) for row in result.rows]
    if t == "clickhouse":
        # Same gap as native_schemas/_native_tables_rdbms's clickhouse branches — system.columns
        # is ClickHouse's own catalog.
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                'SELECT name, type FROM system.columns WHERE database = $1 AND "table" = $2 '
                "ORDER BY position",
                [schema_name, table_name],
            ),
        )
        return [(row[0], row[1]) for row in result.rows]
    if t in _POSTGRES_WIRE:
        # cockroachdb/yugabytedb/greenplum/redshift: connector_duckdb.py has no ATTACH connector
        # for any of them, so this direct-pool path is the only one. postgresql: the path for a
        # source the bound engine holds no live attach of (REQ-1912 — a floored source has no
        # engine catalog to list). All speak the identical wire protocol/information_schema shape.
        typings = await native_column_typings(
            source_id, source_type, schema_name, table_name, pool, config_conn
        )
        return None if typings is None else [(name, typing.data_type) for name, typing in typings]
    if t == "sqlserver":
        # The path for a SQL Server source the bound engine holds no live attach of (REQ-1912).
        # T-SQL's own spellings (nvarchar, datetime2, bit, uniqueidentifier, money) resolve
        # through the IR table's sqlserver overlay.
        from provisa.core.ir_types import to_ir

        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT COLUMN_NAME, DATA_TYPE, NUMERIC_PRECISION, NUMERIC_SCALE "
                "FROM INFORMATION_SCHEMA.COLUMNS WHERE "
                "TABLE_SCHEMA = $1 AND TABLE_NAME = $2 ORDER BY ORDINAL_POSITION",
                [schema_name, table_name],
            ),
        )
        listed = [(row[0], row[1], sized_decimal(*row[1:4])) for row in result.rows]
        return [
            (name, to_ir(reported, "sqlserver") if sized == reported else sized)
            for name, reported, sized in listed
        ]
    if t == "oracle":
        # Same gap, Oracle's own catalog view (no information_schema) — ALL_TAB_COLUMNS mirrors
        # native_tables_rdbms's ALL_TABLES/ALL_TAB_COMMENTS pairing above.
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT column_name, data_type, data_precision, data_scale FROM "
                "all_tab_columns WHERE owner = $1 AND table_name = $2 ORDER BY "
                "column_id",
                [schema_name, table_name],
            ),
        )
        return [(row[0], _oracle_spelling(*row[1:4])) for row in result.rows]
    if t == "jdbc":  # REQ-2191: as its dialect reads them
        return await _jdbc_source_driver(pool, source_id).column_types(schema_name, table_name)
    if t == "saphana":
        # REQ-1753: same "no ATTACH-mechanism seam" gap as trino above — saphana has no DuckDB
        # ATTACH connector, so this is the only path. SYS.TABLE_COLUMNS is HANA's own catalog view.
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT COLUMN_NAME, DATA_TYPE_NAME, LENGTH, SCALE FROM SYS.TABLE_COLUMNS WHERE "
                "SCHEMA_NAME = $1 AND TABLE_NAME = $2 ORDER BY POSITION",
                [schema_name, table_name],
            ),
        )
        return [(row[0], sized_decimal(*row[1:4])) for row in result.rows]
    if t == "duckdb":
        # REQ-1749: contrary to this docstring's original claim, a duckdb-type source registered
        # under the DuckDB ENGINE itself has the same pre-registration gap as trino above — the
        # engine's own ATTACH (DuckDBDuckdbConnector, alias `_src_<source_id>`) happens only once a
        # table on it is registered (REQ-1673), so resolve_available_columns_metadata's engine-
        # catalog fallback saw nothing yet and the column checkboxes never appeared. native_schemas
        # and _native_tables_rdbms's own "duckdb" branches already sidestep this via the DIRECT
        # pool connection (REQ-1746) — this mirrors that, scoped the same way to current_database().
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT column_name, data_type FROM information_schema.columns WHERE "
                "table_catalog = current_database() AND table_schema = $1 AND "
                "table_name = $2 ORDER BY ordinal_position",
                [schema_name, table_name],
            ),
        )
        return [(row[0], row[1]) for row in result.rows]
    if t in ("mysql", "mariadb", "tidb", "singlestore"):
        # `$N` — see _native_tables_rdbms's mysql/mariadb branch for why.
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT COLUMN_NAME, DATA_TYPE, NUMERIC_PRECISION, NUMERIC_SCALE, "
                "CHARACTER_MAXIMUM_LENGTH FROM information_schema.COLUMNS WHERE "
                "TABLE_SCHEMA = $1 AND TABLE_NAME = $2 ORDER BY ORDINAL_POSITION",
                [schema_name, table_name],
            ),
        )
        return [(row[0], mysql_spelling(*row[1:5])) for row in result.rows]
    if t == "snowflake":
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT column_name, data_type, numeric_precision, numeric_scale "
                "FROM information_schema.columns "
                "WHERE table_schema = $1 AND table_name = $2 ORDER BY ordinal_position",
                [schema_name, table_name],
            ),
        )
        return [(row[0], sized_decimal(*row[1:4])) for row in result.rows]
    if t == "databricks":
        if config_conn is None:
            return None
        catalog = await _source_database(source_id, config_conn)
        if not catalog:
            return None
        listing = _qualified(
            "SELECT column_name, data_type, numeric_precision, numeric_scale "
            "FROM information_schema.columns "
            "WHERE table_schema = $1 AND table_name = $2 ORDER BY ordinal_position",
            catalog,
        )
        result = await pool.execute(
            source_id, catalog_read(pool, source_id, listing, [schema_name, table_name])
        )
        return [(row[0], sized_decimal(*row[1:4])) for row in result.rows]
    if t == "bigquery":
        if config_conn is None:
            return None
        project = await _source_database(source_id, config_conn)
        if not project:
            return None
        listing = _qualified(
            "SELECT column_name, data_type FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE table_name = $1 ORDER BY ordinal_position",
            project,
            schema_name,
        )
        result = await pool.execute(source_id, catalog_read(pool, source_id, listing, [table_name]))
        return [(row[0], _bigquery_spelling(row[1])) for row in result.rows]
    if t == "hiveserver2":
        # REQ-1731 gap: see _native_tables_rdbms's hiveserver2 branch — same missing-dispatch
        # symptom, for columns. `DESCRIBE <schema>.<table>` is Hive's own catalog command (no
        # information_schema); returns (col_name, data_type, comment) rows. REQ-913: SQLGlot's
        # Describe node over the relation, its names identifier nodes.
        described = exp.Describe(this=_relation(schema_name, table_name))
        result = await pool.execute(source_id, catalog_read(pool, source_id, described))
        return [(row[0], row[1]) for row in result.rows]
    if t == "spark":
        # REQ-2272: DESCRIBE <schema>.<table> lists (col_name, data_type, comment), its columns
        # first; a partitioned table's partition section follows a row whose name starts "#".
        described = exp.Describe(this=_relation(schema_name, table_name))
        result = await pool.execute(source_id, catalog_read(pool, source_id, described))
        return list(_spark_columns(result.rows))
    if t == "exasol":
        # REQ-1731 gap: see _native_tables_rdbms's exasol branch — same missing-dispatch symptom,
        # for columns. EXA_ALL_COLUMNS is Exasol's own system-catalog view (column_type is the
        # full rendered type, e.g. "VARCHAR(64) UTF8" — same shape pyexasol's own ext.py
        # list_columns() helper reads). Its values are written in at the one render (INLINE).
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT column_name, column_type FROM EXA_ALL_COLUMNS "
                "WHERE column_schema = $1 AND column_table = $2 "
                "ORDER BY column_ordinal_position",
                [schema_name, table_name],
            ),
        )
        return [(row[0], row[1]) for row in result.rows]
    if t in ("fabric", "synapse"):
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT COLUMN_NAME, DATA_TYPE, NUMERIC_PRECISION, NUMERIC_SCALE "
                "FROM INFORMATION_SCHEMA.COLUMNS WHERE "
                "TABLE_SCHEMA = $1 AND TABLE_NAME = $2 ORDER BY ORDINAL_POSITION",
                [schema_name, table_name],
            ),
        )
        return [(row[0], sized_decimal(*row[1:4])) for row in result.rows]
    return None


# -- every column name of a schema, in one statement (REQ-464) -----------------------------------
#
# What the table search loads lazily: the column names of every table of a schema, fetched in
# ONE statement through the source's own driver, where ``native_columns`` costs a statement a
# table. One entry per source kind: its catalog's statement, and how the schema is given
# (bound, or written in for a driver that binds none — the names come from this same dispatch's
# schema list, as in ``native_columns``). Each returns rows of (table, column) in column order.

_PARAM_LOWER = (
    "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = $1 "
    "ORDER BY table_name, ordinal_position"
)
_PARAM_UPPER = (
    "SELECT TABLE_NAME, COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = $1 "
    "ORDER BY TABLE_NAME, ORDINAL_POSITION"
)
#: kind -> its statement, authored in PostgreSQL SQL, the schema its one value ($1) (REQ-913).
_SCHEMA_COLUMNS_SQL: dict[str, str] = {
    "trino": _PARAM_LOWER,
    **{kind: _PARAM_LOWER for kind in _POSTGRES_WIRE},
    "sqlserver": _PARAM_UPPER,
    "fabric": _PARAM_UPPER,
    "synapse": _PARAM_UPPER,
    "oracle": (
        "SELECT table_name, column_name FROM all_tab_columns WHERE owner = $1 "
        "ORDER BY table_name, column_id"
    ),
    "saphana": (
        "SELECT TABLE_NAME, COLUMN_NAME FROM SYS.TABLE_COLUMNS WHERE SCHEMA_NAME = $1 "
        "ORDER BY TABLE_NAME, POSITION"
    ),
    "duckdb": (
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_catalog = current_database() AND table_schema = $1 "
        "ORDER BY table_name, ordinal_position"
    ),
    **{
        kind: (
            "SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = $1 "
            "ORDER BY TABLE_NAME, ORDINAL_POSITION"
        )
        for kind in ("mysql", "mariadb", "tidb", "singlestore")
    },
    "clickhouse": (
        'SELECT "table", name FROM system.columns WHERE database = $1 ORDER BY "table", position'
    ),
    "snowflake": _PARAM_LOWER,
    "exasol": (
        "SELECT column_table, column_name FROM EXA_ALL_COLUMNS "
        "WHERE column_schema = $1 ORDER BY column_table, column_ordinal_position"
    ),
}


def _databricks_schema_columns(catalog: str, schema: str) -> tuple[exp.Expr, list[str]]:
    return _qualified(_PARAM_LOWER, catalog), [schema]


def _bigquery_schema_columns(project: str, schema: str) -> tuple[exp.Expr, list[str]]:
    listing = "SELECT table_name, column_name FROM INFORMATION_SCHEMA.COLUMNS "
    return _qualified(listing + "ORDER BY table_name, ordinal_position", project, schema), []


#: Kinds whose statement is qualified by the source's stored catalog or project: the statement
#: and its values for the database and the schema.
_SCHEMA_COLUMNS_QUALIFIED_SQL = {
    "databricks": _databricks_schema_columns,
    "bigquery": _bigquery_schema_columns,
}


def _grouped(rows) -> dict[str, list[str]]:
    columns: dict[str, list[str]] = {}
    for row in rows:
        columns.setdefault(row[0], []).append(row[1])
    return columns


async def native_schema_columns(  # REQ-464
    source_id: str,
    source_type: str,
    schema_name: str,
    pool: "SourceHandles",
    config_conn: "Connection | None" = None,
) -> "dict[str, list[str]] | None":
    """``{table: [column, ...]}`` for every table of ``schema_name``, in ONE statement through
    the source's own driver; None when this kind has no such statement here (no driver pool
    for the source, a kind listed some other way, or a catalog with no schema-wide column view —
    hiveserver2 describes one table at a time)."""
    t = source_type.lower()
    if not pool.has(source_id):
        return None
    if t in _SCHEMA_COLUMNS_SQL:
        result = await pool.execute(
            source_id, catalog_read(pool, source_id, _SCHEMA_COLUMNS_SQL[t], [schema_name])
        )
        return _grouped(result.rows)
    if t in _SCHEMA_COLUMNS_QUALIFIED_SQL:
        if config_conn is None:
            return None
        database = await _source_database(source_id, config_conn)
        if not database:
            return None
        listing, values = _SCHEMA_COLUMNS_QUALIFIED_SQL[t](database, schema_name)
        result = await pool.execute(source_id, catalog_read(pool, source_id, listing, values))
        return _grouped(result.rows)
    return None


_PK_SQL = (
    "SELECT kcu.column_name FROM information_schema.table_constraints tc "
    "JOIN information_schema.key_column_usage kcu "
    "ON tc.constraint_name = kcu.constraint_name "
    "AND tc.table_schema = kcu.table_schema AND tc.table_name = kcu.table_name "
    "WHERE tc.table_schema = $1 AND tc.table_name = $2 "
    "AND tc.constraint_type = 'PRIMARY KEY' ORDER BY kcu.ordinal_position"
)


async def native_primary_keys(  # REQ-1912
    source_id: str,
    source_type: str,
    schema_name: str,
    table_name: str,
    pool: "SourceHandles",
) -> "list[str] | None":
    """The table's primary-key columns, in key order, through the source's own driver; None for a
    type with no driver listing of keys (the caller then asks the engine's catalog, when the
    engine holds a live attach of the source). The sibling of :func:`native_columns` for the
    families whose columns it lists from ``information_schema``."""
    t = source_type.lower()
    if not pool.has(source_id):
        return None
    if t in _POSTGRES_WIRE or t == "sqlserver":
        result = await pool.execute(
            source_id, catalog_read(pool, source_id, _PK_SQL, [schema_name, table_name])
        )
        return [row[0] for row in result.rows]
    return None


class SourceNotListable(RuntimeError):
    """A source's catalog was asked for, and there is neither a listing through the source's own
    driver nor a live attach of it on the bound engine to list it through (REQ-1912)."""

    def __init__(self, source_id: str, source_type: str, engine_name: str, what: str) -> None:
        self.source_id = source_id
        self.source_type = source_type
        self.engine_name = engine_name
        super().__init__(
            f"cannot list the {what} of source {source_id!r}: its type {source_type!r} has no "
            f"listing through the source's own driver, and engine {engine_name!r} holds no live "
            "attach of it (its reads are served from replicas), so there is no engine catalog "
            "of it to list either"
        )


async def unattached_source(state, source_id: str):
    """The registered source ``source_id`` when the bound engine holds NO live attach of it
    (``replica_routing.has_live_attach``: the operator floors it, or the engine reaches it only
    by replicating it), else None — also None for an id that is not a registered source (a
    built-in catalog, the derived-view source), whose engine catalog is Provisa's own."""
    from provisa.federation.registry_view import registered_sources
    from provisa.federation.replica_routing import has_live_attach

    for source in await registered_sources(state):
        if source.id == source_id:
            if has_live_attach(source, state.federation_engine.engine):
                return None
            return source
    return None


async def require_live_attach(state, source_id: str, what: str) -> None:
    """Refuse an engine-catalog listing of a source the bound engine holds no live attach of
    (REQ-1912): a floored source has no engine catalog — on Trino none is registered — so the
    query is not attempted. Called after the source's own driver had no listing; the error names
    the source and the reason."""
    source = await unattached_source(state, source_id)
    if source is not None:
        raise SourceNotListable(
            source_id, source.type.value, state.federation_engine.engine.name, what
        )


def _listed_by_its_server(source_type: str, state) -> bool:
    """Whether a source of ``source_type`` is read through its bundled connector server on the
    bound engine (``strategy.read_through_its_server``)."""
    from provisa.core.source_type_descriptor import types_with
    from provisa.federation.strategy import read_through_its_server

    if source_type not in types_with("pgwire_replica"):
        return False
    return read_through_its_server(state.federation_engine.engine, source_type)


async def native_tables(  # REQ-012, REQ-250, REQ-252, REQ-295, REQ-307, REQ-314, REQ-322, REQ-147
    source_id: str,
    source_type: str,
    schema_name: str,
    pool: "SourceHandles",
    config_conn: "Connection",
    state,
) -> "list[AvailableTableType] | None":
    """Return table list via native introspection or None to fall back to the engine."""
    t = source_type.lower()
    if t == "athena":
        # REQ-1981: through Athena's metadata API, which runs no billed query; no column is read.
        return await _native_tables_athena(source_id, schema_name)

    if t == "govdata":
        # The adapter serves every schema it has; the source offers the ones it was given
        # (``federation.askamerica``). A schema outside that list has no tables here; one
        # inside it is listed by the engine (None).
        from provisa.federation.askamerica import serves_schema

        row = (
            await config_conn.execute_core(
                select(sources.c.id, sources.c.database).where(sources.c.id == source_id)
            )
        ).fetchone()
        if row is None or not serves_schema(row, schema_name):
            return []
        # Listed from the adapter's information_schema, which it answers as soon as it
        # listens — not through the engine's attach, which waits on the adapter's pg_catalog.
        from provisa.api.admin.types import AvailableTableType
        from provisa.federation.pgwire_replica import adapter_tables

        source = await _adapter_source(source_id)
        async with _adapter_bound():
            names = await adapter_tables(source, schema_name.strip().lower())
        return [AvailableTableType(name=name, comment=None) for name in names]

    if t == "servicenow":
        # REQ-1954: every table of the instance, by name with its label, under its theme; read
        # from the adapter's table list, so no table's columns are resolved to list them.
        from provisa.api.admin.types import AvailableTableType
        from provisa.federation.pgwire_replica import servicenow_table_list

        source = await _adapter_source(source_id)
        async with _adapter_bound():
            listed = await servicenow_table_list(source, schema_name.strip().lower())
        return [
            AvailableTableType(name=name, comment=label, group=theme)
            for name, label, theme in listed
        ]

    if t == "jira":
        # REQ-2069: every form the account can create an issue of, under its project; read from
        # the adapter's form list, so no form's fields are read to list them.
        from provisa.api.admin.types import AvailableTableType
        from provisa.federation.pgwire_replica import jira_form_list

        source = await _adapter_source(source_id)
        async with _adapter_bound():
            forms = await jira_form_list(source, schema_name.strip().lower())
        return [
            AvailableTableType(name=name, comment=issue_type, group=project_key)
            for project_key, issue_type, name in forms
        ]

    if _listed_by_its_server(t, state):
        # Listed from the connector server's information_schema as soon as it listens, as a
        # govdata source's are -- not through the engine's attach of that server, which waits for
        # its first catalog query: it counts the rows of every table, and on a cold runner that ran
        # past the Register Table form's wait for the list (core lane, alpha.482 round 2).
        from provisa.api.admin.types import AvailableTableType
        from provisa.federation.pgwire_replica import adapter_tables

        source = await _adapter_source(source_id)
        async with _adapter_bound():
            names = await adapter_tables(source, schema_name.strip().lower())
        return [AvailableTableType(name=name, comment=None) for name in names]

    if t == "openapi":
        return await _native_tables_openapi(source_id, schema_name, state)

    if t == "dbt":  # REQ-2228: its models, none registered by being listed
        from provisa.api.admin._dbt_table_registration import offered_tables

        return await offered_tables(source_id, schema_name, config_conn)

    if t in ("graphql", "graphql_remote"):
        return await _native_tables_graphql(source_id, schema_name, config_conn, state)

    if t in ("grpc", "grpc_remote"):
        return await _native_tables_grpc(source_id, schema_name, state)

    if t == "kafka":
        return await _native_tables_kafka(source_id, schema_name, config_conn)

    if t in ("neo4j", "sparql"):
        return []

    if t == "quickbooks":  # REQ-2197: the Accounting API's entities
        from provisa.api.admin.types import AvailableTableType
        from provisa.quickbooks.entities import ENTITIES, table_name as _qb_table

        return [
            AvailableTableType(name=_qb_table(e.name), comment=e.description)
            for e in ENTITIES.values()
        ]

    if t == "elasticsearch":
        return await _native_tables_elasticsearch(source_id, schema_name, config_conn, state)

    if t in CODE_SOURCE_TYPES:  # REQ-1984, REQ-1993, REQ-2200: the code's @table functions
        from provisa.api.admin.types import AvailableTableType
        from provisa.codesource import discovery as _code

        found = await _code.tables(state, source_id)
        return (
            None
            if found is None
            else [
                AvailableTableType(name=n, comment=d or None, required_parameters=required)
                for n, d, required in found
            ]
        )

    if t == "cosmosdb":  # REQ-1982
        from provisa.api.admin.types import AvailableTableType
        from provisa.cosmosdb import introspect as _cosmos

        names = await _cosmos.containers(state, source_id)
        return None if names is None else [AvailableTableType(name=n, comment=None) for n in names]

    if t == "mongodb":  # REQ-1730
        from provisa.api.admin.types import AvailableTableType
        from provisa.mongodb import introspect as _mongo

        names = await _mongo.collections(state, source_id, schema_name)
        return None if names is None else [AvailableTableType(name=n, comment=None) for n in names]

    if t == "qdrant":  # REQ-1983
        from provisa.api.admin.types import AvailableTableType
        from provisa.qdrant import introspect as _qdrant

        names = await _qdrant.collections(state, source_id)
        return None if names is None else [AvailableTableType(name=n, comment=None) for n in names]

    if t == "redis":
        return await _native_tables_redis(source_id, schema_name, config_conn, state)

    if t == "cassandra":
        return await _native_tables_cassandra(source_id, schema_name, config_conn, state)

    if t == "prometheus":
        return await _native_tables_prometheus(source_id, schema_name, config_conn, state)

    if t == "pinot":
        return await _native_tables_pinot(source_id, schema_name, config_conn)

    if t == "druid":
        return await _native_tables_druid(source_id, schema_name, config_conn)

    if t == "hive_s3":
        return await _native_tables_hive_s3(source_id, schema_name, config_conn)

    if t == "sqlite":
        return await _native_tables_sqlite(source_id, schema_name, config_conn)

    # REQ-1732/REQ-1743: see native_schemas's csv/parquet/delta_lake/iceberg branch — the source IS
    # the one table, named after the source id itself (each connector's view_ddl).
    if t in ("csv", "parquet", "delta_lake", "iceberg"):
        from provisa.api.admin.types import AvailableTableType

        if schema_name != "main":
            return []
        return [AvailableTableType(name=source_id, comment=None)]

    # REQ-1742: see native_schemas's google_sheets branch — the source IS the one table, named
    # after the source id itself (DuckDBGsheetsConnector's view_ddl), same shape as csv/parquet.
    if t == "google_sheets":
        from provisa.api.admin.types import AvailableTableType

        if schema_name != "main":
            return []
        return [AvailableTableType(name=source_id, comment=None)]

    # REQ-1745: rss/websocket — one feed/socket per source — and ingest, as a matching one-table-
    # per-source placeholder (real ingest usage allows several independently-named backing tables
    # per source, per state.ingest_tables' source_id -> {table_name -> columns} shape; a genuine
    # "type a new table name" input, mirroring the neo4j/sparql custom-projection mode, is the real
    # fix for that and is left as a follow-up — this unblocks the ONE-table case, which is exactly
    # what was completely unreachable before). Named after the source id, as csv/parquet above.
    if t in ("rss", "websocket", "ingest", "logs"):
        from provisa.api.admin.types import AvailableTableType

        if schema_name != "default":
            return []
        return [AvailableTableType(name=source_id, comment=None)]

    # REQ-1923: the canonical tables, the same for every mailbox: those of the resources the
    # source reads -- mail, calendars, tasks (REQ-1994).
    if t in ("google_workspace", "microsoft_365"):
        from provisa.api.admin.types import AvailableTableType
        from provisa.core.canonical_mail import TABLES as CANONICAL
        from provisa.core.canonical_mail import tables_for

        if schema_name != "default":
            return []
        mapping = (
            await config_conn.execute_core(
                select(sources.c.mapping).where(sources.c.id == source_id)
            )
        ).scalar_one()
        resources = list((mapping or {}).get("resources") or [])
        return [
            AvailableTableType(name=name, comment=CANONICAL[name].note)
            for name in tables_for(resources)
        ]

    # See native_schemas's snowflake/databricks/bigquery/fabric/synapse branches for why these
    # need their own path rather than falling through to _native_tables_rdbms's engine-catalog
    # assumption (that function has no config_conn to look up a source's catalog/project with).
    if t == "snowflake":
        from provisa.api.admin.types import AvailableTableType

        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = $1 AND table_type = 'BASE TABLE' ORDER BY table_name",
                [schema_name],
            ),
        )
        # REQ-2230: a Dynamic Table is offered as a table, and says what it is.
        from provisa.executor.snowflake_objects import dynamic_tables

        dynamic = {d.name: d for d in await dynamic_tables(pool, source_id, schema_name)}
        return [
            AvailableTableType(
                name=name,
                comment=" — ".join(p for p in ("DYNAMIC TABLE", dynamic[name].comment) if p)
                if name in dynamic
                else None,
            )
            for name in sorted({row[0] for row in result.rows} | dynamic.keys())
        ]

    if t == "databricks":
        from provisa.api.admin.types import AvailableTableType

        catalog = await _source_database(source_id, config_conn)
        if not catalog:
            return None
        listing = _qualified(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = $1 ORDER BY table_name",
            catalog,
        )
        result = await pool.execute(
            source_id, catalog_read(pool, source_id, listing, [schema_name])
        )
        return [AvailableTableType(name=row[0], comment=None) for row in result.rows]

    if t == "bigquery":
        from provisa.api.admin.types import AvailableTableType

        project = await _source_database(source_id, config_conn)
        if not project:
            return None
        listing = _qualified(
            "SELECT table_name FROM INFORMATION_SCHEMA.TABLES ORDER BY table_name",
            project,
            schema_name,
        )
        result = await pool.execute(source_id, catalog_read(pool, source_id, listing))
        return [AvailableTableType(name=row[0], comment=None) for row in result.rows]

    if t in ("fabric", "synapse"):
        from provisa.api.admin.types import AvailableTableType

        # A Synapse serverless pool holds no tables of its own, only views and external tables,
        # so its views are what it offers; a Fabric warehouse offers its base tables.
        result = await pool.execute(
            source_id,
            catalog_read(
                pool,
                source_id,
                _WAREHOUSE_TABLES_SQL[t],
                [schema_name],
            ),
        )
        return [AvailableTableType(name=row[0], comment=None) for row in result.rows]

    return await _native_tables_rdbms(source_id, source_type, schema_name, pool)


#: A Fabric warehouse's base tables, and a Synapse serverless pool's views and external tables
#: (it holds no tables of its own), the schema their one value.
_WAREHOUSE_TABLES_SQL = {
    "fabric": (
        "SELECT TABLE_NAME, NULL FROM INFORMATION_SCHEMA.TABLES "
        "WHERE TABLE_SCHEMA = $1 AND TABLE_TYPE IN ('BASE TABLE') ORDER BY TABLE_NAME"
    ),
    "synapse": (
        "SELECT TABLE_NAME, NULL FROM INFORMATION_SCHEMA.TABLES "
        "WHERE TABLE_SCHEMA = $1 AND TABLE_TYPE IN ('BASE TABLE', 'VIEW') ORDER BY TABLE_NAME"
    ),
}


# ── Stored-procedure / routine discovery (REQ-887) ──────────────────────────
#
# Extends database-source introspection to discover source-resident routines
# (stored procedures + functions) from the vendor catalog and classify each as
# read-returning ("query") or write/side-effecting ("mutation"). Discovered routines are
# OFFERED, never registered: a steward registers the ones the catalog should carry as
# commands, one at a time (the admin ``availableFunctions`` picker, then the command form) —
# registration is the curation step, for commands as for tables.

# GraphQL scalar names — reuse the tracked-function argument type vocabulary.
_PG_TYPE_TO_GQL: dict[str, str] = {
    "smallint": "Int",
    "integer": "Int",
    "bigint": "Int",
    "int2": "Int",
    "int4": "Int",
    "int8": "Int",
    "real": "Float",
    "double precision": "Float",
    "numeric": "Float",
    "decimal": "Float",
    "float4": "Float",
    "float8": "Float",
    "boolean": "Boolean",
    "bool": "Boolean",
}


def _pg_type_to_gql(pg_type: str) -> str:
    """Map a Postgres argument type name to a GraphQL scalar type name."""
    base = pg_type.strip().lower().split("(")[0].strip()
    if base in _PG_TYPE_TO_GQL:
        return _PG_TYPE_TO_GQL[base]
    if base.startswith("timestamp") or base in ("date", "time", "timestamptz"):
        return "DateTime"
    return "String"


@dataclass
class RoutineArg:
    """A single input argument of a discovered routine."""

    name: str
    type: str  # GraphQL scalar type name


@dataclass(frozen=True)
class RoutineOutput:
    """A value a discovered routine leaves in an OUT or INOUT parameter, as the column its call
    answers it in."""

    name: str
    type: str  # IR type name: a command's output columns are declared in these (REQ-1159)


@dataclass
class DiscoveredRoutine:
    """A stored procedure / function discovered from a source's routine catalog."""

    schema_name: str
    routine_name: str
    kind: str  # "query" (read-returning) | "mutation" (write/side-effecting)
    returns_setof: bool
    arguments: list[RoutineArg] = field(default_factory=list)
    description: str | None = None
    # REQ-205: a stored procedure's parameters, OUT ones included; None for a function.
    procedure: tuple[ProcedureParameter, ...] | None = None
    # REQ-205: the values its OUT and INOUT parameters answer, a function's TABLE columns included.
    outputs: tuple[RoutineOutput, ...] = ()
    # Whether it has an OUT or INOUT value at all: a cursor's columns are in no catalog.
    gives_values: bool = False


def classify_routine(prokind: str, provolatile: str) -> str:
    """Classify a Postgres routine as read-returning ("query") or side-effecting ("mutation").

    prokind: 'p' = procedure, 'f' = function, 'a' = aggregate, 'w' = window.
    provolatile: 'i' = immutable, 's' = stable, 'v' = volatile.

    Procedures always mutate (called via CALL, may run COMMIT). Functions are
    read-returning only when the planner-declared volatility is immutable/stable;
    a volatile function may side-effect, so it is treated as a mutation. This
    mirrors the REQ-887 scenario (prokind + provolatile drive the split).
    """
    if prokind == "p":
        return "mutation"
    if provolatile in ("i", "s"):
        return "query"
    return "mutation"


# proallargtypes and proargmodes are NULL where every argument is an IN one; proargnames and
# proargmodes align with all of the arguments, OUT ones included. obj_description carries the
# COMMENT ON FUNCTION text. Restricted to prokind IN ('f','p') — aggregates and
# window functions are not callable as tracked functions.
_PG_ROUTINE_SQL = (
    "SELECT n.nspname, p.proname, p.prokind::text, p.provolatile::text, p.proretset, "
    "COALESCE(p.proargnames, ARRAY[]::text[]) AS arg_names, "
    "ARRAY(SELECT format_type(t, NULL) FROM "
    "unnest(COALESCE(p.proallargtypes, p.proargtypes::oid[])) AS t) AS arg_types, "
    "obj_description(p.oid, 'pg_proc') AS description, "
    "COALESCE(p.proargmodes::text[], ARRAY[]::text[]) AS arg_modes "
    "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
    "WHERE n.nspname = $1 AND p.prokind IN ('f', 'p') ORDER BY p.proname, p.oid"
)
#: pg_proc.proargmodes: a VARIADIC argument takes a value, a TABLE one is a column of the result.
_PG_ARG_MODES = {"i": IN, "v": IN, "o": OUT, "t": OUT, "b": INOUT}


def _row_to_routine(row) -> DiscoveredRoutine:
    """Build a DiscoveredRoutine from a Postgres pg_proc catalog row."""
    schema, name, prokind, provolatile, proretset, arg_names, arg_types, description, arg_modes = (
        row
    )
    names = list(arg_names or [])
    modes = list(arg_modes or [])
    parameters = [
        ProcedureParameter(
            name=names[i] if i < len(names) and names[i] else f"arg{i + 1}",
            mode=_PG_ARG_MODES[modes[i]] if modes else IN,
            type=pg_type,
        )
        for i, pg_type in enumerate(arg_types or [])
    ]
    gives = [
        (p, i < len(names) and bool(names[i])) for i, p in enumerate(parameters) if p.gives_value
    ]
    return DiscoveredRoutine(
        schema_name=schema,
        routine_name=name,
        kind=classify_routine(prokind, provolatile),
        returns_setof=bool(proretset),
        arguments=[
            RoutineArg(
                name=p.name,
                type=_procedure_argument_type(p.type, "postgres")
                if prokind == "p"
                else _pg_type_to_gql(p.type),
            )
            for p in parameters
            if p.takes_value
        ],
        description=description,
        procedure=tuple(parameters) if prokind == "p" else None,
        outputs=tuple(
            # PostgreSQL answers a value without a name as column1, column2, ... by its place.
            RoutineOutput(p.name if named else f"column{at}", _output_type(p.type, "postgres"))
            for at, (p, named) in enumerate(gives, start=1)
        ),
        gives_values=bool(gives),
    )


#: The types of other databases' parameters PostgreSQL has no type named as.
_VENDOR_TYPE_TO_GQL = {
    "int": "Int",
    "tinyint": "Int",
    "mediumint": "Int",
    "binary_integer": "Int",
    "number": "Float",
    "float": "Float",
    "double": "Float",
    "decfloat": "Float",
    "money": "Float",
    "smallmoney": "Float",
    "binary_float": "Float",
    "binary_double": "Float",
    "pl/sql boolean": "Boolean",
    "datetime": "DateTime",
    "datetime2": "DateTime",
    "smalldatetime": "DateTime",
}


def _procedure_argument_type(source_type: str, dialect: str) -> str:
    """The argument type of a procedure's parameter of ``source_type``."""
    base = source_type.strip().lower().split("(")[0].strip()
    if base == "date":
        return "DateTime" if dialect == "oracle" else "Date"  # Oracle's DATE holds a time
    if base == "time":
        return "String"
    if base == "bit" and dialect == "tsql":
        return "Boolean"
    if dialect != "postgres" and base in _VENDOR_TYPE_TO_GQL:
        return _VENDOR_TYPE_TO_GQL[base]
    return _pg_type_to_gql(source_type)


#: A dialect's name as the IR's type aliases are keyed (ir_types.to_ir), where they differ.
_IR_PLATFORM = {"tsql": "sqlserver"}
#: The parameter types the IR's aliases, which are of columns, name otherwise than a call's driver
#: answers them, or not at all.
_VENDOR_TYPE_TO_IR = {
    ("mysql", "tinyint"): "smallint",
    ("mysql", "mediumint"): "integer",
    ("mysql", "bit"): "bigint",
    ("mysql", "binary"): "bytea",
    ("mysql", "varbinary"): "bytea",
    ("mysql", "tinyblob"): "bytea",
    ("mysql", "mediumblob"): "bytea",
    ("mysql", "longblob"): "bytea",
    ("tsql", "timestamp"): "bytea",  # a row's version, no time
    ("oracle", "float"): "numeric",  # bound as a decimal
    ("oracle", "binary_integer"): "integer",
    ("oracle", "pls_integer"): "integer",
    ("oracle", "pl/sql boolean"): "boolean",
    ("db2", "decfloat"): "numeric",
    ("db2", "binary"): "bytea",
    ("db2", "varbinary"): "bytea",
}


def _output_type(source_type: str, dialect: str) -> str:
    """The IR type of the value a parameter of ``source_type`` is left with."""
    from provisa.core.ir_types import to_ir, type_name

    vendor = _VENDOR_TYPE_TO_IR.get((dialect, type_name(source_type)))
    return vendor or to_ir(source_type, _IR_PLATFORM.get(dialect, dialect))


def _procedure_outputs(
    parameters: list[ProcedureParameter], dialect: str
) -> tuple[RoutineOutput, ...]:
    """The values a procedure's call answers. One of Oracle's that opens a cursor answers the
    cursor's rows in their place, whose columns its catalog does not list."""
    if any(p.type.lower() == "ref cursor" for p in parameters if p.gives_value):
        return ()
    return tuple(
        RoutineOutput(p.name, _output_type(p.type, dialect)) for p in parameters if p.gives_value
    )


# A source's stored procedures (REQ-205), one row per parameter in its declared order and one for a
# procedure with none: which procedure it is (overloads share a name), its name, its comment, then
# the parameter's name, mode, type, length, precision and scale.
_TSQL_PROCEDURES = (
    "SELECT r.SPECIFIC_NAME, r.ROUTINE_NAME, NULL, p.PARAMETER_NAME, p.PARAMETER_MODE, "
    "p.DATA_TYPE, p.CHARACTER_MAXIMUM_LENGTH, p.NUMERIC_PRECISION, p.NUMERIC_SCALE "
    "FROM INFORMATION_SCHEMA.ROUTINES r LEFT JOIN INFORMATION_SCHEMA.PARAMETERS p "
    "ON p.SPECIFIC_SCHEMA = r.SPECIFIC_SCHEMA AND p.SPECIFIC_NAME = r.SPECIFIC_NAME "
    "WHERE r.ROUTINE_SCHEMA = $1 AND r.ROUTINE_TYPE = 'PROCEDURE' "
    # SQL Server's own in a user's schema: msdb.dbo.sp_add_jobstep runs the SQL it is given.
    "AND OBJECTPROPERTY(OBJECT_ID(QUOTENAME(r.SPECIFIC_SCHEMA) + '.' + "
    "QUOTENAME(r.SPECIFIC_NAME)), 'IsMSShipped') = 0 "
    "ORDER BY r.ROUTINE_NAME, p.ORDINAL_POSITION"
)
# A MySQL function may share its procedure's name; PARAMETERS says whose each one is.
_MYSQL_PROCEDURES = (
    "SELECT r.SPECIFIC_NAME, r.ROUTINE_NAME, r.ROUTINE_COMMENT, p.PARAMETER_NAME, "
    "p.PARAMETER_MODE, p.DATA_TYPE, p.CHARACTER_MAXIMUM_LENGTH, p.NUMERIC_PRECISION, "
    "p.NUMERIC_SCALE FROM information_schema.ROUTINES r LEFT JOIN information_schema.PARAMETERS p "
    "ON p.SPECIFIC_SCHEMA = r.ROUTINE_SCHEMA AND p.SPECIFIC_NAME = r.SPECIFIC_NAME "
    "AND p.ROUTINE_TYPE = 'PROCEDURE' "
    "WHERE r.ROUTINE_SCHEMA = $1 AND r.ROUTINE_TYPE = 'PROCEDURE' "
    "ORDER BY r.ROUTINE_NAME, p.ORDINAL_POSITION"
)
# A procedure of a package is not listed: a command names a schema and a procedure.
_ORACLE_PROCEDURES = (
    "SELECT p.object_id, p.object_name, NULL, a.argument_name, a.in_out, a.data_type, "
    "NULL, NULL, NULL FROM all_procedures p LEFT JOIN all_arguments a "
    "ON a.object_id = p.object_id AND a.data_level = 0 AND a.argument_name IS NOT NULL "
    "WHERE p.owner = $1 AND p.object_type = 'PROCEDURE' ORDER BY p.object_name, a.position"
)
# ROWTYPE: P an input, O an output, B both; the others are of a result.
_DB2_PROCEDURES = (
    "SELECT r.SPECIFICNAME, r.ROUTINENAME, r.REMARKS, p.PARMNAME, p.ROWTYPE, p.TYPENAME, "
    "NULL, NULL, NULL FROM SYSCAT.ROUTINES r LEFT JOIN SYSCAT.ROUTINEPARMS p "
    "ON p.ROUTINESCHEMA = r.ROUTINESCHEMA AND p.SPECIFICNAME = r.SPECIFICNAME "
    "AND p.ROWTYPE IN ('P', 'O', 'B') "
    "WHERE r.ROUTINESCHEMA = $1 AND r.ROUTINETYPE = 'P' "
    "ORDER BY r.ROUTINENAME, r.SPECIFICNAME, p.ORDINAL"
)
_PROCEDURES_BY_DIALECT = {
    "tsql": _TSQL_PROCEDURES,
    "mysql": _MYSQL_PROCEDURES,
    "oracle": _ORACLE_PROCEDURES,
    "db2": _DB2_PROCEDURES,
}
_CATALOG_MODES = {
    "IN": IN,
    "OUT": OUT,
    "INOUT": INOUT,
    "IN/OUT": INOUT,
    "P": IN,
    "O": OUT,
    "B": INOUT,
}
_LENGTH_TYPES = frozenset({"char", "varchar", "nchar", "nvarchar", "binary", "varbinary"})


def _spelled(data_type: str, length: int | None, precision: int | None, scale: int | None) -> str:
    """A parameter's type with the size it is declared with: a T-SQL variable without one holds
    one character, or no fraction."""
    name = data_type.lower()
    if name in _LENGTH_TYPES and length is not None:
        return f"{data_type}({'max' if length == -1 else length})"
    if name in ("decimal", "numeric") and precision is not None:
        return f"{data_type}({precision}, {scale or 0})"
    return data_type


def _procedures(schema_name: str, rows, dialect: str) -> list[DiscoveredRoutine]:
    """The procedures of ``rows``, one per parameter (:data:`_PROCEDURES_BY_DIALECT`)."""
    found: dict[object, tuple[str, str | None, list[ProcedureParameter]]] = {}
    for specific, name, comment, parameter, mode, data_type, length, precision, scale in rows:
        _name, _comment, parameters = found.setdefault(specific, (name, comment or None, []))
        if mode is None:
            continue
        parameters.append(
            ProcedureParameter(
                # T-SQL's own name for a parameter begins with @.
                name=(parameter or f"arg{len(parameters) + 1}").removeprefix("@"),
                mode=_CATALOG_MODES[mode.strip()],
                type=_spelled(data_type, length, precision, scale),
            )
        )
    return [
        DiscoveredRoutine(
            schema_name=schema_name,
            routine_name=name,
            kind="mutation",
            returns_setof=False,
            arguments=[
                RoutineArg(name=p.name, type=_procedure_argument_type(p.type, dialect))
                for p in parameters
                if p.takes_value
            ],
            description=comment,
            procedure=tuple(parameters),
            outputs=_procedure_outputs(parameters, dialect),
            gives_values=any(p.gives_value for p in parameters),
        )
        for name, comment, parameters in found.values()
    ]


async def _pg_routines(
    source_id: str, schema_name: str, pool: "SourceHandles"
) -> list[DiscoveredRoutine]:
    result = await pool.execute(
        source_id, catalog_read(pool, source_id, _PG_ROUTINE_SQL, [schema_name])
    )
    routines = [_row_to_routine(row) for row in result.rows]
    if is_the_databases_own("postgres", schema_name):
        return [r for r in routines if r.procedure is None]
    return routines


async def native_routines(  # REQ-887
    source_id: str,
    source_type: str,
    schema_name: str,
    pool: "SourceHandles",
) -> "list[DiscoveredRoutine] | None":
    """Discover + classify stored procedures/functions in a schema.

    Returns None when no native routine-catalog path exists for the source type
    (caller skips routine registration — there is no engine fallback for routines).
    Introspection errors propagate: a failing catalog query is a real source
    fault, not an empty routine set.
    """
    if not pool.has(source_id):
        return None

    t = source_type.lower()
    if t == "postgresql":
        return await _pg_routines(source_id, schema_name, pool)

    # REQ-205: every other relational source that has stored procedures lists those alone: a
    # function of theirs is no relation SELECT * FROM reads.
    if t not in ("jdbc", "mysql", "mariadb", "sqlserver", "oracle"):
        return None
    dialect = pool.dialect_for(source_id)
    if dialect not in DIALECTS:
        return None
    if dialect != "postgres" and is_the_databases_own(dialect, schema_name):
        return []  # no command calls them
    if t == "jdbc":
        driver = _jdbc_source_driver(pool, source_id)
        # SQL Server's metadata lists its own procedures among a schema's: its catalog tells them.
        if driver.is_jdbc and not driver.is_sql_server:
            listed = await driver.procedure_parameters(schema_name)
            return _procedures(schema_name, listed, dialect)
    if dialect == "postgres":
        return await _pg_routines(source_id, schema_name, pool)
    listing = _PROCEDURES_BY_DIALECT[dialect]
    result = await pool.execute(source_id, catalog_read(pool, source_id, listing, [schema_name]))
    return _procedures(schema_name, result.rows, dialect)
