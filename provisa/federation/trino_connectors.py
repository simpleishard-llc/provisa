# Copyright (c) 2026 Kenneth Stott
# Canary: 0f86dfed-dfca-45a0-beba-39bb56617b90
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Trino connector registry (REQ-842).

All Trino catalog connectors — one per reachable source type — extracted from connector.py.
``TRINO_CONNECTORS`` is the single source of truth for a type's Trino ``connector.name``
(the ``USING`` clause in ``CREATE CATALOG``).  A source type absent here gets no Trino catalog.

Trino connector classes follow the ``_TrinoConnector`` base: declare ``trino_connector``
(the ``connector.name``), and ``details()`` returns the catalog ``.properties`` body.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from provisa.core.models import Source

from provisa.codesource.languages import ATTACHED_CODE_TYPES
from provisa.federation.connector_base import Capability, Connector, Mechanism
from provisa.federation.codehost_connectors import CodeHost, is_dev, natives_win, trino_details
from provisa.security.redaction import note_live_credential

# --- Trino: a broad federator (many source types, all ATTACH via catalogs) ---


# The Trino connector is the SOURCE OF TRUTH for a source type's catalog (REQ-842): it declares the
# Trino ``connector.name`` (``trino_connector`` — the ``USING`` clause) and produces the catalog
# ``.properties`` (``details``). A source type with no Trino connector class is simply NOT reachable
# by Trino — no catalog is created for it (catalog.py consults this registry, never a parallel map).


class _TrinoConnector(Connector):
    """Base for a Trino catalog connector: ATTACH mechanism, a declared ``trino_connector`` name, and
    a ``details`` that returns the connector ``.properties`` (minus ``connector.name``, which the
    ``CREATE CATALOG ... USING <trino_connector>`` clause supplies)."""

    engine = "trino"
    mechanism = Mechanism.ATTACH_RW  # primary: federated live in place
    trino_connector: str = ""  # the Trino connector.name for the USING clause

    def capability(self) -> Capability:
        return Capability(
            predicate_pushdown=True, join_pushdown=True, aggregate_pushdown=True, write=True
        )

    def catalog_details(self, source: Source, catalog_name: str) -> dict:
        """The ``CREATE CATALOG`` properties of ``source``'s catalog named ``catalog_name``: its
        ``details`` for every connector whose properties do not depend on the catalog's own name.
        The ``file`` connectors override it to give each catalog its own ``base-directory``."""
        del catalog_name
        return self.details(source)

    def post_create(self, conn, source: Source, catalog_name: str) -> None:
        """Optional follow-up DDL after ``CREATE CATALOG`` succeeds. Default no-op — most
        connectors expose their schemas/tables the moment the catalog exists. Lakehouse
        connectors backed by a metastore that starts out empty (delta_lake/iceberg, REQ-1743)
        override this to register the source's one table into the metastore."""
        return


# The source types whose instant (a column declared timestamptz, REQ-2050) Trino types as a plain
# TIMESTAMP, the UTC wall time with no zone (Trino 481): the MySQL family's TIMESTAMP and an
# Elasticsearch date. Their declared instants are read as with_timezone(col, 'UTC') in Trino's
# physical SQL (transpiler.transpile.rewrite_instants_for_trino).
TRINO_INSTANT_AS_TIMESTAMP = frozenset({"mariadb", "mysql", "tidb", "elasticsearch"})


def trino_utc_wall_columns(state: Any) -> dict[tuple[str, str, str], set[str]]:
    """``(catalog, schema, table)`` -> the columns declared timestamptz of each registered table
    whose source is one of :data:`TRINO_INSTANT_AS_TIMESTAMP`, as Trino addresses it: the source's
    catalog, under the org being served."""
    from provisa.core.ir_types import to_ir

    types = getattr(state, "source_types", None) or {}
    catalogs = getattr(state, "source_catalogs", None) or {}
    out: dict[tuple[str, str, str], set[str]] = {}
    for table in getattr(state, "tables", None) or []:
        source_id = table.get("source_id")
        if types.get(source_id) not in TRINO_INSTANT_AS_TIMESTAMP or source_id not in catalogs:
            continue
        instants = {
            c["column_name"]
            for c in table.get("columns") or []
            if c.get("data_type") and to_ir(c["data_type"]) == "timestamptz"
        }
        if instants:
            key = (catalogs[source_id], table["schema_name"].lower(), table["table_name"].lower())
            out[key] = instants
    return out


# The Trino JDBC connectors that take ``statistics.enabled`` (their client module binds
# JdbcStatisticsConfig, Trino 481). Any other refuses a catalog that sets it ("Configuration
# property 'statistics.enabled' was not used"): Oracle, SingleStore and ClickHouse among them.
_STATISTICS_CONNECTORS = frozenset(
    {"postgresql", "mysql", "mariadb", "sqlserver", "redshift", "exasol"}
)


class _TrinoJdbcConnector(_TrinoConnector):
    """Any JDBC-reachable relational/warehouse/lake source: a connection-url + credentials, built from
    the source's ``jdbc_url``. One class parametrized by ``source_type`` + ``trino_connector``."""

    # Catalog properties a source type needs beyond the connection (see ``_TRINO_JDBC_EXTRA``).
    extra_properties: dict[str, str] = {}

    def details(self, source: Source) -> dict:
        from provisa.core.secrets import resolve_secrets

        host = resolve_secrets(source.host or "")
        jdbc_url = source.jdbc_url(host=host, port=source.port)
        if not jdbc_url:
            return {}
        props = {
            "connection-url": jdbc_url,
            "connection-user": resolve_secrets(source.username or ""),
            "connection-password": resolve_secrets(source.password or "", credential=True),
        }
        if self.trino_connector in _STATISTICS_CONNECTORS:
            props["statistics.enabled"] = "false"
        props.update(self.extra_properties)
        return props


class TrinoPostgresConnector(_TrinoJdbcConnector):
    source_type = "postgresql"
    trino_connector = "postgresql"
    materialized_store = True  # REQ-846: PG is the one proven materialized store today

    def capability(self) -> Capability:
        # REQ-1934 key_range: measured -- a key range is pushed into the connector's JDBC query.
        # No block_sample: the table is one split, so TABLESAMPLE SYSTEM keeps all of it or none.
        return Capability(
            predicate_pushdown=True,
            join_pushdown=True,
            aggregate_pushdown=True,
            write=True,
            key_range=True,
        )

    def details(self, source: Source) -> dict:
        import os

        from provisa.core.secrets import resolve_secrets

        host = resolve_secrets(source.host or "")
        port = source.port
        # REQ-ITEST: Trino runs inside Docker; source.host may be 'localhost' (host-visible
        # address) which is unreachable from inside the coordinator/worker containers.
        # PROVISA_ENGINE_CONTROL_PLANE_HOST/PORT redirect catalog JDBC URLs to the
        # Docker-internal address (e.g. 'postgres:5432') — identical to what
        # trino_system_catalogs.engine_visible_address() does for system catalogs.
        # Not set in production → no behaviour change.
        host = os.environ.get("PROVISA_ENGINE_CONTROL_PLANE_HOST", host)
        port = int(os.environ.get("PROVISA_ENGINE_CONTROL_PLANE_PORT", port or 5432))
        jdbc_url = source.jdbc_url(host=host, port=port)
        if not jdbc_url:
            return {}
        return {
            "connection-url": jdbc_url,
            "connection-user": resolve_secrets(source.username or ""),
            "connection-password": resolve_secrets(source.password or "", credential=True),
            "statistics.enabled": "false",
        }


class TrinoMysqlConnector(_TrinoJdbcConnector):
    source_type = "mysql"
    trino_connector = "mysql"


class TrinoSqlServerConnector(_TrinoJdbcConnector):
    source_type = "sqlserver"
    trino_connector = "sqlserver"


