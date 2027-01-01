# Copyright (c) 2026 Kenneth Stott
# Canary: 5726aa20-3dc9-48f0-9022-b739e905abc5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""DuckDB-family connectors (REQ-893, REQ-899, REQ-901, REQ-907, REQ-908).

Native DuckDB attaches/scanners, postgres_fdw/file_fdw/sqlite_fdw links, and
pg_duckdb scan connectors. Extracted from connector.py; leaf module.
"""

# complexity-gate: allow-ble=1 reason="connector probe (REQ-904) reports any extension load failure as unavailable, surfacing the error type in the ProbeResult; relocated verbatim from connector.py"

from __future__ import annotations

import re


from pathlib import Path
from collections.abc import Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, ClassVar

from provisa.compiler.naming import attach_catalog, engine_attach_name
from provisa.core import engine_memory
from provisa.core.clickhouse_native_port import native_port
from provisa.federation.connector_base import (
    Capability,
    Connector,
    DriverProvider,
    Mechanism,
    ProbeResult,
    RuntimeDep,
    probe_pg_extension,
)
from provisa.federation.duckdb_extensions import connect as _duckdb_connect
from provisa.federation.duckdb_extensions import load_statement
import sqlglot.expressions as exp

from provisa.federation.duckdb_quoting import (
    ado_dsn,
    attach,
    attach_option,
    bigquery_dsn,
    firebird_url,
    libpq_dsn,
    literal_node,
    name_node,
    secret_ddl,
)
from provisa.federation.pg_quoting import (
    fdw_server_ddl,
    fdw_user_mapping_ddl,
    import_foreign_schema_ddl,
    pg_create_schema,
    pg_lit,
)
from provisa.federation.sql_nodes import table_function
from provisa.security.redaction import note_live_credential

if TYPE_CHECKING:
    from provisa.core.models import Source


def read_flat_file_sync(path: str, fmt: str, sql: str) -> list[dict]:  # REQ-229
    """Execute *sql* against a CSV or Parquet file via an in-memory DuckDB connection.

    Registers the file as a view named after its path stem, then runs *sql* against it.
    Sync, stateless, one-shot — the file_source contract, not federation's session-lived
    async contract, so it's a plain helper rather than a Connector/runtime. Reuses
    ``duckdb_extensions.connect()`` for the connection so ``PROVISA_DUCKDB_EXT_DIR`` is
    honored the same way every other DuckDB connection in federation is built.
    """
    if fmt not in ("csv", "parquet"):
        raise ValueError(f"Unsupported flat-file format: {fmt!r}")

    view_name = Path(path).stem.replace("-", "_").replace(".", "_")
    con = _duckdb_connect()
    try:
        scanner = "read_csv_auto" if fmt == "csv" else "read_parquet"
        con.execute(_scan_view(view_name, scanner, path).sql("duckdb", normalize_functions=False))
        rel = con.execute(sql)
        cols = [desc[0] for desc in rel.description]
        rows = rel.fetchall()
        return [dict(zip(cols, row)) for row in rows]
    finally:
        con.close()


class PoolCapBelowWorkers(ValueError):  # REQ-1909
    """A source's live-read cap is below the deployment's worker count: each worker's pool needs at
    least one connection, so the cap cannot be honoured."""


def pg_pool_max_connections(source_id: str, cap: int | None) -> int | None:  # REQ-1909
    """The most connections one worker's DuckDB pool may hold to a source: its live-read ``cap``
    divided over the launch's workers, so every worker's pool together stays within the cap.
    None for a source with no cap: its pool is its ``pool_max`` alone (``pg_pool_size``).

    Refused by name when the cap is below the worker count: a worker's pool cannot hold less than
    one connection, and rounding up would let idle connections exceed the cap."""
    from provisa.core.boot_lock import expected_workers

    if cap is None:
        return None
    workers = expected_workers()
    if cap < workers:
        raise PoolCapBelowWorkers(
            f"source {source_id!r}: max_live_concurrency {cap} is below the {workers} workers this "
            "deployment runs; each worker's connection pool needs at least one connection, so set "
            f"it to {workers} or more, or leave it empty for no cap"
        )
    return cap // workers


def pg_pool_size(source_id: str, cap: int | None, pool_max: int) -> int:  # REQ-1909
    """The connections the engine's pool for a PostgreSQL source may hold: ``pool_max``, or the
    worker's share of the live-read ``cap`` when that is smaller (``pg_pool_max_connections``).
    The extension's own pool opens one connection per engine thread on a parallel scan, past any
    limit; every source's pool is sized here and waits for a free connection instead."""
    share = pg_pool_max_connections(source_id, cap)
    return pool_max if share is None else min(pool_max, share)


#: REQ-2488: the PostgreSQL-wire forks the PostgreSQL connectors (DuckDB's scanner, postgres_fdw)
#: read live as they read PostgreSQL. CockroachDB is not one of them.
PG_FORK_TYPES: frozenset[str] = frozenset({"yugabytedb", "greenplum"})


def _pg_connector_type(connector: str, source_type: str) -> str:
    """``source_type`` when ``connector`` (a PostgreSQL connector) reads it: PostgreSQL or one of
    :data:`PG_FORK_TYPES`; any other type is refused by name."""
    if source_type != "postgresql" and source_type not in PG_FORK_TYPES:
        raise ValueError(f"{connector} does not attach {source_type!r} sources")
    return source_type


def _pg_capability(source_type: str, base: Capability) -> Capability:
    """REQ-2488: a fork's capability on a PostgreSQL connector -- PostgreSQL's ``base``, with what
    the fork does not support turned off. Both connectors update and delete a remote row by its
    ctid (DuckDB's ``WHERE ctid IN (...)``, postgres_fdw's ``WHERE ctid = $1`` when the statement
    is not pushed whole): YugabyteDB has no ctid, and a Greenplum ctid names a row only within one
    segment, so neither writes a fork upstream -- a fork's writes take its native driver, as
    PostgreSQL's do (executor.writable.resolve_write_path). ``key_range`` is claimed only where
    measured (REQ-1934), on PostgreSQL alone."""
    if source_type == "postgresql":
        return base
    return Capability(
        predicate_pushdown=base.predicate_pushdown,
        join_pushdown=base.join_pushdown,
        aggregate_pushdown=base.aggregate_pushdown,
    )


class DuckDBPostgresConnector(Connector):
    engine = "duckdb"
    source_type = "postgresql"
    materialized_store = True  # REQ-846: PG is the one proven materialized store today
    mechanism = Mechanism.ATTACH_RW
    # REQ-1142 (ATTACHABLE MEANS STAGED): what the attach needs staged. Not ``extension``, which
    # names the extensions provisa-duckdb-ext mirrors (postgres is a core wheel's).
    staged_needs = ("postgres",)

    def __init__(self, source_type: str = "postgresql") -> None:
        # REQ-2488: one instance per type read through the scanner (an engine keys its connectors
        # by type); a fork is attached exactly as PostgreSQL is.
        self.source_type = _pg_connector_type("the DuckDB postgres scanner", source_type)
        self.materialized_store = source_type == "postgresql"

    def capability(self) -> Capability:
        # REQ-1934: no key_range. Measured: a BETWEEN on the key is pushed to Postgres and read
        # through its index, but the scanner splits the table into 1000-page ctid tasks and runs the
        # range once per task, so a key-range sample fetches f x rows x pages/1000 tuples (27x on a
        # 27k-page table: 108,108 index fetches for 4,002 rows; 4,004 with pg_use_ctid_scan=false)
        # -- more than the whole table once pages exceed 1000/f.
        return _pg_capability(self.source_type, Capability(predicate_pushdown=True, write=True))

    def details(self, source: Source) -> dict:
        # Each value is written for libpq, which reads the string again, and the string as a
        # literal: a host, database or user holding a space or a quote is that value, never
        # another connection keyword or another statement.
        fields: dict[str, str | int] = {
            "host": source.host,
            "port": source.port,
            "dbname": source.database,
            "user": source.username,
        }
        if source.password:
            fields["password"] = source.password
        dsn = libpq_dsn(**fields)
        # Attach the raw remote under a private ``_src_`` alias, distinct from the physical catalog
        # (``_to_catalog_name(id)``) the runtime creates for the compiler-visible views — else a
        # hyphen-free id collides (id "ordr" → catalog "ordr" == attach alias "ordr"). Quote it:
        # source ids carry hyphens (pet-store-pg) that DuckDB's ATTACH grammar rejects unquoted. An
        # attached Postgres exposes its own schemas verbatim, so the remote schema IS the registered
        # schema — the runtime defaults there (no remote_schema override).
        alias = f"_src_{source.id}"
        details: dict[str, Any] = {
            "attach": attach(dsn, alias, attach_option("TYPE", "postgres")),
            "raw_alias": alias,
        }
        # REQ-1909: the extension's pool otherwise keeps up to 18 connections and connects past its
        # limit ('force'), one per engine thread on a parallel scan; every source's pool holds its
        # pool_max, or its share of the cap when smaller, and waits for a free connection instead.
        # The runtime configures the pool of the catalog it attaches (``configure_pool``).
        details["pool_max_connections"] = pg_pool_size(
            source.id, source.max_live_concurrency, source.pool_max
        )
        return details


class DuckDBCsvConnector(Connector):
    engine = "duckdb"
    source_type = "csv"
    mechanism = Mechanism.SCAN  # a scanner view reads the file in place (read_csv_auto)

    def capability(self) -> Capability:
        return Capability()

    def details(self, source: Source) -> dict:
        return {
            "view_ddl": _scan_view_ddl(source, "read_csv_auto", _located(source)),
            **file_location_details(source),  # REQ-1997: any location, with its credentials
        }


def _s3_secret_ddl(source: "Source") -> str | None:
    """``CREATE SECRET`` DDL for an S3-compatible object store (e.g. Cloudflare R2), so DuckDB's
    httpfs client targets the real endpoint/credentials instead of defaulting to AWS S3. Returns
    ``None`` for a non-``s3://`` path or a source with no object-store credentials configured."""
    path = getattr(source, "path", None) or ""
    if not path.startswith("s3://"):
        return None
    hints = getattr(source, "federation_hints", None) or {}
    key_id = hints.get("access_key_id")
    secret = hints.get("secret_access_key")
    if not (key_id and secret):
        return None
    options: list[tuple[str, Any]] = [("KEY_ID", key_id), ("SECRET", secret)]
    endpoint = hints.get("endpoint")
    if endpoint:
        options.append(("ENDPOINT", endpoint.split("://", 1)[-1]))  # bare host, no scheme
        options.append(("URL_STYLE", "path"))  # R2/MinIO-style endpoints reject virtual-hosted URLs
    return secret_ddl("_s3_" + source.id, "s3", options)


def _scan_view_ddl(source: "Source", scanner: str, location: str) -> exp.Create:
    """The view a scanner connector declares over ``location``: ``scanner`` is the connector's
    own table function, the location a literal. The runtime reads its query (``expression``) and
    exposes it at the source's physical name (REQ-913)."""
    return _scan_view(source.id, scanner, location)


