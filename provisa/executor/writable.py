# Copyright (c) 2026 Kenneth Stott
# Canary: 1e7c9a52-4b38-4d75-8e02-2c7a0d4f9d22
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The single source of truth for the write path: which source types are writable, and by which route.

A mutation can reach a source four ways, in DESCENDING preference (native → sqlalchemy → pgwire
server → engine):

1. NATIVE     — a bespoke async driver (asyncpg/aiomysql/…) runs the mutation directly. Requires the
                driver's dependency to import AND a SQLGlot write dialect (the mutation is compiled to
                PG-canonical SQL then transpiled to the source's dialect before it reaches the driver).
2. SQLALCHEMY — the generic SQLAlchemy fallback driver, for a type with no native driver. Same two
                gates (DBAPI installed + SQLGlot dialect); broadens the set to any SQLAlchemy dialect.
3. PGWIRE     — the source's own bundled pgwire server (REQ-1946): a SharePoint, Salesforce or
                ServiceNow (REQ-1954) source is written through the PostgreSQL driver connected to that server's endpoint
                (``api/data/pgwire_write.py``), on the DIRECT terminal like routes 1 and 2. The
                route does not depend on the serving engine: where the engine reads the source
                through a connector of its own (Trino), the server runs for writes alone.
4. ENGINE     — the federation engine writes upstream through a write-capable ATTACH connector
                (postgres_fdw, DuckDB/the engine ATTACH — Capability.write). The engine executes the
                mutation in ITS OWN dialect against the attached/foreign table, so no per-source
                SQLGlot gate applies; the only gate is the connector declaring write support. This is
                the only route that can reach a source with no direct driver AND no SQLGlot dialect
                (e.g. a NoSQL source exposed as a writable relation by its connector).

