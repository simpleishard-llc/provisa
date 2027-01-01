# Copyright (c) 2026 Kenneth Stott
# Canary: 4173ac49-a012-4e8c-b1f1-789ab7e0fb35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A built code host attached by the federation engine as a Postgres catalog (REQ-2100).

A built source's host (provisa/codehost/front.py) speaks pgwire on its one port and serves each
table function as a table, its parameters as ``_nf_`` columns. Each engine attaches it as it
attaches any PostgreSQL server -- DuckDB's postgres extension, Trino's postgresql connector
(trino_connectors.TrinoCodeHostConnector), postgres_fdw -- over TLS, presenting the organisation's
identity (the only certificate the host accepts) and verifying the host by the certificate pinned
when it was paired (sslmode=verify-ca), from files written where the engine reads them. The schema
build writes them (codesource.attach.prepare) and tells the connector where they are and which
schemas each source's tables are registered under (``provisa.schemas``), which the host serves each
function in. Which code tables are attached rather than landed is codesource.attach's.

REQ-2267 part 3: a DEV-mode source's code runs in this process's worker pool, and its PostgreSQL
face is its pgwire sidecar (provisa/codesource/pgwire_sidecar.py), launched like the other pgwire
replicas. Each engine attaches it as it attaches a built host, at the address the sidecar gives
for engines (``Endpoint.engine_host``), in plain PostgreSQL as the other pgwire replicas are
reached: the sidecar is bound to loopback or to the address the deployment names for its engines
alone, and checks no credentials. The schema build tells the connector each dev-mode source's
prepared code and schemas (:meth:`CodeHost.remember_dev`); the attach starts its sidecar on
demand. The sidecar module registers how a sidecar is started here (:func:`register_sidecar`),
since this module is read by the model and the compiler and keeps out of the executor's imports.

Each environment of an organisation holds its own sources (REQ-1529): one id may name another
address, other code or other tables in each. So what a schema build tells the connectors is kept for
the environment it built, and an attach takes what is its own environment's (``active_env``, by
which the app's state is read too).
"""

# Requirements: REQ-2100, REQ-2267, REQ-1529
from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from provisa.compiler.naming import attach_catalog, engine_attach_name
from provisa.federation.connector_base import (
    Capability,
    Connector,
    Mechanism,
    ProbeResult,
    probe_pg_extension,
)

#: The database name a host answers to: it serves one database, its functions.
DATABASE = "code"
USER = "provisa"
#: The directory the app shares with its Postgres engine's server: on the app's side, and where
#: the server reads it (the same directory where both run on one machine).
PG_FILES_ENV = "PROVISA_PG_ENGINE_FILES"
PG_FILES_AT_ENV = "PROVISA_PG_ENGINE_FILES_AT"


def postgres_shares_files() -> bool:
    """Whether the app shares a directory with its Postgres engine's server."""
    return bool(os.environ.get(PG_FILES_ENV)) and bool(os.environ.get(PG_FILES_AT_ENV))


@dataclass(frozen=True)
class Prepared:
    """What the schema build wrote for one environment, as the engine reads it: its organisation's
    certificate and key (PEM, and the key as PKCS-8 DER, the JDBC driver's form); each built
    source's host certificate, by source; and the schemas each source's tables are registered
    under, by source."""

    certificate: str
    key: str
    key_der: str
    roots: dict[str, str] = field(default_factory=dict)
    schemas: dict[str, str] = field(default_factory=dict)

    def root(self, source_id: str) -> str:
        if source_id not in self.roots:
            raise RuntimeError(
                f"code source {source_id!r}: its host's certificate is not recorded; connect it "
                "again"
            )
        return self.roots[source_id]

    def schemas_of(self, source_id: str) -> str:
        if source_id not in self.schemas:
            raise ValueError(f"code source {source_id!r} has no registered table to attach")
        return self.schemas[source_id]


@dataclass(frozen=True)
class DevSource:
    """REQ-2267: a dev-mode source as the engine attaches it: its prepared code
    (codesource.source.Prepared), which its sidecar serves, and the schemas its tables are
    registered under."""

    prepared: Any
    schemas: str


