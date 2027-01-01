# Copyright (c) 2026 Kenneth Stott
# Canary: 0f7d220b-476b-47c5-ad8a-b649b3d4d25f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Connector pgwire replica strategy (REQ-954/955/956).

files / sharepoint / splunk sources are reached by NO federation engine's own connectors. To
materialize them, Provisa lands a replica through the connector's BUNDLED Calcite pgwire server:

1. RESOLVE + CACHE the bundle via the runtime_deps system — pgwire-file / -sharepoint / -splunk from
   the pinned simpleishard-llc/calcite release, fetched on demand (REQ-956).
2. CONFIGURE the server: write ``model/model.json`` into the bundle from the Source config — the
   source-specific creds/paths per connector (REQ-955).
3. LIFECYCLE: start the server on a UNIQUE ``--port`` / ``--calcite-child`` pair (default 5433 /
   127.0.0.1:5533), health-check it, and stop it on demand (REQ-955).
4. LAND: connect to it as a generic PostgreSQL endpoint and SELECT from the connector schema to land
   rows into the materialize store (REQ-954).

Every failure is LOUD: an unknown/creds-missing source, a port collision, or a missing bundle raises
— never a silent fallback, a partial config, or an empty snapshot.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import logging
import os
import signal
import socket
import threading
import subprocess  # noqa: S404 - launches the pinned first-party pgwire bundle launcher
import time
from dataclasses import dataclass
from pathlib import Path, PurePath
from collections.abc import AsyncIterator, Collection, Hashable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Callable

import sqlglot.expressions as exp

from provisa.core import request_deadline
from provisa.core.held_sizes import held
from provisa.core.secrets import resolve_secret_fields, resolve_secrets
from provisa.core.source_type_descriptor import types_with
from provisa.federation.cloudops import cloudops_server_environment, cloudops_settings
from provisa.federation.connector_config import MissingConnectorConfig
from provisa.federation.pgwire_endpoint import sign_in_password
from provisa.federation.salesforce import salesforce_login_url
from provisa.federation.jira import jira_settings
from provisa.federation.servicenow import servicenow_settings
from provisa.runtime_deps import BundleResolver, BundleSpec, bundle_spec_for

if TYPE_CHECKING:
    from provisa.file_source.adapter_state import AdapterState
    from provisa.file_source.files_glob import FilesAsRead

_log = logging.getLogger(__name__)

# A pgwire-replica source type (its descriptor's ``pgwire_replica``, REQ-2251) has a bundled Calcite
# pgwire server and is landed through this module when no engine connector reaches it.
# Types whose bundle is a complete install — its own model of SEVERAL schemas (AskAmerica: sec,
# econ, ...) and the catalog prebuilt for exactly that model beside it. Such a server is the
# installed bundle started by its own launcher AS IT IS: nothing of it is copied, linked or
# rewritten, since the adapter finds its prebuilt catalog by the model file's bytes and builds
# it afresh (minutes) for any other model. One source of such a type runs from the one install.
# Every other type's model is written from the source into a state directory of its own and has
# ONE schema, named after the source id.
BUNDLE_MODEL_TYPES = frozenset({"govdata"})

#: Where a source's server listens, and the name an engine in a container reaches it by. Both
#: are the deployment's to say (its environment), since they describe its network: unset, a
#: server listens on loopback and an engine on the same host reaches it there. A server checks
#: no credentials, so it is bound beyond loopback only to an address the engine alone reaches —
#: the container bridge's — never to every interface by default.
BIND_HOST_ENV = "PROVISA_PGWIRE_BIND_HOST"
ENGINE_HOST_ENV = "PROVISA_PGWIRE_ENGINE_HOST"


def bind_host() -> str | None:
    """The address the deployment has its pgwire servers listen on, or None for the launcher's
    own (loopback)."""
    return os.environ.get(BIND_HOST_ENV) or None


def engine_visible_host(ports: "PortPair") -> str:
    """The host an engine that is not on this host's loopback (Trino in a container) reaches
    the server by: the deployment's ``PROVISA_PGWIRE_ENGINE_HOST``, else the host the server
    listens on."""
    return os.environ.get(ENGINE_HOST_ENV) or ports.pgwire_host


# Default ports (REQ-955): the pgwire endpoint (--port) and the Calcite child JVM (--calcite-child).
# Each source gets a UNIQUE pair allocated up from these bases so servers never collide.
PGWIRE_DEFAULT_PORT = 5433
CALCITE_CHILD_DEFAULT_HOST = "127.0.0.1"
CALCITE_CHILD_DEFAULT_PORT = 5533
_PORT_SCAN_LIMIT = 512  # how far up from a base to probe before giving up (fail loud)
#: The ports a deployment gives its sources' servers (pgwire and Calcite child alike), comma
#: separated, in place of the scan up from the default bases: the deployment's to say, as the
#: bind host is. A test instance names ports leased for it, so it never binds one another
#: instance on the machine uses (tests/conftest.py); a sandbox tier's child is given its own block
#: by its supervisor (provisa/sandbox_supervisor.py, REQ-2006), so two children starting at once
#: never pick the same port. Every server of the process draws from the one list
#: (:func:`process_ports`).
PORTS_ENV = "PROVISA_PGWIRE_PORTS"
SERVER_STOP_SECONDS = 30  # SIGTERM grace before the group is killed
SERVER_READY_SECONDS = (
    90  # a bundled JVM + Calcite schema boot; the probe measured ~10s on a laptop
)
# Upper bound on one replica SELECT against the pgwire server. Without it a wedged Calcite server
# blocks the caller forever (asyncpg's command timeout defaults to none). A request's own budget
# (REQ-1882 request deadline), when one is bound, tightens it.
LAND_FETCH_SECONDS = 600


def _fetch_timeout() -> float:
    budget = request_deadline.remaining()
    return LAND_FETCH_SECONDS if budget is None else min(LAND_FETCH_SECONDS, budget)


# The Calcite schema factory per connector — the ``model.json`` ``factory`` for the bundle's adapter.
_SCHEMA_FACTORY: dict[str, str] = {
    "files": "org.apache.calcite.adapter.file.FileSchemaFactory",
    "sharepoint": "org.apache.calcite.adapter.sharepoint.SharePointListSchemaFactory",
    "splunk": "org.apache.calcite.adapter.splunk.SplunkSchemaFactory",
    "salesforce": "org.apache.calcite.adapter.salesforce.SalesforceSchemaFactory",
    "servicenow": "org.apache.calcite.adapter.servicenow.ServiceNowSchemaFactory",
    "jira": "org.apache.calcite.adapter.jira.JiraSchemaFactory",  # REQ-2069
    "cloudops": "org.apache.calcite.adapter.ops.CloudOpsSchemaFactory",
}


class PortAllocationError(Exception):  # REQ-955
    """No free port was found scanning up from a base — a port-isolation failure, raised loud."""


class ServerNotServing(Exception):  # REQ-955
    """A source's pgwire server is not accepting connections: it is still starting, did not
    start in time, or exited. The source's tables cannot be read through it now; nothing else
    is affected."""


class ServerLifecycleError(ServerNotServing):  # REQ-955
    """An invalid pgwire server lifecycle transition (start-when-running, health-before-start)."""


class ServerExited(ServerNotServing):  # REQ-955
    """The pgwire server's process ended before it could be read: before it accepted connections
    (its start failed), or after while its first catalog query went unanswered
    (``preparing_catalog``). Not "still starting" — nothing is booting any more — so a discovery
    call reports it, with the exit code and the end of the server's own log, instead of asking to
    be polled again."""

    def __init__(
        self, source_id: str, code: int, log_tail: str, *, preparing_catalog: bool = False
    ) -> None:
        when = (
            "while its first catalog query went unanswered"
            if preparing_catalog
            else "before it accepted connections"
        )
        super().__init__(
            f"the connector server for {source_id!r} exited with code {code} {when}; "
            f"its log ends:\n{log_tail}"
        )
        self.source_id = source_id
        self.code = code


#: How much of a failed server's log its error carries.
_LOG_TAIL_LINES = 20


class InstalledBundleInUse(ServerNotServing):
    """A second source of a type that runs from its one installed bundle (AskAmerica). One
    source of the type is served per instance; the other is refused naming the one that holds
    the bundle."""

    def __init__(self, source_id: str, source_type: str, held_by: str) -> None:
        super().__init__(
            f"{source_type} source {source_id!r} cannot be started: source {held_by!r} already "
            f"runs the one installed {source_type} server of this instance"
        )
        self.source_id = source_id
        self.held_by = held_by


class ServerCatalogFailed(ServerNotServing):
    """The server accepted connections but could not prepare its catalog — the first catalog
    query, which an engine's attach depends on, failed. Not asked again until the server is
    restarted (its source saved again)."""

    def __init__(self, source_id: str, error: BaseException) -> None:
        super().__init__(
            f"the connector server for {source_id!r} could not prepare its catalog: "
            f"{type(error).__name__}: {error}"
        )
        self.source_id = source_id


#: How long a read on a request that was refused the server (another read held it) keeps every
#: background read from being sent: longer than the Register Table form takes to ask again
#: (``STILL_STARTING_POLL_MS``, 3 s, and a request's round trip), so the form's next ask finds the
#: server free. Bounded, so a request that is not asked again holds off the index no longer.
REQUEST_READ_PRIORITY_SECONDS = 15.0

#: A discovery read made off any request -- the catalog index's walk of a saved source, the
#: search's column fill -- rather than for a caller waiting on it (the Register Table lists).
_BACKGROUND_DISCOVERY: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "pgwire_background_discovery", default=False
)


@contextmanager
def background_discovery() -> Iterator[None]:
    """The discovery reads made in this block are background reads: they go after a read on a
    request that is waiting for the same server (``ConnectorReplica.discovery_read``)."""
    token = _BACKGROUND_DISCOVERY.set(True)
    try:
        yield
    finally:
        _BACKGROUND_DISCOVERY.reset(token)


def in_background_discovery() -> bool:
    """Whether a discovery read made here is a background read (:func:`background_discovery`)."""
    return _BACKGROUND_DISCOVERY.get()


#: How soon an unanswered first catalog query is sent again, while its caller still waits.
_CATALOG_RESEND_SECONDS = 1.0


class SourceStillStartingError(ServerNotServing):  # REQ-1824
    """A files/sharepoint/splunk source's bundled Calcite server hasn't finished starting yet —
    raised by a DISCOVERY call (schema/table/column introspection) that chose not to wait the full
    SERVER_READY_SECONDS a real query needs. Not a failure: the message is machine-parseable (a
    fixed ``STARTING:`` prefix) so the frontend can recognize it and poll again shortly instead of
    surfacing it as a hard error."""

    def __init__(
        self,
        source_id: str,
        *,
        preparing_catalog: bool = False,
        answering_read: bool = False,
        catalog_not_requested: bool = False,
    ) -> None:
        # Four states, told apart for whoever is waiting: the server has not opened its port
        # yet, it is listening and preparing its catalog (``ConnectorReplica.await_catalog``), it
        # is listening and answering another discovery read (``ConnectorReplica.discovery_read``),
        # or it is listening and nothing has asked for its catalog, so none is being prepared
        # (``ConnectorReplica.use_catalog``). Waiting alone does not end that last one, so it is
        # not told to try again.
        retry = " — try again shortly."
        if catalog_not_requested:
            doing = (
                "is listening, and its tables can be registered now; its catalog has not been "
                "requested, so none is being prepared. Registering its first table or running "
                "a statement on it requests the catalog."
            )
            retry = ""
        elif preparing_catalog:
            doing = (
                "is listening, and its tables can be registered now; a query on them waits until "
                "the engine can attach it, while the connector answers the engine's first catalog "
                "query by reading the columns of every table it serves"
            )
        elif answering_read:
            doing = "is listening, and is answering another read of the tables it serves"
        else:
            doing = "is still starting up"
        super().__init__(f"STARTING: {source_id!r}'s connector {doing}{retry}")
        self.source_id = source_id
        self.preparing_catalog = preparing_catalog
        self.answering_read = answering_read
        self.catalog_not_requested = catalog_not_requested


class ServerRetired(ServerNotServing):  # REQ-1824
    """A replica taken out of the registry (its source deleted or edited, its org's servers or
    every server stopped) is asked for a server: none is started, and one whose start was in
    flight when it was retired is stopped as it comes up rather than left running unowned."""

    def __init__(self, source_id: str) -> None:
        super().__init__(f"{source_id!r}'s connector server was stopped; it is not started again")
        self.source_id = source_id


class SourceBeingDeleted(ServerNotServing):  # REQ-1824
    """A server is asked for a source whose deletion is under way: none is started for it."""

    def __init__(self, source_id: str) -> None:
        super().__init__(f"{source_id!r} is being deleted; its connector server is not started")
        self.source_id = source_id


def _source_type(source: Any) -> str:
    stype = source.type
    return stype.value if hasattr(stype, "value") else str(stype)


def _rs(value: str | None, *, credential: bool = False) -> str:
    """Resolve a secret reference (``${env:...}``) to its value; ``None`` → empty string.
    ``credential``: as ``resolve_secrets``'s."""
    return resolve_secrets(value, credential=credential) if value else ""


def schema_name(source: Any) -> str:
    """The Calcite schema the bundle exposes the source's tables under — the sql-normalized id."""
    return source.id.replace("-", "_")


def serves_table_schemas(source: Any) -> bool:
    """Whether the source's server exposes each table under the table's OWN schema (a bundle
    model of several schemas, ``BUNDLE_MODEL_TYPES``) rather than under :func:`schema_name`."""
    return _source_type(source) in BUNDLE_MODEL_TYPES


def remote_schema(source: Any, table_schema: str | None) -> str:
    """The schema of the source's server a table is read from: the table's own schema where the
    server serves several (:func:`serves_table_schemas`), else the one :func:`schema_name`. A
    table of a several-schema source that names no schema is a caller error, never a guess."""
    if not serves_table_schemas(source):
        return schema_name(source)
    if not table_schema:
        raise MissingConnectorConfig(
            f"{_source_type(source)} source {source.id!r}: a table of it is read from its own "
            "schema, and none was given"
        )
    return table_schema