class TrinoSnowflakeConnector(_TrinoConnector):
    """Snowflake, read live via Trino's own dedicated snowflake connector (REQ-1730). Not a plain
    JDBC connector: besides connection-url/user/password it needs snowflake.account/database/
    warehouse/role as SEPARATE catalog properties — the generic _TrinoJdbcConnector (connection-url
    only) produced no working catalog here, the same gap delta_lake/iceberg had (REQ-842).
    Source.host is the full "<account>.snowflakecomputing.com" the Sources form's Account URL field
    collects (SourceFormFields.tsx) — SnowflakeDriver.connect (the DIRECT driver) already passes
    this same value straight to snowflake-connector-python's own `account` kwarg, so it's a proven
    account identifier; warehouse/role come from federation_hints exactly like that driver reads
    them (SourcesPage.tsx's federationHints only ever sets warehouse/schema/role for this type)."""

    source_type = "snowflake"
    trino_connector = "snowflake"

    def details(self, source: Source) -> dict:
        from provisa.core.secrets import resolve_secrets

        host = resolve_secrets(source.host or "")
        if not host:
            return {}
        suffix = ".snowflakecomputing.com"
        account = host[: -len(suffix)] if host.endswith(suffix) else host
        host_with_domain = host if host.endswith(suffix) else f"{host}{suffix}"
        props = {
            "connection-url": f"jdbc:snowflake://{host_with_domain}",
            "connection-user": resolve_secrets(source.username or ""),
            "connection-password": resolve_secrets(source.password or "", credential=True),
            "snowflake.account": account,
            "snowflake.database": resolve_secrets(source.database or ""),
        }
        warehouse = source.federation_hints.get("warehouse")
        if warehouse:
            props["snowflake.warehouse"] = warehouse
        role = source.federation_hints.get("role")
        if role:
            props["snowflake.role"] = role
        return props


class TrinoBigQueryConnector(_TrinoConnector):
    """BigQuery, read live via Trino's own dedicated bigquery connector (REQ-1730). Not a JDBC
    connector at all (BigQuery has no JDBC wire) — needs bigquery.project-id plus a credentials
    property, so the generic _TrinoJdbcConnector (empty jdbc_url() for this type, same gap
    delta_lake/iceberg/snowflake/csv/parquet had) produced no working catalog (REQ-842).
    Source.database is the GCP project id (SourceFormFields.tsx's "Project ID" field). Credentials:
    service_account auth stores the key file path in federation_hints["credentials_path"]
    (SourcesPage.tsx) — read and base64-encode it into bigquery.credentials-key, the same bytes
    Trino's connector would read from a credentials-file path, just inlined so no new mount into
    Trino's container is needed. application_default auth (no credentials_path) falls back to
    GOOGLE_APPLICATION_CREDENTIALS on this (the app) process — the same key BigQueryDriver's own
    Application Default Credentials resolution already uses."""

    source_type = "bigquery"
    trino_connector = "bigquery"

    def details(self, source: Source) -> dict:
        import base64
        import os

        from provisa.core.secrets import resolve_secrets

        project = resolve_secrets(source.database or "")
        if not project:
            return {}
        props = {"bigquery.project-id": project}
        creds_path = source.federation_hints.get("credentials_path") or os.environ.get(
            "GOOGLE_APPLICATION_CREDENTIALS"
        )
        if creds_path and os.path.exists(creds_path):
            with open(creds_path, "rb") as f:
                props["bigquery.credentials-key"] = note_live_credential(
                    "cloud_key", base64.b64encode(f.read()).decode("ascii"), holder=source.id
                )
        return props


# Lake/object source types Trino reads IN PLACE via a lakehouse catalog (iceberg/hive/delta) — a SCAN
# (no copy, freshness follows the files), not a live-DB VIRTUAL attach (REQ-951).
_TRINO_SCAN_TYPES = frozenset({"hive", "delta_lake", "iceberg"})


def _jdbc_trino(source_type: str, trino_connector: str) -> type[_TrinoJdbcConnector]:
    """A JDBC Trino connector class for ``source_type`` published under ``trino_connector``. Lake types
    (``_TRINO_SCAN_TYPES``) declare SCAN; relational/warehouse types keep the base ATTACH_RW."""
    attrs: dict = {"source_type": source_type, "trino_connector": trino_connector}
    if source_type in _TRINO_SCAN_TYPES:
        attrs["mechanism"] = Mechanism.SCAN
    if source_type in _TRINO_JDBC_EXTRA:
        attrs["extra_properties"] = _TRINO_JDBC_EXTRA[source_type]
    return type(f"Trino_{source_type}_Connector", (_TrinoJdbcConnector,), attrs)


# The remaining JDBC-family source types (relational + warehouse + lake), each its own catalog under
# the named Trino connector (REQ-229). connection details come from the source's jdbc_url uniformly.
_TRINO_JDBC_TYPES: dict[str, str] = {
    "mariadb": "mariadb",
    "singlestore": "singlestore",
    "oracle": "oracle",
    # Wire-compatible RDBs read via the base wire's Trino connector (REQ-950)
    "cockroachdb": "postgresql",
    "yugabytedb": "postgresql",
    "greenplum": "postgresql",
    "tidb": "mysql",
    "redshift": "redshift",
    "databricks": "delta_lake",
    "exasol": "exasol",
}


# Per-type catalog properties. A type the engine lacks is held as varchar: ClickHouse's String is
# read as varbinary unless the connector is told otherwise, and varbinary cannot be carried into a
# JSON object (the GraphQL nesting) or compared with text.
_TRINO_JDBC_EXTRA: dict[str, dict[str, str]] = {
    "clickhouse": {"clickhouse.map-string-as-varchar": "true"},
}


def _condition_cache_off(conn, catalog_name: str) -> dict[str, str]:
    """The settings that turn ClickHouse's query condition cache off for the catalog
    ``catalog_name`` (REQ-986): asked of the server through the catalog's own connection, so of the
    server and user Trino reaches. The server runs a ClickHouse view's filter, which can hold a
    lambda, on that connection (``clickhouse_condition_cache``)."""
    import sqlglot.expressions as exp

    from provisa.federation.clickhouse_condition_cache import held, to_send

    asked = held("value").select("readonly", exp.Anonymous(this="version"))
    passthrough = exp.Dot.build(
        [
            exp.to_identifier(catalog_name, quoted=True),
            exp.to_identifier("system"),
            exp.Anonymous(
                this="query",
                expressions=[
                    exp.Kwarg(
                        this=exp.var("query"),
                        expression=exp.Literal.string(asked.sql("clickhouse")),
                    )
                ],
            ),
        ]
    )
    probe = exp.select("*").from_(
        exp.Table(this=exp.Anonymous(this="TABLE", expressions=[passthrough]))
    )
    cur = conn.cursor()
    cur.execute(probe.sql("trino"))
    rows = cur.fetchall()
    if not rows:  # a server before 25.3: no such cache, and no such setting
        return {}
    ((value, readonly, version),) = rows
    return to_send(value, readonly=bool(int(readonly)), version=version)


class TrinoClickHouseConnector(_TrinoJdbcConnector):
    """A ClickHouse source's catalog, read through the JDBC driver Trino bundles (clickhouse-jdbc
    0.9 v1) over the HTTP port. The driver sends ``custom_settings`` with every query, so the query
    condition cache is turned off there (REQ-986); a server that has no such setting refuses its
    name, so the catalog is made first and asked, and made again with the setting where it holds
    it."""

    source_type = "clickhouse"
    trino_connector = "clickhouse"
    extra_properties = _TRINO_JDBC_EXTRA["clickhouse"]

    def post_create(self, conn, source: Source, catalog_name: str) -> None:
        from provisa.core.catalog import _escape_sql_string, _validate_identifier, drop_catalog
        from provisa.federation.clickhouse_condition_cache import ClickHouseConditionCacheForced

        try:
            sent = _condition_cache_off(conn, catalog_name)
        except ClickHouseConditionCacheForced:
            # The catalog just made would read with the cache on: it is not left standing.
            drop_catalog(conn, source.id, catalog_name=catalog_name)
            raise
        if not sent:
            return
        props = self.catalog_details(source, catalog_name)
        custom = ",".join(f"{name}={value}" for name, value in sent.items())
        props["connection-url"] += f"&custom_settings={custom}"
        name = _validate_identifier(catalog_name)
        said = ", ".join(f"\"{k}\" = '{_escape_sql_string(v)}'" for k, v in props.items())
        drop_catalog(conn, source.id, catalog_name=catalog_name)
        # REQ-913: writer, SQLGlot reads CREATE CATALOG only as a command; the name is validated
        # and each property a quoted Trino literal, as create_catalog writes them.
        statement = f"CREATE CATALOG {name} USING {self.trino_connector} WITH ({said})"
        cur = conn.cursor()
        cur.execute(statement)
        cur.fetchall()