@dataclass(frozen=True)
class ServedCode:
    """What an engine's attach of a dev-mode source's sidecar was made of: the code the sidecar
    serves, what that code reads with (``Prepared.reads_with``: its credential's reference is no
    part of the code, REQ-1914) and the schemas it serves it in. The address is the source's own, and the rest of the
    source's row (its mapping, its base URL) is no part of the attach."""

    connector: CodeHost
    org_id: str
    env: str
    source_id: str
    content_hash: str
    reads_with: str
    schemas: str

    def stands(self) -> bool:
        """Whether the schema build still names the source with this code in these schemas."""
        return self.connector.served_code(self.org_id, self.env, self.source_id) == self


@dataclass(frozen=True)
class Target:
    """Where an engine's attach of a code source dials, and how: ``tls`` is the built host's
    identity (None for a dev-mode source's sidecar, reached in plain PostgreSQL)."""

    host: str
    port: int
    schemas: str
    tls: Prepared | None

    @property
    def sidecar(self) -> str | None:
        """Where this process's own server of the source listens, its sidecar; None for a built
        host, which listens where the source's row says. What an engine keeps across restarts is
        pointed here again by the next process, whose sidecar may have another port."""
        return f"{self.host}:{self.port}" if self.tls is None else None


_lock = threading.Lock()
#: Whose attaches: (engine, source type, organisation, environment).
_Key = tuple[str, str, str, str]
#: What the schema build wrote, by :data:`_Key`: one map, so every instance of a connector -- the
#: engine's, and the Trino catalog registry's (trino_connectors) -- reads it.
_PREPARED: dict[_Key, Prepared] = {}
#: REQ-2267: each dev-mode source the schema build named, by :data:`_Key`.
_DEV: dict[_Key, dict[str, DevSource]] = {}
#: REQ-2267: ``(prepared, source type) -> (host an engine reaches the sidecar by, its port)``,
#: starting it if it is not running. Set by provisa.codesource.pgwire_sidecar at import.
_sidecar: Callable[[Any, str], tuple[str, int]] | None = None
#: REQ-2267: the sources of an organisation's bound environment whose sidecar ended on its own, and
#: how one is started again. Set with :data:`_sidecar`; until then this process has started no sidecar, so none ended.
_ended: Callable[[str], frozenset[str]] | None = None
_restart: Callable[[str, str], None] | None = None


def register_sidecar(
    resolver: Callable[[Any, str], tuple[str, int]],
    ended: Callable[[str], frozenset[str]],
    restart: Callable[[str, str], None],
) -> None:
    global _sidecar, _ended, _restart
    _sidecar, _ended, _restart = resolver, ended, restart


def ended_sidecars() -> frozenset[str]:
    """The bound environment's sources whose sidecar ended on its own (none with no organisation
    bound: a sidecar is an organisation's)."""
    from provisa.core.request_context import current_org

    org_id = current_org.get()
    return frozenset() if org_id is None or _ended is None else _ended(org_id)


def restart_sidecar(source_id: str) -> None:
    """Start the bound environment's source's sidecar again after it ended on its own."""
    if _restart is None:
        raise RuntimeError(f"no sidecar of code source {source_id!r} was started in this process")
    _restart(_org(), source_id)


def sidecar_endpoint(prepared: Any, source_type: str) -> tuple[str, int]:
    """The (host, port) an engine dials for a dev-mode source of ``source_type``'s sidecar,
    started on demand."""
    if _sidecar is None:
        raise RuntimeError(
            f"the pgwire sidecar of code source {prepared.source_id!r} cannot be started: "
            "provisa.codesource.pgwire_sidecar has not been imported in this process"
        )
    return _sidecar(prepared, source_type)


def is_dev(source: Any) -> bool:
    """Whether code source ``source`` is in dev mode, its code in this process's worker: any mode
    but built (remote_sources.mode_of: a mapping naming none is dev)."""
    return (getattr(source, "mapping", None) or {}).get("mode") != "built"


def _org() -> str:
    from provisa.core.request_context import require_current_org

    return require_current_org()


def _env() -> str:
    from provisa.core.request_context import active_env

    return active_env()