# -- model.json operand builders (REQ-955) -------------------------------------


def _files_operand(source: Any) -> dict:
    """files → ``directory`` (local crawl) OR ``storageType`` + ``storageConfig`` (S3, AWS env vars).
    executionEngine defaults to DUCKDB — verified live: PARQUET (the prior default) silently
    discovered zero tables for a plain csv directory (demo/files/northwind), and TrinoFilesConnector
    already avoids PARQUET for the same reason its own comment gives (Hadoop's
    UserGroupInformation.getCurrentUser() throws under JDK 25's removed Security Manager). DUCKDB
    also reproduces LINQ4J's camelCase-header → snake_case-column convention Provisa's column
    naming relies on elsewhere (customerID -> customer_id), which PARQUET does not."""
    mapping = resolve_secret_fields(source.mapping or {})
    # recursive=True unconditionally, matching TrinoFilesConnector.details() (trino_connectors.py)
    # exactly — REQ-1730 engine parity: a files source registered once must answer the same query
    # under either engine. Without this, DuckDB's ATTACH silently stopped at the top level of the
    # directory (Calcite's FileSchemaFactory default is non-recursive), so a source with files
    # nested even one subdirectory deep listed fewer tables here than the same source on Trino.
    operand: dict = {
        "executionEngine": mapping.get("execution_engine", "DUCKDB"),
        "recursive": True,
    }
    # REQ-1785: Calcite's own periodic-refresh machinery (FileSchema.startPeriodicRefresh(),
    # RefreshInterval.parse()) -- a duration string like "5 minutes"/"30 seconds". Opt-in via
    # mapping.refresh_interval since most files sources are static; omitted entirely (not a
    # default like executionEngine/recursive above) so FileSchema's own null-check
    # (`if (refreshInterval != null)`) skips the background thread unless a source asks for it.
    refresh_interval = mapping.get("refresh_interval")
    if refresh_interval:
        operand["refreshInterval"] = refresh_interval
    # REQ-1960: a declared crawl lands web pages' tables and data files in the directory before
    # the adapter looks for files. A crawl writes to a local directory, which the adapter
    # refuses otherwise by name.
    from provisa.file_source.crawl import crawl_operand

    crawl = crawl_operand(source.id, mapping)
    if crawl is not None:
        operand["crawl"] = crawl
    # How the adapter's Excel reader finds the tables of the source's workbooks, where its
    # mapping says (mapping.excel_hints).
    from provisa.file_source.excel_hints import excel_hints_operand

    excel_hints = excel_hints_operand(source.id, mapping)
    if excel_hints is not None:
        operand["excelHints"] = excel_hints
    storage_type = mapping.get("storage_type")
    if storage_type:
        operand["storageType"] = storage_type
        operand["storageConfig"] = mapping.get("storage_config", {})
        return operand
    raw_path = _rs(source.path)
    if not raw_path:
        raise MissingConnectorConfig(
            f"files source {source.id!r}: requires 'path' (directory) or mapping.storage_type (S3)"
        )
    # Calcite's FileSchemaFactory ``directory`` operand is a plain directory, not a glob — verified
    # live: a wildcard in it makes Calcite look for a subdirectory literally named so. A source
    # whose path is a glob is therefore given as the directory before the glob plus the adapter's
    # ``glob`` operand, matched against each file's path relative to that directory (REQ-788: the
    # source's glob decides its files, so its tables are only the files the glob matches).
    from provisa.file_source.files_glob import adapter_glob, split_source_path

    directory, source_glob = split_source_path(raw_path)
    found_by = adapter_glob(raw_path)
    if found_by is not None:
        operand["glob"] = found_by
    if crawl is not None and found_by != source_glob:
        # The pages a crawl lands are not there yet to be named beside a link that leads out.
        from provisa.file_source.crawl import InvalidCrawl

        raise InvalidCrawl(
            f"files source {source.id!r}: a crawl's folder holds a link that leads out of it"
        )
    # REQ-2280: a onedrive:// or gdrive:// directory is read live by the adapter's drive storage
    # provider, signed in with the source's own credentials; its directory is within the drive.
    from provisa.file_source.drive_operand import drive_adapter_operand

    drive = drive_adapter_operand(source, directory)
    if drive is not None:
        operand.update(drive)
        resolved_dir = drive["directory"]
    else:
        # Also verified live: a relative directory resolves against the bundled Calcite child
        # JVM's OWN cwd (its bundle cache directory), not this process's — an unqualified
        # "demo/files/northwind" found nothing even with the glob already stripped. Absolute-ize
        # against this process's cwd, which is where a source's ``path`` is meant to be
        # interpreted from everywhere else in Provisa.
        resolved_dir = str(Path(directory).resolve())
        operand["directory"] = resolved_dir
    # REQ-788: each file_glob table of this source is a glob-url table of the file adapter, which
    # merges the matched files into one logical table (identical column sets, refused by name
    # otherwise; the optional source-file column). The glob is relative to the source directory.
    glob_tables = getattr(source, "file_glob_tables", None) or []
    tables = []
    for spec in glob_tables:
        # REQ-788: a table's glob reaches only files inside the source's path that the source's
        # own glob matches; any other is refused by name (FileOutsideSourceGlob) before the
        # adapter reads it.
        from provisa.file_source.files_glob import (
            FileOutsideSourceGlob,
            inside_pattern,
            one_file_url,
        )

        try:
            _require_inside(source, raw_path, spec["name"], spec["file_glob"])
            # A source of one file is given to the adapter as that file, where its path leads:
            # the pattern would reach the files beside it, one that arrives later among them.
            alone = (
                one_file_url(resolved_dir, spec["file_glob"])
                if drive is None and source_glob is None and Path(resolved_dir).is_file()
                else None
            )
        except FileOutsideSourceGlob as refused:
            # The source's other tables are served; this one is refused by the same check where
            # it is attached or landed (_require_served_inside).
            _log.error("table %r of source %r is not served: %s", spec["name"], source.id, refused)
            continue
        pattern = inside_pattern(spec["file_glob"])
        if alone is not None:
            url = alone
        elif drive is not None:  # within the drive, as its directory is
            url = "/".join(p for p in (resolved_dir, pattern) if p)
        else:
            url = str(Path(resolved_dir) / pattern)
        entry = {"name": spec["name"], "url": url}
        if spec.get("source_file_column"):
            entry["sourceFileColumn"] = spec["source_file_column"]
        tables.append(entry)
    if tables:
        operand["tables"] = tables
    return operand


def _sharepoint_operand(source: Any) -> dict:
    """sharepoint → siteUrl + tenantId + clientId + (clientSecret OR cert OR device-code). Missing
    siteUrl, tenant/client, or every auth method is a config error (REQ-955).

    Certificate auth carries three hard contracts imposed by the Calcite adapter (REQ-1693):

    * ``authType`` must be emitted as ``CERTIFICATE``. ``SharePointAuthFactory.createAuth`` reads
      ``authType`` and falls back to ``CLIENT_CREDENTIALS`` when it is absent, so a cert operand
      without it dies with "CLIENT_CREDENTIALS auth requires clientId, clientSecret, and tenantId".
    * ``certificatePath`` must be ABSOLUTE. The pgwire server runs with its bundle directory as cwd,
      so a relative path resolves against the cache dir and the PFX is not found. It must also
      EXIST on this host: the server is started here, even for a source an engine in a container
      reads (writes and declared keys go through it, REQ-1946, REQ-2170).
    * ``certificatePassword`` must be PRESENT, even for a password-less PFX, where it is the empty
      string. ``createCertificateAuth`` rejects a null password and ``CertificateAuth`` calls
      ``certificatePassword.toCharArray()``. Absence of the mapping key is a config error, not an
      empty password — the operator must say which one they mean.
    """
    mapping = resolve_secret_fields(source.mapping or {})
    site_url = _rs(source.base_url) or _rs(source.host)
    if not site_url:
        raise MissingConnectorConfig(f"sharepoint source {source.id!r}: requires siteUrl")
    tenant_id = _rs(source.database)
    client_id = _rs(source.username)
    if not tenant_id or not client_id:
        raise MissingConnectorConfig(
            f"sharepoint source {source.id!r}: requires tenantId (database) and clientId (username)"
        )
    operand: dict = {"siteUrl": site_url, "tenantId": tenant_id, "clientId": client_id}
    client_secret = _rs(source.password, credential=True)
    cert_path = mapping.get("certificate_path")
    if client_secret:
        operand["clientSecret"] = client_secret
    elif cert_path:
        if not PurePath(cert_path).is_absolute():
            raise MissingConnectorConfig(
                f"sharepoint source {source.id!r}: mapping.certificate_path must be an absolute "
                f"path (the pgwire server's cwd is its bundle directory), got {cert_path!r}"
            )
        if not Path(cert_path).is_file():
            raise MissingConnectorConfig(
                f"sharepoint source {source.id!r}: mapping.certificate_path {cert_path} does "
                "not exist on this host, where its pgwire server runs; a path that resolves only "
                "inside an engine's container is not one this server can read"
            )
        cert_password = mapping.get("certificate_password")
        if not isinstance(cert_password, str):
            raise MissingConnectorConfig(
                f"sharepoint source {source.id!r}: certificate auth requires "
                f"mapping.certificate_password as a string; use an empty string for a "
                f"password-less PFX (got {type(cert_password).__name__})"
            )
        operand["authType"] = "CERTIFICATE"
        operand["certificatePath"] = cert_path
        operand["certificatePassword"] = cert_password
    elif mapping.get("use_device_code"):
        operand["authType"] = "DEVICE_CODE"
    else:
        raise MissingConnectorConfig(
            f"sharepoint source {source.id!r}: requires clientSecret, a certificate, or device-code"
        )
    return operand


def _splunk_operand(source: Any) -> dict:
    """splunk → url (or host/port/protocol) + (token OR username/password) + optional app,
    disableSslValidation (REQ-724) and datamodelFilter. A missing url/host, or no token and no
    username/password pair, is a config error (REQ-955)."""
    mapping = resolve_secret_fields(source.mapping or {})
    host = _rs(source.host)
    url = _rs(source.base_url)
    if not url and host:
        protocol = mapping.get("protocol", "https")
        port = source.port or 8089
        url = f"{protocol}://{host}:{port}"
    if not url:
        raise MissingConnectorConfig(f"splunk source {source.id!r}: requires url or host")
    operand: dict = {"url": url}
    token = _rs(source.password, credential=True) if mapping.get("use_token", True) else ""
    if token:
        operand["token"] = token
    else:
        username = _rs(source.username)
        password = _rs(source.password, credential=True)
        if not username or not password:
            raise MissingConnectorConfig(
                f"splunk source {source.id!r}: requires token or username/password"
            )
        operand["username"] = username
        operand["password"] = password
    if source.database:
        operand["app"] = source.database
    # The same two mapping keys the Trino connector carries (trino_connectors.TrinoSplunkConnector):
    # a self-signed Splunk cert (REQ-724) and a discovery filter. SplunkSchemaFactory casts
    # ``disableSslValidation`` to Boolean and ``datamodelFilter`` to String, so the operand carries
    # a real bool, never the "true" string a properties file would use.
    if mapping.get("disable_ssl_validation"):
        operand["disableSslValidation"] = True
    datamodel_filter = mapping.get("datamodel_filter")
    if datamodel_filter:
        operand["datamodelFilter"] = datamodel_filter
    return operand


SALESFORCE_AUTH_TYPES = ("CLIENT_CREDENTIALS", "USERNAME_PASSWORD", "ACCESS_TOKEN")
DESCRIBE_CACHE_DIR_NAME = "describe-cache"


def _salesforce_operand(source: Any) -> dict:
    """salesforce → loginUrl + one complete credential set (REQ-1946), chosen by
    ``mapping.auth_type``: the connected app's consumer key and secret (``CLIENT_CREDENTIALS``,
    the default the form writes); a username and password with the consumer key and secret and an
    optional security token (``USERNAME_PASSWORD``); or a pre-issued access token with its
    instance URL (``ACCESS_TOKEN``). An incomplete set is a config error naming what is missing.

    ``lowercaseAliases`` is always false: the adapter otherwise registers each sObject a second
    time under its lower-case name, and an engine that imports the whole schema would hold every
    sObject twice."""
    mapping = resolve_secret_fields(source.mapping or {})
    who = f"salesforce source {source.id!r}"
    operand: dict = {"loginUrl": salesforce_login_url(source), "lowercaseAliases": False}
    auth_type = mapping.get("auth_type", "CLIENT_CREDENTIALS")
    if auth_type not in SALESFORCE_AUTH_TYPES:
        raise MissingConnectorConfig(
            f"{who}: mapping.auth_type {auth_type!r} is not one of {SALESFORCE_AUTH_TYPES}"
        )
    if auth_type == "ACCESS_TOKEN":
        access_token = mapping.get("access_token")
        instance_url = mapping.get("instance_url")
        if not access_token:
            raise MissingConnectorConfig(f"{who}: access-token auth requires the access token")
        if not instance_url:
            raise MissingConnectorConfig(f"{who}: access-token auth requires the instance URL")
        operand["accessToken"] = access_token
        operand["instanceUrl"] = instance_url
    else:
        client_id = _rs(source.username)
        client_secret = _rs(source.password, credential=True)
        if not client_id:
            raise MissingConnectorConfig(f"{who}: requires the connected app's consumer key")
        if not client_secret:
            raise MissingConnectorConfig(f"{who}: requires the connected app's consumer secret")
        operand["clientId"] = client_id
        operand["clientSecret"] = client_secret
        if auth_type == "USERNAME_PASSWORD":
            username = mapping.get("sf_username")
            password = mapping.get("sf_password")
            if not username:
                raise MissingConnectorConfig(f"{who}: username-password auth requires the username")
            if not password:
                raise MissingConnectorConfig(f"{who}: username-password auth requires the password")
            operand["username"] = username
            operand["password"] = password
            if mapping.get("security_token"):
                operand["securityToken"] = mapping["security_token"]
    if mapping.get("api_version"):
        operand["apiVersion"] = mapping["api_version"]
    return operand