def _scan_view(view: str, scanner: str, location: str) -> exp.Create:
    """``CREATE VIEW "view" AS SELECT * FROM scanner('location')``: SQLGlot's Create node
    (REQ-913)."""
    scan = exp.Anonymous(this=scanner, expressions=[literal_node(location)])
    query = exp.select(exp.Star()).from_(scan)
    named = exp.Table(this=name_node(view))
    return exp.Create(this=named, kind="VIEW", expression=query)


def _located(source: "Source") -> str:
    """The file a file source's path names: a path written with the org's tokens (``{files}/...``,
    REQ-1997) is resolved to the org's folder here, where it is read; any other path as it is."""
    from provisa.core.org_files import resolve_path

    return resolve_path(source.path or "")


_GCS_SCHEMES = frozenset({"gs", "gcs"})
_AZURE_SCHEMES = frozenset({"az", "azure", "abfs", "abfss", "wasb", "wasbs"})


def location_kind(path: str | None) -> str | None:
    """Where a file source's path is (REQ-1997): ``s3``, ``gcs``, ``azure`` or ``http`` for a
    remote location, None for a file on this node (a bare path or ``file://``)."""
    match = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*)://", path or "")
    if match is None:
        return None
    scheme = match.group(1).lower()
    if scheme == "file":
        return None
    if scheme in ("s3", "s3a"):
        return "s3"
    if scheme in _GCS_SCHEMES:
        return "gcs"
    if scheme in _AZURE_SCHEMES:
        return "azure"
    if scheme in ("http", "https"):
        return "http"
    raise ValueError(f"{path!r}: DuckDB reads no file at a {scheme}:// location")


def _scope(path: str) -> str:
    """The bucket or container ``path`` is in, as a secret's scope: a source's credentials are
    used for its own location only, never for another source's."""
    scheme, rest = path.split("://", 1)
    return f"{scheme}://{rest.split('/', 1)[0]}"


def object_store_secret_ddl(source: "Source") -> str | None:
    """``CREATE SECRET`` DDL for the object store a file source's path is in (REQ-1997): S3 (and
    S3-compatible stores, through the endpoint), Google Cloud Storage (an HMAC key) or Azure
    Blob Storage (an account key), scoped to the path's bucket; None for a path elsewhere or a
    source that gave no credentials (a public location)."""
    path = getattr(source, "path", None) or ""
    kind = location_kind(path)
    hints = getattr(source, "federation_hints", None) or {}
    name = "_os_" + source.id
    if kind == "s3":
        if not (hints.get("access_key_id") and hints.get("secret_access_key")):
            return None
        options: list[tuple[str, Any]] = [
            ("KEY_ID", hints["access_key_id"]),
            ("SECRET", hints["secret_access_key"]),
        ]
        if hints.get("region"):
            options.append(("REGION", hints["region"]))
        if hints.get("endpoint"):
            options.append(("ENDPOINT", hints["endpoint"].split("://", 1)[-1]))
            options.append(("URL_STYLE", "path"))
        return secret_ddl(name, "s3", [*options, ("SCOPE", _scope(path))])
    if kind == "gcs":
        if not (hints.get("gcs_access_id") and hints.get("gcs_secret_key")):
            return None
        return secret_ddl(
            name,
            "gcs",
            [
                ("KEY_ID", hints["gcs_access_id"]),
                ("SECRET", hints["gcs_secret_key"]),
                ("SCOPE", _scope(path)),
            ],
        )
    if kind == "azure":
        account, key = hints.get("azure_account_name"), hints.get("azure_account_key")
        if not (account and key):
            return None
        connection = (
            f"DefaultEndpointsProtocol=https;AccountName={account};AccountKey={key};"
            "EndpointSuffix=core.windows.net"
        )
        return secret_ddl(
            name, "azure", [("CONNECTION_STRING", connection), ("SCOPE", _scope(path))]
        )
    return None


def file_location_details(source: "Source") -> dict[str, Any]:
    """What a runtime needs before it reads a file source's path (REQ-1997): the DuckDB
    extension that reaches the location (httpfs for http, s3 and gcs; azure for Azure) and the
    location's secret, when the source gave credentials. Nothing for a file on this node."""
    kind = location_kind(getattr(source, "path", None))
    if kind is None:
        return {}
    details: dict[str, Any] = {"extensions": ["azure" if kind == "azure" else "httpfs"]}
    secret = object_store_secret_ddl(source)
    if secret:
        details["secret_ddl"] = secret
    return details


def _attach_options(source: "Source", kind: str) -> list[Any]:
    """A file database's ATTACH options (REQ-1997): read-only for a file in a remote location,
    and for every DuckDB file -- DuckDB shares a file among read-only opens only, so a file the
    engine held read-write would lock every other process and node out of it. A write opens the
    file read-write for its statement alone (``executor.drivers.duckdb_driver``)."""
    remote = location_kind(getattr(source, "path", None)) is not None
    options = [attach_option("TYPE", kind)]
    return options + [attach_option("READ_ONLY")] if remote or kind == "duckdb" else options


class DuckDBParquetConnector(Connector):
    engine = "duckdb"
    source_type = "parquet"
    mechanism = Mechanism.SCAN  # a scanner view reads the file in place (read_parquet)

    def capability(self) -> Capability:
        return Capability(
            predicate_pushdown=True
        )  # parquet supports predicate + projection pushdown

    def details(self, source: Source) -> dict:
        return {
            "view_ddl": _scan_view_ddl(source, "read_parquet", _located(source)),
            **file_location_details(source),  # REQ-1997: any location, with its credentials
        }


class DuckDBSqliteConnector(Connector):
    engine = "duckdb"
    source_type = "sqlite"
    mechanism = Mechanism.ATTACH_RW  # the sqlite extension attaches the file in place
    staged_needs = ("sqlite",)  # REQ-1142: a core wheel's, as postgres

    def capability(self) -> Capability:
        # REQ-863: measured on DuckDB 2.0, the sqlite extension pushes projections only.
        return Capability(write=True)

    def details(self, source: Source) -> dict:
        # ``_src_`` alias: distinct from the physical catalog the runtime creates (see the postgres
        # connector). DuckDB's sqlite scanner exposes every table under the catalog's ``main`` schema
        # regardless of the registered schema name — the runtime references the remote there.
        alias = f"_src_{source.id}"
        return {
            "attach": attach(_located(source), alias, *_attach_options(source, "sqlite")),
            "raw_alias": alias,
            "remote_schema": "main",
            **file_location_details(source),  # REQ-1997: any location, with its credentials
        }


class DuckDBDuckdbConnector(Connector):
    engine = "duckdb"
    source_type = "duckdb"
    mechanism = Mechanism.ATTACH_RW  # DuckDB attaches another DuckDB database file in place (core)

    def capability(self) -> Capability:
        return Capability(
            predicate_pushdown=True, join_pushdown=True, aggregate_pushdown=True, write=True
        )

    def details(self, source: Source) -> dict:
        # A DuckDB→DuckDB ATTACH exposes the remote database's own schemas; the runtime references the
        # remote under its default ``main`` schema, aliased away from the physical catalog.
        alias = f"_src_{source.id}"
        return {
            "attach": attach(_located(source), alias, *_attach_options(source, "duckdb")),
            "raw_alias": alias,
            "remote_schema": "main",
            **file_location_details(source),  # REQ-1997: any location, with its credentials
        }


# --- DuckDB extensions: external DB / warehouse / lake / SaaS reach in place (REQ-899) ---
#
# Each connector declares the extension that gives DuckDB the source (Connector.extension), staged into
# DuckDB's extension directory at build or packaging time (REQ-294) — from the community registry
# (install_from_community=True) or the core registry (False). The probe is LOAD-ONLY (REQ-904): it loads
# the extension and asserts the scanner/attach symbol is registered — it NEVER opens a live connection. details() emits the
# in-place DDL a live EngineRuntime issues; credentials arrive via a DuckDB SECRET / federation_hints at
# attach time, out of scope for the probe.


class _DuckDBExtensionConnector(Connector):  # REQ-899
    """Every ``details()`` below attaches the remote under the private ``_src_<id>`` alias and
    reports it as ``raw_alias`` — the same convention as the postgres/sqlite connectors. Attaching
    under the bare id collided with the physical catalog the runtime creates under that name
    (REQ-1673: "database with name … already exists" on the first introspection or query)."""

    engine = "duckdb"
    mechanism = (
        Mechanism.ATTACH_RW
    )  # referenced in place (ATTACH catalog or scanner view), never landed
    install_from_community = True

    def capability(self) -> Capability:
        return Capability(predicate_pushdown=True)

    def _load_statement(self) -> str:
        if self.extension is None:  # every extension connector names its extension
            raise TypeError(f"{type(self).__name__} names no extension")
        return load_statement(self.extension)

    async def probe(self, fetch) -> ProbeResult:  # REQ-904 / REQ-899 — load-only, no live source
        try:
            await fetch(self._load_statement())
        except Exception as e:
            return ProbeResult(
                False,
                f"{self.extension} did not load: {type(e).__name__}",
                f"stage DuckDB extension '{self.extension}': {engine_memory.STAGE_FIX}",
            )
        rows = await fetch(self._registered_query())
        if rows and rows[0]["n"]:
            return ProbeResult(
                True, f"{self.extension} loaded; {self._registered_what()} registered"
            )
        return ProbeResult(
            False,
            f"{self.extension} loaded but {self._registered_what()} is not registered",
            f"verify this {self.extension} build exposes {self._registered_what()}",
        )

    def _registered_query(self) -> str:
        """``SELECT count(*) AS n ...`` of what the loaded extension must have registered."""
        functions = exp.Table(this=exp.Anonymous(this="duckdb_functions", expressions=[]))
        named = exp.column("function_name").eq(literal_node(str(self.probe_symbol)))
        count = exp.alias_(exp.Count(this=exp.Star()), "n")
        return (
            exp.select(count).from_(functions).where(named).sql("duckdb", normalize_functions=False)
        )

    def _registered_what(self) -> str:
        return str(self.probe_symbol)