class TrinoPgBackedConnector(_TrinoConnector):
    """sqlite/openapi/data-quality checkers: their data is LANDED into the local Postgres by the
    event loop and the query path's residency prep (a sqlite file read by its connector, openapi
    responses fetched, checker scans run) and Trino reads that PG replica. FETCH — Provisa
    materializes them first, then Trino reads the replica — not an in-place ATTACH of the live
    source."""

    trino_connector = "postgresql"
    mechanism = Mechanism.FETCH  # Provisa lands the rows into PG; Trino reads the replica

    def details(self, source: Source) -> dict:
        import os

        pg_host = os.environ.get("POSTGRES_HOST") or os.environ["PG_HOST"]
        jdbc = (
            f"jdbc:postgresql://{pg_host}:{os.environ.get('PG_PORT', '5432')}/"
            f"{os.environ['PG_DATABASE']}?autosave=conservative"
        )
        return {
            "connection-url": jdbc,
            "connection-user": os.environ["PG_USER"],
            "connection-password": note_live_credential(
                "env:PG_PASSWORD",
                os.environ["PG_PASSWORD"],
                platform=True,
                is_user_name=os.environ["PG_PASSWORD"] == os.environ["PG_USER"],
            ),
            "statistics.enabled": "false",
        }


class TrinoSqliteConnector(TrinoPgBackedConnector):
    source_type = "sqlite"


class TrinoOpenapiConnector(TrinoPgBackedConnector):
    source_type = "openapi"


# REQ-1602-followup: graphql_remote is landed the same way openapi is (materialize_exec.py) --
# Trino reads the PG replica, not the live GraphQL endpoint. Without a connector here
# create_catalog skips every graphql_remote source and its catalog name resolves to nothing
# (CATALOG_NOT_FOUND), exactly the failure TrinoGreatExpectationsConnector's comment describes.
class TrinoGraphqlRemoteConnector(TrinoPgBackedConnector):
    source_type = "graphql_remote"


# REQ-1443: a checker has no remote table to federate against — its rows ARE one scan's results,
# produced by running the contract and landed like any other produced dataset. Trino reads that
# landed replica out of the Postgres store, so the checker's catalog is PG-backed exactly as
# sqlite's and openapi's are. Without a connector here `create_catalog` skips the source entirely
# and the compiler's emitted catalog name resolves to nothing (CATALOG_NOT_FOUND).
class TrinoGreatExpectationsConnector(TrinoPgBackedConnector):
    source_type = "great_expectations"


class TrinoSodaConnector(TrinoPgBackedConnector):
    source_type = "soda"


class TrinoMongoConnector(_TrinoConnector):
    source_type = "mongodb"
    trino_connector = "mongodb"

    def capability(self) -> Capability:
        return Capability(predicate_pushdown=True)

    def details(self, source: Source) -> dict:
        from provisa.mongodb.fetch import MongoConnection

        # REQ-1985: a host and port, or the source's connection string, credentials encoded.
        connection = MongoConnection.from_source(source)
        url = connection.url()
        # A connection string carries its own topology options (an SRV string forbids this one).
        if connection.uri is None and source.federation_hints.get("direct_connection") == "true":
            url += "?directConnection=true"
        return {"mongodb.connection-url": url, "mongodb.schema-collection": "_schema"}


class TrinoCassandraConnector(_TrinoConnector):
    source_type = "cassandra"
    trino_connector = "cassandra"

    def capability(self) -> Capability:
        # Trino's Cassandra connector writes the keyspace it attaches: INSERT is supported (UPDATE
        # is not, and DELETE only by partition key, so the source takes inserts — see
        # executor/write_capability._INSERT_ONLY).
        return Capability(predicate_pushdown=True, write=True)

    def details(self, source: Source) -> dict:
        from provisa.core.secrets import resolve_secrets

        return {
            "cassandra.contact-points": resolve_secrets(source.host or ""),
            "cassandra.native-protocol-port": str(source.port),
            "cassandra.load-policy.dc-aware.local-dc": "datacenter1",
            "cassandra.consistency-level": "ONE",
        }


class TrinoPinotConnector(_TrinoConnector):
    source_type = "pinot"
    trino_connector = "pinot"

    def capability(self) -> Capability:
        return Capability(predicate_pushdown=True, aggregate_pushdown=True)

    def details(self, source: Source) -> dict:
        from provisa.core.secrets import resolve_secrets

        # Trino's pinot connector reaches the cluster through the Pinot CONTROLLER's REST endpoint
        # (it discovers brokers/servers from there). pinot.controller-urls is host:port of the
        # controller — 9000 is the controller's default REST port.
        host = resolve_secrets(source.host or "")
        return {"pinot.controller-urls": f"{host}:{source.port or 9000}"}


class TrinoDruidConnector(_TrinoConnector):
    """Apache Druid, read via its broker's Avatica endpoint. NOT a plain JDBC connector: Trino's druid
    connector has no table-statistics support and rejects the base ``statistics.enabled`` property
    ("Configuration property 'statistics.enabled' was not used"), so it cannot reuse
    _TrinoJdbcConnector. connection-url comes from Source.jdbc_url() (the Avatica URL); user/password
    are omitted when empty (Druid quickstart has no auth)."""

    source_type = "druid"
    trino_connector = "druid"

    def capability(self) -> Capability:
        # Druid is read-only through Trino; it does push down predicates and aggregates.
        return Capability(predicate_pushdown=True, aggregate_pushdown=True)

    def details(self, source: Source) -> dict:
        from provisa.core.secrets import resolve_secrets

        host = resolve_secrets(source.host or "")
        jdbc_url = source.jdbc_url(host=host, port=source.port)
        if not jdbc_url:
            return {}
        props: dict = {"connection-url": jdbc_url}
        user = resolve_secrets(source.username or "")
        pw = resolve_secrets(source.password or "", credential=True)
        if user:
            props["connection-user"] = user
        if pw:
            props["connection-password"] = pw
        return props


def _hive_metastore_props(source: Source) -> dict:
    """Common Hive catalog props: the Thrift metastore endpoint (Source.host:port, default 9083).
    Empty when host is unset — create_catalog then no-ops (a hive source with no metastore host is
    not reachable, matching the JDBC connectors that return {} for an empty connection-url)."""
    from provisa.core.secrets import resolve_secrets

    host = resolve_secrets(source.host or "")
    if not host:
        return {}
    port = source.port or 9083  # Hive metastore Thrift default port
    return {
        "hive.metastore": "thrift",
        "hive.metastore.uri": f"thrift://{host}:{port}",
        # Hive 3/4 metastores translate non-ACID "managed" tables to EXTERNAL; Trino refuses writes to
        # external tables unless this is enabled. A federated Hive lake's tables are external by nature
        # (data owned by the warehouse/object store), so governed writes must target them (REQ-1097).
        "hive.non-managed-table-writes-enabled": "true",
    }