_OPERAND_BUILDERS: dict[str, Callable[[Any], dict]] = {
    "files": _files_operand,
    "sharepoint": _sharepoint_operand,
    "splunk": _splunk_operand,
    "salesforce": _salesforce_operand,
    "servicenow": servicenow_settings,  # REQ-1954
    "jira": jira_settings,  # REQ-2069
    "cloudops": cloudops_settings,
}


def build_model_json(source: Any, *, state_dir: Path | None = None) -> dict:
    """The Calcite ``model.json`` for a pgwire-replica source (REQ-955): one custom schema whose
    operand carries the source-specific creds/paths. A non-replica source type is a caller error.

    ``state_dir`` is the directory the source's server runs in (:func:`server_state_dir`). A
    Salesforce model keeps its describe cache there (REQ-1946) — the adapter's own default is a
    directory under the user's home that every server on the machine would share — so a
    Salesforce model built without one is refused. A type that runs on its bundle's own model
    (``BUNDLE_MODEL_TYPES``) has none built."""
    stype = _source_type(source)
    if stype in BUNDLE_MODEL_TYPES:
        raise MissingConnectorConfig(
            f"{stype} source {source.id!r}: its server runs on its bundle's own model; "
            "none is built for it"
        )
    builder = _OPERAND_BUILDERS.get(stype)
    if builder is None:
        raise MissingConnectorConfig(f"source type {stype!r} is not a pgwire-replica connector")
    schema = schema_name(source)
    operand = builder(source)
    if stype == "salesforce":
        if state_dir is None:
            raise MissingConnectorConfig(
                f"salesforce source {source.id!r}: the model needs the server's state directory "
                "for its describe cache"
            )
        operand["describeCacheDirectory"] = str(Path(state_dir) / DESCRIBE_CACHE_DIR_NAME)
    if stype == "files" and state_dir is not None:
        # REQ-1992: the file adapter's conversions, caches and catalog are written in the
        # server's state directory, in its org's folder -- never its working directory's default.
        operand["baseDirectory"] = str(Path(state_dir) / FILE_ADAPTER_DIR_NAME)
    return {
        "version": "1.0",
        "defaultSchema": schema,
        "schemas": [
            {
                "name": schema,
                "type": "custom",
                "factory": _SCHEMA_FACTORY[stype],
                "operand": operand,
            }
        ],
    }


# -- port allocation (REQ-955) -------------------------------------------------


@dataclass(frozen=True)
class PortPair:
    pgwire_port: int
    calcite_child_host: str
    calcite_child_port: int

    @property
    def pgwire_host(self) -> str:
        """Where this host reaches the server's pgwire endpoint: the address it listens on -- the
        deployment's ``PROVISA_PGWIRE_BIND_HOST``, else loopback beside its Calcite child. A
        server bound to the bind host alone is not on loopback."""
        return bind_host() or self.calcite_child_host


def _port_is_free(port: int) -> bool:
    """Whether ``port`` can be bound right now, on loopback and on every address -- the real
    free-port probe. Bound as a server binds, with SO_REUSEADDR: a listener on either address
    still refuses it (the wildcard bind is the one that meets a wildcard listener, which a
    loopback bind with SO_REUSEADDR passes on macOS), while the closed connections a stopped
    server leaves in TIME_WAIT do not, as they do not refuse the server's own bind (Linux keeps
    them 60s, past SERVER_STOP_SECONDS)."""
    # A probe: each socket is bound and closed at once, never listened on.
    for host in ("127.0.0.1", "0.0.0.0"):  # nosec B104
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
            except OSError:
                return False
    return True


class PortAllocator:  # REQ-955
    """Hands each source a UNIQUE (--port, --calcite-child) pair so servers run concurrently without
    collision. Deterministic + idempotent per source id; scans up from the bases past any in-use or
    already-assigned port. ``is_free`` is injectable (tests force collisions without real sockets)."""

    def __init__(
        self,
        *,
        pgwire_base: int = PGWIRE_DEFAULT_PORT,
        calcite_base: int = CALCITE_CHILD_DEFAULT_PORT,
        calcite_host: str = CALCITE_CHILD_DEFAULT_HOST,
        is_free: Callable[[int], bool] | None = None,
    ) -> None:
        self._pgwire_base = pgwire_base
        self._calcite_base = calcite_base
        self._calcite_host = calcite_host
        self._is_free = is_free if is_free is not None else _port_is_free
        self._assigned: dict[Hashable, PortPair] = {}
        self._used: set[int] = set()
        # The deployment's own ports, when it names them (PORTS_ENV): drawn from alone.
        listed = os.environ.get(PORTS_ENV, "").strip()
        self._listed = [int(p) for p in listed.split(",")] if listed else None

    def allocate(self, key: Hashable) -> PortPair:
        """The stable port pair for ``key`` (a source, by its org and id: REQ-1992) — allocated
        once, returned unchanged thereafter."""
        existing = self._assigned.get(key)
        if existing is not None:
            return existing
        pgwire_port = self._next(self._pgwire_base, key)
        calcite_port = self._next(self._calcite_base, key)
        pair = PortPair(pgwire_port, self._calcite_host, calcite_port)
        self._assigned[key] = pair
        return pair

    def _next(self, base: int, key: Hashable) -> int:
        if self._listed is not None:
            for port in self._listed:
                if port not in self._used and self._is_free(port):
                    self._used.add(port)
                    return port
            raise PortAllocationError(
                f"no free port for the pgwire server of {key!r}: every one of the "
                f"{len(self._listed)} ports {PORTS_ENV} gives this process "
                f"({self._listed[0]}..{self._listed[-1]}) is in use"
            )
        port = base
        limit = base + _PORT_SCAN_LIMIT
        while port <= limit:
            if port not in self._used and self._is_free(port):
                self._used.add(port)
                return port
            port += 1
        raise PortAllocationError(
            f"no free port found scanning {base}..{limit} for pgwire replica server"
        )


# -- server lifecycle (REQ-955) ------------------------------------------------


OWNER_PID_SINCE = (0, 82, 1)  # the first pgwire-calcite release whose launcher takes --owner-pid


def bundle_supports_owner_pid(version: str) -> bool:
    """Whether the bundle release ``version`` (``engine-v0.82.1``) accepts ``--owner-pid``. An
    older launcher rejects the unknown flag outright, so the flag is a versioned contract."""
    parts = tuple(int(p) for p in version.removeprefix("engine-v").split("."))
    return parts >= OWNER_PID_SINCE


class _ProcessGroup:
    """The launcher and everything it spawns (the JVM starts the Python server as its own child,
    and that child holds the port): ``terminate`` signals the whole session so the port is freed,
    ``wait`` blocks until the launcher has exited. A process that ignores SIGTERM is killed."""

    def __init__(self, proc: subprocess.Popen) -> None:
        self._proc = proc

    def terminate(self) -> None:
        try:
            os.killpg(self._proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            return  # already gone

    def exit_code(self) -> int | None:
        """The launcher's exit code once it has exited, else None."""
        return self._proc.poll()

    def wait(self, timeout: float) -> None:
        try:
            self._proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(self._proc.pid, signal.SIGKILL)
            self._proc.wait(timeout=timeout)


#: Where a spawned pgwire server's own output goes, inside its bundle directory. Appended to, so
#: two servers out of one bundle interleave into one file rather than truncating each other.
SERVER_LOG_NAME = "pgwire-server.log"


#: Where the file adapter keeps its working files in a server's state directory (REQ-1992).
FILE_ADAPTER_DIR_NAME = ".aperio"


def org_jvm_environment(org_id: str) -> dict[str, str]:
    """The server's JVM writes its temporary files in its org's folder on this node (REQ-1992),
    added to any ``JAVA_TOOL_OPTIONS`` this process has."""
    from provisa.core.org_files import org_tmp

    stated = os.environ.get("JAVA_TOOL_OPTIONS", "").strip()
    option = f"-Djava.io.tmpdir={org_tmp(org_id)}"
    return {"JAVA_TOOL_OPTIONS": f"{stated} {option}".strip()}


def server_environment(source: Any, bundle_dir: Path) -> dict[str, str] | None:
    """What the source's server needs in its environment beyond this process's own, or None
    when its model carries everything (every type but AskAmerica, whose bundled model reads its
    credentials and its catalog by name from the environment). For AskAmerica the bundle's seed
    is installed first (``askamerica.install_seed``): the server is started on that catalog, and
    a bundle that carries none is refused here, by name."""
    if _source_type(source) == "govdata":
        from provisa.federation.askamerica import (
            install_seed,
            server_environment as _askamerica_environment,
        )

        return _askamerica_environment(source, catalog=install_seed(bundle_dir))
    return None


def inherited_environment(source: Any) -> dict[str, str]:
    """What the source's server inherits of this process's environment: all of it, except that a
    cloud inventory source's server gets no cloud credential variable at all; it authenticates
    only with what its model declares (``cloudops.cloudops_server_environment``, maintainer
    2026-11-22)."""
    if _source_type(source) == "cloudops":
        return cloudops_server_environment(os.environ)
    return dict(os.environ)


#: Where a server's launcher keeps its own state (its catalog cache), named in its environment.
CALCITE_STATE_ENV = "PGWIRE_CALCITE_STATE_DIR"


def calcite_state_environment(run_dir: Path) -> dict[str, str]:
    """The server's own state directory, inside its run directory: one per server. Unset, the
    launcher keeps its state under the user's ``$XDG_STATE_HOME`` (``~/.local/state``), shared
    by every server of the connector and unwritable on a host where another user owns it; the
    server then exits at start (REQ-1954)."""
    state = run_dir / "calcite-state"
    state.mkdir(parents=True, exist_ok=True)
    return {CALCITE_STATE_ENV: str(state)}


def _spawn_process(command: list[str], cwd: Path, env: dict[str, str] | None = None) -> Any:
    """Launch the pgwire bundle launcher as a child process (the real spawn) in its own session,
    so stopping it stops the server child that actually listens.

    Its output goes to a FILE in the bundle directory, never to our own stdout. Two reasons, and
    the first is a correctness one. This child is in its own session precisely so that it does not
    die with us, which means a process that is SIGKILLed -- no shutdown hook, no ``atexit`` --
    leaves it running while it still holds the stream it inherited. A supervisor waiting for our
    output to close then waits forever: Playwright's webServer teardown hung exactly this way,
    long after its last test had passed, on a JVM that had outlived the backend that spawned it.
    Owning the handle means an orphan can hold nothing of ours open. The second reason is that the
    server logs every statement it serves, which buried the actual test output when it did share
    our stream -- and the log is more useful next to the bundle anyway.
    """
    log = open(cwd / SERVER_LOG_NAME, "a")  # noqa: SIM115 - handed to the child; closed below
    try:
        return _ProcessGroup(
            subprocess.Popen(  # noqa: S603 - args are code-built, not user input
                command,
                cwd=str(cwd),
                start_new_session=True,
                stdout=log,
                stderr=subprocess.STDOUT,
                # ``env``: the server's whole environment (:func:`inherited_environment` and
                # what it adds, :func:`server_environment`). None inherits unchanged.
                env=env,
            )
        )
    finally:
        # The child holds its own duplicate of the descriptor; ours would otherwise keep the file
        # open for the life of this process and, worse, be inherited by every later spawn.
        log.close()


def _tcp_health(host: str, port: int) -> bool:
    """Whether the pgwire endpoint accepts a TCP connection (the real health probe)."""
    try:
        with socket.create_connection((host, port), timeout=1.0):
            return True
    except OSError:
        return False


def server_state_dir(
    bundle_dir: Path, version: str, org_id: str, source_id: str
) -> Path:  # REQ-955, REQ-1992
    """The directory one source's server runs in on this instance: its own ``model/model.json``,
    its working directory (where the Calcite adapter keeps its per-schema state, ``.aperio/`` and
    ``catalog-cache-*.pkl``) and its log — with the bundle's read-only parts (launcher, jars,
    runtimes) linked in, never copied.

    The bundle is a machine-wide download cache shared by every Provisa on the machine, and its
    launcher reads ``$HERE/model/model.json`` from the directory above its ``bin``. Run from the
    bundle itself, two servers of one connector — two sources, or two instances — shared one
    model and one adapter state keyed by schema name, so one served the other's files. Linking
    ``bin`` makes ``$HERE`` this directory. Kept under the instance's data directory
    (``$PROVISA_DATA_DIR``, else ``~/.provisa``, as the instance's other per-instance state is),
    by bundle version and source id (the key a server's ports are allocated by, with its org) in
    its org's folder on this node (REQ-1992): a source id is unique only within its org."""
    from provisa.core.org_files import node_path

    # The node's own: each node sharing the mount runs its own server for the source.
    state = node_path("pgwire", version, source_id, org_id=org_id)
    state.mkdir(parents=True, exist_ok=True)
    for entry in Path(bundle_dir).iterdir():
        name = entry.name
        # State a server writes is its own; the bundle's copy (from a run before this) is not.
        if name in ("model", SERVER_LOG_NAME) or name.startswith((".", "catalog-cache-")):
            continue
        link = state / name
        if not link.is_symlink() and not link.exists():
            link.symlink_to(entry)
    return state


class PgwireServer:  # REQ-955
    """Lifecycle for one source's bundled Calcite pgwire server: write model.json, start, health,
    stop. The launcher (``bin/pgwire-<connector>``) takes only ``--port`` and ``--calcite-child``
    (REQ-955) and reads ``model/model.json`` from the bundle. ``spawn`` / ``health_check`` are
    injectable so lifecycle is testable without a real JVM/subprocess."""

    def __init__(
        self,
        *,
        bundle_dir: str | Path,
        spec: BundleSpec,
        model: dict | None,
        ports: PortPair,
        spawn: Callable[..., Any] | None = None,
        health_check: Callable[[str, int], bool] | None = None,
        port_is_free: Callable[[int], bool] | None = None,
        environment: dict[str, str] | None = None,
        adapter_state: "AdapterState | None" = None,
    ) -> None:
        # The file adapter's working directory (a files source's server), held while it runs.
        self._adapter_state = adapter_state
        self._bundle_dir = Path(bundle_dir)
        self._spec = spec
        self._model = model
        self._ports = ports
        # The server's whole environment, handed to the spawn when given; None inherits.
        self._environment = environment
        self._spawn = spawn if spawn is not None else _spawn_process
        self._health = health_check if health_check is not None else _tcp_health
        # The port-release probe stop() waits on; injectable so a faked server never consults
        # the machine's real port state (a stray JVM on 5433 failed unit tests otherwise).
        self._port_is_free = port_is_free if port_is_free is not None else _port_is_free
        self._proc: Any = None

    @property
    def model_path(self) -> Path:
        return self._bundle_dir / "model" / "model.json"

    @property
    def ports(self) -> PortPair:
        return self._ports

    def command(self) -> list[str]:
        """The launcher invocation: ``--port`` and ``--calcite-child`` (REQ-955), plus
        ``--owner-pid`` on a bundle that knows it (engine-v0.82.1 and later), so the server
        stops itself when this process dies without running its shutdown — a SIGKILLed host
        (a test runner's teardown, an OOM kill) otherwise stranded every server it started."""
        launcher = self._bundle_dir / "bin" / self._spec.artifact_name
        child = f"{self._ports.calcite_child_host}:{self._ports.calcite_child_port}"
        cmd = [str(launcher), "--port", str(self._ports.pgwire_port), "--calcite-child", child]
        host = bind_host()
        if host is not None:
            cmd += ["--host", host]  # the launcher's own default is loopback
        if bundle_supports_owner_pid(self._spec.version):
            cmd += ["--owner-pid", str(os.getpid())]
        return cmd

    def write_model(self) -> Path:
        """Write ``model/model.json`` into the bundle from the source config (REQ-955).

        Calcite replaces each ``${NAME}`` and ``${NAME:default}`` in the file's text, before it
        is parsed, with a variable of the server's environment or the default. Every reference a
        source holds is resolved before the model is built, and Provisa writes none of its own
        there, so any left is text a user typed (a path, a table's name, a password) and is
        written so that it is read as that text: each ``$`` as its JSON escape."""
        path = self.model_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self._model, indent=2).replace("$", "\\u0024"))
        return path

    def start(self) -> None:
        """Write the model (when one is built for the source) and spawn the server. Starting a
        running server is a lifecycle error."""
        if self._proc is not None:
            raise ServerLifecycleError(
                f"pgwire server on port {self._ports.pgwire_port} already running"
            )
        if self._model is not None:  # None: the installed bundle's own model, left as it is
            self.write_model()
        try:
            if self._environment is None:
                self._proc = self._spawn(self.command(), self._bundle_dir)
            else:
                self._proc = self._spawn(self.command(), self._bundle_dir, self._environment)
        except BaseException:
            self.release_state()
            raise

    def release_state(self) -> None:
        """The server runs no more: its file adapter's working directory is another's to use."""
        if self._adapter_state is not None:
            self._adapter_state.release()

    def health(self) -> bool:
        """Whether the started server's pgwire endpoint is accepting connections."""
        if self._proc is None:
            raise ServerLifecycleError("pgwire server health checked before start")
        return self._health(self._ports.pgwire_host, self._ports.pgwire_port)

    def exit_code(self) -> int | None:
        """The started server's exit code once its process has ended, else None."""
        if self._proc is None:
            raise ServerLifecycleError("pgwire server exit checked before start")
        return self._proc.exit_code()

    def log_tail(self) -> str:
        """The last lines of the server's own output (written next to its working directory),
        led by the log's innermost Java "Caused by:" line when the tail does not show it."""
        lines = (self._bundle_dir / SERVER_LOG_NAME).read_text(errors="replace").splitlines()
        tail = lines[-_LOG_TAIL_LINES:]
        # A JVM failure's stack trace outruns the tail; the innermost "Caused by:" is its root cause.
        causes = [line for line in lines if line.startswith("Caused by:")]
        if causes and causes[-1] not in tail:
            tail = [f"root cause: {causes[-1]}", *tail]
        return "\n".join(tail)

    def stop(self) -> None:
        """Terminate the server and wait for it to exit, so its port is free for the next start
        (idempotent — a no-op if not running)."""
        if self._proc is None:
            return
        self._proc.terminate()
        self._proc.wait(SERVER_STOP_SECONDS)
        self._proc = None
        self.release_state()
        # The launcher exiting is not the port being free: the Python server it spawned closes
        # its listener on its own schedule. A start on this port before that would bind nothing
        # and the next attach would refuse — so stop() returns only once the port is released.
        deadline = time.monotonic() + SERVER_STOP_SECONDS
        while not self._port_is_free(self._ports.pgwire_port):
            if time.monotonic() >= deadline:
                raise ServerLifecycleError(
                    f"pgwire server port {self._ports.pgwire_port} still bound "
                    f"{SERVER_STOP_SECONDS}s after the launcher exited"
                )
            time.sleep(0.1)