class _DuckDBPgwireConnector(_DuckDBExtensionConnector):  # REQ-1690
    """A source whose only reader is its Calcite connector's bundled pgwire server (sharepoint,
    splunk), attached LIVE: DuckDB's postgres extension speaks the wire protocol the server serves
    (pg_catalog introspection and binary COPY out both answer), so the engine reads the connector
    in place — filters and projections push down to Calcite, which pushes its own into the SaaS
    API. ``details()`` starts the server once per source (REQ-955) and attaches its endpoint under
    the private ``_src_<id>`` alias; the connector schema is the sql-normalized source id, the same
    name the landing path uses (``pgwire_replica.schema_name``). Read-only: Calcite serves no DML.
    """

    served_by_bundle = True

    mechanism = Mechanism.ATTACH_R
    extension = "postgres"  # core extension — the runtime LOADs it before the attach
    install_from_community = False
    probe_symbol = "postgres_query"  # postgres_scanner 2.0 registers no postgres_scan

    def capability(self) -> Capability:
        return Capability(predicate_pushdown=True)

    async def probe(self, fetch) -> ProbeResult:  # REQ-904 / REQ-1690
        """Functional truth for a pgwire attach, without starting a server: the postgres extension
        loads on this engine, and this host has a bundle to run — already cached, or published for
        its OS/arch and fetched on first use (a probe never downloads a ~125 MB bundle). A platform
        the release does not build for cannot reach the type, so the dropdown shows it disabled with
        that remediation instead of failing at the first query."""
        from provisa.runtime_deps import BundleResolver, bundle_spec_for
        from provisa.runtime_deps.pgwire_bundles import BundleUnavailable

        loaded = await super().probe(fetch)  # the postgres extension loads and registers its scan
        if not loaded.available:
            return loaded
        try:
            spec = bundle_spec_for(self.source_type)
            asset = spec.asset_filename  # resolves this host's variant; unbuilt platforms raise
        except BundleUnavailable as e:
            return ProbeResult(
                False,
                str(e),
                "run Provisa on macOS arm64, Linux x86_64 or Windows x86_64, or publish a bundle "
                "for this platform in the calcite engine release",
            )
        if BundleResolver().is_cached(spec):
            return ProbeResult(True, f"{spec.artifact_name} bundle cached ({spec.version})")
        return ProbeResult(
            True,
            f"{asset} is staged from the Maven repository by `python -m provisa.runtime_deps.stage_assets`",
        )

    def details(self, source: Source) -> dict:
        from provisa.federation.pgwire_replica import (
            ensure_endpoint,
            schema_name,
            serves_table_schemas,
        )
        from provisa.federation.pgwire_endpoint import sign_in_password

        ports = ensure_endpoint(source)
        password = sign_in_password(source)
        fields: dict[str, str | int] = {
            "host": ports.pgwire_host,
            "port": ports.pgwire_port,
            "user": "provisa",
            "dbname": "provisa",
        }
        if password:
            fields["password"] = password
        dsn = libpq_dsn(**fields)
        alias = f"_src_{source.id}"
        attached = {
            "attach": attach(
                dsn, alias, attach_option("TYPE", "postgres"), attach_option("READ_ONLY")
            ),
            "raw_alias": alias,
        }
        if serves_table_schemas(source):
            # A server of several schemas (AskAmerica): each table is read from its own, which
            # is where the runtime looks when a connector names none — as for a Postgres source.
            return attached
        return {**attached, "remote_schema": schema_name(source)}


class DuckDBSharepointConnector(_DuckDBPgwireConnector):  # REQ-1690
    source_type = "sharepoint"


class DuckDBCloudopsConnector(_DuckDBPgwireConnector):  # REQ-1947
    source_type = "cloudops"


class DuckDBSalesforceConnector(_DuckDBPgwireConnector):  # REQ-1946
    source_type = "salesforce"


class DuckDBServicenowConnector(_DuckDBPgwireConnector):  # REQ-1954
    source_type = "servicenow"


class DuckDBJiraConnector(_DuckDBPgwireConnector):  # REQ-2069
    source_type = "jira"


class DuckDBGovdataConnector(_DuckDBPgwireConnector):  # REQ-540
    """AskAmerica: its bundled pgwire-govdata server, attached like its sibling adapters."""

    source_type = "govdata"


class DuckDBSplunkConnector(_DuckDBPgwireConnector):  # REQ-1690
    source_type = "splunk"


class DuckDBFilesConnector(_DuckDBPgwireConnector):  # REQ-1690
    """A hand-rolled Python ``read_csv_auto`` scanner here (hardcoded to ``<table_name>.csv``,
    ignoring the source's actual file format) predates REQ-1690's pgwire bridge and was never
    converted — verified live: an xlsx-only ``files`` source silently only ever matched/read csv,
    because the extension in ``source.path`` was never consulted. ``files`` is one of
    ``pgwire_replica`` types (with sharepoint/splunk): its only real
    reader is the bundled Calcite ``FileSchemaFactory`` (POI-backed — csv, json, and xlsx/xls all
    supported natively), attached live via ``_DuckDBPgwireConnector`` exactly like those two.
    """

    source_type = "files"


class DuckDBMssqlConnector(_DuckDBExtensionConnector):  # REQ-899
    """A TDS warehouse attached in place via the mssql extension (native TDS): Microsoft SQL Server
    with a SQL login, and Microsoft Fabric Warehouse and Azure Synapse SQL, which speak the same
    TDS but sign in only with a Microsoft Entra token. One class serves the three; each engine holds
    an instance per source type (an engine keys its connectors by type).

    Entra: the extension signs in through an Azure secret. A source that pins its own identity
    names a service principal in ``federation_hints`` (``tenant_id``/``client_id``/
    ``client_secret``); one that does not uses the ambient credential (``az login``) -- the same
    identity rule as the Fabric/Synapse DIRECT driver (executor/drivers/mssql_warehouse.py).
    Verified live against a Fabric Warehouse (tests/integration/test_tds_inplace_duckdb_e2e.py):
    sign-in, the extension's catalog (schemas, tables, columns) and a filtered read."""

    extension = "mssql"
    probe_symbol = "mssql_scan"

    #: The source types signing in with Microsoft Entra rather than a SQL login.
    ENTRA_TYPES = frozenset({"fabric", "synapse"})

    def __init__(self, source_type: str = "sqlserver") -> None:
        if source_type not in self.ENTRA_TYPES | {"sqlserver"}:
            raise ValueError(f"the mssql extension does not attach {source_type!r} sources")
        self.source_type = source_type
        # Unique per instance: the probe report and the disabled-connector list key on it.
        self.key = "duckdb_mssql" if source_type == "sqlserver" else f"duckdb_mssql_{source_type}"
        # REQ-1142: an Entra sign-in is an azure secret, so it needs azure staged as well.
        self.staged_needs = ("mssql", "azure") if source_type in self.ENTRA_TYPES else ("mssql",)

    def details(self, source: Source) -> dict:
        alias = f"_src_{source.id}"
        if self.source_type not in self.ENTRA_TYPES:
            dsn = ado_dsn(
                ("Server", f"{source.host},{source.port}"),
                ("Database", source.database),
                ("User Id", source.username),
                ("Password", source.password),
            )
            # The mssql extension for DuckDB 2.0 verifies the server's TLS certificate: a
            # self-signed one is accepted only where the source pins it (federation_hints), as
            # Source.jdbc_url does for Trino -- never a default.
            if source.federation_hints.get("trust_server_certificate"):
                dsn += ";TrustServerCertificate=yes"
            return {
                "attach": attach(dsn, alias, attach_option("TYPE", "mssql")),
                "raw_alias": alias,
            }
        from provisa.core.secrets import resolve_secret_fields

        hints = resolve_secret_fields(source.federation_hints)
        secret = f"az_{source.id}"
        if hints.get("tenant_id") and hints.get("client_id") and hints.get("client_secret"):
            provider: list[tuple[str, Any]] = [
                ("PROVIDER", exp.var("service_principal")),
                ("TENANT_ID", hints["tenant_id"]),
                ("CLIENT_ID", hints["client_id"]),
                ("CLIENT_SECRET", hints["client_secret"]),
            ]
        else:
            # The source names no identity of its own: the ambient one, as the DIRECT driver uses
            # (DefaultAzureCredential there). The extension's chain does not fall through: given
            # 'env;cli' with no AZURE_* variables set it fails on 'env' (verified live), so the
            # ambient identity is the Azure CLI's signed-in one.
            provider = [("PROVIDER", exp.var("credential_chain")), ("CHAIN", "cli")]
        dsn = ado_dsn(
            ("Server", f"{source.host},{source.port or 1433}"), ("Database", source.database)
        )
        return {
            "attach": secret_ddl(secret, "azure", provider)
            + "; "
            + attach(
                dsn,
                alias,
                attach_option("TYPE", "mssql"),
                attach_option("AZURE_SECRET", literal_node(secret)),
            ),
            "raw_alias": alias,
        }


class DuckDBMongoConnector(_DuckDBExtensionConnector):  # REQ-899
    """MongoDB, attached in place via the mongo extension; collections read as tables."""

    source_type = "mongodb"
    key = "duckdb_mongo"
    extension = "mongo"
    probe_symbol = "mongo_scan"

    def details(self, source: Source) -> dict:
        from provisa.mongodb.fetch import MongoConnection

        # REQ-1985: the extension takes a mongodb:// or mongodb+srv:// connection string; the
        # source's credentials are encoded into it.
        dsn = MongoConnection.from_source(source).url()
        return {
            "attach": attach(dsn, "_src_" + source.id, attach_option("TYPE", "mongo")),
            "raw_alias": f"_src_{source.id}",
        }


class DuckDBSnowflakeConnector(_DuckDBExtensionConnector):  # REQ-899
    """Snowflake, attached read-only via the snowflake extension. The attach names a DuckDB SECRET
    (TYPE snowflake) and creates it first, from the source, as the Azure MSSQL attach does: the
    account is the Account URL's host without its snowflakecomputing.com domain (as Trino's
    snowflake.account), the warehouse and role the source's federation hints."""

    source_type = "snowflake"
    key = "duckdb_snowflake"
    extension = "snowflake"
    probe_symbol = "snowflake_query"

    def details(self, source: Source) -> dict:
        from provisa.core.secrets import resolve_secrets

        host = resolve_secrets(source.host or "")
        suffix = ".snowflakecomputing.com"
        account = host[: -len(suffix)] if host.endswith(suffix) else host
        options: list[tuple[str, Any]] = [
            ("ACCOUNT", account),
            ("USER", resolve_secrets(source.username or "")),
            ("PASSWORD", resolve_secrets(source.password or "", credential=True)),
            ("DATABASE", resolve_secrets(source.database or "")),
        ]
        for hint, option in (("warehouse", "WAREHOUSE"), ("role", "ROLE")):
            if source.federation_hints.get(hint):
                options.append((option, source.federation_hints[hint]))
        secret = f"sf_{source.id}"
        alias = f"_src_{source.id}"
        return {
            "attach": secret_ddl(secret, "snowflake", options)
            + "; "
            + attach(
                "",
                alias,
                attach_option("TYPE", "snowflake"),
                attach_option("SECRET", name_node(secret)),
                attach_option("READ_ONLY"),
            ),
            "raw_alias": alias,
        }


