# Copyright (c) 2026 Kenneth Stott
# Canary: 7c3edad7-ae23-4bc9-a95a-9c0fea6dd528
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Source-type registry: the questions core code asks about a source type, answered from its
descriptor (REQ-2251, ``core.source_type_descriptor``), and the wire-protocol families. Keyed by
the string source-type value so it has no dependency on the SourceType enum.

The Trino catalog ``connector.name`` is NOT held here (REQ-947): it lives on the Trino connector
objects (``TRINO_CONNECTORS[st].trino_connector`` in ``provisa.federation.connector``), read via
``trino_connector_name(source_type)``. The former parallel ``SOURCE_TO_CONNECTOR`` map is retired —
it was a hand-maintained duplicate of those objects' names. REACH, likewise, is the federation
engine's OWN connector registry (``reachable_source_types``), never a parallel map here."""

# Requirements: REQ-229, REQ-250, REQ-251, REQ-372, REQ-950, REQ-947, REQ-2251
from provisa.core.source_type_descriptor import declared, dialects, types_with

# Wire-protocol families (REQ-950): a wire-compatible RDB reuses its base wire's JDBC driver,
# native async driver, and SQLGlot dialect — it only needs registry entries, no new code.
_PG_WIRE_TYPES: frozenset[str] = frozenset({"postgresql", "cockroachdb", "yugabytedb", "greenplum"})
_MYSQL_WIRE_TYPES: frozenset[str] = frozenset({"mysql", "tidb"})


# Federation-engine native-store names that are not source types: SQLAlchemy URL schemes a generic
# RDB engine reports as its native store (REQ-1922), and wire-compatible forks. Kept apart from
# the descriptors' dialects, whose names are all source types that must be catalog-reachable.
ENGINE_DIALECT_ALIASES: dict[str, str] = {
    "mssql": "tsql",
    "exa": "exasol",
    "singlestoredb": "singlestore",
    "opengauss": "postgres",  # openGauss is a PostgreSQL fork on the pg wire
    "ibm_db_sa": "db2",  # ibm_db_sa's own URL scheme for Db2 (provisa/db2/dialect.py)
    "hana": "saphana",  # sqlalchemy-hana's URL scheme for SAP HANA (provisa/saphana/dialect.py)
    # The ClickHouse server engine kind; chDB is "clickhouse" (REQ-2236, ClickHouseBackend).
    "clickhouse-server": "clickhouse",
}


def engine_dialect(store: str) -> str | None:
    """The sqlglot dialect a federation engine whose native store is ``store`` transpiles to: the
    store's own name when sqlglot has a dialect of that name, else the dialect of the source type
    of that name (its descriptor) or its ``ENGINE_DIALECT_ALIASES`` entry, else None (no sqlglot
    dialect for that product)."""
    from sqlglot.dialects.dialect import Dialect

    if store in Dialect.classes:
        return store
    return dialects().get(store) or ENGINE_DIALECT_ALIASES.get(store)


# REQ-2000: a live-only source type (its descriptor's ``live_only``) is a property of the type, never
# a per-source option. The maintainer: "its reserved for scenarios where the engine cannot replicate
# the live db query feature." A type has it only when its defining query capability cannot be
# reproduced by the engine over a replica (Qdrant: its own vector index and query API). A live-only
# source's tables have no replica and no keyed fetch: a statement on the source runs on it, and its
# part of an engine-answered statement is fetched live for that statement.


def is_live_only(source_type: str | None) -> bool:
    """Whether ``source_type`` is live-only (its descriptor's ``live_only``)."""
    return source_type in types_with("live_only")


# REQ-151, REQ-152: each source type's declaration (its descriptor's ``path_columns``) of how a column registered at a path in a
# document is served. ``PATHS_RESOLVED``: its connector reads the path itself, so the relation an
# engine reads holds the column under its own name (a MongoDB table on Trino's live catalog holds
# the document instead, sql_rewrite.read_document_paths). ``PATHS_EXTRACTED``: the relation holds
# the table as its source stores it, the document in a JSON column, and the governed relation
# extracts the path from it (compiler/stage2._read_stored). A type with no entry serves no path
# column -- its connector is never given a column's path and its rows are read by column name (a
# Calcite adapter behind the pgwire bridge: ServiceNow, Salesforce, Splunk, SharePoint, ...) -- and
# a table of it that registers one is refused (compiler/sql_types.extracts_paths).
PATHS_RESOLVED = "resolved"
PATHS_EXTRACTED = "extracted"