#: A catalog preparation that failed for want of an answer -- the connection timed out, was
#: refused or was dropped -- rather than one the server answered with an error.
_UNANSWERED: tuple[type[BaseException], ...] = (TimeoutError, OSError)


def _prepare_catalog(ports: PortPair, password: str) -> None:
    """Send the server its first catalog query, as the user the engines attach as, and wait for
    the answer (see ``ConnectorReplica.await_catalog``). One round trip on a connection of its
    own (the module's generic PostgreSQL connect), closed when the answer comes or the query
    fails. Run on the preparation's own thread, so it has an event loop of its own."""
    import asyncio

    async def _ask() -> None:
        conn = await _pg_connect(ports.pgwire_host, ports.pgwire_port, password)
        try:
            await conn.fetch("SELECT count(*) FROM pg_catalog.pg_class")
        finally:
            await conn.close()

    asyncio.run(_ask())


# -- land via SELECT (REQ-954) -------------------------------------------------


async def _pg_connect(host: str, port: int, password: str) -> Any:
    """Open a generic PostgreSQL connection to the pgwire endpoint (the real connect), signed in
    with the source's ``password`` (:func:`sign_in_password`)."""
    import asyncpg

    try:
        return await asyncpg.connect(
            host=host, port=port, user="provisa", password=password, database="provisa"
        )
    except TimeoutError as exc:
        # asyncpg's connect timeout carries no message: name what did not answer.
        raise TimeoutError(
            f"the source's connector server at {host}:{port} accepted no connection"
        ) from exc


def _registered_columns(table: Any) -> list[str] | None:
    """The columns a registered table's replica keeps, by name; None for a table named bare. The
    landing's commit time is the landing's own, never a column of the source (REQ-1163)."""
    from provisa.federation.commit_time import SOURCE_COMMITTED_AT

    columns = getattr(table, "columns", None)
    if not columns:
        return None
    return [c.name for c in columns if c.name != SOURCE_COMMITTED_AT]


async def land_via_select(
    ports: PortPair,
    schema: str,
    table: str,
    *,
    password: str,
    connect: Callable[[str, int, str], Any] | None = None,
    where: exp.Expr | None = None,
    columns: list[str] | None = None,
) -> list[dict]:
    """Connect to the pgwire endpoint as generic PostgreSQL and SELECT the connector table's rows
    (REQ-954). Returns the rows as dicts keyed by column name; the caller lands them into the store.
    ``where`` is the table's landing filter (REQ-2062) as a predicate, or None.
    ``columns`` are the registered columns the replica keeps, the ones asked for; None (a table
    named bare, with none registered) asks for every column."""
    do_connect = connect if connect is not None else _pg_connect
    conn = await do_connect(ports.pgwire_host, ports.pgwire_port, password)
    projection = [exp.column(c, quoted=True) for c in columns] if columns else [exp.Star()]
    query = exp.select(*projection).from_(exp.table_(table, db=schema, quoted=True))
    if where is not None:
        # Every identifier is quoted: a column named as a keyword of the server's SQL (year,
        # month, date in Calcite's) is read as that keyword unquoted (landing_filter.where).
        query = query.where(where.copy())
    try:
        rows = await conn.fetch(_pg(query, identify=where is not None), timeout=_fetch_timeout())
        return [dict(row) for row in rows]
    finally:
        await conn.close()


# -- discovery: the server's information_schema, over a plain connection ------------------------
#
# What a source's server holds is read here and nowhere else: its information_schema, which the
# server answers through Calcite as soon as it listens. Never its pg_catalog: the first
# pg_catalog query makes the server build its catalog database from the columns of every
# table it serves. An engine's attach reads pg_catalog (the engine's own scanner), so
# a statement the engine computes waits for that (``ConnectorReplica.await_catalog``); the
# Register Table lists, the catalog index and the search's column fill do not.


def _pg(node: exp.Expr, *, identify: bool = False) -> str:
    """``node`` written as the source's pgwire server reads it: PostgreSQL (REQ-913)."""
    return node.sql("postgres", identify=identify)


def _named(schema: str, table: str) -> exp.Table:
    """``"schema"."table"`` on the source's server."""
    return exp.table_(table, db=schema, quoted=True)


def _identifier(name: str, what: str) -> str:
    """``name`` as it is written into a statement: held to an identifier, since the server's
    handling of a bound text value is not relied on."""
    import re

    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name or ""):
        raise ValueError(f"{name!r} is not a {what} name")
    return name


def listening_endpoint(source: Any) -> PortPair:
    """The source's server once it accepts connections, waited for no longer than a discovery
    call waits; ``SourceStillStartingError`` until then. Its catalog is NOT waited for: what is
    read through this endpoint is information_schema."""
    try:
        return _endpoint_replica(source).endpoint(timeout=DISCOVERY_READY_SECONDS)
    except ServerLifecycleError as exc:
        raise SourceStillStartingError(source.id) from exc


async def _read_information_schema(source: Any, statement: str) -> list[Any]:
    """Run one discovery statement on the source's server over a connection of its own: its
    information_schema, or a catalog table its adapter serves (a ServiceNow source's table and
    column lists). THE one reader discovery uses; a statement naming pg_catalog is refused."""
    import asyncio

    if "pg_catalog" in statement.lower():
        raise ValueError("discovery reads the server's information_schema, never pg_catalog")
    import asyncpg

    ports = await asyncio.to_thread(listening_endpoint, source)
    replica = _endpoint_replica(source)
    if replica.catalog_preparing():
        # The server holds every statement behind its first catalog query while that runs, so
        # a read sent now would wait out the preparation: answered "still starting" at once
        # (REQ-1824), and asked again by its caller.
        raise SourceStillStartingError(source.id, preparing_catalog=True)
    # Nor is a read sent behind another of ours: the server would hold it until that one is
    # answered, and nothing the server does ends the wait sooner (it keeps a signed-in client's
    # statement queued for as long as the client is connected).
    with replica.discovery_read():
        conn = await _pg_connect(ports.pgwire_host, ports.pgwire_port, sign_in_password(source))
        try:
            return list(await conn.fetch(statement, timeout=_fetch_timeout()))
        except asyncpg.QueryCanceledError as exc:
            # The server cancels a statement it held queued past its queue bound, behind the
            # preparation of its catalog (the engine's first catalog query): while that runs
            # the source is still starting (``ConnectorReplica.await_catalog``), and the read
            # is asked again once it has started. A cancel after the catalog is prepared, or
            # after it failed, is the server's answer. One no use has requested is not being
            # prepared, and is not reported so.
            if replica.catalog_pending():
                requested = replica.catalog_requested()
                raise SourceStillStartingError(
                    source.id, preparing_catalog=requested, catalog_not_requested=not requested
                ) from exc
            raise
        finally:
            await conn.close()


async def adapter_tables(source: Any, schema: str) -> list[str]:
    """The tables of one schema of the source's server, those that may be read: one statement."""
    import asyncio

    schema = _identifier(schema, "schema")
    listing = (
        exp.select("table_name")
        .from_(exp.table_("tables", db="information_schema"))
        .where(exp.column("table_schema").eq(exp.Literal.string(schema)))
        .order_by(exp.column("table_name"))
    )
    rows = await _read_information_schema(source, _pg(listing))
    # Read by position: the server labels a result column in its own lexical case (TABLE_NAME
    # under its ORACLE lexer), so the label is not the name the statement wrote.
    return await asyncio.to_thread(tables_inside, source, [row[0] for row in rows])


async def servicenow_table_list(source: Any, schema: str) -> list[tuple[str, str, str]]:
    """``[(name, label, theme), ...]`` of every table a ServiceNow source's server offers
    (REQ-1954), from the one table it serves for that (``servicenow.TABLE_LIST``): one statement,
    and no table's columns resolved."""
    from provisa.federation.servicenow import TABLE_LIST

    schema = _identifier(schema, "schema")
    listing = exp.select("name", "label", "theme").from_(_named(schema, TABLE_LIST))
    rows = await _read_information_schema(
        source, _pg(listing.order_by(exp.column("theme"), exp.column("name")))
    )
    return [(row[0], row[1], row[2]) for row in rows]  # by position, as in adapter_tables


async def servicenow_columns(source: Any, schema: str, table: str) -> list[tuple[str, str]]:
    """``[(column, type), ...]`` of one table of a ServiceNow source (REQ-1954), in order, from the
    adapter's column list (``servicenow.COLUMN_LIST``): that table's metadata alone is read."""
    from provisa.federation.servicenow import COLUMN_LIST

    schema = _identifier(schema, "schema")
    table = _identifier(table, "table")
    listing = (
        exp.select("column_name", "data_type")
        .from_(_named(schema, COLUMN_LIST))
        .where(exp.column("table_name").eq(exp.Literal.string(table)))
        .order_by(exp.column("ordinal_position"))
    )
    rows = await _read_information_schema(source, _pg(listing))
    return [(row[0], row[1]) for row in rows]