``resolve_write_path`` returns the highest-preference available route (or None). The direct predicates
(``is_writable`` = native-or-sqlalchemy) remain for callers that only care about the driver path.
"""

from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING

from provisa.core.source_type_descriptor import declared, dialects, types_with
from provisa.executor.drivers.registry import (
    has_driver,
    has_native_driver,
    has_sqlalchemy_fallback,
)

if TYPE_CHECKING:
    from provisa.federation.engine import FederationEngine


class WritePath(str, Enum):  # REQ-229, REQ-842
    NATIVE = "native"  # bespoke async driver, direct
    SQLALCHEMY = "sqlalchemy"  # generic SQLAlchemy fallback, direct
    PGWIRE = "pgwire"  # the source's own bundled pgwire server, on the PostgreSQL driver
    ENGINE = "engine"  # federation engine writes upstream via a write-capable connector
    API = "api"  # REQ-1994: a mail source's calendar and task writes, made through its API


# What each source type can write is its descriptor's (REQ-2251): ``pgwire_server_written``
# (REQ-1946: written through its own bundled pgwire server; ``files`` and ``splunk`` have such a
# server too, and it reads only), ``pgwire_server_returns_rows`` (REQ-1954, REQ-2069: that server
# answers each write with the rows it wrote), ``api_written`` (REQ-1994: the events, attendees and
# tasks of a mail source, written through the provider's API by ``federation.mail_write``),
# ``write_returns_no_rows``, ``runs_with_write`` and ``write_refused_forms`` (below).


# Whether a write on each route can hand back the rows it wrote (a ``RETURNING`` clause). The
# Salesforce server's release (engine-v0.108.0) is said to take ``RETURNING``, and that has not
# been run against a live org; the SharePoint server's release does not take it (REQ-1946). PGWIRE
# becomes True here, and nothing else changes, once both servers are seen to return written rows.
_ROUTE_RETURNS_WRITTEN_ROWS: dict[WritePath, bool] = {
    WritePath.NATIVE: True,
    WritePath.SQLALCHEMY: True,
    WritePath.PGWIRE: False,
    WritePath.ENGINE: True,
    WritePath.API: False,
}


# The statement forms a write route does not carry, beyond the plain INSERT, UPDATE and DELETE
# every route takes. A source's pgwire server writes one sObject or list per statement and
# commits it as it runs: no ON CONFLICT, no UPDATE ... FROM, no DELETE ... USING (it answers
# each 0A000), and its contract names neither MERGE nor TRUNCATE.
# ``with_write`` (REQ-039) is a write whose governed form leads with a WITH: the key-set read stage
# 2 puts before an UPDATE or DELETE that reads beyond its target, or the write held in a CTE whose
# RETURNING is read (``WITH w AS (<write> RETURNING ...) SELECT ... FROM w``). A route refusing it
# takes the same write in two steps -- the keys and new values read as any read is, then a plain
# write by key -- never as one statement.
WRITE_FORMS: frozenset[str] = frozenset(
    {"on_conflict", "update_from", "delete_using", "merge", "truncate", "with_write"}
)
_ROUTE_REFUSED_FORMS: dict[WritePath, frozenset[str]] = {
    WritePath.NATIVE: frozenset(),
    WritePath.SQLALCHEMY: frozenset(),
    WritePath.PGWIRE: WRITE_FORMS,
    WritePath.ENGINE: frozenset(),
    WritePath.API: WRITE_FORMS,
}


# What a source type's own SQL lacks, beside its route's, is its descriptor's. REQ-1981: Athena has
# no RETURNING, so a write returns no rows (``write_returns_no_rows``); nor ON CONFLICT, UPDATE ...
# FROM, DELETE ... USING or TRUNCATE (``write_refused_forms``; MERGE it takes, on an Iceberg table:
# ``write_capability``). REQ-2000: a Qdrant write returns no rows; it takes ON CONFLICT on the point
# id as an upsert (its driver refuses any other conflict clause by name), and none of UPDATE ...
# FROM, DELETE ... USING, MERGE or TRUNCATE.
# REQ-039: the source types whose own SQL runs a WITH-led write -- a leading WITH on an UPDATE or
# DELETE, and a data-modifying statement inside a CTE -- on a direct route (``runs_with_write``).
# Every other type, and the engine route (Trino and DuckDB take neither), refuses ``with_write`` and
# is written in two steps. MySQL and its kin, SQLite, DuckDB, SQL Server, Oracle, Snowflake,
# BigQuery, ClickHouse, Databricks, Redshift and Greenplum (whose writable CTEs are not those of a
# current PostgreSQL) are among them.
_DIRECT_ROUTES: frozenset[WritePath] = frozenset({WritePath.NATIVE, WritePath.SQLALCHEMY})


def is_api_written(source_type: str | None) -> bool:
    """Whether ``source_type``'s writes are made through the provider's API (REQ-1994)."""
    return source_type in types_with("api_written")


def has_pgwire_server_write(source_type: str | None) -> bool:
    """Whether ``source_type`` is written through its own bundled pgwire server (REQ-1946),
    whatever drivers this process has."""
    return source_type in types_with("pgwire_server_written")


def is_written_through_pgwire_server(source_type: str) -> bool:
    """Whether ``source_type``'s write route is its own pgwire server — the ONE predicate that
    decides it (REQ-1946). The server speaks the PostgreSQL wire, so the route needs that driver."""
    return has_pgwire_server_write(source_type) and has_native_driver("postgresql")


def sqlglot_write_dialect(source_type: str) -> str | None:
    """The SQLGlot write dialect for ``source_type``, or None when SQLGlot cannot emit it.

    Resolves the source type to its dialect name (its descriptor's) and confirms SQLGlot
    recognizes it — an unmapped type, or a name SQLGlot does not know, yields None (no guess).
    """
    dialect = dialects().get(source_type)
    if dialect is None:
        return None
    from sqlglot.dialects.dialect import Dialect

    try:
        Dialect.get_or_raise(dialect)
    except ValueError:  # sqlglot raises ValueError for an unknown dialect name
        return None
    return dialect


def is_writable(source_type: str) -> bool:
    """Whether the direct write path can mutate ``source_type``: native driver AND SQLGlot dialect."""
    return has_driver(source_type) and sqlglot_write_dialect(source_type) is not None


def writable_source_types() -> list[str]:
    """Every source type the direct write path can mutate (both gates satisfied)."""
    return [t for t in dialects() if is_writable(t)]


def _writes_upstream(connector: object) -> bool:
    """Whether ``connector`` writes the SOURCE: a live read-write attach (Mechanism.ATTACH_RW) that
    declares write support. A land connector's ``write`` is its own replica store, never the
    source the replica was copied from."""
    from provisa.federation.connector_base import Mechanism

    return (
        getattr(connector, "mechanism", None) == Mechanism.ATTACH_RW
        and connector.capability().write  # type: ignore[attr-defined]
    )


def is_writable_via_engine(source_type: str, engine: FederationEngine) -> bool:
    """Whether ``source_type`` can be written through the engine's connector.

    The engine executes the mutation in its own dialect against the attached/foreign table, so no
    per-source SQLGlot gate applies — the sole gate is a live read-write attach of the source.
    """
    connector = engine.connectors.get(source_type)
    return connector is not None and _writes_upstream(connector)


def engine_writable_source_types(engine: FederationEngine) -> set[str]:
    """The source types the engine can write upstream through a write-capable connector."""
    return {t for t, c in engine.connectors.items() if _writes_upstream(c)}


def resolve_write_path(
    source_type: str, engine: FederationEngine | None = None
) -> WritePath | None:
    """The highest-preference write route for ``source_type``, or None if unwritable.

    Preference order is native → sqlalchemy → pgwire server → engine: a bespoke driver is fastest and best-tuned; the
    SQLAlchemy fallback fills driver gaps; the engine route is last, used when there is no direct
    driver at all (and it alone can reach a source with no SQLGlot dialect). ``engine`` is required to
    consider the ENGINE route.
    """
    has_dialect = sqlglot_write_dialect(source_type) is not None
    if has_native_driver(source_type) and has_dialect:
        return WritePath.NATIVE
    if has_sqlalchemy_fallback(source_type) and has_dialect:
        return WritePath.SQLALCHEMY
    if is_written_through_pgwire_server(source_type):
        return WritePath.PGWIRE
    if is_api_written(source_type):
        return WritePath.API
    if engine is not None and is_writable_via_engine(source_type, engine):
        return WritePath.ENGINE
    return None


def is_writable_on(source_type: str, engine: FederationEngine | None = None) -> bool:
    """Whether ``source_type`` is writable by ANY route (direct driver, or engine when supplied)."""
    return resolve_write_path(source_type, engine) is not None


def write_returns_rows(source_type: str, engine: FederationEngine | None = None) -> bool:
    """Whether a write to ``source_type`` can return the rows it wrote — the flag of its write
    route (``_ROUTE_RETURNS_WRITTEN_ROWS``), or on the pgwire route its own server's
    (``pgwire_server_returns_rows``), unless the type's own SQL cannot (``write_returns_no_rows``).
    A source with no write route returns none."""
    route = resolve_write_path(source_type, engine)
    if route is None or source_type in types_with("write_returns_no_rows"):
        return False
    return _ROUTE_RETURNS_WRITTEN_ROWS[route] or (
        route is WritePath.PGWIRE and source_type in types_with("pgwire_server_returns_rows")
    )


def write_refused_forms(source_type: str, engine: FederationEngine | None = None) -> frozenset[str]:
    """The statement forms (``WRITE_FORMS``) a write to ``source_type`` does not carry — its
    write route's own (``_ROUTE_REFUSED_FORMS``) and its type's (``write_refused_forms``). A source
    with no write route refuses none here: it takes no write at all."""
    route = resolve_write_path(source_type, engine)
    if route is None:
        return frozenset()
    refused = _ROUTE_REFUSED_FORMS[route] | declared("write_refused_forms").get(
        source_type, frozenset()
    )
    if route not in _DIRECT_ROUTES or source_type not in types_with("runs_with_write"):
        refused |= {"with_write"}  # REQ-039: written in two steps
    return refused