def forget_environment(org_id: str, env: str) -> None:
    """Forget what the schema builds of ``org_id``'s environment ``env`` told the connectors: the
    environment is retired."""
    with _lock:
        for named in (_PREPARED, _DEV):
            for key in [k for k in named if k[2:] == (org_id, env)]:
                del named[key]


def forget_source(org_id: str, env: str, source_id: str) -> None:
    """Forget the dev-mode source the schema builds of ``org_id``'s environment ``env`` named: it
    is deleted there."""
    with _lock:
        for key, sources in _DEV.items():
            if key[2:] == (org_id, env):
                sources.pop(source_id, None)


def named_code(org_id: str) -> set[tuple[str, str]]:
    """(source, content) of each dev-mode source as the last schema build of each of ``org_id``'s
    environments here named it."""
    with _lock:
        return {
            (source_id, dev.prepared.content_hash)
            for key, sources in _DEV.items()
            if key[2] == org_id
            for source_id, dev in sources.items()
        }


def _remote(source: Any) -> tuple[str, int]:
    remote = (getattr(source, "mapping", None) or {}).get("remote") or {}
    if not remote.get("host") or not remote.get("port"):
        raise ValueError(f"code source {source.id!r} names no remote host: connect it again")
    from provisa.security import sandbox_egress

    # REQ-2006: a held org's remote host is checked at each attach, as it was when it paired.
    sandbox_egress.require_allowed(remote["host"], int(remote["port"]))
    return remote["host"], int(remote["port"])


class CodeHost:
    """What every engine's attach of a built host shares: the files and schemas the schema build
    wrote, by organisation and environment. ``files_for`` names where this engine reads them
    (codesource.engine_identity)."""

    files_for = ""
    #: A code source's own reach lands it (its worker's rows); a code source asks for this attach
    #: instead, of a built host or of a dev-mode sidecar (FederationEngine.asks_in_place).
    opt_in_reach = True
    #: Whether this engine attaches a BUILT source's host, presenting the organisation's TLS
    #: identity. One that cannot (ClickHouse) attaches dev-mode sidecars alone, and its built
    #: sources keep their type's reach: they land.
    attaches_built = True

    def attaches(self, source: Any) -> bool:
        """Whether this engine attaches ``source`` rather than landing it: a dev-mode source's
        sidecar always, a built source's host where the engine presents the TLS identity."""
        return self.attaches_built or is_dev(source)

    def _key(self, org_id: str, env: str) -> _Key:
        return (getattr(self, "engine", ""), getattr(self, "source_type", ""), org_id, env)

    def remember(self, org_id: str, prepared: Prepared) -> None:
        """What the schema build of ``org_id``'s bound environment wrote."""
        with _lock:
            _PREPARED[self._key(org_id, _env())] = prepared

    def ready(self) -> bool:
        """Whether the bound environment's schema build wrote the identity for this engine."""
        with _lock:
            return self._key(_org(), _env()) in _PREPARED

    def remember_dev(self, org_id: str, sources: dict[str, DevSource]) -> None:
        """REQ-2267: the dev-mode sources of ``org_id``'s bound environment, as its schema build
        last named them."""
        with _lock:
            _DEV[self._key(org_id, _env())] = dict(sources)

    def dev_ready(self, source_id: str) -> bool:
        """Whether the bound environment's schema build named the dev-mode source for this
        engine."""
        with _lock:
            return source_id in _DEV.get(self._key(_org(), _env()), {})

    def served_code(self, org_id: str, env: str, source_id: str) -> ServedCode | None:
        """What an attach of the dev-mode source of ``org_id``'s environment ``env`` is made of
        now; None for one the schema build has not named."""
        with _lock:
            dev = _DEV.get(self._key(org_id, env), {}).get(source_id)
        if dev is None:
            return None
        code = dev.prepared
        return ServedCode(
            self, org_id, env, source_id, code.content_hash, code.reads_with, dev.schemas
        )

    def dev_source(self, source_id: str) -> DevSource:
        org_id = _org()
        with _lock:
            found = _DEV.get(self._key(org_id, _env()), {}).get(source_id)
        if found is None:
            raise RuntimeError(
                f"code source {source_id!r} of organisation {org_id!r}: the schema build has not "
                f"named it for the {getattr(self, 'engine', '')} engine yet"
            )
        return found

    def identity_given(self) -> bool:
        """Whether this engine, one that attaches built hosts (``attaches_built``), can be given
        the identity a built host accepts now. A dev-mode source's sidecar needs none (REQ-2267),
        so an engine that cannot still attaches those, and refuses each built source by name."""
        return True

    def refuse_built(self, source: Any) -> None:
        """Refuse by name the attach of built source ``source`` on an engine that cannot be given
        the identity its host accepts (:meth:`identity_given`)."""
        raise RuntimeError(
            f"code source {source.id!r} is built: the {getattr(self, 'engine', '')} engine "
            "cannot be given the identity its host accepts"
        )

    def target(self, source: Any) -> Target:
        """Where the engine's attach of ``source`` dials: a built source's host over TLS, or a
        dev-mode source's sidecar (REQ-2267), started now if it is not running."""
        if is_dev(source):
            dev = self.dev_source(source.id)
            host, port = sidecar_endpoint(dev.prepared, getattr(self, "source_type"))
            return Target(host, port, dev.schemas, None)
        if not self.identity_given():
            self.refuse_built(source)
        host, port = _remote(source)
        files = self.prepared()
        return Target(host, port, files.schemas_of(source.id), files)

    def prepared(self) -> Prepared:
        org_id = _org()
        with _lock:
            found = _PREPARED.get(self._key(org_id, _env()))
        if found is None:
            raise RuntimeError(
                f"organisation {org_id!r}: its remote-host identity is not written for the "
                f"{getattr(self, 'engine', '')} engine yet (the schema build writes it)"
            )
        return found