async def servicenow_transform_maps(source: Any, schema: str, target: str) -> list[tuple[str, str]]:
    """``[(name, import set), ...]`` of the active transform maps of a ServiceNow source that
    write into ``target`` (REQ-1954), from the adapter's transform map list
    (``servicenow.TRANSFORM_MAP_LIST``): the import sets a table may be bound to. A map whose
    import set is not one of the tables the integration user can read (the adapter's table list)
    is not offered: binding a table to it is refused when its columns are read, and an instance
    keeps maps of plugins it does not have."""
    from provisa.federation.servicenow import TABLE_LIST, TRANSFORM_MAP_LIST

    schema = _identifier(schema, "schema")
    target = _identifier(target, "table")
    readable = exp.select("name").from_(_named(schema, TABLE_LIST))
    listing = (
        exp.select("name", "source_table")
        .from_(_named(schema, TRANSFORM_MAP_LIST))
        .where(
            exp.and_(
                exp.column("target_table").eq(exp.Literal.string(target)),
                exp.column("active"),
                exp.column("source_table").isin(query=readable),
            )
        )
        .order_by(exp.column("name"))
    )
    rows = await _read_information_schema(source, _pg(listing))
    return [(row[0], row[1]) for row in rows]


async def jira_form_list(source: Any, schema: str) -> list[tuple[str, str, str]]:
    """``[(project_key, issue_type, name), ...]`` of every form a Jira source's account can create
    (REQ-2069), from the adapter's form list (``jira.FORM_LIST``): one statement, and no form's
    fields read."""
    from provisa.federation.jira import FORM_LIST

    schema = _identifier(schema, "schema")
    listing = exp.select("project_key", "issue_type", "name").from_(_named(schema, FORM_LIST))
    rows = await _read_information_schema(
        source, _pg(listing.order_by(exp.column("project_key"), exp.column("issue_type")))
    )
    return [(row[0], row[1], row[2]) for row in rows]


async def jira_fields(
    source: Any, schema: str, project_key: str, issue_type: str
) -> list[tuple[str, str, str, str, bool, bool]]:
    """``[(field_id, field_name, column_name, data_type, required, read_only), ...]`` of one form
    of a Jira source (REQ-2069), in order, from the adapter's field list (``jira.FIELD_LIST``):
    that form's metadata alone is read. A user field's display name is a field of its own
    (``assignee.displayName``), read only."""
    from provisa.federation.jira import FIELD_LIST

    schema = _identifier(schema, "schema")
    # A project key or issue type name may hold a space ("Service Request"): a literal.
    listing = (
        exp.select("field_id", "field_name", "column_name", "data_type", "required", "read_only")
        .from_(_named(schema, FIELD_LIST))
        .where(
            exp.and_(
                exp.column("project_key").eq(exp.Literal.string(project_key)),
                exp.column("issue_type").eq(exp.Literal.string(issue_type)),
            )
        )
        .order_by(exp.column("ordinal_position"))
    )
    rows = await _read_information_schema(source, _pg(listing))
    return [(row[0], row[1], row[2], row[3], bool(row[4]), bool(row[5])) for row in rows]


async def adapter_columns(
    source: Any, schema: str, table: str | None = None
) -> dict[str, list[tuple[str, str]]]:
    """``{table: [(column, type), ...]}`` for one schema of the source's server — every table
    of it, or ``table`` alone — in one statement, columns in their order. A files source's columns
    are what its files name, so those of a table that may not be read are left out."""
    import asyncio

    schema = _identifier(schema, "schema")
    which = [exp.column("table_schema").eq(exp.Literal.string(schema))]
    if table is not None:
        which.append(exp.column("table_name").eq(exp.Literal.string(_identifier(table, "table"))))
    listing = (
        exp.select("table_name", "column_name", "data_type")
        .from_(exp.table_("columns", db="information_schema"))
        .where(exp.and_(*which))
        .order_by(exp.column("table_name"), exp.column("ordinal_position"))
    )
    rows = await _read_information_schema(source, _pg(listing))
    columns: dict[str, list[tuple[str, str]]] = {}
    for row in rows:  # by position, as in adapter_tables
        columns.setdefault(row[0], []).append((row[1], row[2]))
    inside = await asyncio.to_thread(tables_inside, source, list(columns))
    return {name: columns[name] for name in inside}


async def schema_columns(source: Any, schema: str) -> dict[str, list[str]]:
    """``{table: [column, ...]}`` for every table of one schema: the names of
    :func:`adapter_columns`, as the search's column fill keeps them."""
    return {
        table: [name for name, _type in columns]
        for table, columns in (await adapter_columns(source, schema)).items()
    }


# -- orchestration + engine integration ----------------------------------------


async def land_via_select_keys(
    ports: PortPair,
    schema: str,
    table: str,
    pk_columns: list[str],
    keys: list[tuple[Any, ...]],
    *,
    password: str,
    connect: Callable[[str, int, str], Any] | None = None,
) -> list[dict]:
    """Connect to the pgwire endpoint as generic PostgreSQL and SELECT exactly the rows whose
    ``pk_columns`` match one of ``keys`` (REQ-1865 keyed fetch) — the same connection
    ``land_via_select`` uses, a bound ``= ANY($1)`` predicate instead of a full-table scan.
    Single-column only, mirroring the other keyed loaders' own single-column contract."""
    if len(pk_columns) != 1:
        raise ValueError(
            f"pgwire-replica keyed fetch on a composite PK {pk_columns!r} is not implemented "
        )
    if not keys:
        return []
    do_connect = connect if connect is not None else _pg_connect
    conn = await do_connect(ports.pgwire_host, ports.pgwire_port, password)
    try:
        col = pk_columns[0]
        values = [k[0] for k in keys]
        bound = exp.Any(this=exp.Paren(this=exp.Parameter(this=exp.Literal.number(1))))
        query = (
            exp.select(exp.Star())
            .from_(_named(schema, table))
            .where(exp.column(col, quoted=True).eq(bound))
        )
        rows = await conn.fetch(_pg(query), values, timeout=_fetch_timeout())
        return [dict(row) for row in rows]
    finally:
        await conn.close()


def needs_pgwire_replica(source: Any, engine: Any) -> bool:
    """Whether ``source`` must be landed through the pgwire replica on ``engine`` (REQ-954): a
    pgwire-replica type the engine does not read LIVE through a connector of its own. Trino's
    file/sharepoint/splunk connectors and DuckDB's pgwire attaches (REQ-1690) read in place, so
    no replica is landed there; an engine whose only entry for the type is the land placeholder
    ``complete_reach``/``build_*_engine`` synthesize (a FETCH ``WarehouseNativeConnector``) needs
    the bridge — that placeholder IS the landing path, not a reader (issue #114)."""
    from provisa.federation.strategy import engine_attaches

    if _source_type(source) not in types_with("pgwire_replica"):
        return False
    return not engine_attaches(engine, _source_type(source))