class TrinoHiveConnector(_TrinoConnector):
    """Apache Hive tables read IN PLACE via a Thrift metastore (SCAN, a lakehouse read — REQ-951).
    Trino's hive connector is NOT a JDBC connector: it needs hive.metastore.uri
    (thrift://<metastore>:9083), not connection-url/statistics.enabled, so it cannot reuse
    _TrinoJdbcConnector (whose jdbc_url() is empty for hive anyway — that empty url is exactly why the
    generic JDBC path silently no-op'd the hive catalog before REQ-1097). The metastore endpoint comes
    from Source.host/Source.port; storage is the Hadoop-native filesystem (fs.hadoop.enabled) covering
    the local/HDFS warehouse paths the metastore records."""

    source_type = "hive"
    trino_connector = "hive"
    mechanism = Mechanism.SCAN  # lakehouse read: files/objects the metastore points at, no copy

    def details(self, source: Source) -> dict:
        props = _hive_metastore_props(source)
        if not props:
            return {}
        # One `hive` source type; the object store its tables live on is a config choice — the storage
        # backend (hadoop/local, S3, or ADLS) is carried in source.mapping["storage"] rather than in a
        # separate source type. Each backend wires Trino's hive connector with its native filesystem.
        storage = (source.mapping.get("storage") or "hadoop").lower()
        if storage in ("hadoop", "hdfs", "local", ""):
            # Table data on the Hadoop-native filesystem (local file:/ or HDFS paths the metastore
            # recorded). Trino's hadoop filesystem handles both; no object-store props are emitted.
            props["fs.hadoop.enabled"] = "true"
            return props
        if storage == "s3":
            return _hive_s3_props(source, props)
        if storage in ("azure", "adls"):
            return _hive_adls_props(source, props)
        raise ValueError(f"Source {source.id!r}: unknown hive storage backend {storage!r}")


class TrinoHiveS3Connector(_TrinoConnector):
    """REQ-229: ``hive_s3`` is a distinct Trino-only source type — a Hive lake whose table data lives on
    S3-compatible object storage. It reuses the Hive Thrift metastore (connector.name is still ``hive``)
    but, unlike the generic ``hive`` type where the object store is a ``mapping['storage']`` choice,
    selecting ``hive_s3`` DECLARES S3 storage: it always wires Trino's native S3 filesystem from the
    source mapping, and a missing s3 mapping is a misconfiguration that fails loud (no fallback)."""

    source_type = "hive_s3"
    trino_connector = "hive"
    mechanism = Mechanism.SCAN  # lakehouse read: S3 objects the metastore points at, no copy

    def details(self, source: Source) -> dict:
        props = _hive_metastore_props(source)
        if not props:
            return {}
        return _hive_s3_props(source, props, err_ctx="hive_s3")


def _hive_s3_props(source: Source, props: dict, err_ctx: str = "hive S3 storage") -> dict:
    """Wire Trino's hive connector with the NATIVE S3 filesystem (fs.native-s3.enabled + s3.*). The S3
    settings come from source.mapping (endpoint/access_key_id/secret_access_key/region) — an S3-backed
    hive source with no S3 mapping is a misconfiguration, so this fails loud (no fallback). ``err_ctx``
    names the requirement in the error (``hive_s3`` for the dedicated type, ``hive S3 storage`` for the
    storage-mapping path on the generic ``hive`` type)."""
    from provisa.core.secrets import resolve_secret_fields

    m = resolve_secret_fields(source.mapping)
    endpoint = m.get("s3_endpoint") or m.get("endpoint")
    access = m.get("access_key_id") or m.get("aws_access_key_id")
    secret = m.get("secret_access_key") or m.get("aws_secret_access_key")
    region = m.get("region") or m.get("s3_region")
    if not (endpoint and access and secret and region):
        raise ValueError(
            f"Source {source.id!r}: {err_ctx} requires s3 endpoint, access_key_id, "
            "secret_access_key and region in mapping"
        )
    props["fs.native-s3.enabled"] = "true"
    props["s3.endpoint"] = endpoint
    props["s3.aws-access-key"] = access
    props["s3.aws-secret-key"] = secret
    props["s3.region"] = region
    # path-style addressing is required by MinIO and any non-AWS S3-compatible endpoint; default on
    # unless the mapping explicitly declares virtual-hosted addressing (documented default, REQ-1097 —
    # not a silent fallback for a missing required value).
    props["s3.path-style-access"] = "false" if m.get("path_style") is False else "true"
    return props


def _hive_adls_props(source: Source, props: dict) -> dict:
    """Wire Trino's hive connector with the NATIVE Azure filesystem (fs.native-azure.enabled +
    azure.*) for a Hive lake whose tables live on ADLS Gen2. The storage account + credential (shared
    access key or SAS token) come from source.mapping — a missing account/credential is a
    misconfiguration, so this fails loud (no fallback)."""
    from provisa.core.secrets import resolve_secret_fields

    m = resolve_secret_fields(source.mapping)
    account = m.get("storage_account")
    access_key = m.get("access_key")
    sas_token = m.get("sas_token")
    if not account or not (access_key or sas_token):
        raise ValueError(
            f"Source {source.id!r}: hive ADLS storage requires storage_account and an access_key "
            "or sas_token in mapping"
        )
    props["fs.native-azure.enabled"] = "true"
    props["azure.auth-type"] = "ACCESS_KEY" if access_key else "SAS"
    if access_key:
        props["azure.access-key"] = access_key
    else:
        props["azure.sas-token"] = sas_token
    return props


# REQ-1992/REQ-1730: where each ``file`` catalog's adapter writes (conversion and Parquet caches,
# its DuckDB catalog and spill, temporary files), as a path inside the Trino container. The
# trino-file plugin (calcite engine-v0.131.1) requires ``base-directory`` and has no default. It is
# under node.data-dir=/data/trino, which every Trino Provisa runs sets (trino/etc/node.properties,
# install-host.sh, k8s_provisioner.py) and which the trinodb image gives to the uid Trino runs as.
TRINO_FILE_BASE_ROOT = "/data/trino/file"


def _with_file_base_directory(details: dict, catalog_name: str) -> dict:
    """``details`` of a ``file`` catalog with its own ``base-directory`` (REQ-1992): one directory
    per catalog, so two catalogs never share the adapter's DuckDB catalog or caches."""
    return {**details, "base-directory": f"{TRINO_FILE_BASE_ROOT}/{catalog_name}"}


class TrinoFilesConnector(_TrinoConnector):
    """The ``file`` catalog's own config docstring (extracted from the bundled
    calcite-trino-file plugin, trino/plugins/trino-file/) names the trade-off directly:
    "execution engine: DUCKDB (default), PARQUET, LINQ4J or ARROW. DUCKDB reads CSV/Parquet
    natively without Hadoop; PARQUET converts via Hadoop, which is incompatible with the JDK 25
    that Trino requires." LINQ4J (the value this connector used before) turned out to have the
    same problem transitively for any glob containing a .parquet file — its own Parquet
    statistics extractor calls Hadoop's UserGroupInformation.getCurrentUser(), which throws
    UnsupportedOperationException("getSubject is not supported") on JDK 25 (Security Manager
    fully removed, JEP 486) and silently EXCLUDES the whole table rather than failing loud
    (verified live 2026-09-17 via the container's own docker logs). DUCKDB has no such
    dependency and was verified live against both a single file and this exact multi-file
    recursive glob (REQ-842/REQ-1730)."""

    source_type = "files"
    trino_connector = "file"
    reads_with_bundled_duckdb = True
    mechanism = Mechanism.SCAN  # the file catalog reads the glob in place — no copy (REQ-951)

    def capability(self) -> Capability:
        return Capability()

    def catalog_details(self, source: Source, catalog_name: str) -> dict:
        return _with_file_base_directory(self.details(source), catalog_name)

    def details(self, source: Source) -> dict:
        from provisa.core.secrets import resolve_secrets

        if source.path is None:
            raise ValueError(
                f"Source {source.id!r}: 'path' (glob pattern) is required for files connector"
            )
        glob = resolve_secrets(source.path)
        import json

        from provisa.file_source.drive_operand import drive_adapter_operand

        # REQ-2280: a onedrive:// or gdrive:// glob is read live by the adapter's drive storage
        # provider. The trino-file plugin (calcite engine-v0.131.1) takes the adapter's
        # storageConfig as its ``storage-config`` property (the same keys the pgwire bundle is
        # given) and reads the glob past its scheme within the drive, so the drive's owner (or root
        # folder id) leaves the glob for the storage config.
        drive = drive_adapter_operand(source, glob)
        storage_config = None
        if drive is not None:
            glob = f"{drive['storageType']}://{drive['directory']}"
            storage_config = json.dumps(drive["storageConfig"], sort_keys=True)
        details = {
            "glob": glob,
            "recursive": "true",
            "schema-name": source.id.replace("-", "_"),
            "execution-engine": "DUCKDB",
            "case-insensitive-name-matching": "true",
        }
        if storage_config is not None:
            details["storage-config"] = storage_config
        # REQ-1960/REQ-1730: the same crawl operand the pgwire bundle is given, as the catalog's
        # one JSON-valued ``crawl`` property; the glob is then the directory its files land in.
        from provisa.file_source.crawl import crawl_operand

        crawl = crawl_operand(source.id, source.mapping)
        if crawl is not None:
            details["crawl"] = json.dumps(crawl, sort_keys=True)
        # The same Excel hints the pgwire bundle is given, as the ``excel-hints`` property.
        from provisa.file_source.excel_hints import excel_hints_operand

        excel_hints = excel_hints_operand(source.id, source.mapping)
        if excel_hints is not None:
            details["excel-hints"] = json.dumps(excel_hints, sort_keys=True)
        return details