def natives_win(connectors: Iterable[Connector]) -> list[Connector]:
    """REQ-2486 (amended 2026-12-26): ``connectors`` without the code host of each type an engine
    reads in place with a connector of its own (Trino's elasticsearch connector, DuckDB's
    postgres scanner). The code host is a type's reach only where the engine has no native
    in-place connector for it; a connector that lands its rows (Trino's PostgreSQL-backed reach
    of an OpenAPI source) reads nothing in place and leaves the code host its reach."""
    listed = list(connectors)
    native = {c.source_type for c in listed if not isinstance(c, CodeHost) and c.reads_in_place}
    return [c for c in listed if not (isinstance(c, CodeHost) and c.source_type in native)]


class DuckDBCodeHostConnector(CodeHost, Connector):
    """DuckDB's postgres extension, its identity in a directory of this process."""

    engine = "duckdb"
    extension = "postgres"
    mechanism = Mechanism.ATTACH_R
    materialized_store = False
    files_for = "process"

    def __init__(self, source_type: str) -> None:
        self.source_type = source_type

    def capability(self) -> Capability:
        return Capability(predicate_pushdown=True)

    async def probe(self, fetch) -> ProbeResult:
        return ProbeResult(True, "the postgres extension, loaded for every Postgres attach")

    def details(self, source: Any) -> dict:
        # Read before the target: code named meanwhile is attached again, never taken for this.
        served = self.served_code(_org(), _env(), source.id) if is_dev(source) else None
        at = self.target(source)
        if at.tls is None:
            security = "sslmode=disable"
        else:
            security = (
                f"sslmode=verify-ca sslrootcert={at.tls.root(source.id)} "
                f"sslcert={at.tls.certificate} sslkey={at.tls.key}"
            )
        dsn = (
            f"host={at.host} port={at.port} dbname={DATABASE} user={USER} {security} "
            f"options='-c provisa.schemas={at.schemas}'"
        )
        from provisa.federation.duckdb_quoting import attach, attach_option

        alias = f"_src_{source.id}"
        return {
            "attach": attach(
                dsn, alias, attach_option("TYPE", "postgres"), attach_option("READ_ONLY")
            ),
            "raw_alias": alias,
            "served_code": served,
        }