class ConnectorReplica:  # REQ-954/955/956
    """Per-source pgwire replica: resolve+cache the bundle (956), allocate ports + start/health/stop
    the server (955), and land rows via SELECT (954). Starts the server lazily on first ``load`` and
    reuses it; ``close`` stops it. Every seam (resolver, allocator, spawn, health, connect) is
    injectable so the whole flow is unit-testable without a network, JVM, or real Postgres."""

    def __init__(
        self,
        source: Any,
        *,
        resolver: BundleResolver | None = None,
        allocator: PortAllocator | None = None,
        spawn: Callable[..., Any] | None = None,
        health_check: Callable[[str, int], bool] | None = None,
        connect: Callable[[str, int, str], Any] | None = None,
        version: str | None = None,
        port_is_free: Callable[[int], bool] | None = None,
        prepare_catalog: Callable[[PortPair, str], None] | None = None,
        key: tuple[str, str] | None = None,
    ) -> None:
        self._source = source
        # REQ-1992: the source by its org and id, bound when the replica is made: its ports, its
        # state directory and its registry entry are this org's source's and no other's.
        from provisa.core.org_scope import source_key

        # ``key``: a server shared by several orgs is known by its own (``server_key``).
        self._key = key if key is not None else source_key(source.id)
        self._resolver = resolver if resolver is not None else BundleResolver()
        self._allocator = allocator if allocator is not None else PortAllocator()
        self._spawn = spawn
        self._health = health_check
        self._port_is_free = port_is_free
        self._connect = connect
        self._spec: BundleSpec = (
            bundle_spec_for(_source_type(source), version=version)
            if version is not None
            else bundle_spec_for(_source_type(source))
        )
        self._server: PgwireServer | None = None
        # The local folder, or one file, a files source's server was given: its path's links
        # followed when the server's model was written. None for a remote one.
        self._reads_from: str | None = None
        # The links out of a files source's folder that its server was started without.
        self._withheld: frozenset[str] = frozenset()
        # A files source as its server was given it, each secret it names resolved: what a check
        # of a running server reads, on whichever thread a statement runs and with no vault bound.
        self._given: Any = None
        # The server's catalog, prepared once per server off any request (:meth:`await_catalog`).
        self._prepare_catalog = prepare_catalog if prepare_catalog is not None else _prepare_catalog
        self._catalog_ready = False
        self._catalog_error: BaseException | None = None
        self._catalog_thread: threading.Thread | None = None
        # REQ-540: a server whose source is started when saved (``STARTED_WHEN_SAVED``) holds
        # every statement while its catalog is prepared, which takes minutes, so the preparation
        # waits for the source's first use by the engine (:meth:`use_catalog`). Any other type's
        # catalog is prepared on the first request that needs it.
        self._catalog_wanted = _source_type(source) not in STARTED_WHEN_SAVED
        # Until when a read on a request that was refused the server is waiting to ask again:
        # a background read is not sent before it (:meth:`discovery_read`).
        self._request_waiting_until = 0.0
        # Which server the preparation in flight belongs to: one outlived by its server (the
        # server was stopped under it) reports to no one.
        self._catalog_server = 0
        # A start and the first endpoint request can come from different threads; one server.
        self._start_lock = threading.Lock()
        # ``_server`` and ``_retired``, read and set together. Not ``_start_lock``: that is held
        # for a whole start (a bundle download included), and a retire never waits on one.
        self._server_lock = threading.Lock()
        # Taken out of the registry (:meth:`retire`): it never serves again.
        self._retired = False
        # Discovery reads this process has in flight on the server (:meth:`discovery_read`).
        self._discovery_reads = 0

    @property
    def spec(self) -> BundleSpec:
        return self._spec

    @property
    def source_type(self) -> str:
        return _source_type(self._source)

    def _ensure_server(self, *, asked_next: bool = False) -> PgwireServer:
        """The server, started if it does not run. ``asked_next``: the caller asks a running one of
        its files next, before it reads any. Of a remote source each check lists the whole folder,
        so its files are asked of here only where nothing else asks before they are read: a start
        asks for itself."""
        if not (self._lists_a_remote() if self._server is None else asked_next):
            self._refuse_brotli()
        with self._start_lock:
            return self._ensure_server_locked()

    def _ensure_server_locked(self) -> PgwireServer:
        if self._server is not None:
            return self._server
        if self._retired:
            raise ServerRetired(self._source.id)
        bundle_dir = self._resolver.resolve(self._spec)  # REQ-956 (resolve + cache)
        ports = self._allocator.allocate(self._key)  # REQ-955 (unique ports), REQ-1992
        model: dict | None
        adapter_state: AdapterState | None = None
        if _source_type(self._source) in BUNDLE_MODEL_TYPES:
            # The installed bundle, started by its own launcher as it is: its model and the
            # catalog prebuilt for that model are used where they were installed.
            run_dir, model = Path(bundle_dir), None
            # The subject map is held to a record of what this release serves; a bundle whose
            # model (read here, never changed) serves anything else is refused by name rather
            # than started.
            from provisa.govdata.subjects import require_recorded_schemas

            require_recorded_schemas(
                json.loads((run_dir / "model" / "model.json").read_text()), self._spec.version
            )
        else:
            # The server runs from its own state directory, the bundle's code linked in: the
            # shared bundle is never written to (one model and one adapter state per server).
            run_dir = server_state_dir(bundle_dir, self._spec.version, *self._key)
            if self.source_type == "files":
                from provisa.file_source.files_glob import links_out

                self._given = _with_secrets(self._source)
                # Before the model, which leaves out each link that is there when it is written.
                self._withheld = links_out(_rs(self._source.path) or "")
            model = build_model_json(self._source, state_dir=run_dir)  # REQ-955 (config)
            if self.source_type == "files":
                operand = model["schemas"][0]["operand"]
                self._reads_from = None if "storageType" in operand else operand["directory"]
                # Where the path's links lead now.
                self._refuse_brotli_in(self._given, self._reads_from)
                # REQ-788: what the adapter made of the source's files is found again only by a
                # server started on the same files.
                from provisa.file_source.adapter_state import hold_adapter_state

                adapter_state = hold_adapter_state(Path(operand["baseDirectory"]), operand)
                operand["baseDirectory"] = str(adapter_state.path)
        environment = server_environment(self._source, Path(bundle_dir))
        if _source_type(self._source) not in BUNDLE_MODEL_TYPES:
            environment = {**(environment or {}), **calcite_state_environment(run_dir)}
        server = PgwireServer(
            bundle_dir=run_dir,
            spec=self._spec,
            model=model,
            ports=ports,
            spawn=self._spawn,
            health_check=self._health,
            port_is_free=self._port_is_free,
            environment={
                **inherited_environment(self._source),
                **(environment or {}),
                **org_jvm_environment(self._key[0]),
            },
            adapter_state=adapter_state,
        )
        server.start()  # REQ-955 (lifecycle)
        with self._server_lock:
            retired = self._retired
            if not retired:
                self._server = server
        if retired:
            # Retired while this start was in flight (its source deleted mid-download): no one
            # holds this replica any more, so a server left running here would never be stopped.
            server.stop()
            raise ServerRetired(self._source.id)
        return server

    def _refuse_brotli(self) -> None:
        """A files source's server is not given a Brotli Parquet file to read (CVE-2026-111497):
        asked before each start of the server, before its catalog is first read and before each
        statement on the source (:meth:`refuse_files`), since a file may arrive or be replaced
        while it runs. A running one is asked of where it reads from, not of where the source's
        path leads by now."""
        if self.source_type == "files":
            if self._server is None:
                self._refuse_brotli_in(self._source, None)
            else:
                self._refuse_brotli_in(self._given, self._reads_from)

    def _lists_a_remote(self) -> bool:
        """Whether the source is a files source whose files are not on a filesystem of this host."""
        if self.source_type != "files":
            return False
        path = _rs(self._source.path) or ""
        stored = (getattr(self._source, "mapping", None) or {}).get("storage_type")
        return bool(stored) or ("://" in path and not path.startswith("file://"))

    @staticmethod
    def _refuse_brotli_in(source: Any, directory: str | None) -> None:
        from provisa.file_source.parquet_brotli import refuse_brotli

        refuse_brotli(source, same_host=True, directory=directory)

    def refuse_files(self, tables: Collection[str]) -> bool:
        """Before a statement that reads ``tables`` of a files source from its running server:
        refuse by name the source if a Parquet file of it is Brotli (``ParquetRefused``), and each
        of ``tables`` that is reached through a link that leads out of its folder by now, or whose
        pattern is not inside it (REQ-788, ``FileOutsideSourceGlob``): the rule an attach is held
        to. One walk of the local folder for them all; no remote is listed for a link. Asked of
        where the server reads from. False, with nothing asked, when no server runs: the start and
        the attach a read then needs ask for themselves (:meth:`_ensure_server`,
        :func:`_require_served_inside`)."""
        if self._server is None:
            return False
        self._refuse_brotli_in(self._given, self._reads_from)
        path = self._given.path
        if not path:  # a source of mapping.storage_type names no path and serves no glob table
            return True
        from provisa.federation.served_tables import served_glob_tables
        from provisa.file_source.files_glob import require_tables_inside

        globs = {spec["name"]: spec["file_glob"] for spec in served_glob_tables(self._source.id)}
        require_tables_inside(
            path,
            {name: globs.get(name) for name in sorted(tables)},
            directory=self._reads_from,
            withheld=self._withheld,
        )
        return True

    def files_as_read(self, tables: Collection[str]) -> FilesAsRead | None:
        """What ``tables`` of a files source are read through as its running server reads them now
        (``files_glob.files_as_read``); None when no server runs."""
        from provisa.federation.served_tables import served_glob_tables
        from provisa.file_source.files_glob import files_as_read

        if self._server is None:
            return None
        globs = {spec["name"]: spec["file_glob"] for spec in served_glob_tables(self._source.id)}
        return files_as_read(
            self._given.path or "",
            {name: globs.get(name) for name in sorted(tables)},
            directory=self._reads_from,
        )

    def tables_inside(self, names: list[str]) -> list[str] | None:
        """Of ``names``, the tables the running server of a files source lists, those
        :meth:`refuse_files` refuses no statement; None when no server runs. One walk for them
        all."""
        from provisa.federation.served_tables import served_glob_tables
        from provisa.file_source.files_glob import tables_inside

        if not self.refuse_files(()):
            return None
        globs = {spec["name"]: spec["file_glob"] for spec in served_glob_tables(self._source.id)}
        return tables_inside(
            self._given.path or "",
            {name: globs.get(name) for name in names},
            directory=self._reads_from,
            withheld=self._withheld,
        )

    @contextlib.asynccontextmanager
    async def _asked_read_of(self, table_name: str) -> AsyncIterator[None]:
        """The block a SELECT of ``table_name`` is sent to the source's server in, past the engine's
        terminals, which ask of theirs: :meth:`refuse_files` just before it, and again before its
        rows are handed on, with what the table is read through unmoved between the two, since a
        file replaced as it was read is in them and a landing would keep them. The rule is a files
        source's alone."""
        import asyncio

        if self.source_type != "files":
            yield
            return
        stood = await asyncio.to_thread(self.files_as_read, {table_name})
        if stood is None or not await asyncio.to_thread(self.refuse_files, {table_name}):
            raise _not_asked(self._source.id)
        yield
        if not await asyncio.to_thread(self.refuse_files, {table_name}):
            raise _not_asked(self._source.id)
        await asyncio.to_thread(stood.require_unmoved)

    def start(self) -> None:
        """Start the server if it is not running; does not wait for it to listen."""
        self._ensure_server()

    def endpoint(self, *, timeout: float | None = None, asked_next: bool = False) -> PortPair:
        """The healthy server's endpoint: start it if needed and wait for its listener (the JVM
        takes seconds to bind); a server that never answers is loud (REQ-955).

        ``timeout`` (REQ-1824) overrides the default ``SERVER_READY_SECONDS`` wait — a real query
        (the only caller that needs this default) has no useful way to proceed without the
        attach, so it should keep waiting the full budget; a discovery/introspection caller should
        pass a short value and treat the resulting ``ServerLifecycleError`` as "still starting",
        not a hard failure. Never starts a SECOND server or restarts a slow one: the JVM keeps
        booting in the background regardless of this call's own timeout, cached in ``_ENDPOINTS``,
        so a later poll (same or longer timeout) picks up wherever it actually is.

        ``asked_next``: see :meth:`_ensure_server`."""
        server = self._ensure_server(asked_next=asked_next)
        wait = SERVER_READY_SECONDS if timeout is None else timeout
        deadline = time.monotonic() + wait
        while not server.health():
            if self._retired:  # stopped under this wait (REQ-1824): its exit is no failure
                raise ServerRetired(self._source.id)
            code = server.exit_code()
            if code is not None:
                # A start that failed: forgotten, so a later call starts the server afresh.
                with self._server_lock:
                    if self._server is server:
                        self._server = None
                server.release_state()
                raise ServerExited(self._source.id, code, server.log_tail())
            if time.monotonic() >= deadline:
                raise ServerLifecycleError(
                    f"pgwire server for {self._source.id!r} did not accept connections on port "
                    f"{server.ports.pgwire_port} within {wait}s"
                )
            time.sleep(0.25)
        return server.ports

    async def load(self, table: Any) -> list[dict]:
        """Land the connector table's current rows: start the server if needed, then SELECT (REQ-954).
        ``table`` may be a registered Table (``.table_name``) or a bare table-name string."""
        from provisa.core.landing_filter import predicate as landing_predicate

        table_name = getattr(table, "table_name", table)
        _require_served_inside(self._source, table_name)
        ports = self.endpoint(asked_next=True)
        # REQ-2062: a registered table's landing filter, read by the server as PostgreSQL; a bare
        # name is no registered table and has none.
        where = None if isinstance(table, str) else landing_predicate(table)
        async with self._asked_read_of(table_name):
            rows = await land_via_select(
                ports,
                self._schema_of(table),
                table_name,
                password=sign_in_password(self._source),
                connect=self._connect,
                where=where,
                columns=_registered_columns(table),
            )
        return rows

    def _schema_of(self, table: Any) -> str:
        """The server schema ``table`` is read from (:func:`remote_schema`)."""
        return remote_schema(self._source, getattr(table, "schema_name", None))

    async def load_keys(
        self, table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]]
    ) -> list[dict]:
        """Exactly the rows whose ``pk_columns`` match one of ``keys`` (REQ-1865 keyed fetch) —
        the ``load_keys`` counterpart to :meth:`load`, same server-start-if-needed shape."""
        table_name = getattr(table, "table_name", table)
        _require_served_inside(self._source, table_name)
        ports = self.endpoint(asked_next=True)
        async with self._asked_read_of(table_name):
            rows = await land_via_select_keys(
                ports,
                self._schema_of(table),
                table_name,
                pk_columns,
                keys,
                password=sign_in_password(self._source),
                connect=self._connect,
            )
        return rows

    def require_serving(self) -> None:
        """Raise if a server was started for the source and cannot be read through yet: not
        accepting connections (``SourceStillStartingError``), exited (``ServerExited``, with its
        log's end), or listening with its catalog still being prepared (:meth:`await_catalog`).
        A files source with a Brotli Parquet file is refused by name (``ParquetRefused``) until
        its catalog is prepared, which reads its files; from then on by the statement that reads
        them (:meth:`refuse_files`). Starts no server and waits for nothing."""
        server = self._server
        if server is None or not self._catalog_ready:
            self._refuse_brotli()
        if server is None:
            return
        # A statement reads the source: its first use by the engine (REQ-540).
        self.use_catalog()
        if server.health():
            self.await_catalog(server.ports, 0)
            return
        code = server.exit_code()
        if code is not None:
            raise ServerExited(self._source.id, code, server.log_tail())
        raise SourceStillStartingError(self._source.id)

    def use_catalog(self) -> None:
        """The source is in use by the engine: its first registered table, or a statement on it
        (REQ-540). From now on its catalog is prepared, and the preparation is sent at once if the
        server listens. Waits for nothing."""
        with self._start_lock:
            self._catalog_wanted = True
            server = self._server
        if server is not None and server.health():
            with self._start_lock:
                self._start_catalog_locked(server.ports)

    def _start_catalog_locked(self, ports: PortPair) -> None:
        """Send the catalog query from a thread of its own, unless it is prepared, failed, in
        flight, or not yet wanted (:meth:`use_catalog`). Caller holds ``_start_lock``."""
        if self._catalog_ready or not self._catalog_wanted:
            return
        if self._catalog_error is None and self._catalog_thread is None:
            thread = threading.Thread(
                target=self._prepare_catalog_once,
                args=(ports, self._catalog_server),
                daemon=True,
                name=f"pgwire-catalog:{self._source.id}",
            )
            self._catalog_thread = thread
            thread.start()

    def await_catalog(self, ports: PortPair, timeout: float) -> None:
        """Return once the listening server's catalog is prepared; until then raise
        ``SourceStillStartingError``, having waited at most ``timeout`` seconds. A source not yet
        in use by the engine (:meth:`use_catalog`) has no preparation sent: it is answered still
        starting at once.

        A server's FIRST catalog query can take far longer than any later one (a server whose
        catalog was not prebuilt for its model builds it then). An engine's attach issues that
        query, and an attach runs on the request path under the engine's one attach lock, so an
        attach that paid for it held every other statement of every other source. Instead the
        query is sent here, once, from a thread of its own (``_prepare_catalog``); every attach
        and statement meanwhile is answered "still starting" at once, and the attach that
        follows finds the catalog prepared. A failed preparation is ``ServerCatalogFailed`` and
        is not sent again until the server is restarted -- unless it failed for want of an answer
        (a timeout, a refused or dropped connection): a server that has only just opened its port
        can be too busy to answer, so the next request sends it again, and meanwhile the source is
        still starting rather than failed for good."""
        deadline = time.monotonic() + timeout
        while True:
            with self._start_lock:
                if self._catalog_ready:
                    return
                if not self._catalog_wanted:
                    raise SourceStillStartingError(self._source.id, catalog_not_requested=True)
                self._start_catalog_locked(ports)
                thread = self._catalog_thread
            left = deadline - time.monotonic()
            if thread is not None and left > 0:
                thread.join(left)
            if self._catalog_ready:
                return
            if self._catalog_error is not None:
                raise ServerCatalogFailed(self._source.id, self._catalog_error)
            # Unanswered: sent again only while the server runs -- one that has exited answers
            # nothing, ever, and is reported by its exit and its log, not as still starting.
            server = self._server
            if server is not None and (code := server.exit_code()) is not None:
                raise ServerExited(self._source.id, code, server.log_tail(), preparing_catalog=True)
            left = deadline - time.monotonic()
            if left <= 0:
                raise SourceStillStartingError(self._source.id, preparing_catalog=True)
            # Unanswered (a server only just listening): sent again, within the same bound.
            time.sleep(min(_CATALOG_RESEND_SECONDS, left))

    def _prepare_catalog_once(self, ports: PortPair, server: int) -> None:
        error: BaseException | None = None
        try:
            self._prepare_catalog(ports, sign_in_password(self._source))
        except Exception as exc:  # noqa: BLE001 - kept and reported by name (ServerCatalogFailed)
            error = exc
        with self._start_lock:
            if server != self._catalog_server:
                return  # its server was stopped: the next one's catalog is prepared afresh
            if isinstance(error, _UNANSWERED):
                # Not an answer from the server, so nothing it said is kept: the next
                # await_catalog sends the query again.
                self._catalog_thread = None
                return
            self._catalog_error = error
            self._catalog_ready = error is None

    def catalog_requested(self) -> bool:
        """Whether the source's use has asked for its catalog (:meth:`use_catalog`; any type not
        started when saved has from the start). Starts nothing and waits for nothing."""
        with self._start_lock:
            return self._catalog_wanted

    def catalog_pending(self) -> bool:
        """Whether the server's catalog is still being prepared: neither prepared nor failed.
        Starts nothing and waits for nothing."""
        with self._start_lock:
            return not self._catalog_ready and self._catalog_error is None

    def discovery_read(self) -> contextlib.AbstractContextManager[None]:
        """Hold the server for one discovery read, or raise ``SourceStillStartingError`` at once
        if another read of this process holds it.

        The server runs every statement on its one engine connection, one at a time: a read sent
        while another is in flight waits behind it, and a fresh server's first reads of a schema
        take a minute and more (its catalog is fetched). So a second read is not sent: it is
        answered still starting, and asked again by its caller (REQ-1824). A retired replica
        refuses (``ServerRetired``). Waits for nothing.

        A read on a request goes before a background read (:func:`background_discovery`): the
        catalog index walks every schema of a saved source one read after another, and a
        Register Table listing refused while one of them held the server found it taken again
        by the next, for the whole walk. So a refused request read holds off every background
        read for ``REQUEST_READ_PRIORITY_SECONDS``, or until it is asked again and sent; a
        background read held off is answered still starting, and asked again by its caller."""
        # REQ-1905: a read counted and never ended would refuse every later one as still starting.
        return request_deadline.holding(self._begin_discovery, self._end_discovery)

    def _begin_discovery(self) -> None:
        background = _BACKGROUND_DISCOVERY.get()
        with self._server_lock:
            if self._retired:
                raise ServerRetired(self._source.id)
        with self._start_lock:
            now = time.monotonic()
            if self._discovery_reads or (background and now < self._request_waiting_until):
                if not background:
                    self._request_waiting_until = now + REQUEST_READ_PRIORITY_SECONDS
                raise SourceStillStartingError(self._source.id, answering_read=True)
            self._discovery_reads += 1
            if not background:
                self._request_waiting_until = 0.0  # sent: the background reads go on after it

    def _end_discovery(self) -> None:
        with self._start_lock:
            self._discovery_reads -= 1

    def catalog_preparing(self) -> bool:
        """Whether the server's first catalog query has been sent and is not yet answered.
        Starts nothing and waits for nothing."""
        with self._start_lock:
            return (
                self._catalog_thread is not None
                and not self._catalog_ready
                and self._catalog_error is None
            )

    def close(self) -> None:
        """Stop the server (idempotent). The next server's catalog is prepared afresh."""
        with self._server_lock:
            server, self._server = self._server, None
        if server is not None:
            server.stop()
        with self._start_lock:
            # A preparation in flight loses its connection with the server and reports to no one.
            self._catalog_server += 1
            self._catalog_ready = False
            self._catalog_error = None
            self._catalog_thread = None

    def retire(self) -> None:
        """Stop the server and never start another (REQ-1824): this replica is out of the
        registry, so a start still in flight -- or asked for later by a caller holding it --
        stops what it started and raises ``ServerRetired``. Waits for no start in flight."""
        with self._server_lock:
            self._retired = True
            server, self._server = self._server, None
        if server is not None:
            server.stop()


