# Copyright (c) 2026 Kenneth Stott
# Canary: 7a3e9c15-0b84-4d62-9f17-c5e2a8b0d463
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which data writes a registered table's source can take — the one place it is decided.

A table offers ``insert``, ``update`` and ``delete`` (a pgwire ``COPY … FROM STDIN`` is an insert)
only as far as its source can carry them. The answer is computed here once per table when the model
loads, carried on the table's record (``write_ops``), and read everywhere a write is offered or
admitted: the write admission refuses an operation the table does not offer, naming the table and
the operation, before any right is checked; GraphQL offers a mutation field, and gRPC an insert RPC,
only for the operations the table offers; the admin table page shows them.

* A view or materialized view takes no writes.
* The model catalog's own tables (the meta and ops domains, read from the control plane's own
  sources) take none: a write there would change the model without the model store — its
  dependency refusals, origin and the rights a role may be granted.
* A remote API's tables (GraphQL, OpenAPI, gRPC) take no table writes: a remote write is one of the
  remote's operations, registered as a command.
* A SharePoint, Salesforce or ServiceNow source takes all three through its own pgwire server,
  whatever engine serves its reads (REQ-1946, REQ-1954).
* A Google Workspace or Microsoft 365 source takes all three on its ``events``,
  ``event_attendees`` and ``tasks`` tables, through the provider's API, and none on any other
  (REQ-1994).
* A source with no write route (``executor/writable.resolve_write_path``) takes none.
* A SQLite or DuckDB file in a remote location (https, s3, gs, az) is attached read-only and takes
  none (REQ-1997).
* An Athena table takes all three when it is an Iceberg table, and inserts only otherwise (a Hive
  table), its format recorded when it is registered (REQ-1981).
* A Spark table takes all three when its format keeps versions (Delta, Iceberg, Hudi), inserts
  only in any other format (Parquet, ORC, Hive and the like), and none when it is a view of the
  cluster's catalog; its format is recorded when it is registered, and a refusal names it
  (REQ-2272).
* An append-only store takes inserts only: ClickHouse (its UPDATE and DELETE are asynchronous
  mutations), Iceberg and Delta Lake, a Kafka topic (a produce) and an ingest stream.
* Every other writable source takes all three.