class PgCodeHostConnector(CodeHost, Connector):
    """postgres_fdw, its identity in the directory Provisa shares with the engine's server."""

    engine = "postgres"
    mechanism = Mechanism.ATTACH_R
    materialized_store = False
    files_for = "postgres"

    def __init__(self, source_type: str) -> None:
        self.source_type = source_type

    def capability(self) -> Capability:
        return Capability(predicate_pushdown=True)

    async def probe(self, fetch) -> ProbeResult:
        # REQ-2267: postgres_fdw alone; whether built hosts are attached too is per source
        # (identity_given), since a dev-mode source's sidecar needs no identity directory.
        return await probe_pg_extension(fetch, "postgres_fdw", auto_create=True)

    def identity_given(self) -> bool:
        """A built host's identity is written in the directory Provisa shares with the server."""
        return postgres_shares_files()

    def refuse_built(self, source: Any) -> None:
        raise RuntimeError(
            f"code source {source.id!r} is built, and Provisa shares no directory with this "
            "Postgres engine's server for the identity its host accepts: set "
            f"{PG_FILES_ENV} (Provisa's side) and {PG_FILES_AT_ENV} (the server's) to one "
            "directory both reach"
        )

    def details(self, source: Any) -> dict:
        from provisa.federation.pg_quoting import (
            fdw_server_ddl,
            fdw_user_mapping_ddl,
            import_foreign_schema_ddl,
            pg_create_schema,
        )

        at = self.target(source)
        server = engine_attach_name("fdw_codehost", attach_catalog(source))
        local_schema = engine_attach_name("fdw_codehost", attach_catalog(source))
        schema = getattr(source, "schema_name")
        local_schema = f"{local_schema}_{schema}"
        security: list[tuple[str, str | int]] = (
            [("sslmode", "disable")]
            if at.tls is None
            else [
                ("sslmode", "verify-ca"),
                ("sslrootcert", at.tls.root(source.id)),
                ("sslcert", at.tls.certificate),
                ("sslkey", at.tls.key),
            ]
        )
        server_options: list[tuple[str, str | int]] = [
            ("host", at.host),
            ("port", at.port),
            ("dbname", DATABASE),
            *security,
            ("options", f"-c provisa.schemas={at.schemas}"),
        ]
        server_ddl = [
            "CREATE EXTENSION IF NOT EXISTS postgres_fdw",
            fdw_server_ddl(server, "postgres_fdw", server_options),
            # The host signs in by certificate alone, the sidecar checks none: no password.
            fdw_user_mapping_ddl(server, [("user", USER), ("password_required", "false")]),
            pg_create_schema(local_schema),
        ]
        # Where the server dials: pointed on by the process whose sidecar listens elsewhere
        # (pg_runtime._ensure_server).
        listens = {} if at.sidecar is None else {"endpoint": at.sidecar}
        return {
            **listens,
            "attach_ddl": [*server_ddl, import_foreign_schema_ddl(schema, server, local_schema)],
            "local_schema": local_schema,
            "server_ddl_for_copy": server_ddl,
            "server": server,
            "remote_schema": schema,
            # Its foreign tables are never ANALYZEd: postgres_fdw's ANALYZE asks the host
            # pg_relation_size, a storage function it does not answer (the integration run:
            # "Scalar Function with name pg_relation_size does not exist"), and would read the
            # live remote whole to sample it.
            "never_analyzed": True,
        }


def trino_details(connector: CodeHost, source: Any) -> dict:
    """Trino's postgresql connector: a built host with its identity in the engine tree it
    mounts, a dev-mode source's sidecar in plain PostgreSQL (REQ-2267)."""
    from urllib.parse import quote

    at = connector.target(source)
    options = quote(f"-c provisa.schemas={at.schemas}")
    if at.tls is None:
        security = "sslmode=disable"
    else:
        security = (
            f"sslmode=verify-ca&sslrootcert={quote(at.tls.root(source.id))}"
            f"&sslcert={quote(at.tls.certificate)}&sslkey={quote(at.tls.key_der)}"
        )
    url = f"jdbc:postgresql://{at.host}:{at.port}/{DATABASE}?{security}&options={options}"
    return {
        "connection-url": url,
        "connection-user": USER,
        # The host's names are the code's own: mixed case, matched as the engine folds them.
        "case-insensitive-name-matching": "true",
        # Its row estimate is the count it last answered (pg_class.reltuples).
        "statistics.enabled": "true",
    }
