# Copyright (c) 2026 Kenneth Stott
# Canary: 3d5b7c14-9a2e-4f83-b1c6-0e7d2a48f915
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Runtime-derived definitions for the three Provisa-owned Trino catalogs (REQ-1332).

``provisa_admin`` (the control-plane self-catalog), ``otel`` and ``results`` are not config
sources — nothing registers them through ``_upsert_sources``. They existed only as checked-in
``trino/catalog/*.properties`` files, and a ``catalog.management=dynamic`` Trino still auto-loads
that directory. A file-loaded catalog cannot be dropped, so ``CREATE CATALOG IF NOT EXISTS``
silently no-ops against one: every deployment inherited the repo's dev values (the bundled
``postgres:5432/provisa``, ``minioadmin``) regardless of how it was actually configured — on the
SaaS node ``provisa_admin`` pointed at the bundled Postgres instead of Cloud SQL.

These specs are the single source of truth instead: built from the live control-plane engine URL
and the object-store environment, registered dynamically at boot, and re-registered by the
reload-catalog admin endpoint. The ``.properties`` files stay under ``trino/catalog-install/``,
which is staging only and never mounted at ``/etc/trino/catalog``.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy.engine import URL

# The results catalog name is owned by the CTAS-redirect writer; import rather than restate it.
from provisa.executor.trino_write import RESULTS_CATALOG
from provisa.federation.trino_types import TrinoConnection, TrinoQueryError
from provisa.security.redaction import note_live_credential

if TYPE_CHECKING:
    from provisa.core.platform_state.catalogs import CatalogRecord

log = logging.getLogger(__name__)

PROVISA_ADMIN_CATALOG = "provisa_admin"
OTEL_CATALOG = "otel"

SYSTEM_CATALOGS = (PROVISA_ADMIN_CATALOG, OTEL_CATALOG, RESULTS_CATALOG)


@dataclass(frozen=True)
class CatalogSpec:
    """One dynamic Trino catalog: its name, connector, and properties (minus ``connector.name``)."""

    name: str
    connector: str
    properties: dict[str, str]


def _pg_parts(url: URL) -> tuple[str, int, str, str, str]:
    """(host, port, database, user, password) from the control-plane URL.

    Trino reaches both the self-catalog and the Iceberg JDBC metastore over JDBC, so the control
    plane (REQ-2014: PostgreSQL) must be reachable on a host.
    """
    if not url.host or not url.database:
        raise ValueError("control_plane.tenant_url must specify a host and a database for Trino")
    # Port omitted in the URL means the Postgres default — the same reading ControlPlane.tenant_parts
    # applies (models.py), not a stand-in for a missing value.
    return url.host, url.port or 5432, url.database, url.username or "", url.password or ""


def engine_visible_address(host: str, port: int) -> tuple[str, int]:
    """The control-plane address as *Trino* reaches it, which is not always the app's.

    Every property below is a JDBC URL the coordinator dials, so the address has to be resolvable
    from Trino's network, not from the process that built the spec. In a deployment those coincide
    — app and coordinator are containers on one compose network and both say ``postgres:5432`` — so
    these variables are unset and this returns the URL's own address unchanged. They exist for the
    split case, where the app runs outside the stack and reaches Postgres on a host-published
    ephemeral port that means nothing inside the coordinator (the integration harness, which
    publishes every service on a reserved port). This is the same distinction a source row already
    makes: ``sources.host`` is the engine-visible host, which is why the fixture configs say
    ``postgres`` while the app's own URL says ``localhost``.
    """
    return (
        os.environ.get("PROVISA_ENGINE_CONTROL_PLANE_HOST", host),
        int(os.environ.get("PROVISA_ENGINE_CONTROL_PLANE_PORT", port)),
    )


def engine_visible_s3_endpoint(endpoint: str) -> str:
    """The object-store endpoint as *Trino* reaches it, mirroring ``engine_visible_address``.

    ``otel_object_store()["endpoint"]`` is read for two different callers — the app's own boto3
    client (REQ-1332: "one reading of the object-store env") and the Iceberg catalog spec Trino
    dials — which coincide in a deployment (app and coordinator share a compose network) but not in
    the split integration-harness case, where the app reaches MinIO on a host-published port that
    means nothing inside the Trino container. Unset, this returns the endpoint unchanged.
    """
    return os.environ.get("PROVISA_ENGINE_OTEL_S3_ENDPOINT", endpoint)


#: REQ-427: a store holds embeddings as REAL[] (companion tables, replica embedding columns), and
#: the control plane's database is the store of a deployment that names no other. The connector's
#: default (DISABLED) neither creates nor reads an array column; AS_ARRAY maps REAL[] to
#: array(real) both ways.
STORE_ARRAYS = {"postgresql.array-mapping": "AS_ARRAY"}


def control_plane_spec(url: URL) -> CatalogSpec:
    """The ``provisa_admin`` catalog: the tenant control plane's database, with NO default schema.

    One catalog of this name serves every org and environment on a coordinator, so its spec is
    the same for all of them: the database, and nothing of who is asking. It once carried
    ``currentSchema=org_<id>`` (REQ-1623: the asking environment's), which made the catalog the
    last builder's -- each org's or environment's build dropped and re-created it for itself, a
    statement that arrived in between found no catalog, and an unqualified name through it
    resolved in whichever schema was built last. A statement that names this catalog names its
    schema (``unqualified_admin_references`` finds one that does not).
    """
    host, port, database, user, password = _pg_parts(url)
    host, port = engine_visible_address(host, port)
    return CatalogSpec(
        name=PROVISA_ADMIN_CATALOG,
        connector="postgresql",
        properties={
            "connection-url": f"jdbc:postgresql://{host}:{port}/{database}",
            "connection-user": user,
            "connection-password": password,
            "statistics.enabled": "false",
            **STORE_ARRAYS,
        },
    )


def otel_object_store() -> dict[str, str]:
    """The MinIO/S3 coordinates of the OTel parquet store (otlp2parquet writes, Iceberg reads)."""
    from provisa.core import settings_registry

    return {
        # REQ-1913: the operator setting `otel.s3_endpoint` (PROVISA_OTEL_S3_ENDPOINT sets it).
        "endpoint": settings_registry.value("otel.s3_endpoint"),
        "bucket": os.environ.get("PROVISA_OTEL_BUCKET", "provisa-otel"),
        # Set by the deployment (its launcher, its chart): no account is assumed.
        "access_key": os.environ["PROVISA_OTEL_S3_ACCESS_KEY"],
        "secret_key": note_live_credential(
            "env:PROVISA_OTEL_S3_SECRET_KEY",
            os.environ["PROVISA_OTEL_S3_SECRET_KEY"],
            platform=True,
        ),
        "region": os.environ.get("PROVISA_OTEL_S3_REGION", "us-east-1"),
    }


def _iceberg_spec(
    name: str, url: URL, bucket: str, store: dict[str, str], extra: dict[str, str]
) -> CatalogSpec:
    host, port, database, user, password = _pg_parts(url)
    host, port = engine_visible_address(host, port)
    props = {
        "iceberg.catalog.type": "jdbc",
        "iceberg.jdbc-catalog.driver-class": "org.postgresql.Driver",
        "iceberg.jdbc-catalog.connection-url": f"jdbc:postgresql://{host}:{port}/{database}",
        "iceberg.jdbc-catalog.connection-user": user,
        "iceberg.jdbc-catalog.connection-password": password,
        "iceberg.jdbc-catalog.catalog-name": name,
        "iceberg.jdbc-catalog.default-warehouse-dir": f"s3://{bucket}/warehouse",
        "fs.native-s3.enabled": "true",
        "s3.endpoint": engine_visible_s3_endpoint(store["endpoint"]),
        "s3.aws-access-key": store["access_key"],
        "s3.aws-secret-key": store["secret_key"],
        "s3.path-style-access": "true",
        "s3.region": store["region"],
        "iceberg.register-table-procedure.enabled": "true",
        "iceberg.max-previous-versions": "1",
    }
    props.update(extra)
    return CatalogSpec(name=name, connector="iceberg", properties=props)


def otel_spec(url: URL) -> CatalogSpec:
    """The ``otel`` Iceberg catalog over the telemetry bucket."""
    store = otel_object_store()
    return _iceberg_spec(
        OTEL_CATALOG,
        url,
        store["bucket"],
        store,
        {
            "iceberg.metadata-cache.enabled": "true",
            # Snapshot expiry never runs against telemetry younger than the ops retention window.
            "iceberg.expire-snapshots.min-retention": "7d",
        },
    )


def results_spec(url: URL) -> CatalogSpec:
    """The ``results`` Iceberg catalog the CTAS redirect writes into (REQ-045)."""
    from provisa.executor.redirect import RedirectConfig

    # PROVISA_REDIRECT_BUCKET names the bucket ensure_results_bucket creates; the endpoint and
    # credentials come from the object-store env, because one bundled MinIO backs both the results
    # and the telemetry bucket (docker-compose.core.yml provisions them in the same mc block).
    return _iceberg_spec(
        RESULTS_CATALOG, url, RedirectConfig.from_env().bucket, otel_object_store(), {}
    )


def system_catalog_specs(url: URL) -> list[CatalogSpec]:
    """Every Provisa-owned catalog, derived from the live control plane + object store. None of
    them depends on the org or environment asking: one coordinator holds one of each."""
    return [control_plane_spec(url), otel_spec(url), results_spec(url)]


def spec_for(name: str, url: URL) -> CatalogSpec:
    """The spec for one system catalog by name; raises for anything else."""
    for spec in system_catalog_specs(url):
        if spec.name == name:
            return spec
    raise ValueError(f"{name!r} is not a Provisa system catalog ({', '.join(SYSTEM_CATALOGS)})")


def store_catalog_spec(name: str, dsn: str) -> CatalogSpec:
    """A PostgreSQL store reached by Trino as catalog ``name`` (REQ-1048, REQ-1922): an org's own
    materialize store, or another region's replicas store its tables are read from. Trino reads
    a store through its postgresql connector only; any other store is refused, naming it."""
    from sqlalchemy import make_url

    url = make_url(dsn)
    if not url.get_backend_name().startswith("postgresql"):
        raise ValueError(
            f"Trino reads a store through its postgresql connector; store {name!r} is "
            f"{url.get_backend_name()!r}"
        )
    if not url.host or not url.database or not url.username:
        raise ValueError(
            f"store {name!r} must name a host, a database and a user for Trino to reach it"
        )
    # A store reached without a password (trust auth) sets none.
    password = {} if url.password is None else {"connection-password": url.password}
    return CatalogSpec(
        name=name,
        connector="postgresql",
        properties={
            # Port omitted in the URL means the Postgres default, the same reading _pg_parts gives.
            "connection-url": f"jdbc:postgresql://{url.host}:{url.port or 5432}/{url.database}",
            "connection-user": url.username,
            **password,
            "statistics.enabled": "false",
            **STORE_ARRAYS,
        },
    )


def register_catalog(conn: TrinoConnection, spec: CatalogSpec) -> None:
    """Drop and recreate one system catalog so its properties match ``spec`` exactly.

    Trino exposes no way to read a live catalog's properties back, and ``CREATE CATALOG IF NOT
    EXISTS`` against an existing catalog is a no-op, so refreshing means dropping first. A catalog
    that refuses to drop is file-loaded — the shadowing this module exists to end — and that is
    raised, never worked around: a silently stale catalog is what pointed the SaaS control plane at
    the wrong database.
    """
    from provisa.core.catalog import _escape_sql_string, _validate_identifier, drop_refused

    name = _validate_identifier(spec.name)
    connector = _validate_identifier(spec.connector)
    cur = conn.cursor()
    try:
        cur.execute(f"DROP CATALOG IF EXISTS {name}")
        cur.fetchall()
    except TrinoQueryError as exc:
        raise drop_refused(name, exc) from exc

    props_sql = ", ".join(
        f"\"{k}\" = '{_escape_sql_string(v)}'" for k, v in spec.properties.items()
    )
    cur.execute(f"CREATE CATALOG {name} USING {connector} WITH ({props_sql})")
    cur.fetchall()
    log.info("Registered Trino system catalog %s (%s)", name, connector)


# The two tables Iceberg's JdbcCatalog reads on initialize. Trino's TrinoJdbcCatalogFactory does
# not create them, so a CREATE CATALOG against a database that lacks them fails the whole statement
# with "Cannot check and eventually update SQL schema" / relation "iceberg_tables" does not exist.
# Column types match db/init.sql, which is the same DDL — that file reaches the BUNDLED Postgres
# through docker-entrypoint-initdb.d and reaches nothing else, so a managed control plane (the SaaS
# node's Cloud SQL) never got it and every boot died registering the otel/results catalogs.
_ICEBERG_CATALOG_DDL = (
    """
    CREATE TABLE IF NOT EXISTS iceberg_tables (
        catalog_name VARCHAR(255) NOT NULL,
        table_namespace VARCHAR(255) NOT NULL,
        table_name VARCHAR(255) NOT NULL,
        metadata_location VARCHAR(1000),
        previous_metadata_location VARCHAR(1000),
        iceberg_type VARCHAR(5),
        PRIMARY KEY (catalog_name, table_namespace, table_name)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS iceberg_namespace_properties (
        catalog_name VARCHAR(255) NOT NULL,
        namespace VARCHAR(255) NOT NULL,
        property_key VARCHAR(255),
        property_value VARCHAR(1000),
        PRIMARY KEY (catalog_name, namespace, property_key)
    )
    """,
)


def _boot_wait() -> float:
    """How long a boot step waits on the control plane or the engine: engine.ready_timeout."""
    from provisa.core import settings_registry  # REQ-1913: the operator setting

    return settings_registry.value("engine.ready_timeout")


def ensure_iceberg_catalog_tables(url: URL, timeout: float | None = None) -> None:
    """Create the Iceberg JDBC metastore tables in the control-plane database if they are absent.

    Runs against the same database ``_iceberg_spec`` hands Trino, so the catalog Trino is about to
    open always finds its metastore. Idempotent (``IF NOT EXISTS``) and unconditional — the tables
    belong to the Iceberg catalog, not to any org schema, and live in the connection's default
    schema exactly as the JDBC URL in ``_iceberg_spec`` resolves them.
    """
    import psycopg2

    host, port, database, user, password = _pg_parts(url)
    # Bounded: an unreachable control plane fails here, naming itself, rather than hanging boot.
    wait = _boot_wait() if timeout is None else timeout
    with psycopg2.connect(
        host=host,
        port=port,
        dbname=database,
        user=user,
        password=password,
        connect_timeout=max(1, int(wait)),
    ) as pg:
        with pg.cursor() as cur:
            for ddl in _ICEBERG_CATALOG_DDL:
                cur.execute(ddl)
    pg.close()


#: The control-plane advisory lock the processes of one deployment take around registering the
#: shared coordinator's system catalogs: ``register_catalog`` drops then creates, and two
#: processes doing it at once interleave — one's CREATE meets the other's (``ALREADY_EXISTS``)
#: and that process fails to boot.
_CATALOG_LOCK_KEY = 7338


def spec_hash(spec: CatalogSpec) -> str:
    """What identifies a catalog's definition: its name, connector and every property."""
    import hashlib
    import json

    body = json.dumps([spec.name, spec.connector, sorted(spec.properties.items())])
    return hashlib.sha256(body.encode()).hexdigest()


@contextmanager
def one_registrar(url: URL, timeout: float | None = None) -> Iterator[None]:
    """Hold the deployment's catalog-registration lock for the block: a transaction-scoped advisory
    lock (``pg_advisory_xact_lock``) taken in a transaction that stays open for the block and ends
    with it, so the lock is released at its commit or rollback however the block ends.

    Transaction-scoped, not session-scoped: through a transaction-pooling PgBouncer (the chart's
    default) a session belongs to no one client, so a session lock is held by whichever server
    connection took it and released by whichever one runs the unlock. A transaction keeps its
    server connection for its whole length, so the lock and its release stay together.

    Waiting for the lock is bounded like connecting: a holder that never lets go fails boot with a
    lock timeout instead of blocking it forever."""
    import psycopg2

    host, port, database, user, password = _pg_parts(url)
    wait = _boot_wait() if timeout is None else timeout
    pg = psycopg2.connect(
        host=host,
        port=port,
        dbname=database,
        user=user,
        password=password,
        connect_timeout=max(1, int(wait)),
    )
    try:
        with pg.cursor() as cur:  # psycopg2 opens the transaction with this first statement
            cur.execute("SELECT set_config('lock_timeout', %s, true)", (f"{int(wait * 1000)}ms",))
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (_CATALOG_LOCK_KEY,))
        try:
            yield
        except BaseException:
            pg.rollback()
            raise
        pg.commit()
    finally:
        pg.close()


def _bring_in_line(conn: TrinoConnection, url: URL, record: "CatalogRecord") -> list[str]:
    """Create each system catalog the coordinator lacks, and re-create one only when the spec it
    was created from is not the spec it should have now; the names it (re)created.

    A catalog that is live and was created from this spec is LEFT ALONE: ``register_catalog``
    refreshes by dropping first, and every statement that names the catalog between its drop and
    its create fails CATALOG_NOT_FOUND. One coordinator serves every org, environment and worker
    of the deployment, each of which comes through here when it boots or builds a runtime; before
    this each of them dropped ``provisa_admin`` under the others' statements. Called with the
    registration lock held; ``record`` is the platform state store's
    (``provisa.core.platform_state.catalogs``), written only after the catalog was created."""
    coordinator = f"{conn.host}:{conn.port}"
    live = _live_catalogs(conn)
    changed = []
    for spec in system_catalog_specs(url):
        wanted = spec_hash(spec)
        if spec.name in live and record.created_from(coordinator, spec.name) == wanted:
            continue
        register_catalog(conn, spec)
        record.record(coordinator, spec.name, wanted)
        changed.append(spec.name)
    return changed


def recreate_catalog(conn: TrinoConnection, url: URL, name: str, record: "CatalogRecord") -> None:
    """Drop and re-create one system catalog because an administrator asked (the reload action),
    whatever it was last created from, and record what it now is: the next boot or runtime build
    then finds it in line and leaves it alone. Under the registration lock, like every registrar.
    Raises ``ValueError`` for a name that is no system catalog."""
    spec = spec_for(name, url)
    with one_registrar(url):
        register_catalog(conn, spec)
        record.record(f"{conn.host}:{conn.port}", spec.name, spec_hash(spec))


def register_system_catalogs(
    conn: TrinoConnection, url: URL, record: "CatalogRecord", timeout: float | None = None
) -> None:
    """Bring the coordinator's Provisa-owned catalogs in line with the runtime values. Boot-time;
    blocking, and each wait bounded by ``timeout`` (engine.ready_timeout when not given)."""
    from provisa.core.catalog import wait_until_ready

    wait = _boot_wait() if timeout is None else timeout
    wait_until_ready(conn, wait)  # a coordinator that just restarted races app boot
    ensure_iceberg_catalog_tables(url, wait)
    with one_registrar(url, wait):
        _bring_in_line(conn, url, record)


def unqualified_admin_references(sql: str) -> list[str]:
    """The tables ``sql`` reads through ``provisa_admin`` without naming their schema.

    The catalog has no default schema (``control_plane_spec``): ``provisa_admin.orders`` names no
    table anywhere, and before it had none it named whichever org's or environment's schema the
    catalog was last created for. Every statement built for the catalog names
    ``provisa_admin.<schema>.<table>``; the tests of each place that builds one hold it to this."""
    import sqlglot
    from sqlglot import exp

    return [
        f"{table.db}.{table.name}"
        for table in sqlglot.parse_one(sql, dialect="trino").find_all(exp.Table)
        # Two parts whose first is the catalog's name: ``<catalog>.<table>``, no schema between.
        if not table.catalog and table.db.lower() == PROVISA_ADMIN_CATALOG
    ]


def _live_catalogs(conn: TrinoConnection) -> set[str]:
    cur = conn.cursor()
    cur.execute("SHOW CATALOGS")
    return {row[0] for row in cur.fetchall()}


def ensure_system_catalogs(conn: TrinoConnection, url: URL, record: "CatalogRecord") -> None:
    """Bring this coordinator's system catalogs in line without disturbing the ones already serving.

    REQ-1429: ``register_catalog`` refreshes by dropping first, because Trino cannot read a
    catalog's properties back, and the drop races the create. A per-org rebuild that re-registered
    the deployment's catalogs dropped ones every other org was querying: switching an org's engine
    did exactly that on the SaaS node, where the rebuild dropped ``otel``, its own CREATE lost the
    race and failed CATALOG_NOT_FOUND, and the shared coordinator was left with no ``otel`` at all.

    No system catalog is the asking org's: each is created once and re-created only when its spec
    changed (``_bring_in_line``).
    """
    from provisa.core.catalog import wait_until_ready

    wait_until_ready(conn)
    ensure_iceberg_catalog_tables(url)
    with one_registrar(url):
        _bring_in_line(conn, url, record)
