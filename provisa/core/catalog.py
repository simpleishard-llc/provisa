# Copyright (c) 2026 Kenneth Stott
# Canary: a1f2052b-6d0c-4f11-ac0a-a427d9968419
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Trino dynamic catalog management via SQL CREATE/DROP CATALOG."""

# Requirements: REQ-012, REQ-017, REQ-250, REQ-251

import logging
import re
import time
from collections.abc import Callable

from provisa.core.models import Source
from provisa.compiler.sql_literals import sql_literal
from provisa.federation.trino_types import (
    TrinoConnection,
    TrinoConnectionError,
    TrinoError,
    TrinoQueryError,
)

log = logging.getLogger(__name__)

# A coordinator that (re)started reports SERVER_STARTING_UP until it finishes
# initializing. Catalog registration runs on every app boot and must work
# "regardless of Trino start order" (see create_kafka_catalog), so it waits for
# the coordinator to become query-ready rather than failing boot.
_STARTING_UP = "SERVER_STARTING_UP"


class TrinoCatalogNotCreated(RuntimeError):
    """A source whose type Trino reaches over JDBC, but whose JDBC URL Provisa cannot build."""

    def __init__(self, source_id: str, source_type: str, connector: str) -> None:
        super().__init__(
            f"No Trino catalog was created for source {source_id!r}: its type {source_type!r} "
            f"is read through Trino's {connector!r} connector, but Source.jdbc_url() builds no "
            f"JDBC URL for {source_type!r}."
        )
        self.source_id = source_id
        self.source_type = source_type


def drop_refused(catalog: str, exc: TrinoQueryError) -> RuntimeError:
    """Why Trino would not drop ``catalog``, for the operator who has to fix it.

    Two different deployments refuse a DROP CATALOG. A coordinator on the static catalog store
    refuses every one — Provisa registers its catalogs at runtime, so it needs
    ``catalog.management=dynamic``. A dynamic store refuses only a catalog loaded from a file in its
    catalog directory, which shadows the runtime definition until the file is removed."""
    if "static catalog store" in str(exc):
        return RuntimeError(
            f"Trino catalog {catalog!r} cannot be dropped ({exc}) — this coordinator runs the static "
            "catalog store, and Provisa registers its catalogs at runtime. Set "
            "catalog.management=dynamic in the coordinator's and workers' config.properties."
        )
    return RuntimeError(
        f"Trino catalog {catalog!r} cannot be dropped ({exc}) — it is loaded from a static "
        f"/etc/trino/catalog/{catalog}.properties file, which shadows the runtime definition. "
        "Remove that file from the mounted catalog directory."
    )


def _ready_timeout_secs() -> float:
    from provisa.core import settings_registry  # REQ-1913: the operator setting

    return settings_registry.value("engine.ready_timeout")


def wait_until_ready(conn: TrinoConnection, timeout: float | None = None) -> None:
    """Block until the coordinator answers a trivial query (past SERVER_STARTING_UP).

    Raises the last error if the coordinator is still initializing at the deadline —
    a genuinely down engine must surface, not be swallowed.
    """
    # A caller that names no timeout waits the operator setting `engine.ready_timeout`.
    deadline = time.monotonic() + (timeout if timeout is not None else _ready_timeout_secs())
    while True:
        try:
            cur = conn.cursor()
            cur.execute("SELECT 1")
            cur.fetchone()
            return
        except TrinoQueryError as e:
            if e.error_name != _STARTING_UP or time.monotonic() >= deadline:
                raise
            time.sleep(2)
        except TrinoConnectionError:
            # A coordinator restarting/under load drops the socket ("connection
            # reset/refused") — the same "not ready yet" signal as SERVER_STARTING_UP,
            # not a permanent failure. Keep waiting until the deadline; a genuinely
            # unreachable engine still surfaces when the deadline passes.
            if time.monotonic() >= deadline:
                raise
            time.sleep(2)


_VALID_IDENTIFIER = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


def _validate_identifier(name: str) -> str:
    if not _VALID_IDENTIFIER.match(name):
        raise ValueError(f"Invalid Trino identifier: {name!r}")
    return name


def _escape_sql_string(value: str) -> str:
    """A Trino SQL string literal body (quote-doubled; Trino has no backslash escape)."""
    return sql_literal(value, "trino")[1:-1]


def _to_catalog_name(source_id: str) -> str:
    return _validate_identifier(source_id.replace("-", "_"))


def _build_catalog_properties(source: Source, resolved_password: str) -> dict[str, str]:
    # REQ-250, REQ-251, REQ-842. Trino connector catalog properties for a source,
    # derived from the source type's Trino Connector class (single source of truth).
    # A type with no Trino connector returns {} (not reachable by Trino). Exercised
    # by the splunk/sharepoint/file-lake connector unit tests to assert the props a
    # source produces; ``resolved_password`` is unused (the connector resolves
    # secrets itself) but kept for call-site compatibility.
    del resolved_password
    from provisa.federation.trino_connectors import TRINO_CONNECTORS

    connector = TRINO_CONNECTORS.get(source.type.value)
    return connector.details(source) if connector is not None else {}


def create_catalog(
    conn: TrinoConnection,
    source: Source,
    resolved_password: str,
    catalog_name: str | None = None,
    standing: Callable[[str], bool] | None = None,
) -> str | None:  # REQ-012, REQ-250, REQ-251, REQ-1266, REQ-1914
    """Drop and recreate the Trino dynamic catalog for a registered source.

    ``catalog_name`` (REQ-1266) is the org-prefixed physical catalog name; when omitted
    the bare per-source name is used (default-org / single-org behavior).

    REQ-1354: this used to skip when the catalog already existed, which pinned a catalog to
    whatever credentials and connection properties it was first created with. Trino exposes no
    way to read a live catalog's properties back and ``CREATE CATALOG IF NOT EXISTS`` no-ops
    against an existing one, so refreshing means dropping first — the same reasoning as
    ``trino_system_catalogs.register_catalog``. Rotating the source password left every source
    catalog authenticating with the dead credential until the catalog was dropped by hand.
    Registration runs at config load and on admin source registration, never per query.

    REQ-1914: returns the ``CREATE CATALOG`` statement the catalog is made by; None for a source
    that has no catalog of its own. ``standing``: asked with that statement, whether the catalog
    the coordinator holds was made by it, which is then left standing.
    """
    catalog_name = catalog_name or _to_catalog_name(source.id)

    # REQ-842: the Trino Connector class is the source of truth for reach + catalog. A type with no
    # Trino connector is not reachable by Trino — no catalog (never a parallel type→name map).
    from provisa.federation.trino_connectors import TRINO_CONNECTORS

    stype = source.type.value
    trino_connector = TRINO_CONNECTORS.get(stype)
    if trino_connector is None:
        log.warning("No Trino connector for source type %r — skipping catalog creation", stype)
        return None
    from provisa.federation.connector_base import LIVE_IN_PLACE

    if trino_connector.mechanism not in LIVE_IN_PLACE:
        # REQ-1912: a source Trino cannot read in place is read from its replica, addressed in the
        # store's replicas schema. It has no catalog of its own: there is nothing live to attach.
        return None
    connector = _validate_identifier(trino_connector.trino_connector)
    props = trino_connector.catalog_details(source, catalog_name)
    client_file_wait = 0.0

    if not props:
        from provisa.federation.trino_connectors import _TrinoJdbcConnector

        if isinstance(trino_connector, _TrinoJdbcConnector):
            # A JDBC type is built from the source's own host and port, so empty props mean
            # Source.jdbc_url() has no URL for the type. Returning here left the planner addressing
            # a catalog that was never made ("Catalog 'x' not found"), with nothing saying why.
            raise TrinoCatalogNotCreated(source.id, stype, trino_connector.trino_connector)
        # A reachable type with no Source-row props (e.g. kafka, registered via create_kafka_catalog).
        return None

    # REQ-250/251: write table-description files the connector reads before the
    # catalog is created (redis).
    from provisa.core.trino_catalog_files import (
        is_mapping_dsl_source,
        with_catalog_dirs,
        write_table_definitions,
    )

    if stype == "redis":
        from provisa.core.engine_shard import bound_org_shard

        shard = bound_org_shard()
        if shard is not None:
            # REQ-2073: refused when saved (repositories.source.refuse_on_engine_shard), so only a
            # source stored before that rule reaches here. It gets no catalog and is named at ERROR
            # rather than raised: this runs in the boot, which one source must not stop.
            log.error(
                "Redis source %r cannot be read by engine shard %s, which cannot be given its "
                "table-description directory: no catalog is created for it",
                source.id,
                shard,
            )
            return None

    if stype == "kafka":
        props, client_file_wait = _with_kafka_client(source, props, catalog_name)

    if is_mapping_dsl_source(source):
        write_table_definitions(source, resolved_password, catalog_name)
        props = with_catalog_dirs(source, props, catalog_name)

    props_sql = ", ".join(f"\"{k}\" = '{_escape_sql_string(v)}'" for k, v in props.items())
    statement = f"CREATE CATALOG {catalog_name} USING {connector} WITH ({props_sql})"
    if standing is not None and standing(statement):
        return statement

    # Failed source registration must not continue silently — propagate.
    cur = conn.cursor()
    try:
        cur.execute(f"DROP CATALOG IF EXISTS {catalog_name}")
        cur.fetchall()
    except TrinoQueryError as exc:
        raise drop_refused(catalog_name, exc) from exc

    _create_waiting_for_client_file(conn, statement, client_file_wait)

    # REQ-1730: delta_lake/iceberg's shared metastore starts out empty — post_create is where
    # TrinoIcebergConnector/TrinoDeltaLakeConnector register the source's one table into it.
    # Every other connector's default no-op keeps this a behavior change for exactly those two.
    trino_connector.post_create(conn, source, catalog_name)
    return statement


def create_kafka_catalog(
    conn: TrinoConnection, kafka_source: dict, catalog: str, client_file_wait: float = 0
) -> None:  # REQ-147, REQ-1992, REQ-2073
    """Register a ``kafka_sources[]`` entry as a Trino dynamic catalog.

    Kafka is the one source type whose connector props are not built from a
    Source row (no host/JDBC url), so it never went through ``create_catalog``'s
    dynamic ``CREATE CATALOG`` path — it only wrote a static ``.properties`` file,
    which a ``catalog.management=dynamic`` Trino that started before the app never
    loads. Register it dynamically here (idempotent) so kafka sources work
    regardless of Trino start order, like every other source.
    """
    from provisa.core.trino_catalog_files import kafka_catalog_props

    # REQ-1992: the org-qualified catalog its tables are read under, never the bare source id.
    catalog_name = _validate_identifier(catalog)
    wait_until_ready(conn)  # a coordinator that just restarted races app boot
    if catalog_exists(conn, catalog_name):
        return
    props = kafka_catalog_props(kafka_source, catalog_name)
    if not props.get("kafka.nodes"):
        return
    props_sql = ", ".join(f"\"{k}\" = '{_escape_sql_string(v)}'" for k, v in props.items())
    sql = f"CREATE CATALOG IF NOT EXISTS {catalog_name} USING kafka WITH ({props_sql})"
    _create_waiting_for_client_file(conn, sql, client_file_wait)


def _with_kafka_client(
    source: "Source", props: dict[str, str], catalog: str
) -> tuple[dict[str, str], float]:  # REQ-147, REQ-2073
    """``props`` of a Kafka source's catalog, naming its client properties where it has any (a
    secured cluster), and how long the catalog may wait for them to arrive. Trino's connector reads
    TLS and SASL settings only from that file, so it is put where the engine reads it first."""
    from provisa.core.engine_shard import bound_org_shard
    from provisa.core.trino_catalog_files import (
        KAFKA_CLIENT_PROPERTY,
        kafka_client_path,
        kafka_client_resource,
        write_kafka_client_file,
    )
    from provisa.kafka.security import KafkaSecurity

    client_props = KafkaSecurity.of_source(source).client_properties()
    if client_props is None:
        return props, 0.0
    named = {**props, KAFKA_CLIENT_PROPERTY: kafka_client_resource(catalog)}
    shard = bound_org_shard()
    if shard is None:
        write_kafka_client_file(kafka_client_path(catalog), client_props)
        return named, 0.0
    from provisa.federation.k8s_provisioner import put_kafka_client_on_shard

    return named, put_kafka_client_on_shard(shard, catalog, client_props)


def _create_waiting_for_client_file(
    conn: TrinoConnection, sql: str, client_file_wait: float
) -> None:  # REQ-2073
    """Run a ``CREATE CATALOG``. On an engine shard the client properties arrive through a Secret
    volume, which the kubelet syncs into the running pod some seconds after it is written; until
    then Trino refuses the catalog for naming a file that does not exist. That one refusal is
    waited out for ``client_file_wait`` seconds, and raised past it."""
    from provisa.core.trino_catalog_files import KAFKA_CLIENT_PROPERTY

    deadline = time.monotonic() + client_file_wait
    while True:
        try:
            cur = conn.cursor()
            cur.execute(sql)
            cur.fetchall()
            return
        except TrinoQueryError as exc:
            if KAFKA_CLIENT_PROPERTY not in str(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(2)


def analyze_capable_catalogs(conn: TrinoConnection) -> set[str]:  # REQ-636
    """Catalogs on this coordinator whose connector implements ANALYZE.

    ``system.metadata.analyze_properties`` carries one row per (catalog, analyze property);
    a connector that does not implement statistics collection contributes none. Asking the
    coordinator is the only way to know — Trino answers a connector that cannot collect stats
    with NOT_SUPPORTED at execution time, which is what every SQLite/JDBC/adapter-backed
    catalog did on every config load.
    """
    cur = conn.cursor()
    cur.execute("SELECT DISTINCT catalog_name FROM system.metadata.analyze_properties")
    return {row[0] for row in cur.fetchall()}


def analyze_source_tables(  # REQ-636, REQ-1266
    conn: TrinoConnection,
    source: "Source",
    tables: list,
    catalog_name: str | None = None,
) -> None:
    """Run ANALYZE on each registered table for a source.

    Errors are logged and swallowed — connector may not support ANALYZE,
    and registration must not fail because of it.

    ``catalog_name`` (REQ-1266): org-prefixed physical catalog; bare name when omitted.
    """
    catalog_name = catalog_name or _to_catalog_name(source.id)
    if catalog_name not in analyze_capable_catalogs(conn):
        log.debug("ANALYZE %s skipped: connector collects no statistics", catalog_name)
        return
    from provisa.core.parameters import not_read_reason, parameter_facts, required_of

    cur = conn.cursor()
    for tbl in tables:
        if tbl.source_id != source.id:
            continue
        # REQ-1986: ANALYZE reads the table whole; a table whose metadata states required
        # parameters gives no such read, so it is left out from its metadata, never tried.
        required = required_of(parameter_facts(tbl.columns))
        if required:
            log.debug("ANALYZE %s skipped: it %s", tbl.table_name, not_read_reason(required))
            continue
        schema = _validate_identifier(tbl.schema_name)
        table = _validate_identifier(tbl.table_name)
        sql = f"ANALYZE {catalog_name}.{schema}.{table}"
        try:
            cur.execute(sql)
            cur.fetchall()
            log.info("ANALYZE %s.%s.%s ok", catalog_name, schema, table)
        except TrinoError as e:
            # Best-effort: the connector may not support ANALYZE, or the table may
            # be transiently unavailable. Any Trino-side error is non-fatal here.
            log.debug("ANALYZE %s.%s.%s skipped: %s", catalog_name, schema, table, e)


def drop_catalog(
    conn: TrinoConnection, source_id: str, catalog_name: str | None = None
) -> None:  # REQ-012, REQ-1266
    """Drop a Trino dynamic catalog. ``catalog_name`` (REQ-1266): org-prefixed physical
    catalog; bare name when omitted."""
    catalog_name = catalog_name or _to_catalog_name(source_id)
    sql = f"DROP CATALOG IF EXISTS {catalog_name}"
    cur = conn.cursor()
    cur.execute(sql)
    cur.fetchall()


def has_catalog(conn: TrinoConnection, catalog_name: str) -> bool:  # REQ-1914
    """Whether the coordinator holds the catalog ``catalog_name``."""
    cur = conn.cursor()
    cur.execute("SHOW CATALOGS")
    return catalog_name in {row[0] for row in cur.fetchall()}


def catalog_exists(conn: TrinoConnection, source_id: str) -> bool:  # REQ-636
    """Check if a Trino catalog exists."""
    catalog_name = _to_catalog_name(source_id)
    cur = conn.cursor()
    cur.execute("SHOW CATALOGS")
    catalogs = [row[0] for row in cur.fetchall()]
    return catalog_name in catalogs