class _TrinoSingleFileConnector(_TrinoConnector):
    """csv/parquet: a single-file instance of the same ``file`` catalog TrinoFilesConnector uses
    for a glob of many (REQ-842/REQ-1730) — csv/parquet had no Trino connector class at all before
    this (same empty-catalog-properties gap delta_lake/iceberg and snowflake had), so single-file
    sources were never Trino-reachable. The ``file`` connector exposes one table per glob-matched
    file, named after the file's own basename (verified live via a northwind glob, whose
    customers.csv/orders.csv/products.csv become tables "customers"/"orders"/"products") — the
    table name isn't otherwise configurable.

    DuckDBCsvConnector/DuckDBParquetConnector (connector_duckdb.py) instead register ONE view
    named after the SOURCE ID under a fixed "main" schema (REQ-1732) — the same schema/table pair
    ``registered_tables`` records regardless of engine, so a source registered under DuckDB and
    replayed under Trino (REQ-1730) must resolve to that exact "main".<source.id> pair here too.
    schema-name is therefore fixed at "main" (isolated per-source already, since each source gets
    its own Trino catalog); callers must point ``path`` at a file whose OWN basename already IS
    the source id (a per-run copy — this class does not rename anything itself).

    ``execution-engine: DUCKDB`` (see TrinoFilesConnector's own docstring for why) is what makes
    parquet work here at all — the LINQ4J default this class started with silently excluded any
    .parquet file (verified live 2026-09-17)."""

    trino_connector = "file"
    reads_with_bundled_duckdb = True
    mechanism = Mechanism.SCAN

    def capability(self) -> Capability:
        return Capability()

    def catalog_details(self, source: Source, catalog_name: str) -> dict:
        return _with_file_base_directory(self.details(source), catalog_name)

    def details(self, source: Source) -> dict:
        import os

        from provisa.core.secrets import resolve_secrets

        if source.path is None:
            raise ValueError(f"Source {source.id!r}: 'path' is required for {self.source_type}")
        path = resolve_secrets(source.path)
        # The literal single-file path is not itself a valid glob for this connector — verified
        # live 2026-09-17: pointing `glob` straight at one file produced a catalog with zero
        # tables. A wildcard matching within the file's own directory works (that directory holds
        # exactly this one file, so the wildcard still resolves to exactly one table).
        glob = "/".join((os.path.dirname(path), "*"))  # a file glob, not SQL
        return {
            "glob": glob,
            "recursive": "false",
            "schema-name": "main",
            "execution-engine": "DUCKDB",
            "case-insensitive-name-matching": "true",
        }


class TrinoCsvConnector(_TrinoSingleFileConnector):
    source_type = "csv"


class TrinoParquetConnector(_TrinoSingleFileConnector):
    source_type = "parquet"


def _lake_metastore_uri() -> str:
    """The shared Hive Thrift metastore delta_lake/iceberg catalogs register their one table into
    (REQ-1730). Unlike the ``hive``/``hive_s3`` types, a delta_lake/iceberg Source carries no
    host/port of its own (REQ-899: it is a bare warehouse ``path``, matching DuckDB's own
    catalog-less delta_scan/iceberg_scan reads) — the metastore is shared infrastructure, not a
    per-source config choice, so its address is an environment override
    (PROVISA_ENGINE_LAKEHOUSE_METASTORE_HOST/PORT), the same override-else-absent shape as
    PROVISA_ENGINE_CONTROL_PLANE_HOST (trino_connectors.py's TrinoPostgresConnector). Unset in
    production today (no metastore is deployed) — a delta_lake/iceberg catalog then gets no
    properties and no catalog, same graceful no-op as every other empty-props connector here."""
    import os

    host = os.environ.get("PROVISA_ENGINE_LAKEHOUSE_METASTORE_HOST", "")
    if not host:
        return ""
    port = os.environ.get("PROVISA_ENGINE_LAKEHOUSE_METASTORE_PORT", "9083")
    return f"thrift://{host}:{port}"


def _lake_post_create(conn, source: Source, catalog_name: str, *, is_iceberg: bool) -> None:
    """Register the source's one table into the shared metastore (REQ-1730).

    A fresh hive_metastore-backed delta_lake/iceberg catalog starts out with no databases/tables
    at all — unlike ``hive``/``hive_s3``, whose metastore is populated ahead of time by an
    external process, delta_lake/iceberg's fixture tables are written directly to disk (pyiceberg/
    deltalake, REQ-1743) with no metastore entry. Trino's own ``register_table`` procedure is the
    documented way to attach an existing table's files to a catalog without rewriting them;
    schema "main" and table = source.id mirror exactly what DuckDBIcebergConnector/
    DuckDBDeltaConnector name the view under DuckDB (connector_duckdb.py), so the SAME
    schema.table the app recorded in ``registered_tables`` under DuckDB resolves under Trino too.
    """
    import re

    from provisa.core.catalog import _validate_identifier
    from provisa.core.secrets import resolve_secrets
    from provisa.federation.trino_types import TrinoQueryError

    path = resolve_secrets(source.path or "")
    if not path:
        return
    import sqlglot.expressions as exp

    from provisa.federation.sql_nodes import create_schema
    from provisa.federation.sql_nodes import table as table_node

    table = _validate_identifier(source.id.replace("-", "_"))
    cur = conn.cursor()
    cur.execute(create_schema(table_node(catalog_name, "main")).sql("trino"))
    cur.fetchall()
    location = path if "://" in path else f"file://{path}"

    def register(**named: str) -> str:
        """``CALL "catalog".system.register_table(name => 'value', ...)``."""
        arguments = [
            exp.Kwarg(this=exp.var(key), expression=exp.Literal.string(value))
            for key, value in named.items()
        ]
        procedure = exp.Dot.build(
            [
                exp.to_identifier(catalog_name, quoted=True),
                exp.to_identifier("system"),
                exp.Anonymous(this="register_table", expressions=arguments),
            ]
        )
        # REQ-913: writer, SQLGlot reads CALL only as a command; the procedure is a call node
        # with quoted catalog and literal arguments, written for Trino.
        return exp.Command(this="CALL", expression=procedure.sql("trino")).sql("trino")

    given = {"schema_name": "main", "table_name": table, "table_location": location}
    try:
        cur.execute(register(**given))
        cur.fetchall()
    except TrinoQueryError as exc:
        # A table whose metadata dir carries more than one same-generation metadata file (here:
        # make-file-lake-fixtures.py's own v1.metadata.json, copied alongside the real
        # 00001-<uuid>.metadata.json pyiceberg wrote, for a DuckDB iceberg_scan compatibility some
        # older DuckDB builds needed) makes Trino's own latest-file auto-discovery ambiguous
        # (ICEBERG_INVALID_METADATA: "More than one latest metadata file found ... are [file://.../
        # 00001-<uuid>.metadata.json, file://.../v1.metadata.json]"). register_table's optional
        # metadata_file_name disambiguates (trino#16363 documents the same case for Spark-written
        # tables) — parsed straight out of Trino's own error rather than listed off the local
        # filesystem, since this process may run somewhere that can't see the path it's given at
        # all (e.g. a remote engine host); Trino's own error message names the real file either way.
        if not is_iceberg or "More than one latest metadata file found" not in str(exc):
            raise
        candidates = re.findall(r"([^/\s,]+\.metadata\.json)", str(exc))
        versioned = [f for f in candidates if not re.match(r"^v\d+\.metadata\.json$", f)]
        if not versioned:
            raise
        cur.execute(register(**given, metadata_file_name=versioned[0]))
        cur.fetchall()