class DuckDBMotherDuckConnector(_DuckDBExtensionConnector):  # REQ-1998
    """A MotherDuck database attached in place by DuckDB's motherduck extension (``md:<db>``).

    The source's token (its password, already resolved when the engine registers the source) is
    never part of these details: the runtime gives it to the connection as a bound value
    (``SET GLOBAL motherduck_token = ?``) before this ATTACH, so no statement text, log, trace or
    error carries it. With no token the extension starts an interactive sign-in and waits for a
    minute, so a source without one is refused here, before anything is attached. One DuckDB
    instance is signed in to one MotherDuck account (``motherduck_token`` is the instance's).

    Hybrid execution needs nothing of its own: the engine's one connection holds every source,
    so a statement joining a local DuckDB file's table with this one's is one DuckDB statement,
    and MotherDuck decides where each part runs -- which may move local rows to its side."""

    source_type = "motherduck"
    key = "duckdb_motherduck"
    extension = "motherduck"
    install_from_community = False  # DuckDB's core extension repository

    def capability(self) -> Capability:
        # Writes reach the MotherDuck database through the engine, as on the Postgres engine.
        return Capability(
            predicate_pushdown=True, join_pushdown=True, aggregate_pushdown=True, write=True
        )

    def _registered_query(self) -> str:
        return "SELECT count(*) AS n FROM duckdb_settings() WHERE name = 'motherduck_token'"

    def _registered_what(self) -> str:
        return "the motherduck_token setting"

    def details(self, source: Source) -> dict:
        if not source.password:
            raise ValueError(
                f"Source {source.id!r}: a MotherDuck source signs in with its token (the password "
                "field); none is set"
            )
        database = source.database
        if not database:
            raise ValueError(f"Source {source.id!r}: name the MotherDuck database to attach")
        alias = f"_src_{source.id}"
        return {
            "attach": attach("md:" + database, alias),
            "raw_alias": alias,
            "signs_in": "motherduck",
        }


class DuckDBBigQueryConnector(_DuckDBExtensionConnector):  # REQ-899
    """BigQuery, attached read-only via the bigquery extension. The GCP project id comes from the
    source's federation_hints; auth is ADC / GOOGLE_APPLICATION_CREDENTIALS in the engine environment."""

    source_type = "bigquery"
    key = "duckdb_bigquery"
    extension = "bigquery"
    probe_symbol = "bigquery_scan"

    def details(self, source: Source) -> dict:
        project = source.federation_hints["project"]
        return {
            "attach": attach(
                bigquery_dsn(project),
                "_src_" + source.id,
                attach_option("TYPE", "bigquery"),
                attach_option("READ_ONLY"),
            ),
            "raw_alias": f"_src_{source.id}",
        }


class DuckDBFirebirdConnector(_DuckDBExtensionConnector):  # REQ-899
    """Firebird (3/4/5), attached in place via the firebird extension (projection + filter pushdown)."""

    source_type = "firebird"
    key = "duckdb_firebird"
    extension = "firebird"
    probe_symbol = "firebird_scan"

    def details(self, source: Source) -> dict:
        if source.path is None:
            raise ValueError(f"firebird source {source.id!r} has no path (the database file)")
        dsn = firebird_url(source.username, source.password, source.host, source.port, source.path)
        return {
            "attach": attach(dsn, "_src_" + source.id, attach_option("TYPE", "firebird")),
            "raw_alias": f"_src_{source.id}",
        }


class DuckDBGsheetsConnector(_DuckDBExtensionConnector):  # REQ-899
    """Google Sheets, referenced in place via a read_gsheet scanner view (gsheets extension). The
    spreadsheet id is ``source.database`` (the Sources form's "Metadata Sheet ID" field — REQ-1742:
    matches TrinoGsheetsConnector's own read of the same field, the shape the UI actually sends;
    ``federation_hints`` is never populated with a ``spreadsheet_id`` key by anything, so reading it
    here always raised KeyError before this fix — no UI-registered google_sheets source could ever
    attach on the DuckDB engine). Auth is a DuckDB SECRET (TYPE gsheet, PROVIDER key_file), built
    from the service-account key path in ``source.mapping["credentials_json"]`` — the gsheets
    extension requires a secret even for a publicly-viewable sheet (confirmed empirically in
    tests/integration/test_google_sheets_source_e2e.py)."""

    source_type = "google_sheets"
    key = "duckdb_gsheets"
    extension = "gsheets"
    probe_symbol = "read_gsheet"
    mechanism = Mechanism.SCAN  # read_gsheet scanner view — read in place, no attach (REQ-951)

    def capability(self) -> Capability:
        return Capability()  # a Sheets scan has no predicate pushdown

    def details(self, source: Source) -> dict:
        if not source.database:
            raise ValueError(
                f"Source {source.id!r}: 'database' (Google metadata sheet id) is required for the "
                "google_sheets connector"
            )
        sheet = source.database
        details: dict[str, Any] = {"view_ddl": _scan_view_ddl(source, "read_gsheet", sheet)}
        credentials = source.mapping.get("credentials_json")
        if credentials:
            details["secret_ddl"] = secret_ddl(
                "_gsheet_" + source.id,
                "gsheet",
                [("PROVIDER", exp.var("key_file")), ("FILEPATH", credentials)],
            )
        return details


class DuckDBAirportConnector(_DuckDBExtensionConnector):  # REQ-899
    """Arrow Flight server, attached in place via the airport extension. The Flight location is the
    source's base_url when set (an explicit override, e.g. a non-standard scheme), else derived
    from host+port as ``grpc://host:port`` — the same override-else-derive shape
    neo4j_config_from_source uses (provisa/neo4j/persist.py) — so the generic Sources form's
    plain host/port fields (REQ-1730's HOST_PORT_ONLY) are enough to register one; auth is a
    DuckDB SECRET (TYPE airport)."""

    source_type = "airport"
    key = "duckdb_airport"
    extension = "airport"
    probe_symbol = "airport_take_flight"

    def details(self, source: Source) -> dict:
        location = source.base_url or f"grpc://{source.host}:{source.port}"
        return {
            "attach": attach(location, "_src_" + source.id, attach_option("TYPE", "AIRPORT")),
            "raw_alias": f"_src_{source.id}",
        }


class DuckDBIcebergConnector(_DuckDBExtensionConnector):  # REQ-899
    """Apache Iceberg table, referenced in place via an iceberg_scan scanner view. Unlike the other
    six, iceberg is a CORE extension (install_from_community=False). The table location is the source's
    path (a warehouse/object-store URI); object-store access needs httpfs + a DuckDB SECRET, provisioned
    at attach time and out of scope for the load-only probe."""

    source_type = "iceberg"
    key = "duckdb_iceberg"
    extension = "iceberg"
    staged_needs = ("iceberg", "avro")  # REQ-1142: iceberg loads avro
    install_from_community = False  # core registry — INSTALL iceberg (no FROM community)
    probe_symbol = "iceberg_scan"
    mechanism = Mechanism.SCAN  # iceberg_scan scanner view — read in place, no attach (REQ-951)

    def details(self, source: Source) -> dict:
        details: dict[str, Any] = {
            "view_ddl": _scan_view_ddl(source, "iceberg_scan", str(source.path))
        }
        secret_ddl = _s3_secret_ddl(source)
        if secret_ddl:
            details["secret_ddl"] = secret_ddl
        return details


class DuckDBDeltaConnector(_DuckDBExtensionConnector):  # REQ-899
    """Delta Lake table, referenced in place via a delta_scan scanner view. Like iceberg, delta is a
    CORE extension (install_from_community=False) — LOAD delta registers delta_scan,
    which reads the table's current version from its ``_delta_log`` (zero copy). The table location is
    the source's path (a warehouse/object-store URI); object-store access needs httpfs + a DuckDB
    SECRET, provisioned at attach time and out of scope for the load-only probe."""

    source_type = "delta_lake"
    key = "duckdb_delta"
    extension = "delta"
    install_from_community = False  # core registry
    probe_symbol = "delta_scan"
    mechanism = Mechanism.SCAN  # delta_scan scanner view — read in place, no attach (REQ-951)

    def details(self, source: Source) -> dict:
        details: dict[str, Any] = {
            "view_ddl": _scan_view_ddl(source, "delta_scan", str(source.path))
        }
        secret_ddl = _s3_secret_ddl(source)
        if secret_ddl:
            details["secret_ddl"] = secret_ddl
        return details


class DuckDBDatabricksIcebergConnector(_DuckDBExtensionConnector):  # REQ-1867
    """Read a Databricks Unity Catalog table IN PLACE via DuckDB's core iceberg extension
    (``iceberg_scan``), the DuckDB-engine twin of ``PgDuckdbDatabricksIcebergConnector``.

    An OPT-IN reach (``opt_in_reach``): a Databricks source keeps landing through its native
    driver unless the steward asks for this one with ``federation_hints['reach'] = 'scan'``. Only
    native Iceberg and UniForm-Iceberg tables resolve; any other fails loud, naming the table.

    Nothing is resolved here: per query, the DuckDB runtime reads the table's CURRENT metadata
    pointer and the storage credentials Unity Catalog vends for it (``databricks_iceberg_resolver``),
    issues them as a DuckDB SECRET and re-points the table's view, so every query reads the live
    snapshot with fresh credentials and nothing is cached."""

    source_type = "databricks"
    key = "duckdb_databricks_iceberg"
    extension = "iceberg"
    staged_needs = ("iceberg", "avro")  # REQ-1142: iceberg loads avro
    install_from_community = False  # core registry — INSTALL iceberg (no FROM community)
    probe_symbol = "iceberg_scan"
    mechanism = Mechanism.SCAN  # iceberg_scan scanner view — read in place, no copy (REQ-951)
    opt_in_reach = True

    def details(self, source: Source) -> dict:
        # resolved per query by the runtime (metadata pointer + vended credentials), never here;
        # iceberg_scan's named arguments, each written as ``name := value`` (REQ-913)
        return {"databricks_iceberg": {"allow_moved_paths": True}}


class DuckDBClickHouseConnector(_DuckDBExtensionConnector):  # REQ-899
    """ClickHouse, read live over its HTTP interface: core httpfs + ``read_parquet`` of
    ``SELECT ... FORMAT Parquet``. There is no ClickHouse DuckDB extension, so no view can stand in
    for the table — the runtime replaces each reference at query time with a read whose ClickHouse
    query carries the statement's projection and literal predicates (clickhouse_http_scan). The
    source's port is ClickHouse's HTTP port (as for the native driver); ``secure`` in
    federation_hints selects https. The registered table's schema is the ClickHouse database.
    Credentials ride in a DuckDB http SECRET (X-ClickHouse-User / X-ClickHouse-Key headers),
    never in a URL. Declaring this connector makes ClickHouse attachable on DuckDB, so
    row_materialize is ignored for it and a failed live read raises (REQ-1865)."""

    source_type = "clickhouse"
    key = "duckdb_clickhouse"
    extension = "httpfs"
    install_from_community = False  # core registry
    probe_symbol = "read_parquet"
    mechanism = Mechanism.SCAN  # a query-time read_parquet scan — read in place, never landed

    def capability(self) -> Capability:
        # Literal predicates reach ClickHouse's WHERE; joins and aggregates run in DuckDB.
        return Capability(predicate_pushdown=True, join_pushdown=False)

    # REQ-904 probe: read_parquet is built in, so what proves httpfs is the http secret type the
    # credentials ride in.
    def _registered_query(self) -> str:
        return "SELECT count(*) AS n FROM duckdb_secret_types() WHERE type = 'http'"

    def _registered_what(self) -> str:
        return "the http secret type"

    def details(self, source: Source) -> dict:
        from provisa.federation.clickhouse_http_scan import secret_ddl

        secure = str(source.federation_hints.get("secure", "")).lower() in ("1", "true", "yes")
        port = source.port or (8443 if secure else 8123)
        base_url = f"{'https' if secure else 'http'}://{source.host}:{port}"
        # ClickHouse's own defaults, as the native driver and PgClickHouseFdwConnector apply them:
        # an unset user is ClickHouse's built-in "default" user, whose stock password is empty.
        user = source.username or "default"
        password = source.password or ""
        return {
            "clickhouse_http": base_url,
            "secret_ddl": secret_ddl(source.id, base_url, user, password),
        }


