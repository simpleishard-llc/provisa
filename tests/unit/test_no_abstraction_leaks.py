# Copyright (c) 2026 Kenneth Stott
# Canary: ab9f62c9-bf7c-4eb6-8bfc-7ce997c9985c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Regression guard: physical-store/remote-service client libraries must stay behind
the federation, executor, or dedicated source-module abstractions — never imported
directly by callers. See REQ-012 audit plan (abstraction-leak sweep).

Two allowlists per tracked library:
  * OWNERS — the module(s) allowed to import the driver directly, because they *are*
    the abstraction boundary for that physical store.
  * ACCEPTED_OUT_OF_SCOPE — files that import a driver for a self-contained concern
    that is not "federated querying" (CDC signal consumption, subscription/live
    delivery, caching, ACL, health checks, Provisa's own served protocol) — there is
    no second implementation to abstract behind, so routing them through the source
    owner would be a fake abstraction. Each entry is commented with why.
"""

from __future__ import annotations

import ast
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

PROVISA_ROOT = Path(__file__).resolve().parents[2] / "provisa"

# library import root -> files allowed to import it directly (the abstraction owners)
OWNERS: dict[str, set[str]] = {
    "duckdb": {
        "provisa/federation/duckdb_extensions.py",
        "provisa/federation/duckdb_backend.py",
        "provisa/federation/duckdb_runtime.py",
        "provisa/federation/backend.py",
        "provisa/executor/drivers/duckdb_driver.py",
        # REQ-2194: the DuckDB driver's Arrow reader (duckdb_driver and duckdb_runtime import it);
        # it raises a reader error met mid-stream as the duckdb exception the statement run raises.
        "provisa/executor/drivers/duckdb_arrow.py",
        # REQ-1730: a scratch in-memory DuckDB connection is the only available reader for a
        # source type DuckDB reaches only by community extension (firebird/airport) and no other
        # engine reaches at all — there is no separate Python client library for either wire
        # protocol in this codebase.
        "provisa/events/source_loader.py",
        # A scratch in-memory DuckDB connection with S3 access via CREATE SECRET — reads Hive-on-S3
        # data, not federating through the live engine connection.
        "provisa/hive/fetch.py",
        # REQ-1901: the flock-serialized materialize-store broker — every DuckDB-store operation
        # opens its own transient `duckdb.connect(":memory:")`, ATTACHes the store file under the
        # sentinel lock, and closes; this is the one place that connection is opened, by design.
        "provisa/federation/materialize_broker.py",
        # REQ-1994: a scratch in-memory DuckDB holding the one row a mail-source write names, to
        # evaluate the governed WHERE over it exactly as SQL does -- no engine, no store.
        "provisa/federation/mail_write.py",
        # REQ-2100: a built code host's front end, carried as it is into the image, imports nothing
        # of Provisa's: its scratch in-memory DuckDB applies a read's residual to the function's
        # Arrow batches (residual.py) and answers pgwire's catalog over them (pgfront.py).
        "provisa/codehost/residual.py",
        "provisa/codehost/pgfront.py",
        # REQ-2100, REQ-2194: the DuckDB form every DuckDB answering a statement runs, carried into
        # every image beside residual.py: it reads DuckDB's exception classes to raise an error its
        # Arrow reader met mid-stream as DuckDB raises it (engine_error; duckdb_arrow and residual).
        "provisa/codehost/duckdb_sql.py",
        # REQ-2068: a scratch in-memory DuckDB ATTACHes a regions demo's seed file and a region's
        # PostgreSQL store and copies tables between them -- no engine, no org, no query path.
        "provisa/api/demo_region_seed.py",
        # REQ-2091: a scratch in-memory DuckDB with the fake functions computes a sample's fakes
        # by the faked projection, beside its real values, for the leak-rate check -- no engine,
        # no store, nothing leaves the process.
        "provisa/fakes/adequacy.py",
        # REQ-039 (lead decision 2026-12-19): a scratch in-memory DuckDB, opened through
        # core.engine_memory, reads a statement's own query over the rows a write in two steps
        # returned, as PostgreSQL reads it over its one write's -- no engine, no store; it reads
        # DuckDB's exception class to refuse by name, before writing, a query it cannot read.
        "provisa/pgwire/keyed_writes.py",
        # REQ-2006: the one door every DuckDB database is opened through -- capped by the
        # deployment's engine.duckdb_memory_limit, and kept while open for the leak probe's reading.
        "provisa/core/engine_memory.py",
    },
    "trino": {
        "provisa/federation/trino_types.py",  # REQ-1678: the connection/exception alias leaf
        "provisa/federation/trino_lifecycle.py",
        "provisa/federation/backend.py",
        "provisa/executor/trino.py",
        "provisa/executor/trino_write.py",
    },
    "clickhouse_connect": {
        "provisa/federation/clickhouse_runtime.py",
        "provisa/executor/drivers/clickhouse.py",
    },
    "clickhouse_driver": {
        "provisa/federation/clickhouse_runtime.py",
    },
    "snowflake.connector": {
        "provisa/federation/snowflake_runtime.py",
        "provisa/executor/drivers/snowflake.py",
        # Horizon publishing maps the connector's own error class; the publisher IS the owner of
        # that surface (REQ-1372), the way the runtime owns the connection.
        "provisa/api/metadata_export/snowflake_horizon.py",
    },
    "snowflake.sqlalchemy": set(),
    "databricks.sql": {
        # The direct driver owns its connector, as the ClickHouse and Snowflake drivers do: it maps
        # the connector's own connection-level error classes to decide a pooled connection is dead.
        "provisa/executor/drivers/databricks.py",
        # Unity Catalog publishing maps the connector's own error class to report a refused
        # statement against its product, as Horizon does for Snowflake's (REQ-2117).
        "provisa/api/metadata_export/unity_catalog.py",
        # The engine runtime maps the connector's errors to a refused statement or a lost
        # warehouse (REQ-778), as clickhouse_runtime and snowflake_runtime do for theirs.
        "provisa/federation/databricks_runtime.py",
    },
    "google.cloud.bigquery": {
        # The direct BigQuery driver — uses the client's own bq_to_arrow_field (REQ-2194)
        # to build the Arrow schema from the job's result schema, so the cast matches
        # exactly what the library's own page-fetching produces.
        "provisa/executor/drivers/bigquery.py",
        # The BigQuery engine's runtime — sends a statement's values as typed query parameters
        # with the client's own typing, as the direct driver does (REQ-913).
        "provisa/federation/bigquery_runtime.py",
    },
    "asyncpg": {
        "provisa/federation/connector_postgres.py",
        # Raw wire-byte DataRow passthrough (REQ-1863) — deliberately bypasses asyncpg's own
        # row-decoding for a source/engine that's genuinely Postgres, relaying DataRow bytes
        # unmodified; a distinct capability from the row-decoded federation drivers above, so it
        # owns its own asyncpg connections rather than routing through them.
        "provisa/pgwire/pg_passthrough.py",
        # self-connects to Provisa's own pgwire endpoint for the LAND-via-SELECT
        # flow — not a leak into an external physical store.
        "provisa/federation/pgwire_replica.py",
    },
    "psycopg": {
        # REQ-052/REQ-1882: the DIRECT postgres source driver — psycopg 3's extended protocol keeps
        # per-connection server-side prepared statements (psycopg2 has none).
        "provisa/executor/drivers/postgresql.py",
        # REQ-828/REQ-1882: the control-plane store abstraction — JSONB parameter wrapping, the
        # COPY field rendering, and the LISTEN/NOTIFY listener thread's own connection.
        "provisa/core/database.py",
        "provisa/federation/pg_runtime.py",
        "provisa/federation/pg_backend.py",
        # REQ-1915: the PostgreSQL store's replica write face — one COPY ... FROM STDIN held
        # open for a build (psycopg 3's ``cursor.copy``; psycopg2 has no row-wise COPY writer).
        "provisa/federation/replica_target.py",
        # REQ-929: a PostgreSQL source's logical replication slot, read by its background
        # listener on a connection of its own -- not a statement the source's pooled DIRECT
        # driver runs under a request's deadline.
        "provisa/subscriptions/pg_logical.py",
    },
    "psycopg_pool": {
        # The DIRECT postgres source driver's one shared, thread-safe pool per source.
        "provisa/executor/drivers/postgresql.py",
    },
    "psycopg2": {
        "provisa/federation/pg_runtime.py",
        # REQ-2171: the readers of the PostgreSQL engine's connections and of the URL engines' over
        # psycopg2: no connection of its own.
        "provisa/federation/psycopg2_reads.py",
        "provisa/federation/pg_backend.py",
        "provisa/core/trino_system_catalogs.py",
    },
    "sqlite3": {
        "provisa/federation/connector_sqlite.py",
        # snapshots the control-plane file with sqlite3's own online-backup API before DuckDB
        # attaches it — reading Provisa's own store, not federating an external one.
        "provisa/federation/duckdb_runtime.py",
    },
    "aiosqlite": set(),
    "motor": set(),
    "pymongo": {
        # REQ-1730: the native (non-Trino) MongoDB source reader, mirroring redis/fetch.py's own
        # role — an adapter loader for materializing a mongodb source under an engine with no
        # live connector for it.
        "provisa/mongodb/fetch.py",
    },
    "redis": {
        "provisa/cache/store.py",  # caching feature, not a federated source — see Context
        "provisa/api/admin/system_health.py",  # health-check ping, not a federated source
        "provisa/redis/fetch.py",  # REQ-1675: the native (non-Trino) Redis source reader
    },
    "grpc": {
        "provisa/grpc_remote/executor.py",
        "provisa/source_adapters/grpc_remote_adapter.py",
        "provisa/executor/function_dispatch.py",
        # dynamic gRPC reflection-based invocation/introspection for API-source
        # registration — a distinct concern from the structured pb2 execution path
        # above; both are legitimate owners of raw grpc usage, not duplicates.
        "provisa/api_source/caller.py",
        # REQ-2272: the Spark source's direct driver. Spark Connect is a gRPC protocol and Provisa
        # speaks it itself, with no Spark client, so this driver owns that connection's channel.
        "provisa/executor/drivers/spark_connect.py",
        # Provisa's own served gRPC protocol (not a remote-source client) — same
        # "listening" pattern as bolt/pgwire/flight/MCP — plus its internal client.
        "provisa/grpc/reflection.py",
        "provisa/grpc/server.py",
        "provisa/grpc/auth.py",  # auth interceptors for the served protocol, same owner family
        "provisa/grpc/redaction.py",  # the served protocol's error-redacting interceptor
        "provisa/security/mtls.py",  # builds the served protocol's mTLS server credentials
        "provisa/auth/approval_pb2_grpc.py",
        "provisa/auth/approval_hook.py",
    },
    "confluent_kafka": set(),
    "aiokafka": {
        "provisa/kafka/source.py",  # kafka as federated source, per owner map
        # REQ-1730: the native (non-Trino) Kafka source reader, mirroring source.py's own role —
        # an adapter loader for materializing a kafka source under an engine with no live
        # connector for it (draining a topic from earliest offset, not delivery/sink work).
        "provisa/kafka/fetch.py",
        # The product's producer (change events, sinks, live outputs): delivery through the one
        # Kafka client the product ships, not federated querying.
        "provisa/kafka/producer.py",
        # REQ-1733: where a table's landing stopped on its topic, committed and read back as a
        # consumer group's offsets, so its listener or pipeline starts there.
        "provisa/kafka/landed_offsets.py",
    },
    "kafka": set(),
    "aiomysql": {
        "provisa/federation/connector_mysql.py",
    },
    "aioodbc": {
        "provisa/federation/connector_mssql.py",
    },
    # REQ-1882: the DIRECT mysql/sqlserver source drivers use sync DBAPIs behind one shared,
    # thread-safe pool per source (every request runs on its own thread).
    "pymysql": {
        "provisa/executor/drivers/mysql.py",
        # REQ-2415: the Rust driver writes a statement's values with PyMySQL's escaping and
        # raises PyMySQL's errors, so its answers and failures are the PyMySQL driver's.
        "provisa/executor/drivers/mysql_rust.py",
    },
    "pyodbc": {
        "provisa/executor/drivers/sqlserver.py",
        "provisa/executor/drivers/mssql_warehouse.py",
        "provisa/federation/mssql_warehouse_runtime.py",
    },
}

# files that import a tracked driver for a concern outside the "federated querying"
# abstraction boundary entirely — accepted, not owners, still must be declared
ACCEPTED_OUT_OF_SCOPE: dict[str, str] = {
    "provisa/subscriptions/kafka_provider.py": (
        "CDC-signal consumption (aiokafka) — self-contained, not federated querying"
    ),
    "provisa/subscriptions/mongo_provider.py": (
        "CDC-signal consumption (motor) — self-contained, not federated querying"
    ),
    "provisa/subscriptions/debezium_provider.py": (
        "CDC-signal consumption (aiokafka) — self-contained, not federated querying"
    ),
    "provisa/subscriptions/trino_polling_provider.py": (
        "CDC-signal consumption (trino) — self-contained, not federated querying"
    ),
    "provisa/core/redis_factory.py": "redis-as-cache connection factory, not a federated source",
    "provisa/core/org_provisioning.py": "redis ACL provisioning, not a federated source",
}


def _iter_py_files():
    for path in PROVISA_ROOT.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        rel = path.relative_to(PROVISA_ROOT.parent).as_posix()
        yield rel, path


def _is_type_checking_guard(test: ast.expr) -> bool:
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    if isinstance(test, ast.Attribute):
        return test.attr == "TYPE_CHECKING"
    return False


def _imported_top_level_libs(tree: ast.Module) -> set[str]:
    """Collect every imported library anywhere in the file (module-level, function-local,
    inside try/except — lazy-import is an established, deliberate pattern here), except
    inside ``if TYPE_CHECKING:`` blocks, which are type-only and never execute."""
    found: set[str] = set()

    def visit(node: ast.AST) -> None:
        if isinstance(node, ast.If) and _is_type_checking_guard(node.test):
            for child in node.orelse:
                visit(child)
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                found.add(node.module)
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    return found


def _matches_lib(imported: str, lib: str) -> bool:
    return imported == lib or imported.startswith(lib + ".")


def test_no_direct_driver_imports_outside_owners():
    violations = []
    for rel, path in _iter_py_files():
        if rel in ACCEPTED_OUT_OF_SCOPE:
            continue
        tree = ast.parse(path.read_text(), filename=rel)
        imported = _imported_top_level_libs(tree)
        for lib, owners in OWNERS.items():
            if rel in owners:
                continue
            if any(_matches_lib(name, lib) for name in imported):
                violations.append(f"{rel} imports {lib!r} directly (not an owner)")
    assert not violations, "Abstraction leak(s):\n" + "\n".join(violations)


def test_accepted_out_of_scope_files_still_exist():
    missing = [rel for rel in ACCEPTED_OUT_OF_SCOPE if not (PROVISA_ROOT.parent / rel).exists()]
    assert not missing, f"Accepted-out-of-scope entries reference missing files: {missing}"


def test_owner_files_still_exist():
    missing = []
    for owners in OWNERS.values():
        for rel in owners:
            if not (PROVISA_ROOT.parent / rel).exists():
                missing.append(rel)
    assert not missing, f"Owner allowlist references missing files: {missing}"


# ---------------------------------------------------------------------------
# Behavioral check: isolated_sync() yields an EngineSession, never a raw driver
# connection.
# ---------------------------------------------------------------------------


class _FakeRuntime:
    def __init__(self):
        self.connection = MagicMock(name="raw_driver_connection")
        # the lock the cache terminal holds on ``connection`` (none for this runtime)
        self.connection_lock = nullcontext()

    def ensure_materialize_attached(self):
        return "materialize"


def test_native_backend_isolated_sync_yields_engine_session_not_raw_connection():
    from provisa.federation.native_backend import NativeEngineBackend
    from provisa.executor.session import EngineSession

    class _FakeNativeBackend(NativeEngineBackend):
        def __init__(self):  # avoids real engine wiring
            self._runtime = _FakeRuntime()
            # the session carries the engine's dialect, read off the backend's engine
            self.engine = SimpleNamespace(native_store="duckdb", name="duckdb")

        def _runtime_for(self, state):
            return self._runtime

    backend = _FakeNativeBackend()
    with backend.isolated_sync(SimpleNamespace()) as session:
        assert isinstance(session, EngineSession)
        assert not isinstance(session, MagicMock)