# -- live endpoint for an engine that ATTACHes the pgwire server (REQ-1690) --------------------

# One replica (one server) per source id, shared by every engine connection that attaches it; the
# shared allocator keeps concurrent sources on distinct ports. Stopped by ``stop_all_servers``.
_ENDPOINT_ALLOCATOR = PortAllocator()


def process_ports() -> PortAllocator:
    """The allocator every pgwire server of this process draws its ports from -- the connectors'
    servers and the dev-mode code sources' sidecars (provisa/codesource/pgwire_sidecar.py) alike
    -- so two of them never take the same port of the process's ``PROVISA_PGWIRE_PORTS``."""
    return _ENDPOINT_ALLOCATOR


#: By the source's org and id (REQ-1992): a source id is unique only within its org -- or, for a
#: server the sandbox tier's orgs share, by ``server_key``.
_ENDPOINTS: dict[tuple[str, str], ConnectorReplica] = {}
#: The orgs reading each shared server; it is stopped when the last of them goes.
_ENDPOINT_USERS: dict[tuple[str, str], set[str]] = {}
held(__name__, "_ENDPOINTS", _ENDPOINTS)
held(__name__, "_ENDPOINT_USERS", _ENDPOINT_USERS)
#: The server each source (by org and id) is read through: its ``server_key`` when its replica
#: was asked for. A statement knows only the source's id, and a demo org's source is served under
#: its template's key, never its own (REQ-1992).
_SERVED_BY: dict[tuple[str, str], tuple[str, str]] = {}
held(__name__, "_SERVED_BY", _SERVED_BY)
#: The sources (by org and id) being deleted: no server is started for one (REQ-1824).
_DELETING: set[tuple[str, str]] = set()
held(__name__, "_DELETING", _DELETING)
# One server per source id: an engine attach, a discovery call and a write can each be the first
# to ask for a source's endpoint, from different threads.
_ENDPOINTS_LOCK = threading.Lock()


def _demo_template_of(org_id: str) -> str | None:
    """The template org of the demo a sandbox-tier org is (itself, for a template); None for any
    other org, and for a sandbox no longer open."""
    from provisa.core.demo_bundles import bundled_demos, own_demo_directory
    from provisa.core.org_ids import TEMPLATE_PREFIX, is_sandbox_tier_org, is_template_org

    if not is_sandbox_tier_org(org_id):
        return None
    if is_template_org(org_id):
        return org_id
    directory = own_demo_directory(org_id)
    if directory is None:
        return None
    # A bundle's directory is its version; the demo is the directory above it.
    return TEMPLATE_PREFIX + (directory.parent.name if bundled_demos() else directory.name)


def server_key(source: Any) -> tuple[str, str]:
    """What ``source``'s server is known by. A source of a demo's template or sandbox is served by
    one server for every org of that demo whose source reads the same files the same way (its
    path, which names the demo's version, and its glob tables): a demo's data is read-only and the
    same for every visitor, and a server per sandbox cost each one a JVM of ~570 MB. A sandbox
    whose tables were changed reads differently and gets a server of its own. Any other source is
    served by its own org's server (REQ-1992)."""
    from provisa.core.org_scope import source_key

    key = source_key(source.id)
    template = _demo_template_of(key[0])
    if template is None:
        return key
    reads = json.dumps(
        [getattr(source, "path", None), getattr(source, "file_glob_tables", None) or []],
        sort_keys=True,
        default=str,
    )
    return template, f"{source.id}@{hashlib.sha256(reads.encode()).hexdigest()[:12]}"


def _with_served_globs(source: Any) -> Any:
    """``source`` as its server is started: a files source carries the glob tables the schema
    build recorded as registered from it (REQ-788, ``served_tables.served_glob_tables``), not
    whatever the caller's copy of the source holds. The callers that start a server are many (a
    discovery call, a replica build, the engine's attach), each with its own copy of the source;
    one built from the ``sources`` row alone carries none, and the server it started -- kept for
    the life of the process -- never served a registered glob table."""
    if _source_type(source) != "files":
        return source
    from types import SimpleNamespace

    from provisa.federation.served_tables import served_glob_tables

    globs = served_glob_tables(source.id)
    if hasattr(source, "model_copy"):
        return source.model_copy(update={"file_glob_tables": globs})
    return SimpleNamespace(**{**vars(source), "file_glob_tables": globs})


def _with_secrets(source: Any) -> Any:
    """``source`` with each secret reference in its connection resolved."""
    from types import SimpleNamespace

    from provisa.federation.source_vault import CONNECTION_FIELDS, CONNECTION_MAPS

    held: dict[str, Any] = {}
    for name in CONNECTION_FIELDS:
        if isinstance(value := getattr(source, name, None), str):
            held[name] = _rs(value, credential=name == "password")
    for name in CONNECTION_MAPS:
        if value := getattr(source, name, None):
            held[name] = resolve_secret_fields(value)
    if hasattr(source, "model_copy"):
        return source.model_copy(update=held)
    return SimpleNamespace(**{**vars(source), **held})


def _endpoint_replica(source: Any) -> ConnectorReplica:
    """The one replica for ``source``."""
    from provisa.core.org_scope import source_key

    source = _with_served_globs(source)
    key = server_key(source)
    org_id = source_key(source.id)[0]
    with _ENDPOINTS_LOCK:
        if source_key(source.id) in _DELETING:
            raise SourceBeingDeleted(source.id)
        if key != source_key(source.id):  # a server shared: its template is a user as a sandbox is
            _ENDPOINT_USERS.setdefault(key, set()).add(org_id)
        replica = _ENDPOINTS.get(key)
        if replica is None:
            stype = _source_type(source)
            if stype in BUNDLE_MODEL_TYPES:
                # One source of such a type runs from the one installed bundle.
                for (_org, held_by), other in _ENDPOINTS.items():
                    if other.source_type == stype:
                        raise InstalledBundleInUse(source.id, stype, held_by)
            replica = ConnectorReplica(source, allocator=_ENDPOINT_ALLOCATOR, key=key)
            _ENDPOINTS[key] = replica
        _SERVED_BY[source_key(source.id)] = key
        _reap_on_exit()
    return replica


def start_endpoint(source: Any) -> None:
    """Start (once) the source's pgwire server without waiting for it to listen (REQ-1946): a
    Salesforce server describes every sObject first, which takes minutes on a large org, so it is
    started when the source is registered or loaded rather than by the first statement that
    needs it. A bundle or config error is raised here; readiness is asked for by
    :func:`ensure_endpoint` / :func:`ensure_endpoint_for_discovery`."""
    _endpoint_replica(source).start()


#: Types whose server takes minutes to first accept a connection (AskAmerica's mounts every
#: schema it serves from object storage), so it is started when the source is saved rather than
#: by the first discovery call or statement that needs it.
STARTED_WHEN_SAVED = frozenset({"govdata"})


def start_when_saved(source: Any) -> None:
    """Start ``source``'s server in the background if its type is one started at save
    (``STARTED_WHEN_SAVED``). A failure to start is logged under the task's name; the discovery
    call or statement that needs the server reports it again."""
    if _source_type(source) not in STARTED_WHEN_SAVED:
        return
    import asyncio

    from provisa.core.connection_loop import spawn_background

    spawn_background(asyncio.to_thread(start_endpoint, source), name=f"pgwire-server:{source.id}")


def serve_for_build(source: Any) -> None:
    """Return once ``source``'s server serves, for a replica build that reads the source through
    the engine. A type whose server takes minutes to start (``STARTED_WHEN_SAVED``) is skipped by
    the engine's attach until it serves, so a build that read it sooner named a catalog nobody
    attached ("Catalog ... does not exist"). The build runs in the background and has no useful
    way to proceed without the server, so it waits -- within the bound of one replica read
    (``LAND_FETCH_SECONDS``) -- and the engine's next attach pass attaches it. Any other type is
    started and waited for by the attach itself."""
    if _source_type(source) not in STARTED_WHEN_SAVED:
        return
    _endpoint_replica(source).use_catalog()  # a build of a registered table uses the source
    ensure_endpoint(source, timeout=LAND_FETCH_SECONDS)


def use_catalog_of(source: Any) -> None:
    """A table of ``source`` was registered: its first use by the engine, so a server started
    when saved (``STARTED_WHEN_SAVED``) has its catalog prepared from now on (REQ-540). Until
    then the server serves its information_schema with no statement held behind that
    preparation. Waits for nothing; any other type is left to its first attach."""
    if _source_type(source) not in STARTED_WHEN_SAVED:
        return
    _endpoint_replica(source).use_catalog()


#: How long a statement waits for a source's server that is still starting, in all: below the
#: default request timeout, so a statement on such a source answers "still starting" by name
#: (503) instead of running out its request (REQ-1824).
STATEMENT_START_WAIT_SECONDS = 20


def _served_by(source_id: str) -> ConnectorReplica | None:
    """The replica the bound org's source is read through; None when this process made none."""
    from provisa.core.org_scope import source_key

    with _ENDPOINTS_LOCK:
        key = _SERVED_BY.get(source_key(source_id))
        return None if key is None else _ENDPOINTS[key]


def refuse_files(source_id: str, tables: Collection[str]) -> bool:
    """:meth:`ConnectorReplica.refuse_files` of the files source ``source_id``; False when no
    server of it runs in this process."""
    replica = _served_by(source_id)
    return replica is not None and replica.refuse_files(tables)


def files_as_read(source_id: str, tables: Collection[str]) -> FilesAsRead | None:
    """:meth:`ConnectorReplica.files_as_read` of the files source ``source_id``; None when no server
    of it runs in this process."""
    replica = _served_by(source_id)
    return None if replica is None else replica.files_as_read(tables)


@contextlib.contextmanager
def asked_read_of(source: Any) -> Iterator[None]:
    """The block the table ``source`` names is read in through an engine's attach, past the engine's
    terminals: asked of as ``ConnectorReplica._asked_read_of`` asks. Asks nothing of a source that
    is not a files source."""
    if _source_type(source) != "files":
        yield
        return
    tables = {source.table_name}
    stood = files_as_read(source.id, tables)
    if stood is None or not refuse_files(source.id, tables):
        raise _not_asked(source.id)
    yield
    if not refuse_files(source.id, tables):
        raise _not_asked(source.id)
    stood.require_unmoved()


def tables_inside(source: Any, names: list[str]) -> list[str]:
    """Of ``names``, the tables ``source``'s running server lists, those a statement may read
    (``ConnectorReplica.tables_inside``): all of them for a source that is not a files source."""
    if _source_type(source) != "files" or not names:
        return names
    replica = _served_by(source.id)
    inside = None if replica is None else replica.tables_inside(names)
    if inside is None:
        raise _not_asked(source.id)
    return inside


def _not_asked(source_id: str) -> ServerLifecycleError:
    """The server stopped since it was started for the read: with none, no file is asked of."""
    return ServerLifecycleError(
        f"the connector server for {source_id!r} stopped as its table was read"
    )


def await_serving(source_id: str, source_type: str, timeout: float) -> None:
    """Return once the server this process started for the source serves, waiting at most
    ``timeout`` seconds; past it ``SourceStillStartingError`` names the source, and a server that
    exited is ``ServerExited`` with its log's end. A type with no server of its own, or a source
    no server was started for, is answered at once: the engine's attach starts it."""
    if source_type not in types_with("pgwire_replica"):
        return
    replica = _served_by(source_id)
    if replica is None:  # no server was started for the source: the engine's attach starts it
        return
    deadline = time.monotonic() + timeout
    while True:
        try:
            replica.require_serving()
            return
        except SourceStillStartingError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.5)


def server_start_errors() -> tuple[type[BaseException], ...]:
    """What starting a source's server, or waiting for it, raises when the source cannot be
    read through it: the server is not serving, its bundle is not available for this host, its
    configuration is incomplete or its crawl settings are refused (one saved before
    CVE-2026-111497 may name Parquet), one of its files is refused, a files table's pattern
    reaches past the source's files, or (AskAmerica) its key is missing or refused. An engine's
    attach treats each as "this table is not queryable now" — logged by name and skipped, so one
    source's server never fails a statement that does not read it."""
    from provisa.federation.askamerica import (
        AskAmericaKeyMissing,
        AskAmericaKeyRefused,
        AskAmericaUnavailable,
        BundleSeedMissing,
    )
    from provisa.file_source.crawl import InvalidCrawl
    from provisa.file_source.files_glob import FileOutsideSourceGlob
    from provisa.file_source.parquet_brotli import ParquetRefused
    from provisa.govdata.subjects import BundleSchemasChanged
    from provisa.runtime_deps.pgwire_bundles import BundleUnavailable

    return (
        FileOutsideSourceGlob,
        ServerNotServing,
        ParquetRefused,
        InvalidCrawl,
        BundleSchemasChanged,
        BundleUnavailable,
        MissingConnectorConfig,
        AskAmericaKeyMissing,
        AskAmericaKeyRefused,
        AskAmericaUnavailable,
        BundleSeedMissing,
    )