class TrinoIcebergConnector(_TrinoConnector):
    """Apache Iceberg table read IN PLACE via a Hive Thrift metastore (SCAN, REQ-951/REQ-1730).
    Trino's iceberg connector is not a JDBC connector — it needs iceberg.catalog.type +
    hive.metastore.uri, not connection-url, so (like TrinoHiveConnector) it cannot reuse
    _TrinoJdbcConnector. post_create registers the source's one table via CALL
    iceberg.system.register_table since the shared metastore starts out empty."""

    source_type = "iceberg"
    trino_connector = "iceberg"
    mechanism = Mechanism.SCAN

    def capability(self) -> Capability:
        # REQ-1934 block_sample: measured -- Trino drops whole splits (a data file, or a slice of a
        # large one) before reading them: SYSTEM (10) on 40 files read 3 splits, 112,500 of 1.5M
        # rows. The unit is coarse (SYSTEM (1) on those 40 files read none), so the run reads
        # again at four times the percentage while a sample is under half its target.
        return Capability(
            predicate_pushdown=True,
            join_pushdown=True,
            aggregate_pushdown=True,
            write=True,
            block_sample=True,
        )

    def details(self, source: Source) -> dict:
        uri = _lake_metastore_uri()
        if not uri:
            return {}
        return {
            "iceberg.catalog.type": "hive_metastore",
            "hive.metastore.uri": uri,
            "fs.hadoop.enabled": "true",
            "iceberg.register-table-procedure.enabled": "true",
        }

    def post_create(self, conn, source: Source, catalog_name: str) -> None:
        _lake_post_create(conn, source, catalog_name, is_iceberg=True)


class TrinoDeltaLakeConnector(_TrinoConnector):
    """Delta Lake table read IN PLACE via a Hive Thrift metastore (SCAN, REQ-951/REQ-1730). Like
    TrinoIcebergConnector, Trino's delta_lake connector needs hive.metastore.uri, not a JDBC
    connection-url. post_create registers the source's one table via CALL
    delta.system.register_table."""

    source_type = "delta_lake"
    trino_connector = "delta_lake"
    mechanism = Mechanism.SCAN

    def details(self, source: Source) -> dict:
        uri = _lake_metastore_uri()
        if not uri:
            return {}
        return {
            "hive.metastore.uri": uri,
            "fs.hadoop.enabled": "true",
            "delta.register-table-procedure.enabled": "true",
        }

    def post_create(self, conn, source: Source, catalog_name: str) -> None:
        _lake_post_create(conn, source, catalog_name, is_iceberg=False)


class TrinoSharepointConnector(_TrinoConnector):
    """REQ-1730: unlike splunk (simpleishard-llc/calcite@28db96ca1/@4a042e872), the underlying
    trino-sharepoint plugin already had a fully working, correctly-wired `schema` catalog property
    end to end (SharePointConfig -> SharePointClientModule -> SharePointListDriver's own model
    builder) — verified by reading the source before assuming the same fix was needed, per this
    session's own [[feedback-verify-old-exclusion-labels]] lesson. Only this connector needed to
    pass it, so DuckDB (whose pgwire bridge exposes schema=<sql-normalized source id>) and Trino
    address the identical physical schema for a table registered once."""

    source_type = "sharepoint"
    trino_connector = "sharepoint"

    def capability(self) -> Capability:
        return Capability(predicate_pushdown=True)

    def details(self, source: Source) -> dict:
        from provisa.core.secrets import resolve_secret_fields, resolve_secrets

        mapping = resolve_secret_fields(source.mapping)
        props: dict = {
            "site-url": resolve_secrets(source.base_url or source.host or ""),
            "auth-type": mapping.get("auth_type", "CLIENT_CREDENTIALS"),
            # Same sql-normalization pgwire_replica.schema_name() applies — inlined rather than
            # imported, same reasoning as TrinoSplunkConnector's own comment: keeps
            # trino_connectors.py out of pgwire_replica's strategy/engine/executor import chain
            # (lint-imports' compiler/cypher must-not-import-executor contract).
            "schema": source.id.replace("-", "_"),
        }
        if source.username:
            props["client-id"] = resolve_secrets(source.username)
        pw = resolve_secrets(source.password or "", credential=True)
        if pw:
            props["client-secret"] = pw
        if source.database:
            props["tenant-id"] = resolve_secrets(source.database)
        if mapping.get("certificate_path"):
            props["certificate-path"] = mapping["certificate_path"]
        if mapping.get("certificate_password"):
            props["certificate-password"] = mapping["certificate_password"]
        props["case-insensitive-name-matching"] = "true"
        return props


def _kebab(operand_key: str) -> str:
    """A model operand key as the catalog property the Trino plugins name it by
    (``azure.tenantId`` -> ``azure.tenant-id``)."""
    return re.sub(r"(?<=[a-z])(?=[A-Z])", "-", operand_key).lower()


#: Whether Trino reads a pgwire-adapter source LIVE through its built-in PostgreSQL connector
#: (``TrinoPgwireAdapterConnector``) rather than a replica landed through the adapter.
#:
#: REQ-540: off until tests/integration/test_govdata_trino_source_e2e.py is green in CI's Trino lane.
#: That test is the first time Trino's PostgreSQL connector (pgjdbc) meets the adapter's pg_catalog
#: emulation, and what it settles cannot be read from source: that the driver's metadata queries
#: return correct rows, the binary result format for every column type, and how lower-cased
#: identifiers resolve against the adapter. A stated, temporary condition, not a fallback: while
#: it is False a govdata source federates on Trino as every pgwire type without a Trino connector
#: does (a ``pgwire_replica`` descriptor). Turning it on is this one line.
TRINO_READS_PGWIRE_ADAPTER_LIVE = False


class TrinoPgwireAdapterConnector(_TrinoConnector):
    """A source read through its bundled Calcite pgwire server, as a catalog of Trino's own
    PostgreSQL connector pointed at that server — the endpoint every other engine attaches. One
    catalog per source; a table is addressed in the adapter schema it names, as a table of any
    PostgreSQL catalog is. Read-only: the adapter serves no DML for these types."""

    trino_connector = "postgresql"
    mechanism = Mechanism.ATTACH_R

    def capability(self) -> Capability:
        return Capability(predicate_pushdown=True)

    def details(self, source: Source) -> dict:
        from provisa.federation.pgwire_endpoint import engine_endpoint, sign_in_password

        host, port = engine_endpoint(source)  # starts (once) the source's bundled server
        return {
            # The server serves one database; the password is the one it signs a connection in
            # with (pgwire_replica.sign_in_password).
            "connection-url": f"jdbc:postgresql://{host}:{port}/provisa",
            "connection-user": "provisa",
            "connection-password": sign_in_password(source),
            # The adapter serves no pg_stats / pg_statistic, which the connector reads for
            # table statistics.
            "statistics.enabled": "false",
            # TO CONFIRM by the test named above: the adapter's default lexer is not
            # PostgreSQL's, and Trino sends lower-cased quoted names.
            "case-insensitive-name-matching": "true",
        }


class TrinoGovdataConnector(TrinoPgwireAdapterConnector):  # REQ-540
    source_type = "govdata"


class TrinoJiraConnector(TrinoPgwireAdapterConnector):  # REQ-2069, REQ-2486
    """A Jira source read live through its ``pgwire-jira`` server: a table is a form, served in
    the source's schema (``pgwire_replica.schema_name``). Its server checks no credentials, so it
    listens only where the engine alone reaches it (``PROVISA_PGWIRE_BIND_HOST`` /
    ``PROVISA_PGWIRE_ENGINE_HOST``). Read-only here: a write goes through the source's own server
    (the pgwire write route), not this catalog."""

    source_type = "jira"