# --- Postgres: a single-node federator that ATTACHes remote sources via postgres_fdw (SQL/MED) ---


class PostgresFdwConnector(Connector):  # REQ-893
    """Attach a remote PostgreSQL source into a Postgres engine via postgres_fdw (SQL/MED).

    A remote source is referenced in place through a foreign server + imported foreign schema — the
    SQL-standard analog of a Trino catalog / DuckDB ATTACH. ``details`` carries the ordered DDL the
    engine issues once to attach the source; per-query the engine just reads the foreign tables.
    """

    engine = "postgres"
    source_type = "postgresql"
    materialized_store = True  # REQ-846: PG is the one proven materialized store today
    mechanism = Mechanism.ATTACH_RW
    key = "postgres_fdw"

    def __init__(self, source_type: str = "postgresql") -> None:
        # REQ-2488: one instance per type read through postgres_fdw; a fork is attached exactly as
        # PostgreSQL is. Its own key: the probe report and the disabled-connector list key on it.
        self.source_type = _pg_connector_type("postgres_fdw", source_type)
        self.materialized_store = source_type == "postgresql"
        if source_type != "postgresql":
            self.key = f"postgres_fdw_{source_type}"

    async def probe(
        self, fetch
    ) -> ProbeResult:  # REQ-904 — engine creates it on attach, so installable is enough
        return await probe_pg_extension(fetch, "postgres_fdw", auto_create=True)

    def capability(self) -> Capability:
        # postgres_fdw pushes down predicates, joins between same-server foreign tables, and (PG14+)
        # aggregates; a cross-SERVER join still materializes locally (single-node — REQ-894). It is
        # writable (INSERT/UPDATE/DELETE on foreign tables since PG9.3).
        # REQ-1934 key_range: measured -- a key range reaches the remote as Remote SQL and is read
        # through its index. No block_sample: Postgres refuses TABLESAMPLE on a foreign table.
        return _pg_capability(
            self.source_type,
            Capability(
                predicate_pushdown=True,
                join_pushdown=True,
                aggregate_pushdown=True,
                write=True,
                key_range=True,
            ),
        )

    def details(self, source: Source) -> dict:
        # local_schema/server are this connector's OWN internal staging names, private to this
        # attach step -- they do NOT need to match catalog_folded_into_schema's convention. That
        # reconciliation already happens one layer up, in PgFederationRuntime.attach_source
        # (provisa/federation/pg_runtime.py), which wraps whatever `remote =
        # "{local_schema}"."{table_name}"` this returns in a canonical
        # "{source_to_catalog(id)}_{source.schema_name}"."{table_name}" VIEW. Making local_schema
        # HERE also match that convention was tried and reverted (REQ-1730/1871, 2026-09-28): it
        # made the wrapping view self-referential (CREATE OR REPLACE VIEW x AS SELECT * FROM x)
        # whenever this connector's own remote_schema guess happened to coincide with the TABLE's
        # separately-registered schema_name -- confirmed live as a real collision for the
        # mongodb-wrapper connector, whose FEDERATION_HINTS-derived guess coincided exactly.
        # Quoted: source.id may contain a hyphen (e.g. "bench-postgresql"), which an unquoted
        # identifier here parses as subtraction — reproduced live (REQ-1730, 2026-09-27/28):
        # "CREATE SERVER IF NOT EXISTS fdw_bench-postgresql ..." raised "syntax error at or near
        # '-'" against a real Postgres server.
        server = engine_attach_name("fdw", attach_catalog(source))
        local_schema = engine_attach_name("fdw", attach_catalog(source))
        # Remote schema override rides on federation_hints (Source has no `schema` field — and
        # ``source.schema`` would resolve to pydantic's BaseModel.schema method, never the default).
        remote_schema = source.federation_hints.get("schema") or "public"
        details: dict[str, Any] = {
            "attach_ddl": [
                "CREATE EXTENSION IF NOT EXISTS postgres_fdw",
                fdw_server_ddl(
                    server,
                    "postgres_fdw",
                    [("host", source.host), ("port", source.port), ("dbname", source.database)],
                ),
                fdw_user_mapping_ddl(
                    server, [("user", source.username), ("password", source.password)]
                ),
                pg_create_schema(local_schema),
                import_foreign_schema_ddl(remote_schema, server, local_schema),
            ],
            "local_schema": local_schema,
            # What an engine-side copy of ONE table needs (replica_target.pg_statement_copy):
            # the statements that make the server reachable, and the names to import a single
            # foreign table by.
            "server_ddl_for_copy": [
                "CREATE EXTENSION IF NOT EXISTS postgres_fdw",
                fdw_server_ddl(
                    server,
                    "postgres_fdw",
                    [("host", source.host), ("port", source.port), ("dbname", source.database)],
                ),
                fdw_user_mapping_ddl(
                    server, [("user", source.username), ("password", source.password)]
                ),
                pg_create_schema(local_schema),
            ],
            "server": server,
            "remote_schema": remote_schema,
        }
        if self.source_type == "yugabytedb":
            # REQ-2488: YugabyteDB refuses TABLESAMPLE ("'TABLESAMPLE' clause is not yet supported
            # by YugaByte", the integration run), which postgres_fdw 16 samples a remote table
            # with when the engine ANALYZEs the foreign table at attach. That sampling is turned
            # off for the type: random() sampling, which YugabyteDB answers, in its place
            # (PgFederationRuntime._hold_analyze_sampling).
            details["analyze_sampling"] = "random"
        return details


class PgClickHouseFdwConnector(Connector):  # REQ-1870
    """Attach a live ClickHouse source into a Postgres engine via ClickHouse's own official
    pg_clickhouse extension (FDW name ``clickhouse_fdw``, github.com/ClickHouse/pg_clickhouse) —
    live-verified this session against a real ~60M-row table: IMPORT FOREIGN SCHEMA auto-typed the
    full 22-column schema correctly, and EXPLAIN VERBOSE confirmed full predicate/aggregate
    pushdown executes as remote SQL run by ClickHouse itself, not locally. ADDITIONAL reach
    alongside the existing Mechanism.DIRECT (native driver, materialize-required) — not a
    replacement (REQ-947/951). No apt/PGDG package exists for pg_clickhouse (confirmed), so it is
    bundled+built into provisa_pg_ext (scripts/ci/build_pg_extensions.sh), unlike the
    operator-installed FDWs (oracle_fdw, mongo_fdw candidate). The source's port is ClickHouse's
    HTTP port (as for the native driver and DuckDBClickHouseConnector), so the attach uses
    pg_clickhouse's http driver there, unless the source declares ``federation_hints.native_port``
    (issue #432): then the binary driver at that port, which keeps its connections where the http
    driver opens one per remote statement. ``secure`` in federation_hints selects TLS, stated
    outright because pg_clickhouse would infer it only from the default TLS ports.
    """

    engine = "postgres"
    source_type = "clickhouse"
    mechanisms = frozenset({Mechanism.ATTACH_RW, Mechanism.DIRECT})
    mechanism = Mechanism.ATTACH_RW
    key = "pg_clickhouse"
    runtime_deps = (
        RuntimeDep("libssl/libcrypto", DriverProvider.BUNDLED),
        RuntimeDep("liblz4/libzstd", DriverProvider.BUNDLED),
        RuntimeDep("libcurl/libuuid", DriverProvider.BUNDLED),
    )

    async def probe(self, fetch) -> ProbeResult:  # REQ-904/1870
        return await probe_pg_extension(fetch, "pg_clickhouse", auto_create=True)

    def capability(self) -> Capability:
        # Live-verified: predicate AND aggregate pushdown both confirmed via EXPLAIN VERBOSE.
        return Capability(predicate_pushdown=True, join_pushdown=False, aggregate_pushdown=True)

    def details(self, source: Source) -> dict:
        server = engine_attach_name("ch", attach_catalog(source))
        local_schema = engine_attach_name("ch", attach_catalog(source))
        remote_database = source.database or source.federation_hints.get("database") or "default"
        secure = str(source.federation_hints.get("secure", "")).lower() in ("1", "true", "yes")
        # Issue #432: a declared native port takes the binary driver, which keeps its connections;
        # the http driver opens one per remote statement, so a per-row subquery under concurrency
        # can exhaust the engine's local ports (REQ-1870, amended 2026-12-15).
        declared_native = native_port(source.federation_hints)
        if declared_native is not None:
            driver, port = "binary", declared_native
        else:
            driver, port = "http", source.port or (8443 if secure else 8123)
        return {
            "attach_ddl": [
                "CREATE EXTENSION IF NOT EXISTS pg_clickhouse",
                fdw_server_ddl(
                    server,
                    "clickhouse_fdw",
                    [
                        ("driver", driver),
                        ("host", source.host),
                        ("port", port),
                        ("secure", "on" if secure else "off"),
                        ("dbname", remote_database),
                    ],
                ),
                fdw_user_mapping_ddl(
                    server,
                    [("user", source.username or "default"), ("password", source.password)],
                ),
                pg_create_schema(local_schema),
                import_foreign_schema_ddl(remote_database, server, local_schema),
            ],
            "local_schema": local_schema,
            "server": server,
            # REQ-986: the engine turns the server's query condition cache off (pg_runtime).
            "condition_cache": True,
        }


class PgDuckdbMotherDuckConnector(Connector):  # REQ-1868
    """Attach a MotherDuck-hosted DuckDB database into a Postgres engine, LIVE, via pg_duckdb's own
    FOREIGN DATA WRAPPER (``TYPE 'motherduck'``) — distinct from ``_PgDuckdbScanConnector``, which
    wraps a DuckDB scanner table function in a view; this is pg_duckdb's FDW/foreign-server path, the
    same SQL/MED shape ``PostgresFdwConnector`` uses for postgres_fdw. Read + write reaches the live
    MotherDuck database in place (REQ-951).
    """

    engine = "postgres"
    source_type = "motherduck"
    mechanism = Mechanism.ATTACH_RW
    key = "pg_duckdb_motherduck"
    runtime_deps = (RuntimeDep("libduckdb", DriverProvider.BUNDLED),)  # the embedded DuckDB engine

    async def probe(self, fetch) -> ProbeResult:  # REQ-904/1868
        pre = await fetch("SELECT current_setting('shared_preload_libraries') AS v")
        if not (pre and "pg_duckdb" in (pre[0]["v"] or "")):
            return ProbeResult(
                False,
                "pg_duckdb not in shared_preload_libraries",
                "add pg_duckdb to shared_preload_libraries and restart Postgres",
            )
        if await fetch("SELECT 1 FROM pg_foreign_data_wrapper WHERE fdwname = 'duckdb'"):
            return ProbeResult(True, "pg_duckdb duckdb foreign data wrapper registered")
        return ProbeResult(
            False,
            "pg_duckdb duckdb foreign data wrapper not registered",
            "CREATE EXTENSION pg_duckdb",
        )

    def capability(self) -> Capability:
        return Capability(
            predicate_pushdown=True, join_pushdown=True, aggregate_pushdown=True, write=True
        )

    def details(self, source: Source) -> dict:
        """What pg_motherduck.attach needs: the database, the token, and the options of the
        engine's MotherDuck server should this source be the one that creates it. pg_duckdb's
        sync worker creates the tables (issue 254): there is no foreign schema to import."""
        if not source.password:
            raise ValueError(
                f"Source {source.id!r}: 'password' (MotherDuck token) is required for the "
                "motherduck connector"
            )
        if not source.database:
            raise ValueError(f"Source {source.id!r}: name the MotherDuck database to attach")
        hints = source.federation_hints
        options = {
            k: hints[k]
            for k in (
                "default_database",
                "tables_owner_role",
                "background_catalog_refresh_inactivity_timeout",
            )
            if hints.get(k)
        }
        return {
            "motherduck": {
                "database": source.database,
                "token": source.password,
                "server_options": options,
            }
        }