def path_columns(source_type: str) -> str | None:
    """How ``source_type`` serves a path column (its descriptor's ``path_columns``):
    ``PATHS_RESOLVED``, ``PATHS_EXTRACTED``, or None for a type that declares neither and serves
    none."""
    return declared("path_columns").get(source_type)


# REQ-1865: row fetch by keys -- each source type's declaration (its descriptor's
# ``row_fetch_by_keys``, ``module:attribute``) of how the full rows of a list of primary keys are
# read from it, which row_materialize needs (a row is fetched by its key when it is first read and
# when it goes stale). A type that declares none does not support it, and row_materialize on its
# tables is refused by name. A type whose descriptor says ``row_fetch_by_keys_per_table`` has a
# fetch of each table's own: a table has it only where its source offers it for that table -- a
# remote GraphQL schema with a field that returns the table's rows for a list of its key
# (graphql_remote.by_keys). ``tests/unit/test_row_fetch_by_keys.py`` holds this to the fetches
# ``load_keys`` is wired with.


def fetches_by_keys_per_table(source_type: str | None) -> bool:
    """Whether ``source_type``'s fetch by keys is each table's own (``row_fetch_by_keys_per_table``)."""
    return source_type in types_with("row_fetch_by_keys_per_table")


def supports_row_fetch_by_keys(source_type: str | None) -> bool:
    """Whether ``source_type`` declares a row fetch by primary keys (``row_fetch_by_keys``); for
    a type whose fetch is each table's own, whether some of its tables may have one."""
    return source_type in declared("row_fetch_by_keys")


def no_key_fetch_refusal(table_name: str) -> str:
    """The refusal of row_materialize for a table whose own fetch by keys its remote lacks."""
    return (
        f"{table_name}: row_materialize needs row fetch by primary keys, and its remote "
        "schema has no field that returns its rows for a list of its primary key"
    )


def row_materialize_refusal(
    table_name: str, source_type: str | None, *, table_fetches_by_keys: bool | None = None
) -> str | None:
    """Why ``table_name``, of a ``source_type`` source, may not set row_materialize (REQ-1865), or
    None when it may: a type refused for a reason of its own says it; any other type without a
    row fetch by keys is refused for that. For a type whose fetch is each table's own
    (:func:`fetches_by_keys_per_table`) the caller says whether this table has one
    (``table_fetches_by_keys``). A type refused for a reason of its own declares it
    (``row_materialize_refused``), said before the missing fetch is."""
    if fetches_by_keys_per_table(source_type):
        if table_fetches_by_keys is None:
            raise TypeError(
                f"a {source_type} table's fetch by keys is its own: say whether it has one"
            )
        return None if table_fetches_by_keys else no_key_fetch_refusal(table_name)
    reason = declared("row_materialize_refused").get(source_type or "")
    if reason is not None:
        return (
            f"table {table_name!r}: row_materialize=True is refused for source type "
            f"{source_type!r}: {reason}"
        )
    if not supports_row_fetch_by_keys(source_type):
        return (
            f"{table_name}: row_materialize needs row fetch by primary keys, which "
            f"{source_type} sources don't support"
        )
    return None


# REQ-2000: the ``qdrant`` dialect (the qdrant descriptor's) is registered with SQLGlot wherever this mapping is
# read, so a Qdrant source's statements transpile and its writes find their dialect.
import provisa.qdrant.dialect  # noqa: E402, F401

# REQ-2191: the ``ansi`` dialect a JDBC source may be written in, registered likewise.
import provisa.jdbc_source.dialect  # noqa: E402, F401

# REQ-2236: the ``db2`` dialect a Db2 federation engine is written in (``engine_dialect``).
import provisa.db2.dialect  # noqa: E402, F401

# REQ-2236: the ``saphana`` dialect a SAP HANA federation engine is written in (``engine_dialect``).
import provisa.saphana.dialect  # noqa: E402, F401