#: Whether :func:`stop_all_servers` has been registered to run when this interpreter exits.
#: Registered on the FIRST server start rather than at import, so a process that never attaches a
#: replica registers nothing.
_ATEXIT_REGISTERED = False


def _reap_on_exit() -> None:
    """Make this interpreter's exit stop the servers it started, however it exits.

    A pgwire server is spawned into its OWN session (``start_new_session=True``) so that stopping
    it can signal its whole process group without signalling this process's. The cost of that
    detachment is that it does NOT die with its parent: an interpreter that exits without reaching
    the app's shutdown hook -- a pytest run, a CLI invocation, a server whose supervisor loses
    patience mid-shutdown and sends SIGKILL -- left a JVM running with nobody to stop it, holding
    its port and its parent's inherited stdout. Observed as a Playwright run that never exited
    after its last test passed: the webServer was gone and the JVM it started still held the
    output stream open.

    ``atexit`` is the backstop, not the plan: the app's own shutdown still stops these explicitly
    (provisa/api/app.py), and neither this nor anything else can run on SIGKILL of THIS process.
    """
    global _ATEXIT_REGISTERED
    if _ATEXIT_REGISTERED:
        return
    import atexit

    atexit.register(stop_all_servers)
    _ATEXIT_REGISTERED = True


def _require_inside(source: Any, path: str, table_name: str, file_glob: str | None) -> None:
    """Raise ``FileOutsideSourceGlob`` when ``table_name`` of the files source ``source``, whose
    resolved path is ``path``, reads a file that is not the source's (REQ-788)."""
    from provisa.file_source.cloud_drive import drive_storage_options
    from provisa.file_source.drive_schemes import scheme_of
    from provisa.file_source.files_glob import (
        matched_files,
        require_table_inside,
        split_source_path,
    )

    require_table_inside(path, table_name, file_glob)
    # A drive with no glob has no links to follow: its pattern is enough, and it is not listed.
    if file_glob and (split_source_path(path)[1] is not None or scheme_of(path) is None):
        matched_files(path, file_glob, drive_storage_options(source))


def _require_served_inside(source: Any, table_name: str | None) -> None:
    """Refuse by name ``table_name`` of a files source when it reads a file that is not inside the
    source's path (REQ-788), by the pattern it is registered with or, with none, through a link:
    its server is started without it (``_files_operand``). ``table_name`` is None, or empty, for a
    caller that asks for the source's server and no one table."""
    if not table_name or _source_type(source) != "files":
        return
    from provisa.federation.served_tables import served_glob_tables

    path = _rs(source.path)
    if not path:  # a source of mapping.storage_type names no path and serves no glob table
        return
    globs = {spec["name"]: spec["file_glob"] for spec in served_glob_tables(source.id)}
    _require_inside(source, path, table_name, globs.get(table_name))


def ensure_endpoint(source: Any, *, timeout: float | None = None) -> PortPair:
    """Start (once) the source's Calcite pgwire server and return the endpoint the engine attaches
    (REQ-1690). The server must be healthy before the ATTACH, so an unhealthy start is loud here.

    Every pgwire server counts its tables' rows on its first catalog query, so for every type
    the endpoint is returned only once that is done (``ConnectorReplica.await_catalog``), within
    the same bound as the wait for the port; past it the answer is ``SourceStillStartingError``.

    ``timeout`` (REQ-1824): see ``ConnectorReplica.endpoint``. A type whose server takes
    minutes to start (``STARTED_WHEN_SAVED``) is not waited for by an attach: it was started
    when its source was saved, and until it listens AND its catalog is prepared
    (``ConnectorReplica.await_catalog``) the attach is answered ``SourceStillStartingError`` at
    once rather than holding its caller — and the engine's attach pass — for the wait. Its
    catalog is not prepared for an attach until the source is in use (``use_catalog_of``,
    ``ConnectorReplica.require_serving``, :func:`serve_for_build`)."""
    _require_served_inside(source, getattr(source, "table_name", None))
    replica = _endpoint_replica(source)
    if _source_type(source) not in STARTED_WHEN_SAVED:
        # A server that starts in seconds is waited for -- and its catalog within the same bound.
        # An attach (no timeout) runs on a statement's request, so it waits at most
        # STATEMENT_START_WAIT_SECONDS: past it the server is still starting, which the
        # statement answers by name (await_serving) rather than outliving its request timeout.
        wait = STATEMENT_START_WAIT_SECONDS if timeout is None else timeout
        try:
            ports = replica.endpoint(timeout=wait)
        except ServerLifecycleError as exc:
            raise SourceStillStartingError(source.id) from exc
        replica.await_catalog(ports, wait)
        return ports
    if timeout is None:
        # An attach: answered at once, never holding the engine's attach pass.
        try:
            ports = replica.endpoint(timeout=DISCOVERY_READY_SECONDS)
        except ServerLifecycleError as exc:
            raise SourceStillStartingError(source.id) from exc
        replica.await_catalog(ports, 0)
        return ports
    ports = replica.endpoint(timeout=timeout)
    replica.await_catalog(ports, timeout)  # listening is not yet readable: see await_catalog
    return ports


# REQ-1824: how long a DISCOVERY call (schema/table/column introspection) waits for the bundled
# server before reporting "still starting" instead of hanging the request — a real query keeps
# using SERVER_READY_SECONDS via plain ensure_endpoint()/endpoint(), since it has no useful way to
# proceed without the attach either way.
DISCOVERY_READY_SECONDS = 3


def ensure_endpoint_for_discovery(source: Any) -> PortPair:
    """Like ``ensure_endpoint``, but for a discovery/introspection call only: waits at most
    ``DISCOVERY_READY_SECONDS`` (not the full ``SERVER_READY_SECONDS`` a real query needs) and
    raises ``SourceStillStartingError`` — not ``ServerLifecycleError`` — if the server isn't ready
    yet, so callers can tell "still booting, poll again" apart from a genuine startup failure.
    Never starts a second server: the same cached ``ConnectorReplica`` keeps booting in the
    background regardless of how many discovery calls time out waiting on it."""
    try:
        return ensure_endpoint(source, timeout=DISCOVERY_READY_SECONDS)
    except ServerLifecycleError as exc:
        raise SourceStillStartingError(source.id) from exc


def stop_all_servers() -> None:
    """Stop every pgwire server started for a live attach (app shutdown)."""
    for replica in _ENDPOINTS.values():
        replica.retire()
    _ENDPOINTS.clear()
    _ENDPOINT_USERS.clear()
    _SERVED_BY.clear()


def stop_org_servers(org_id: str) -> None:
    """Stop and forget every server this process started for ``org_id``'s sources (REQ-1992:
    before the org's folder's files are encrypted or decrypted)."""
    with _ENDPOINTS_LOCK:
        mine = [key for key in _ENDPOINTS if key[0] == org_id and key not in _ENDPOINT_USERS]
        # A server several orgs share goes when the last of them stops reading it.
        for key, users in list(_ENDPOINT_USERS.items()):
            users.discard(org_id)
            if not users:
                del _ENDPOINT_USERS[key]
                if key in _ENDPOINTS:
                    mine.append(key)
        replicas = [_ENDPOINTS.pop(key) for key in mine]
        for read_by in [sk for sk in _SERVED_BY if sk[0] == org_id]:
            del _SERVED_BY[read_by]
    for replica in replicas:
        replica.retire()


def stop_endpoint(source_id: str) -> None:
    """Stop and forget one source's pgwire server, if one was ever started (REQ-1690 delete gap).

    ``ensure_endpoint`` starts a server ONCE per source id and caches it in ``_ENDPOINTS`` for the
    life of this process — every later ATTACH (a fresh DuckDB introspection call, a recreated
    source reusing the same id, an edited path/mapping) reuses that same already-running JVM
    without ever rebuilding ``model.json``. Deleting a source must drop this too, or a source
    recreated under the same id keeps serving whatever schema the first server was started with,
    however stale (confirmed live: a deleted-and-recreated `files` source, same name/id/path,
    that was never re-scanned for its new format because the old server was still answering)."""
    from provisa.core.org_scope import source_key

    read_by = source_key(source_id)
    with _ENDPOINTS_LOCK:
        key = _SERVED_BY.pop(read_by, None)
        if key is None:  # no server was ever started for the source
            return
        users = _ENDPOINT_USERS.get(key)
        if users is not None:  # a server several orgs share goes when the last of them stops
            users.discard(read_by[0])
            if users:
                return
            del _ENDPOINT_USERS[key]
        replica = _ENDPOINTS.pop(key)
    # Retired, not closed: a caller still holding it (a start in flight, an index read)
    # starts no server on it that nothing would ever stop (REQ-1824).
    replica.retire()


@contextmanager
def deleting(source_id: str) -> Iterator[None]:
    """While ``source_id`` (in the bound org) is being deleted, no server is started for it
    (``SourceBeingDeleted``): an index walk, an attach pass or a discovery call that asks for it
    mid-delete would otherwise start one after its server was stopped (REQ-1824)."""
    from provisa.core.org_scope import source_key

    key = source_key(source_id)
    with _ENDPOINTS_LOCK:
        _DELETING.add(key)
    try:
        yield
    finally:
        with _ENDPOINTS_LOCK:
            _DELETING.discard(key)


async def load_through_server(source: Any, table: Any) -> list[dict]:
    """The rows of ``table`` read through ``source``'s own server: the one its attach and its
    discovery use (:func:`_endpoint_replica`), so reading it starts no second server."""
    return await _endpoint_replica(source).load(table)


# REQ-2062: its SELECT applies a table's landing filter (ConnectorReplica.load).
load_through_server.applies_landing_filter = True  # type: ignore[attr-defined]


def make_pgwire_loader(
    *,
    resolver: BundleResolver | None = None,
    allocator: PortAllocator | None = None,
    spawn: Callable[..., Any] | None = None,
    health_check: Callable[[str, int], bool] | None = None,
    connect: Callable[[str, int, str], Any] | None = None,
    port_is_free: Callable[[int], bool] | None = None,
    replicas: dict[tuple[str, str], "ConnectorReplica"] | None = None,
) -> Callable[[Any, Any], Any]:
    """Build a TYPE-level ``adapter_loaders`` row-fetch for pgwire-replica sources (REQ-954), fitting
    the ``SourceRowLoader`` adapter seam ``async (source, table) -> list[dict]``. One
    ``ConnectorReplica`` (one server) is created + reused per source id, so several sources of the same
    type each get their own server on its own allocated port (the shared allocator keeps them unique).

    ``replicas`` (REQ-1865): pass the SAME dict given to :func:`make_pgwire_keyed_loader` for this
    type so the whole-table and keyed loaders share one server per source id instead of each
    starting its own -- defaults to a private dict when this loader is built alone."""
    alloc = allocator if allocator is not None else PortAllocator()
    _replicas: dict[tuple[str, str], ConnectorReplica] = replicas if replicas is not None else {}

    async def _load(source: Any, table: Any) -> list[dict]:
        from provisa.core.org_scope import source_key

        key = source_key(source.id)
        replica = _replicas.get(key)
        if replica is None:
            replica = ConnectorReplica(
                _with_served_globs(source),
                resolver=resolver,
                allocator=alloc,
                spawn=spawn,
                health_check=health_check,
                connect=connect,
                port_is_free=port_is_free,
            )
            _replicas[key] = replica
        return await replica.load(table)

    # REQ-2062: its SELECT applies a table's landing filter (ConnectorReplica.load).
    _load.applies_landing_filter = True  # type: ignore[attr-defined]
    return _load


def make_pgwire_keyed_loader(
    *,
    resolver: BundleResolver | None = None,
    allocator: PortAllocator | None = None,
    spawn: Callable[..., Any] | None = None,
    health_check: Callable[[str, int], bool] | None = None,
    connect: Callable[[str, int, str], Any] | None = None,
    port_is_free: Callable[[int], bool] | None = None,
    replicas: dict[tuple[str, str], "ConnectorReplica"] | None = None,
) -> Callable[[Any, Any, list[str], list[tuple[Any, ...]]], Any]:
    """Build a TYPE-level ``keyed_adapter_loaders`` row-fetch for pgwire-replica sources (REQ-1865)
    -- the ``load_keys`` counterpart to :func:`make_pgwire_loader`. Pass the SAME ``replicas`` dict
    (and allocator/resolver/etc.) given to this source's :func:`make_pgwire_loader` call, or a
    second server starts for the same source id."""
    alloc = allocator if allocator is not None else PortAllocator()
    _replicas: dict[tuple[str, str], ConnectorReplica] = replicas if replicas is not None else {}

    async def _load(
        source: Any, table: Any, pk_columns: list[str], keys: list[tuple[Any, ...]]
    ) -> list[dict]:
        from provisa.core.org_scope import source_key

        key = source_key(source.id)
        replica = _replicas.get(key)
        if replica is None:
            replica = ConnectorReplica(
                _with_served_globs(source),
                resolver=resolver,
                allocator=alloc,
                spawn=spawn,
                health_check=health_check,
                connect=connect,
                port_is_free=port_is_free,
            )
            _replicas[key] = replica
        return await replica.load_keys(table, pk_columns, keys)

    return _load


def _engine_endpoint(source: Any) -> tuple[str, int]:
    """The (host, port) an engine's catalog dials for the source's server (``pgwire_endpoint``)."""
    ports = ensure_endpoint(source)
    return engine_visible_host(ports), ports.pgwire_port


def _register_engine_endpoint() -> None:
    from provisa.federation import pgwire_endpoint

    pgwire_endpoint.register(_engine_endpoint)


_register_engine_endpoint()