class _PgPgwireConnector(Connector):  # REQ-1730
    """Attach a connector-pgwire-replica source (files/sharepoint/splunk, ``strategy.py``'s
    ``pgwire_replica``) into a Postgres engine LIVE via postgres_fdw, pointed at the
    source's own bundled Calcite pgwire server instead of a real remote Postgres.

    The pgwire bridge (``pgwire_replica.py``) is nothing but a real Postgres wire endpoint — DuckDB
    already attaches to it this way (``_DuckDBPgwireConnector``, REQ-1690); postgres_fdw is pg's own
    equivalent generic-Postgres-attach mechanism, so the same trick applies with no new server. Once
    registered, ``FederationEngine.complete_reach()`` skips its own land-reach fallback for this type
    (an attach connector always wins), so a files/sharepoint/splunk source is live-attached on pg
    instead of falling to ``pgwire_replica.ConnectorReplica``'s landed-copy path. Read-only: Calcite
    serves no DML (same restriction ``_DuckDBPgwireConnector`` documents).

    ``CREATE USER MAPPING`` carries the password the server signs a connection in with
    (``pgwire_replica.sign_in_password``): the govdata source's AskAmerica API key, and none for
    every other type, whose server checks no credentials. postgres_fdw only enforces
    ``password_required`` (default true) for a non-superuser mapping owner, so a non-superuser pg
    engine role fails loud on a password-less mapping with postgres_fdw's own "password is
    required" error, not a silent gap.
    """

    served_by_bundle = True

    engine = "postgres"
    mechanism = Mechanism.ATTACH_R
    materialized_store = False

    async def probe(self, fetch) -> ProbeResult:  # REQ-904
        from provisa.runtime_deps import BundleResolver, bundle_spec_for
        from provisa.runtime_deps.pgwire_bundles import BundleUnavailable

        fdw = await probe_pg_extension(fetch, "postgres_fdw", auto_create=True)
        if not fdw.available:
            return fdw
        try:
            spec = bundle_spec_for(self.source_type)
            asset = spec.asset_filename  # resolves this host's variant; unbuilt platforms raise
        except BundleUnavailable as e:
            return ProbeResult(
                False,
                str(e),
                "run Provisa on macOS arm64, Linux x86_64 or Windows x86_64, or publish a bundle "
                "for this platform in the calcite engine release",
            )
        if BundleResolver().is_cached(spec):
            return ProbeResult(True, f"{spec.artifact_name} bundle cached ({spec.version})")
        return ProbeResult(
            True,
            f"{asset} is staged from the Maven repository by `python -m provisa.runtime_deps.stage_assets`",
        )

    def capability(self) -> Capability:
        return Capability(predicate_pushdown=True)

    def details(self, source: Source) -> dict:
        from provisa.federation.pgwire_replica import (
            ensure_endpoint,
            schema_name,
            serves_table_schemas,
        )
        from provisa.federation.pgwire_endpoint import sign_in_password

        ports = ensure_endpoint(source)  # starts (once) the source's bundled Calcite pgwire server
        password = sign_in_password(source)
        mapping: list[tuple[str, str | int]] = [("user", "provisa")]
        if password:
            mapping.append(("password", password))
        server = engine_attach_name("fdw_pgwire", attach_catalog(source))
        # Where this process's own server listens: another process's, or another start's, differs.
        endpoint = f"{ports.pgwire_host}:{ports.pgwire_port}"
        local_schema = engine_attach_name("fdw_pgwire", attach_catalog(source))
        server_ddl = [
            "CREATE EXTENSION IF NOT EXISTS postgres_fdw",
            fdw_server_ddl(
                server,
                "postgres_fdw",
                [
                    ("host", ports.pgwire_host),
                    ("port", ports.pgwire_port),
                    ("dbname", "provisa"),
                ],
            ),
            fdw_user_mapping_ddl(server, mapping),
        ]
        if serves_table_schemas(source):
            # A server of several schemas (AskAmerica): one foreign schema per server schema,
            # each table imported on its own from the schema it names — the per-table attach a
            # Postgres source takes (``PgFederationRuntime._ensure_foreign_table``).
            from provisa.federation.pgwire_replica import remote_schema

            schema = remote_schema(source, getattr(source, "schema_name", None))
            local_schema = f"{local_schema}_{schema}"
            server_ddl.append(pg_create_schema(local_schema))
            return {
                "attach_ddl": [
                    *server_ddl,
                    import_foreign_schema_ddl(schema, server, local_schema),
                ],
                "local_schema": local_schema,
                "server_ddl_for_copy": server_ddl,
                "server": server,
                "endpoint": endpoint,
                "remote_schema": schema,
            }
        return {
            "attach_ddl": [
                *server_ddl,
                pg_create_schema(local_schema),
                import_foreign_schema_ddl(schema_name(source), server, local_schema),
            ],
            "local_schema": local_schema,
            "server": server,
            "endpoint": endpoint,
        }


class PgFilesConnector(_PgPgwireConnector):  # REQ-1730
    source_type = "files"

    def details(self, source: Source) -> dict:
        # Its foreign tables are never ANALYZEd: postgres_fdw's ANALYZE asks the file adapter's
        # server for pg_relation_size, which it does not answer, and the attach failed on it.
        return {**super().details(source), "never_analyzed": True}


class PgSharepointConnector(_PgPgwireConnector):  # REQ-1730
    source_type = "sharepoint"


class PgCloudopsConnector(_PgPgwireConnector):  # REQ-1947
    source_type = "cloudops"


class PgSalesforceConnector(_PgPgwireConnector):  # REQ-1946
    source_type = "salesforce"


class PgServicenowConnector(_PgPgwireConnector):  # REQ-1954
    source_type = "servicenow"


class PgJiraConnector(_PgPgwireConnector):  # REQ-2069
    source_type = "jira"


class PgGovdataConnector(_PgPgwireConnector):  # REQ-540
    source_type = "govdata"


class PgSplunkConnector(_PgPgwireConnector):  # REQ-1730
    source_type = "splunk"


class FileFdwConnector(Connector):  # REQ-893
    """Attach a CSV file into a Postgres engine via file_fdw (a stock/core PG contrib FDW).

    file_fdw needs an explicit column list, so the per-table CREATE FOREIGN TABLE is completed by the
    engine runtime from the registry's column metadata; ``details`` carries the column-independent
    server setup plus the file OPTIONS the foreign table binds.
    """

    engine = "postgres"
    source_type = "csv"
    mechanism = Mechanism.SCAN  # file_fdw foreign table reads the CSV in place (REQ-951)
    key = "file_fdw"

    async def probe(self, fetch) -> ProbeResult:  # REQ-904
        return await probe_pg_extension(fetch, "file_fdw", auto_create=True)

    def capability(self) -> Capability:
        return Capability()  # file_fdw is a plain sequential scan — no pushdown

    def details(self, source: Source) -> dict:
        server = engine_attach_name("fdw_file", attach_catalog(source))
        return {
            "server_ddl": [
                "CREATE EXTENSION IF NOT EXISTS file_fdw",
                fdw_server_ddl(server, "file_fdw"),
            ],
            "server": server,
            "table_options": (
                f"OPTIONS (filename {pg_lit(_located(source))}, format 'csv', header 'true')"
            ),
        }


class SqliteFdwConnector(Connector):  # REQ-907
    """Attach a SQLite file into a Postgres engine via sqlite_fdw (external contrib; links system libsqlite3).

    A SQLite database file is referenced in place through a foreign server (OPTIONS database '<path>')
    plus an imported foreign schema. Same ATTACH shape as postgres_fdw; per-query the engine reads the
    foreign tables. sqlite_fdw's only runtime dependency is the OS libsqlite3.
    """

    engine = "postgres"
    source_type = "sqlite"
    mechanism = Mechanism.ATTACH_RW
    key = "sqlite_fdw"
    runtime_deps = (RuntimeDep("libsqlite3", DriverProvider.SYSTEM),)  # OS-provided on macOS/Linux

    async def probe(self, fetch) -> ProbeResult:  # REQ-904
        return await probe_pg_extension(fetch, "sqlite_fdw", auto_create=True)

    def capability(self) -> Capability:
        # sqlite_fdw pushes some predicates to SQLite and supports write on foreign tables.
        return Capability(predicate_pushdown=True, write=True)

    def details(self, source: Source) -> dict:
        server = engine_attach_name("fdw", attach_catalog(source))
        local_schema = engine_attach_name("fdw", attach_catalog(source))
        return {
            "attach_ddl": [
                "CREATE EXTENSION IF NOT EXISTS sqlite_fdw",
                fdw_server_ddl(server, "sqlite_fdw", [("database", _located(source))]),
                pg_create_schema(local_schema),
                import_foreign_schema_ddl("public", server, local_schema),
            ],
            "local_schema": local_schema,
            "server": server,
        }


class MysqlFdwConnector(Connector):  # REQ-907
    """Attach a remote MySQL/MariaDB source into a Postgres engine via mysql_fdw (external contrib).

    Same ATTACH shape as postgres_fdw. mysql_fdw links a MySQL client library (libmysqlclient /
    mariadb-connector-c), which the distribution must bundle — so this connector is probe-gated and
    only becomes active where the extension is actually installed.
    """

    engine = "postgres"
    source_type = "mysql"
    mechanism = Mechanism.ATTACH_RW
    key = "mysql_fdw"
    runtime_deps = (RuntimeDep("libmysqlclient / mariadb-connector-c", DriverProvider.BUNDLED),)

    async def probe(self, fetch) -> ProbeResult:  # REQ-904
        return await probe_pg_extension(fetch, "mysql_fdw", auto_create=True)

    def capability(self) -> Capability:
        # mysql_fdw pushes predicates and joins, and supports write on foreign tables.
        return Capability(predicate_pushdown=True, join_pushdown=True, write=True)

    def details(self, source: Source) -> dict:
        server = engine_attach_name("fdw", attach_catalog(source))
        local_schema = engine_attach_name("fdw", attach_catalog(source))
        # Remote schema override rides on federation_hints (Source has no `schema` field — and
        # ``source.schema`` would resolve to pydantic's BaseModel.schema method, never the default).
        remote_schema = source.federation_hints.get("schema") or source.database
        return {
            "attach_ddl": [
                "CREATE EXTENSION IF NOT EXISTS mysql_fdw",
                fdw_server_ddl(server, "mysql_fdw", [("host", source.host), ("port", source.port)]),
                fdw_user_mapping_ddl(
                    server, [("username", source.username), ("password", source.password)]
                ),
                pg_create_schema(local_schema),
                import_foreign_schema_ddl(remote_schema, server, local_schema),
            ],
            "local_schema": local_schema,
            "server": server,
        }