Whether a write can return the rows it wrote is its route's flag, decided here beside the
operations (:func:`table_write_returns_rows`) and carried the same way (``write_returns_rows``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from provisa.executor.writable import (
    is_api_written,
    resolve_write_path,
    write_refused_forms,
    write_returns_rows,
)

if TYPE_CHECKING:
    from provisa.federation.engine import FederationEngine

WRITE_OPS: tuple[str, ...] = ("insert", "update", "delete")
#: REQ-1981: an Athena table's format (``registered_tables.table_format``) that takes every write.
ICEBERG = "iceberg"
# Sources that take new rows only. Cassandra through the engine (REQ-910): Trino's connector
# inserts, has no UPDATE, and deletes only by whole partition key.
_INSERT_ONLY = frozenset({"cassandra", "clickhouse", "iceberg", "delta_lake", "kafka", "ingest"})
_REMOTE_API = frozenset({"graphql_remote", "openapi", "grpc_remote"})
#: REQ-1997: the file databases, which a remote location attaches read-only.
_FILE_DATABASES = frozenset({"sqlite", "duckdb"})
#: REQ-2272: a Spark table's format (``registered_tables.table_format``, its catalog's provider,
#: lower case, or ``view``) and the formats that take every write.
SPARK = "spark"
SPARK_VIEW = "view"
_SPARK_VERSIONED = frozenset({"delta", "iceberg", "hudi"})
# The control plane's own sources: the model catalog and the operations log are read from them.
CONTROL_PLANE_SOURCE_IDS = frozenset({"provisa-admin", "provisa-otel"})


def table_write_ops(
    table: dict[str, Any],
    source_type: str | None,
    engine: "FederationEngine | None",
    *,
    source_path: str | None,
) -> frozenset[str]:
    """The data writes ``table`` (a registered table record) can take, given its source's type
    and path (None for a view, which has no source of its own, and for a source with no path)."""
    if table.get("view_sql") or source_type is None or source_type in _REMOTE_API:
        return frozenset()
    if source_type in _FILE_DATABASES and _remote(source_path):
        return frozenset()  # REQ-1997: attached read-only where it is
    if table.get("source_id") in CONTROL_PLANE_SOURCE_IDS:
        return frozenset()
    if resolve_write_path(source_type, engine) is None:
        return frozenset()
    if is_api_written(source_type):
        from provisa.core.canonical_mail import WRITABLE_COLUMNS

        return frozenset(WRITE_OPS) if table.get("table_name") in WRITABLE_COLUMNS else frozenset()
    if source_type in _INSERT_ONLY:
        return frozenset({"insert"})
    if source_type == "qdrant" and table.get("query_template"):
        # REQ-2000: a Qdrant search is read under its arguments; points are written to a
        # collection table.
        return frozenset()
    if source_type == "athena" and table.get("table_format") != ICEBERG:
        # REQ-1981: Athena changes or removes rows only of an Iceberg table; a Hive table takes
        # inserts alone.
        return frozenset({"insert"})
    if source_type == SPARK:
        return _spark_write_ops(table.get("table_format"))
    return frozenset(WRITE_OPS)


def _spark_write_ops(table_format: str | None) -> frozenset[str]:
    """REQ-2272: what a Spark table takes, by its recorded format."""
    if table_format in _SPARK_VERSIONED:
        return frozenset(WRITE_OPS)
    if table_format is None or table_format == SPARK_VIEW:
        # A view takes no writes; a table whose format was not recorded is not known to take any.
        return frozenset()
    return frozenset({"insert"})


def table_write_limit(table: dict[str, Any], source_type: str | None) -> str | None:
    """REQ-2272: what a refused write names besides the table and the operation -- the kind of
    table whose format decides its writes (``"a parquet table"``) -- or None where no format
    decides them."""
    if source_type == SPARK:
        found = table.get("table_format")
        if found == SPARK_VIEW:
            return "a view of the Spark catalog"
        return f"a {found or 'Spark'} table" if found not in _SPARK_VERSIONED else None
    if source_type == "athena" and table.get("table_format") != ICEBERG:
        return "a Hive table"
    return None


def _remote(path: str | None) -> bool:
    from provisa.federation.connector_duckdb import location_kind

    return location_kind(path) is not None


def table_write_returns_rows(
    table: dict[str, Any],
    source_type: str | None,
    engine: "FederationEngine | None",
    *,
    source_path: str | None,
) -> bool:
    """Whether a write to ``table`` can return the rows it wrote — its write route's flag
    (``executor/writable.write_returns_rows``), carried on the table's record beside
    ``write_ops`` (``write_returns_rows``). A GraphQL mutation field returns the written rows, so
    one is offered only where this holds; a SQL write with a ``RETURNING`` clause is refused at
    admission where it does not. A table that takes no writes returns none."""
    if not table_write_ops(table, source_type, engine, source_path=source_path):
        return False
    assert source_type is not None  # a table that takes a write has a source
    return write_returns_rows(source_type, engine)


def table_write_refused_forms(
    table: dict[str, Any],
    source_type: str | None,
    engine: "FederationEngine | None",
    *,
    source_path: str | None,
) -> frozenset[str]:
    """The statement forms a write to ``table`` does not carry — its write route's own
    (``executor/writable.write_refused_forms``), carried on the table's record beside
    ``write_ops`` (``write_refused_forms``). An upsert is an INSERT ... ON CONFLICT, so GraphQL
    offers none where that form is refused; a SQL statement in a refused form is refused at
    admission, naming the form."""
    if not table_write_ops(table, source_type, engine, source_path=source_path):
        return frozenset()
    assert source_type is not None  # a table that takes a write has a source
    refused = write_refused_forms(source_type, engine)
    if source_type == "athena" and table.get("table_format") != ICEBERG:
        refused |= {"merge"}  # REQ-1981: MERGE changes rows, which only an Iceberg table takes
    if source_type == SPARK and table.get("table_format") not in _SPARK_VERSIONED:
        refused |= {"merge"}  # REQ-2272: MERGE changes rows, which only a versioned format takes
    return refused