class TrinoCloudopsConnector(_TrinoConnector):
    """REQ-1947: Azure / AWS / GCP resource inventory read through the trino-cloudops plugin,
    which reads only. The catalog carries the settings the source's pgwire server is given
    (``cloudops.cloudops_settings``, where a partly named cloud is refused by name), each under
    the plugin's property name, and the same schema name, so a table registered once is addressed
    identically on every engine. ``case-insensitive-name-matching`` is always on: the plugin
    refuses to start without it."""

    source_type = "cloudops"
    trino_connector = "cloudops"
    mechanism = Mechanism.ATTACH_R

    def capability(self) -> Capability:
        return Capability(predicate_pushdown=True)

    def details(self, source: Source) -> dict:
        from provisa.federation.cloudops import cloudops_settings

        props: dict = {_kebab(k): str(v) for k, v in cloudops_settings(source).items()}
        # Same sql-normalization pgwire_replica.schema_name() applies — inlined, as
        # TrinoSharepointConnector's is.
        props["schema"] = source.id.replace("-", "_")
        props["case-insensitive-name-matching"] = "true"
        return props


# REQ-1946: where the Trino salesforce plugin keeps each source's describe results, as a path
# inside the Trino container. /data/trino/cache is the volume the compose stack mounts on the
# coordinator and on each worker (docker-compose.core.yml trino_cache / trino_worker_cache), so
# what is kept there outlives the Trino process.
SALESFORCE_DESCRIBE_CACHE_ROOT = "/data/trino/cache/salesforce-describe"


class TrinoSalesforceConnector(_TrinoConnector):
    """REQ-1946: a Salesforce org read through the trino-salesforce plugin, which reads only. The
    catalog carries the same credential set the source's pgwire server is given
    (``pgwire_replica._salesforce_operand``, where an incomplete set is refused by name), and the
    same schema name, so a table registered once is addressed identically on every engine.
    ``case-insensitive-name-matching`` is always on: sObject names are mixed case and the plugin
    refuses to start without it.

    ``describe-cache-directory`` is the source's own directory under ``SALESFORCE_DESCRIBE_CACHE_ROOT``. The
    plugin describes every sObject of the org when its catalog is first used (about 1,200 API
    calls on an org with as many sObjects) and keeps the results there; its own default is a
    directory under the Trino user's home, which a restarted container does not keep, so each
    Trino restart would spend that many calls of the org's daily allowance again."""

    source_type = "salesforce"
    trino_connector = "salesforce"
    mechanism = Mechanism.ATTACH_R

    def capability(self) -> Capability:
        return Capability(predicate_pushdown=True)

    def details(self, source: Source) -> dict:
        from provisa.core.secrets import resolve_secret_fields, resolve_secrets
        from provisa.federation.salesforce import salesforce_login_url

        mapping = resolve_secret_fields(source.mapping)
        props: dict = {
            "login-url": salesforce_login_url(source),
            # Same sql-normalization pgwire_replica.schema_name() applies — inlined, as
            # TrinoSharepointConnector's is (lint-imports' must-not-import-executor contract).
            "schema": source.id.replace("-", "_"),
        }
        auth_type = mapping.get("auth_type", "CLIENT_CREDENTIALS")
        if auth_type == "ACCESS_TOKEN":
            props["access-token"] = mapping.get("access_token", "")
            props["instance-url"] = mapping.get("instance_url", "")
        else:
            props["client-id"] = resolve_secrets(source.username or "")
            props["client-secret"] = resolve_secrets(source.password or "", credential=True)
            if auth_type == "USERNAME_PASSWORD":
                props["username"] = mapping.get("sf_username", "")
                props["password"] = mapping.get("sf_password", "")
                if mapping.get("security_token"):
                    props["security-token"] = mapping["security_token"]
        if mapping.get("api_version"):
            props["api-version"] = mapping["api_version"]
        props["case-insensitive-name-matching"] = "true"
        props["describe-cache-directory"] = f"{SALESFORCE_DESCRIBE_CACHE_ROOT}/{props['schema']}"
        return props


class TrinoServicenowConnector(_TrinoConnector):
    """REQ-1954: a ServiceNow instance read through the trino-servicenow plugin, which reads only.
    The catalog carries the same settings the source's pgwire server is given
    (``servicenow.servicenow_settings``, where a missing one is refused by name), and the same
    schema name, so a table registered once is addressed identically on every engine."""

    source_type = "servicenow"
    trino_connector = "servicenow"
    mechanism = Mechanism.ATTACH_R

    def capability(self) -> Capability:
        return Capability(predicate_pushdown=True)

    def details(self, source: Source) -> dict:
        from provisa.federation.servicenow import servicenow_settings

        settings = servicenow_settings(source)
        props = {
            "instance-url": settings["instanceUrl"],
            "auth-type": settings["authType"],
            "username": settings["username"],
            "password": settings["password"],
            # Same sql-normalization pgwire_replica.schema_name() applies, inlined as the other
            # pgwire siblings' is (lint-imports' must-not-import-executor contract).
            "schema": source.id.replace("-", "_"),
            "case-insensitive-name-matching": "true",
        }
        if "tables" in settings:
            props["tables"] = ",".join(settings["tables"])
        if "importSet" in settings:
            props["import-set"] = ",".join(
                f"{target}:{staging}" for target, staging in sorted(settings["importSet"].items())
            )
        return props


class TrinoSplunkConnector(_TrinoConnector):
    """REQ-1730: the underlying trino-splunk plugin (a standalone wrapper over Calcite's splunk
    adapter, distinct from the bundled Calcite pgwire bridge DuckDB attaches through) used to
    register its schema under the fixed literal "splunk" regardless of configuration — a table
    registered under DuckDB (whose pgwire bridge exposes schema=<sql-normalized source id>,
    pgwire_replica.schema_name()) physically addressed a schema Trino's connector never had,
    verified live via SCHEMA_NOT_FOUND. Fixed upstream (calcite/splunk's SplunkDriver now honors a
    'schema' connection property, simpleishard-llc/calcite@28db96ca1) — passing the SAME schema name here
    keeps DuckDB and Trino addressing the identical physical schema for a table registered once
    under either engine."""

    source_type = "splunk"
    trino_connector = "splunk"

    def capability(self) -> Capability:
        return Capability(predicate_pushdown=True)

    def details(self, source: Source) -> dict:
        from provisa.core.secrets import resolve_secret_fields, resolve_secrets

        mapping = resolve_secret_fields(source.mapping)
        host = resolve_secrets(source.host or "")
        port = source.port or 8089
        pw = resolve_secrets(source.password or "", credential=True)
        props: dict = {
            "url": resolve_secrets(source.base_url or f"https://{host}:{port}"),
            # Same sql-normalization pgwire_replica.schema_name() applies — inlined rather than
            # imported to avoid pulling this module (and its own strategy/engine/executor import
            # chain) into trino_connectors.py's dependency graph (lint-imports' compiler/cypher
            # must-not-import-executor contract; core.models -> trino_connectors is already on
            # that path). Keep this literally in sync with pgwire_replica.schema_name() if it ever
            # changes.
            "schema": source.id.replace("-", "_"),
        }
        if mapping.get("use_token", True) and pw:
            props["token"] = pw
        else:
            if source.username:
                props["user"] = resolve_secrets(source.username)
            if pw:
                props["password"] = pw
        if source.database:
            props["app"] = source.database
        if mapping.get("datamodel_filter"):
            props["datamodel-filter"] = mapping["datamodel_filter"]
        if mapping.get("disable_ssl_validation"):
            props["disable-ssl-validation"] = "true"
        props["case-insensitive-name-matching"] = "true"
        return props