class TdsFdwConnector(Connector):  # REQ-900
    """Attach a remote Microsoft SQL Server source into a Postgres engine via tds_fdw (external contrib).

    Same ATTACH shape as postgres_fdw (foreign server + imported foreign schema). tds_fdw speaks TDS
    through FreeTDS; it is READ-ONLY with WHERE + column pushdown only (no JOIN/aggregate pushdown).
    ``msg_handler 'notice'`` surfaces SQL Server messages as PG notices. The SQL Server default schema
    is ``dbo`` unless overridden via federation_hints.
    """

    engine = "postgres"
    source_type = "sqlserver"
    mechanism = Mechanism.ATTACH_R  # read-only live attach (tds_fdw has no write path)
    key = "tds_fdw"
    runtime_deps = (RuntimeDep("freetds", DriverProvider.BUNDLED),)

    async def probe(self, fetch) -> ProbeResult:  # REQ-904
        return await probe_pg_extension(fetch, "tds_fdw", auto_create=True)

    def capability(self) -> Capability:
        # tds_fdw pushes WHERE + column projection to SQL Server; no JOIN/aggregate pushdown, read-only.
        return Capability(predicate_pushdown=True, write=False)

    def details(self, source: Source) -> dict:
        server = engine_attach_name("fdw", attach_catalog(source))
        local_schema = engine_attach_name("fdw", attach_catalog(source))
        remote_schema = source.federation_hints.get("schema") or "dbo"
        return {
            "attach_ddl": [
                "CREATE EXTENSION IF NOT EXISTS tds_fdw",
                fdw_server_ddl(
                    server,
                    "tds_fdw",
                    [
                        ("servername", source.host),
                        ("port", source.port),
                        ("database", source.database),
                        ("msg_handler", "notice"),
                    ],
                ),
                fdw_user_mapping_ddl(
                    server, [("username", source.username), ("password", source.password)]
                ),
                pg_create_schema(local_schema),
                import_foreign_schema_ddl(remote_schema, server, local_schema),
            ],
            "local_schema": local_schema,
            "server": server,
        }


class OracleFdwConnector(Connector):  # REQ-900
    """Attach a remote Oracle source into a Postgres engine via oracle_fdw (external contrib).

    Same ATTACH shape as postgres_fdw. The server ``dbserver`` is an EZConnect string
    ``//host:port/service``. oracle_fdw links the Oracle Instant Client, which is Oracle-proprietary
    and NOT redistributable — the DEPLOYMENT supplies it (OPERATOR dep) and sets ORACLE_HOME /
    LD_LIBRARY_PATH; the catalog never bundles it. Oracle schema names are upper-cased.
    """

    engine = "postgres"
    source_type = "oracle"
    mechanism = Mechanism.ATTACH_RW  # oracle_fdw supports read + write on foreign tables
    key = "oracle_fdw"
    runtime_deps = (RuntimeDep("Oracle Instant Client + SDK", DriverProvider.OPERATOR),)

    async def probe(self, fetch) -> ProbeResult:  # REQ-904
        return await probe_pg_extension(fetch, "oracle_fdw", auto_create=True)

    def capability(self) -> Capability:
        # oracle_fdw pushes WHERE + ORDER BY and same-server joins; writable on foreign tables.
        return Capability(predicate_pushdown=True, join_pushdown=True, write=True)

    def details(self, source: Source) -> dict:
        server = engine_attach_name("fdw", attach_catalog(source))
        local_schema = engine_attach_name("fdw", attach_catalog(source))
        # Oracle schema defaults to the connecting user's schema (upper-cased), overridable via hints.
        remote_schema = (source.federation_hints.get("schema") or source.username or "").upper()
        return {
            "attach_ddl": [
                "CREATE EXTENSION IF NOT EXISTS oracle_fdw",
                fdw_server_ddl(
                    server,
                    "oracle_fdw",
                    [("dbserver", f"//{source.host}:{source.port}/{source.database}")],
                ),
                fdw_user_mapping_ddl(
                    server, [("user", source.username), ("password", source.password)]
                ),
                pg_create_schema(local_schema),
                import_foreign_schema_ddl(remote_schema, server, local_schema),
            ],
            "local_schema": local_schema,
            "server": server,
        }


# --- Postgres + pg_duckdb: attach files IN PLACE via an embedded DuckDB (no landing) ---


class _PgDuckdbScanConnector(Connector):  # REQ-901
    """Attach a file source into a Postgres engine via pg_duckdb's DuckDB reader (read_csv/read_parquet).

    pg_duckdb embeds DuckDB inside Postgres, so a file is referenced in place through a DuckDB table
    function wrapped in a named-column view — the same ATTACH shape as DuckDB's scanner views, but the
    query runs entirely inside the embedded PG. pg_duckdb must be in shared_preload_libraries (declared
    here); the per-table column list is completed by the engine runtime from registry metadata, since
    the DuckDB functions expose columns via the ``r['name']`` element syntax.
    """

    engine = "postgres"
    mechanism = Mechanism.ATTACH_RW
    _reader = ""  # read_csv | read_parquet | read_json | iceberg_scan
    #: The reader's named arguments after the path (iceberg_scan's ``allow_moved_paths``).
    _scan_args: ClassVar[Mapping[str, object]] = MappingProxyType({})
    runtime_deps = (
        RuntimeDep("libduckdb", DriverProvider.BUNDLED),  # the embedded DuckDB engine
        RuntimeDep(
            "libssl/libcrypto via httpfs", DriverProvider.BUNDLED
        ),  # relocated to @loader_path
    )  # also requires pg_duckdb in shared_preload_libraries (see probe)

    async def probe(self, fetch) -> ProbeResult:  # REQ-904
        # The lesson case: presence is not enough — pg_duckdb only works if it is preloaded.
        pre = await fetch("SELECT current_setting('shared_preload_libraries') AS v")
        if not (pre and "pg_duckdb" in (pre[0]["v"] or "")):
            return ProbeResult(
                False,
                "pg_duckdb not in shared_preload_libraries",
                "add pg_duckdb to shared_preload_libraries and restart Postgres",
            )
        if await fetch("SELECT 1 FROM pg_extension WHERE extname = 'pg_duckdb'"):
            return ProbeResult(True, "pg_duckdb preloaded and installed")
        if await fetch("SELECT 1 FROM pg_available_extensions WHERE name = 'pg_duckdb'"):
            return ProbeResult(True, "pg_duckdb preloaded", "CREATE EXTENSION pg_duckdb")
        return ProbeResult(False, "pg_duckdb not installed", "install pg_duckdb")

    def capability(self) -> Capability:
        # DuckDB pushes down predicates and projection into the file scan (parquet also skips row groups).
        return Capability(predicate_pushdown=True)

    def details(self, source: Source) -> dict:
        return {
            "requires_preload": "pg_duckdb",
            "reader": self._reader,
            "scan": table_function(self._reader, _located(source), self._scan_args),
        }


class PgDuckdbCsvConnector(_PgDuckdbScanConnector):  # REQ-901
    source_type = "csv"
    _reader = "read_csv"
    key = "pg_duckdb_csv"
    mechanism = Mechanism.SCAN  # read_csv reads the file in place — no copy (REQ-951)


class PgDuckdbParquetConnector(_PgDuckdbScanConnector):  # REQ-901
    source_type = "parquet"
    _reader = "read_parquet"
    key = "pg_duckdb_parquet"
    mechanism = Mechanism.SCAN  # read_parquet reads the file in place — no copy (REQ-951)


class PgDuckdbJsonConnector(_PgDuckdbScanConnector):  # REQ-901
    source_type = "json"
    _reader = "read_json"
    key = "pg_duckdb_json"
    mechanism = Mechanism.SCAN  # read_json reads the file in place — no copy (REQ-951)


class PgDuckdbIcebergConnector(_PgDuckdbScanConnector):  # REQ-908
    """Attach an Apache Iceberg table IN PLACE via pg_duckdb's iceberg_scan (DuckDB iceberg extension).

    Reads the table's current snapshot from its metadata; ``allow_moved_paths`` lets DuckDB resolve
    manifest/data paths relative to the table location. The iceberg extension links aws-sdk-cpp / avro-c
    / roaring, all STATIC-linked into libduckdb by the vcpkg build (no extra runtime dylib). Requires a
    pg_duckdb built WITH the iceberg extension — the probe verifies iceberg_scan is registered, not just
    that pg_duckdb is loaded (a pg_duckdb without iceberg passes the base probe but lacks the function).
    """

    source_type = "iceberg"
    _reader = "iceberg_scan"
    _scan_args = MappingProxyType({"allow_moved_paths": True})
    key = "pg_duckdb_iceberg"
    mechanism = Mechanism.SCAN  # iceberg_scan reads the table in place — no copy (REQ-951)
    runtime_deps = (
        RuntimeDep("libduckdb", DriverProvider.BUNDLED),  # the embedded DuckDB engine
        # aws-sdk-cpp / avro-c / roaring — static-linked into libduckdb via vcpkg
        RuntimeDep("aws-sdk-cpp / avro-c / roaring", DriverProvider.BUNDLED),
    )

    async def probe(self, fetch) -> ProbeResult:  # REQ-904/908
        base = await super().probe(fetch)
        if not base.available:
            return base
        if await fetch("SELECT 1 FROM pg_proc WHERE proname = 'iceberg_scan'"):
            return ProbeResult(True, "pg_duckdb with iceberg extension")
        return ProbeResult(
            False,
            "pg_duckdb is loaded but was built without the iceberg extension",
            "rebuild pg_duckdb with the iceberg DuckDB extension (vcpkg)",
        )


class PgDuckdbSnowflakeIcebergConnector(PgDuckdbIcebergConnector):  # REQ-1867
    """Attach a Snowflake-managed Iceberg table IN PLACE via pg_duckdb's iceberg_scan, resolved to
    the table's LIVE ``metadata_location`` through Snowflake's own
    ``SYSTEM$GET_ICEBERG_TABLE_INFORMATION`` — catalog-aware, unlike ``PgDuckdbIcebergConnector``'s
    bare storage path (``source.path``). A snowflake source stays reachable DIRECT too
    (SnowflakeDriver, materialize-required land path) — this SCAN reach is ADDITIONAL, not a
    replacement (REQ-947/951).
    """

    source_type = "snowflake"
    key = "pg_duckdb_snowflake_iceberg"
    mechanisms = frozenset({Mechanism.SCAN, Mechanism.DIRECT})
    runtime_deps = (
        *PgDuckdbIcebergConnector.runtime_deps,
        RuntimeDep("snowflake-connector-python", DriverProvider.OPERATOR),
    )

    def details(self, source: Source) -> dict:
        from provisa.federation.snowflake_runtime import resolve_snowflake_iceberg_metadata_location

        metadata_location = resolve_snowflake_iceberg_metadata_location(source)
        return {
            "requires_preload": "pg_duckdb",
            "reader": self._reader,
            "scan": table_function(self._reader, metadata_location, self._scan_args),
        }

    async def probe(self, fetch) -> ProbeResult:  # REQ-904/1867
        base = await super().probe(fetch)
        if not base.available:
            return base
        from provisa.federation.snowflake_runtime import snowflake_connector_available

        if not snowflake_connector_available():
            return ProbeResult(
                False,
                "snowflake-connector-python not installed",
                "pip install snowflake-connector-python",
            )
        return ProbeResult(True, "pg_duckdb with iceberg extension and snowflake-connector-python")


class PgDuckdbDatabricksIcebergConnector(_PgDuckdbScanConnector):  # REQ-1867
    """Read a Databricks Unity Catalog table IN PLACE via pg_duckdb's iceberg_scan.

    An OPT-IN reach (``opt_in_reach``): a Databricks source keeps landing through its native
    driver (the engine's per-type reach, REQ-987) unless the steward asks for this one with
    ``federation_hints['reach'] = 'scan'``. Only tables that are native Iceberg or UniForm-Iceberg
    can be read this way; any other fails loud, naming the table.

    Nothing is resolved here: the table's CURRENT metadata pointer and the storage credentials
    Unity Catalog vends for it are read per query by the pg runtime
    (``databricks_iceberg_resolver``), never cached on the connector, so every query reads the
    live snapshot with fresh credentials.
    """

    source_type = "databricks"
    _reader = "iceberg_scan"
    _scan_args = MappingProxyType({"allow_moved_paths": True})
    key = "pg_duckdb_databricks_iceberg"
    mechanism = Mechanism.SCAN  # iceberg_scan reads the table in place — no copy (REQ-951)
    opt_in_reach = True
    runtime_deps = (
        RuntimeDep("libduckdb", DriverProvider.BUNDLED),  # the embedded DuckDB engine
        # aws-sdk-cpp / avro-c / roaring — static-linked into libduckdb via vcpkg
        RuntimeDep("aws-sdk-cpp / avro-c / roaring", DriverProvider.BUNDLED),
    )

    async def probe(self, fetch) -> ProbeResult:  # REQ-904/1867
        # The Unity Catalog REST call itself is per-SOURCE (host/token/catalog/schema/table), and
        # probe(fetch) is engine-wide with no source in scope — a live network check here would have
        # nothing to check against. The only thing honestly probeable at this point is the same local
        # dependency PgDuckdbIcebergConnector already verifies: pg_duckdb built WITH iceberg_scan.
        base = await super().probe(fetch)
        if not base.available:
            return base
        if await fetch("SELECT 1 FROM pg_proc WHERE proname = 'iceberg_scan'"):
            return ProbeResult(True, "pg_duckdb with iceberg extension")
        return ProbeResult(
            False,
            "pg_duckdb is loaded but was built without the iceberg extension",
            "rebuild pg_duckdb with the iceberg DuckDB extension (vcpkg)",
        )

    def details(self, source: Source) -> dict:
        return {
            "requires_preload": "pg_duckdb",
            "reader": self._reader,
            # resolved per query (metadata pointer + vended storage credentials), never here
            "databricks_iceberg": dict(self._scan_args),
        }


def _resolve_biglake_metadata_location(source: Source) -> str:
    """Resolve a BigLake Iceberg table's CURRENT ``metadata-location`` from BigLake Metastore's
    Iceberg REST Catalog (REQ-1867).

    Config follows the existing BigQuery driver's per-source convention (``executor/drivers/
    bigquery.py``): ``database`` is the project, ``federation_hints`` carries ``credentials_path``/
    ``credentials_json`` (falls back to Application Default Credentials when absent) plus the
    BigLake-specific ``biglake_catalog``/``biglake_namespace``/``biglake_table`` identifying the table.
    No fallback for the identifying fields — a source missing any of them cannot be resolved.
    """
    project = source.database or source.host
    if not project:
        raise ValueError("bigquery iceberg source requires a project (source database)")
    catalog = source.federation_hints.get("biglake_catalog")
    if not catalog:
        raise ValueError("bigquery iceberg source requires federation_hints['biglake_catalog']")
    namespace = source.federation_hints.get("biglake_namespace")
    if not namespace:
        raise ValueError("bigquery iceberg source requires federation_hints['biglake_namespace']")
    table = source.federation_hints.get("biglake_table")
    if not table:
        raise ValueError("bigquery iceberg source requires federation_hints['biglake_table']")

    import google.auth
    import google.auth.transport.requests
    import httpx

    scopes = ["https://www.googleapis.com/auth/bigquery"]
    if source.federation_hints.get("credentials_path"):
        from google.oauth2 import service_account

        credentials = service_account.Credentials.from_service_account_file(
            source.federation_hints["credentials_path"], scopes=scopes
        )
    elif source.federation_hints.get("credentials_json"):
        import json

        from google.oauth2 import service_account

        credentials = service_account.Credentials.from_service_account_info(
            json.loads(source.federation_hints["credentials_json"]), scopes=scopes
        )
    else:
        credentials, _ = google.auth.default(scopes=scopes)
    credentials.refresh(google.auth.transport.requests.Request())
    note_live_credential("cloud_token", credentials.token, holder=f"biglake {source.id}")

    # BigLake Metastore's Iceberg REST Catalog implements the Apache Iceberg REST spec's
    # LoadTable endpoint; the response's "metadata-location" is the table's current metadata pointer.
    url = (
        "https://biglake.googleapis.com/iceberg/v1/restcatalog/v1/"
        f"projects/{project}/catalogs/{catalog}/namespaces/{namespace}/tables/{table}"
    )
    response = httpx.get(url, headers={"Authorization": f"Bearer {credentials.token}"})
    response.raise_for_status()
    return response.json()["metadata-location"]


class PgDuckdbBigQueryIcebergConnector(_PgDuckdbScanConnector):  # REQ-1867
    """Attach a BigQuery BigLake Iceberg table IN PLACE via pg_duckdb's iceberg_scan, pointed at the
    LIVE ``metadata_location`` resolved from BigLake Metastore's Iceberg REST Catalog.

    Unlike ``PgDuckdbIcebergConnector`` (a bare storage path, no catalog awareness), ``details()``
    resolves the table's current metadata pointer on every call, so the scan always reads the latest
    committed snapshot. This is an ADDITIONAL reach mode for ``bigquery`` sources — alongside the
    existing DIRECT (materialize-required) reach (``executor/drivers/bigquery.py``), not a replacement:
    a source's ``mechanisms`` advertises both, and the planner/source UI pick between them (REQ-947).
    """

    source_type = "bigquery"
    _reader = "iceberg_scan"
    _scan_args = MappingProxyType({"allow_moved_paths": True})
    key = "pg_duckdb_bigquery_iceberg"
    mechanism = Mechanism.ATTACH_R  # live BigLake-catalog-resolved scan, read-only (REQ-1867)
    mechanisms = frozenset({Mechanism.ATTACH_R, Mechanism.DIRECT})
    runtime_deps = (
        RuntimeDep("libduckdb", DriverProvider.BUNDLED),  # the embedded DuckDB engine
        # aws-sdk-cpp / avro-c / roaring — static-linked into libduckdb via vcpkg
        RuntimeDep("aws-sdk-cpp / avro-c / roaring", DriverProvider.BUNDLED),
        RuntimeDep("google-auth", DriverProvider.BUNDLED),  # BigLake REST catalog auth
    )

    async def probe(self, fetch) -> ProbeResult:  # REQ-904/1867
        base = await super().probe(fetch)
        if not base.available:
            return base
        if not await fetch("SELECT 1 FROM pg_proc WHERE proname = 'iceberg_scan'"):
            return ProbeResult(
                False,
                "pg_duckdb is loaded but was built without the iceberg extension",
                "rebuild pg_duckdb with the iceberg DuckDB extension (vcpkg)",
            )
        try:
            import google.auth  # noqa: F401
        except ImportError:
            return ProbeResult(
                False,
                "google-auth not installed",
                "install google-cloud-bigquery (pulls in google-auth)",
            )
        return ProbeResult(True, "pg_duckdb with iceberg extension and google-auth available")

    def details(self, source: Source) -> dict:
        metadata_location = _resolve_biglake_metadata_location(source)
        return {
            "requires_preload": "pg_duckdb",
            "reader": self._reader,
            "scan": table_function(self._reader, metadata_location, self._scan_args),
        }


class PgDuckdbDeltaConnector(_PgDuckdbScanConnector):  # REQ-900
    """Attach a Delta Lake table IN PLACE via pg_duckdb's delta_scan (DuckDB delta extension).

    Reads the table's current version from its ``_delta_log``; zero copy. Requires a pg_duckdb built
    WITH the delta extension — the probe verifies ``delta_scan`` is registered, not just that pg_duckdb
    is loaded (a pg_duckdb without delta passes the base probe but lacks the function). v1 curated set
    (REQ-900): delta_lake routes through pg_duckdb, the same single .so that backs parquet + iceberg."""

    source_type = "delta_lake"
    _reader = "delta_scan"
    key = "pg_duckdb_delta"
    mechanism = Mechanism.SCAN  # delta_scan reads the table in place — no copy (REQ-951)
    runtime_deps = (
        RuntimeDep("libduckdb", DriverProvider.BUNDLED),  # the embedded DuckDB engine
        # aws-sdk-cpp / delta-kernel-rs — static-linked into libduckdb via vcpkg
        RuntimeDep("aws-sdk-cpp / delta-kernel-rs", DriverProvider.BUNDLED),
    )

    async def probe(self, fetch) -> ProbeResult:  # REQ-904/900
        base = await super().probe(fetch)
        if not base.available:
            return base
        if await fetch("SELECT 1 FROM pg_proc WHERE proname = 'delta_scan'"):
            return ProbeResult(True, "pg_duckdb with delta extension")
        return ProbeResult(
            False,
            "pg_duckdb is loaded but was built without the delta extension",
            "rebuild pg_duckdb with the delta DuckDB extension (vcpkg)",
        )


# --- ClickHouse: an OLAP federator that ATTACHes external sources via integration engines ---
#
# ClickHouse reaches external data through native integration engines, not an FDW. Relational
# sources (PostgreSQL/MySQL) mount as a DATABASE engine that auto-exposes every remote table — the
# CREATE DATABASE analog of postgres_fdw's IMPORT FOREIGN SCHEMA (details carry ``attach_ddl`` +
# ``local_schema``). File sources (csv/parquet) and MongoDB mount as a per-table TABLE engine
# (S3/URL/File by path scheme, or MongoDB); details carry the ``engine_clause`` the runtime binds
# into a ``CREATE TABLE`` — columns inferred where the engine supports it (S3/URL/File), supplied
# from registry metadata where it does not (MongoDB). mechanism is ATTACH throughout: the data is
# referenced in place, never landed.