class _TrinoMappingDslConnector(_TrinoConnector):
    """redis/elasticsearch/prometheus: catalog properties come from the type's mapping-DSL generator
    (the source module is the source of truth for the DSL); this connector routes to it."""

    def capability(self) -> Capability:
        return Capability(predicate_pushdown=True)

    def details(self, source: Source) -> dict:
        from provisa.core.secrets import resolve_secrets
        from provisa.core.trino_catalog_files import catalog_properties_for

        props = catalog_properties_for(
            source, resolve_secrets(source.password or "", credential=True)
        )
        return props or {}


class TrinoRedisConnector(_TrinoMappingDslConnector):
    source_type = "redis"
    trino_connector = "redis"


class TrinoElasticsearchConnector(_TrinoMappingDslConnector):
    source_type = "elasticsearch"
    trino_connector = "elasticsearch"


class TrinoPrometheusConnector(_TrinoMappingDslConnector):
    source_type = "prometheus"
    trino_connector = "prometheus"


class TrinoGsheetsConnector(_TrinoConnector):
    """Google Sheets read live in place through Trino's ``gsheets`` connector. Trino addresses sheets
    through a METADATA sheet — a spreadsheet whose rows map a table name to the sheet range that backs
    it — so the catalog needs that sheet's id plus a service-account key, and every table in it becomes
    a table in this catalog. That is a different addressing model from the DuckDB engine's
    ``read_gsheet`` scanner view, which names one spreadsheet per source.

    Read-only: the connector has no write path upstream."""

    source_type = "google_sheets"
    trino_connector = "gsheets"
    mechanism = (
        Mechanism.ATTACH_R
    )  # live in place, read-only — Sheets is not writable through Trino

    def capability(self) -> Capability:
        return (
            Capability()
        )  # the Sheets connector pushes nothing down; Trino filters after the fetch

    def details(self, source: Source) -> dict:
        from provisa.core.secrets import resolve_secrets

        # Both are required by Trino's connector — a catalog missing either fails to load, so an
        # absent value is a misconfigured source and is raised here rather than papered over.
        if not source.database:
            raise ValueError(
                f"Source {source.id!r}: 'database' (Google metadata sheet id) is required for the "
                "gsheets connector"
            )
        credentials = source.mapping.get("credentials_json")
        if not credentials:
            raise ValueError(
                f"Source {source.id!r}: mapping 'credentials_json' (service-account key path) is "
                "required for the gsheets connector"
            )
        return {
            "gsheets.metadata-sheet-id": resolve_secrets(source.database),
            "gsheets.credentials-path": resolve_secrets(credentials, credential=True),
            "case-insensitive-name-matching": "true",
        }


class TrinoKafkaConnector(_TrinoConnector):
    source_type = "kafka"
    trino_connector = "kafka"

    def capability(self) -> Capability:
        return Capability(predicate_pushdown=True)

    def details(self, source: Source) -> dict:
        # REQ-1730: Trino's native kafka connector needs a Confluent Schema Registry to discover
        # topics (CONFLUENT table-description-supplier) — with none configured there is nothing for
        # Trino to scan, so the source stays unreachable under Trino (create_catalog's `if not
        # props: return` skips catalog creation) the same as before this connector built real
        # properties. The Sources form's kafka "Schema Registry URL" field writes to source.database
        # (SourceFormFieldsExtended.tsx's isKafka block); host/port combine into kafka.nodes the same
        # way push_wiring.py's CDC listener builds bootstrap_servers (REQ-1766).
        if not source.database:
            return {}
        from provisa.core.secrets import resolve_secrets

        host = resolve_secrets(source.host or "")
        bootstrap_servers = f"{host}:{source.port}" if source.port else host
        return {
            "kafka.nodes": bootstrap_servers,
            "kafka.hide-internal-columns": "false",
            "kafka.table-description-supplier": "CONFLUENT",
            "kafka.confluent-schema-registry-url": resolve_secrets(source.database),
        }


class TrinoCodeHostConnector(CodeHost, _TrinoConnector):  # REQ-2100, REQ-2267
    """A built code host, or a dev-mode source's pgwire sidecar, through Trino's postgresql
    connector (codehost_connectors)."""

    trino_connector = "postgresql"
    mechanism = Mechanism.ATTACH_R
    files_for = "trino"
    opt_in_reach = True

    def __init__(self, source_type: str) -> None:
        self.source_type = source_type

    def capability(self) -> Capability:
        return Capability(predicate_pushdown=True)

    def details(self, source: Source) -> dict:
        # The catalog is created by the schema build once it has named the source for Trino
        # (codesource.attach.prepare), which registers the source on the engine again: a built
        # one once its identity is written where Trino reads it, a dev-mode one (REQ-2267) once
        # its code is prepared, its sidecar started by this attach.
        ready = self.dev_ready(source.id) if is_dev(source) else self.ready()
        if not ready:
            return {}
        return trino_details(self, source)


def build_trino_connectors() -> list[_TrinoConnector]:
    """Every Trino catalog connector (REQ-842) — the complete, authoritative reach of the Trino
    engine. This is THE source of truth for a type's Trino ``connector.name`` (``trino_connector``):
    a type absent here is not Trino-reachable and gets no catalog (REQ-947)."""
    connectors: list[_TrinoConnector] = [
        TrinoPostgresConnector(),
        TrinoMysqlConnector(),
        TrinoSqlServerConnector(),
        TrinoSnowflakeConnector(),
        TrinoBigQueryConnector(),
        TrinoSqliteConnector(),
        TrinoOpenapiConnector(),
        TrinoGraphqlRemoteConnector(),
        TrinoGreatExpectationsConnector(),
        TrinoSodaConnector(),
        TrinoMongoConnector(),
        TrinoCassandraConnector(),
        TrinoPinotConnector(),
        TrinoDruidConnector(),
        TrinoHiveConnector(),
        TrinoHiveS3Connector(),
        TrinoIcebergConnector(),
        TrinoDeltaLakeConnector(),
        TrinoFilesConnector(),
        TrinoCsvConnector(),
        TrinoParquetConnector(),
        TrinoSharepointConnector(),
        TrinoSalesforceConnector(),
        TrinoServicenowConnector(),
        TrinoCloudopsConnector(),
        TrinoSplunkConnector(),
        TrinoRedisConnector(),
        TrinoElasticsearchConnector(),
        TrinoPrometheusConnector(),
        TrinoGsheetsConnector(),
        TrinoKafkaConnector(),
    ]
    if TRINO_READS_PGWIRE_ADAPTER_LIVE:
        connectors.append(TrinoGovdataConnector())
    connectors.extend(
        cls() for cls in (_jdbc_trino(st, tc) for st, tc in _TRINO_JDBC_TYPES.items())
    )
    # REQ-986: ClickHouse's catalog is the JDBC one, its query condition cache turned off.
    connectors.append(TrinoClickHouseConnector())
    # REQ-2100: a built code host, attached as the Postgres server it speaks as. REQ-2267: a
    # built-in (OpenAPI, remote GraphQL) keeps its land reach above in the engine's connectors,
    # and its catalog (TRINO_CONNECTORS, last of a type wins) is this attach of its sidecar.
    # REQ-2486 (amended 2026-12-26): a type Trino reads in place with a connector of its own
    # (elasticsearch) keeps it; the code host is the reach only of a type it has none for.
    connectors.extend(TrinoCodeHostConnector(t) for t in sorted(ATTACHED_CODE_TYPES))
    return natives_win(connectors)  # type: ignore[return-value]  # every one is a Trino connector


# source_type -> Trino connector, the registry catalog.py consults ("no connector ⇒ no catalog").
TRINO_CONNECTORS: dict[str, _TrinoConnector] = {c.source_type: c for c in build_trino_connectors()}


def trino_connector_name(source_type: str) -> str | None:
    """The Trino catalog ``connector.name`` (the ``CREATE CATALOG … USING <name>`` label) for a source
    type, or None if Trino has no connector for it. The single source of truth is the Trino connector
    objects themselves — this retires the parallel ``SOURCE_TO_CONNECTOR`` name map (REQ-947)."""
    connector = TRINO_CONNECTORS.get(source_type)
    return connector.trino_connector if connector is not None else None
