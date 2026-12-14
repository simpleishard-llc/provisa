# Copyright (c) 2026 Kenneth Stott
# Canary: 5a62440b-76a1-4a34-827c-6f1b850c55c1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which columns of each table are indexed, as a nested read is stated by (REQ-2404).

A nested field is read per row of its parent only where the child's key is indexed
(``transpiler.nested_reads``). What is indexed is known before any request:

* a PostgreSQL source's own tables, in one catalog query of the source. It is read after every
  build of the model -- at startup, when a table is registered, when its schema is refreshed -- and
  again every :data:`MINUTES` minutes, so an index added or dropped at the source is followed. An
  index counts if it is valid, covers every row and is one equality is looked up in; the columns it
  includes beyond its key, and those after an expression, do not;
* a copy of Provisa's own in the PostgreSQL engine's store (a replica, a materialized view,
  REQ-2015), from the copy's own record: its indexes are built after it lands, and only one
  recorded as built counts. Each change of a record moves the ``indexes`` stamp, which every
  process watches (``core.config_watch``).

Each process holds them on its org's runtime and replaces them only when they changed, which makes
every plan they decided again (:func:`turn`; ``core.model_epochs``). No request reads or waits for
any of it. A source whose indexes cannot be read has none, and :func:`unread` says why.

Beside its indexes, each table of a PostgreSQL source is read for what states a nested list as rows
(:class:`TableValues`): which of its columns the encoder reads as PostgreSQL sends them, and which
of its keys name one row.

A source whose dialect has no words for the place of nulls in an order (SQL Server's and MySQL's
families) is read, on the same schedule, for the columns of its own tables that are declared NOT
NULL: an ORDER BY of one needs no key for its nulls, and so can follow an index
(``transpiler.null_order``). No view's column counts: both families keep a view's columns as they
were when it was made. Where they cannot be read none counts, and the log says why.
"""

# Requirements: REQ-2404, REQ-2015

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Protocol

from provisa.core import config_stamp
from provisa.core.connection_loop import spawn_background
from provisa.core.environments import PROD
from provisa.core.request_context import (
    reset_current_env,
    reset_current_org,
    set_current_env,
    set_current_org,
)


if TYPE_CHECKING:
    from provisa.api.org_runtime import OrgRuntime
    from provisa.executor.drivers.base import DirectDriver
    from provisa.transpiler.null_order import Required

log = logging.getLogger(__name__)

#: The columns of each index of a table, in the index's order, by the table's (schema, name).
Indexes = Mapping[tuple[str, str], tuple[tuple[str, ...], ...]]

#: How often the indexes are read again (REQ-2404, amended 2026-12-13).
MINUTES = 5
JOB_ID = "source_indexes"

#: The turn of Provisa's own copies, beside each source's by its id.
_COPIES = ""

_CATALOG = """
SELECT n.nspname::text AS schema_name, c.relname::text AS table_name,
       i.indexrelid::bigint AS index_id, a.attname::text AS column_name
FROM pg_catalog.pg_index i
JOIN pg_catalog.pg_class c ON c.oid = i.indrelid
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
JOIN pg_catalog.pg_class x ON x.oid = i.indexrelid
JOIN pg_catalog.pg_am m ON m.oid = x.relam
CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, place)
LEFT JOIN pg_catalog.pg_attribute a
  ON a.attrelid = c.oid AND a.attnum = k.attnum AND k.attnum > 0
WHERE i.indisvalid AND i.indisready AND i.indpred IS NULL
  AND m.amname IN ('btree', 'hash')
  AND k.place <= i.indnkeyatts
  AND n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
ORDER BY n.nspname, c.relname, i.indexrelid, k.place
"""


#: How the encoder reads the text of each type of PostgreSQL's it reads in a row
#: (``provisa._encoders.json.RowsShape``), by ``pg_type.typname``. A value of any other is the JSON
#: PostgreSQL writes of it.
KINDS = {
    **dict.fromkeys(("int2", "int4", "int8", "float4", "float8", "numeric"), "number"),
    **dict.fromkeys(("text", "varchar", "bpchar", "name", "uuid", "date", "time"), "text"),
    **dict.fromkeys(("timestamp", "timestamptz"), "stamp"),
    **dict.fromkeys(("json", "jsonb"), "json"),
    "bool": "bool",
}

#: The types of PostgreSQL's whose values are equal by the same rule across them, losing nothing: a
#: double equals every bigint it rounds, a char ignores the spaces a varchar ends with, and a
#: timestamp is taken to a zone to equal a timestamptz.
_ALIKE = {
    **dict.fromkeys(("int2", "int4", "int8", "numeric"), "number"),
    **dict.fromkeys(("text", "varchar"), "text"),
}

#: The columns of PostgreSQL's own types, a domain's and an extension's left out. A session that writes a date
#: in another style than ISO is told of no column of one.
_COLUMNS = """
SELECT n.nspname::text AS schema_name, c.relname::text AS table_name,
       a.attname::text AS column_name, t.typname::text AS type_name,
       a.attcollation::bigint AS collation_id
FROM pg_catalog.pg_attribute a
JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
JOIN pg_catalog.pg_type t ON t.oid = a.atttypid
JOIN pg_catalog.pg_namespace tn ON tn.oid = t.typnamespace
WHERE a.attnum > 0 AND NOT a.attisdropped
  AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
  AND tn.nspname = 'pg_catalog'
  AND n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
  AND (t.typname NOT IN ('date', 'timestamp', 'timestamptz')
       OR current_setting('DateStyle') LIKE 'ISO%')
"""

#: The keys that name one row of their table at every moment: not a deferred one, nor one of a
#: table others inherit from, whose rows it does not cover. A column its index compares by another
#: collation than its own is as an expression.
_UNIQUE = """
SELECT n.nspname::text AS schema_name, c.relname::text AS table_name,
       i.indexrelid::bigint AS index_id, a.attname::text AS column_name
FROM pg_catalog.pg_index i
JOIN pg_catalog.pg_class c ON c.oid = i.indrelid
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, place)
LEFT JOIN pg_catalog.pg_attribute a
  ON a.attrelid = c.oid AND a.attnum = k.attnum AND k.attnum > 0
  AND a.attcollation = i.indcollation[(k.place - 1)::int]
WHERE i.indisunique AND i.indimmediate AND i.indisvalid AND i.indisready AND i.indpred IS NULL
  AND k.place <= i.indnkeyatts
  AND NOT (c.relkind = 'r' AND c.relhassubclass)
  AND n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
ORDER BY n.nspname, c.relname, i.indexrelid, k.place
"""


@dataclass(frozen=True)
class TableValues:
    """What of a table states a nested read of it as rows."""

    #: How the encoder reads each column (:data:`KINDS`) whose text it reads, by the column's name.
    kinds: Mapping[str, str]
    #: What each column's values are equal by, by its name: two columns of one compare exactly.
    compares: Mapping[str, str]
    #: The columns of each key that names one row.
    unique: tuple[tuple[str, ...], ...] = ()


#: What is known of each table's values, by the table's (schema, name).
Values = Mapping[tuple[str, str], TableValues]


#: The columns declared NOT NULL of each table of the source's own, by its dialect. An external
#: table's are declared of data the source does not check.
_REQUIRED_TSQL = """
SELECT s.name, t.name, c.name
FROM sys.columns AS c
JOIN sys.tables AS t ON t.object_id = c.object_id
JOIN sys.schemas AS s ON s.schema_id = t.schema_id
WHERE c.is_nullable = 0 AND t.is_external = 0
"""
_REQUIRED_MYSQL = """
SELECT c.table_schema, c.table_name, c.column_name
FROM information_schema.columns AS c
JOIN information_schema.tables AS t
  ON t.table_schema = c.table_schema AND t.table_name = c.table_name
WHERE c.is_nullable = 'NO' AND t.table_type = 'BASE TABLE'
  AND c.table_schema NOT IN ('mysql', 'sys', 'information_schema', 'performance_schema')
"""
_REQUIRED = {
    **dict.fromkeys(("tsql", "fabric"), _REQUIRED_TSQL),
    **dict.fromkeys(("mysql", "doris", "starrocks"), _REQUIRED_MYSQL),
}


class _Fetches(Protocol):
    async def fetch(self, sql: str) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class SourceIndexes:
    """What one org's environment knows of its tables' indexes."""

    #: source id -> its tables' indexes.
    sources: Mapping[str, Indexes] = field(default_factory=dict)
    #: source id -> what is known of its tables' values.
    values: Mapping[str, Values] = field(default_factory=dict)
    #: source id -> why its indexes could not be read.
    unread: Mapping[str, str] = field(default_factory=dict)
    #: source id -> the columns of its tables that hold no null.
    required: Mapping[str, Required] = field(default_factory=dict)
    #: source id -> why those could not be read.
    required_unread: Mapping[str, str] = field(default_factory=dict)
    #: The indexes built on Provisa's own copies, by the copy's address in the engine's store.
    copies: Indexes = field(default_factory=dict)
    #: How many times each of these changed, by source id (``_COPIES``: the copies).
    turns: Mapping[str, int] = field(default_factory=dict)


_NONE = SourceIndexes()
_replacing = threading.Lock()


def _held(state: Any) -> SourceIndexes:
    # A state that carries none -- an engine runtime built outside the app, with no registry -- has
    # no registered table, so nothing is known of one (as ``FederationRuntime._replica_routes``).
    return getattr(state, "source_indexes", _NONE)


def of_source(state: Any, source_id: str) -> Indexes:
    """The indexes of ``source_id``'s tables, by the names the source gives them."""
    return _held(state).sources.get(source_id, {})


def values_of(state: Any, source_id: str) -> Values:
    """What is known of the values of ``source_id``'s tables, by the names the source gives them."""
    return _held(state).values.get(source_id, {})


def required_of(state: Any, source_id: str) -> Required:
    """The columns of ``source_id``'s tables that hold no null, by the names the source gives
    them, where its dialect needs told (:func:`read_required`)."""
    return _held(state).required.get(source_id, {})


def of_copies(state: Any) -> Indexes:
    """The indexes built on Provisa's own copies, by their address in the engine's store. A copy
    with none built yet is there with none."""
    return _held(state).copies


def turn(state: Any, source_id: str | None) -> int:
    """What a plan's statement is kept under beside its text: moved when the indexes it was stated
    by changed. ``source_id`` None: a statement of the engine, stated by the copies' indexes."""
    return _held(state).turns.get(_COPIES if source_id is None else source_id, 0)


def unread(state: Any, source_id: str) -> str | None:
    """Why the indexes of ``source_id`` could not be read; None where they were."""
    return _held(state).unread.get(source_id)


async def read_catalog(conn: _Fetches) -> dict[tuple[str, str], tuple[tuple[str, ...], ...]]:
    """The indexes of every table of a PostgreSQL database, in one query."""
    indexes: dict[tuple[str, str], dict[int, list[str | None]]] = {}
    for row in await conn.fetch(_CATALOG):
        table = indexes.setdefault((row["schema_name"], row["table_name"]), {})
        table.setdefault(row["index_id"], []).append(row["column_name"])
    return {
        table: tuple(
            columns for named in by_index.values() if (columns := _before_expression(named))
        )
        for table, by_index in indexes.items()
    }


async def read_values(conn: _Fetches) -> dict[tuple[str, str], TableValues]:
    """What states a nested read as rows, of every table of a PostgreSQL database that has a column
    the encoder reads."""
    kinds: dict[tuple[str, str], dict[str, str]] = {}
    compares: dict[tuple[str, str], dict[str, str]] = {}
    for row in await conn.fetch(_COLUMNS):
        table, column, typed = (
            (row["schema_name"], row["table_name"]),
            row["column_name"],
            row["type_name"],
        )
        if typed in KINDS:
            kinds.setdefault(table, {})[column] = KINDS[typed]
        compares.setdefault(table, {})[column] = f"{_ALIKE.get(typed, typed)} {row['collation_id']}"
    keys: dict[tuple[str, str], dict[int, list[str | None]]] = {}
    for row in await conn.fetch(_UNIQUE):
        table_keys = keys.setdefault((row["schema_name"], row["table_name"]), {})
        table_keys.setdefault(row["index_id"], []).append(row["column_name"])
    return {
        table: TableValues(
            named,
            compares[table],
            tuple(
                tuple(c for c in key if c is not None)
                for key in keys.get(table, {}).values()
                if None not in key
            ),
        )
        for table, named in kinds.items()
    }


async def read_required(
    driver: DirectDriver, dialect: str
) -> dict[tuple[str, str], frozenset[str]]:
    """The NOT NULL columns of every table of a ``dialect`` database, in one query."""
    from provisa.transpiler.bind_style import BoundStatement

    found = await driver.execute(BoundStatement(_REQUIRED[dialect], (), None))
    columns: dict[tuple[str, str], set[str]] = {}
    for schema, table, column in found.rows:
        columns.setdefault((schema, table), set()).add(column)
    return {table: frozenset(named) for table, named in columns.items()}


def _before_expression(columns: list[str | None]) -> tuple[str, ...]:
    held: list[str] = []
    for column in columns:
        if column is None:
            break
        held.append(column)
    return tuple(held)


async def read_sources(state: Any) -> None:
    """Read the indexes of each PostgreSQL source of the bound runtime, and the NOT NULL columns
    of each whose dialect needs told, and put in force what changed."""
    runtime = state._active_runtime()
    found: dict[str, Indexes] = {}
    values: dict[str, Values] = {}
    failed: dict[str, str] = {}
    required: dict[str, Required] = {}
    required_failed: dict[str, str] = {}
    for source_id, dialect in list(runtime.source_dialects.items()):
        # One with no connection of its own is answered by the engine, in the engine's dialect.
        if dialect not in _REQUIRED or not state.source_pools.has(source_id):
            continue
        try:
            required[source_id] = await read_required(state.source_pools.get(source_id), dialect)
        except Exception as error:  # allow-ble: REQ-2404 keeps the nulls' key for such a source, with the reason logged
            required_failed[source_id] = str(error) or type(error).__name__
            if runtime.source_indexes.required_unread.get(source_id) != required_failed[source_id]:
                log.warning(
                    "the NOT NULL columns of source %s could not be read", source_id, exc_info=True
                )
    for source_id, kind in list(runtime.source_types.items()):
        if kind != "postgresql":
            continue
        if not state.source_pools.has(source_id):
            failed[source_id] = "the source has no connection of its own"
            continue
        try:
            driver = state.source_pools.get(source_id)
            found[source_id], values[source_id] = (
                await driver.fetch_indexes(),
                await driver.fetch_values(),
            )
        except Exception as error:  # allow-ble: REQ-2404 counts such a source as having no index, with the reason shown
            failed[source_id] = str(error) or type(error).__name__
            if runtime.source_indexes.unread.get(source_id) != failed[source_id]:
                log.warning("the indexes of source %s could not be read", source_id, exc_info=True)
    _put(
        runtime,
        sources=found,
        values=values,
        unread=failed,
        required=required,
        required_unread=required_failed,
    )


async def read_copies(state: Any) -> None:
    """Read the indexes recorded as built on the copies in the bound runtime's engine store, and
    put in force what changed. Only the PostgreSQL engine's statements are stated by them."""
    from provisa.federation import replica_state

    runtime = state._active_runtime()
    if runtime.tenant_db is None:
        return
    # Before the records: a change that lands while they are read is picked up by the next check.
    stamp = (await config_stamp.read(runtime.tenant_db))[config_stamp.INDEXES]
    copies: Indexes = {}
    if state.federation_engine.dialect == "postgres":
        async with runtime.tenant_db.acquire() as conn:
            copies = await replica_state.copies_indexes(conn, state)
    _put(runtime, copies=copies)
    runtime.index_stamp = stamp


def _put(runtime: OrgRuntime, **read: Any) -> None:
    with _replacing:
        held = runtime.source_indexes
        changed = {name: value for name, value in read.items() if value != getattr(held, name)}
        if not changed:
            return
        turns = dict(held.turns)
        moved: set[str] = set()
        for name in ("sources", "values", "required"):
            was = getattr(held, name)
            now = changed.get(name, was)
            moved |= {sid for sid in now.keys() | was.keys() if now.get(sid) != was.get(sid)}
        for source_id in moved:
            turns[source_id] = turns.get(source_id, 0) + 1
        if "copies" in changed:
            turns[_COPIES] = turns.get(_COPIES, 0) + 1
        runtime.source_indexes = replace(held, **changed, turns=turns)


async def _read_logged(state: Any) -> None:
    for read in (read_sources, read_copies):
        try:
            await read(state)
        except (
            Exception
        ):  # allow-ble: detached; what was read before stands and the next read tries again
            log.exception("the tables' indexes could not be read")


def start(state: Any) -> None:
    """Read the bound runtime's indexes after a build of its model, detached: no one waits."""
    spawn_background(_read_logged(state), name="source-indexes")


async def read_every_runtime() -> None:
    """Read the indexes of each org environment this process serves."""
    from provisa.api.app import state

    for runtime in state.org_registry.runtimes():
        if runtime.model_db is None:
            continue  # dropped since listed
        org = set_current_org(runtime.org_id)
        env = set_current_env(None if runtime.env == PROD else runtime.env)
        try:
            await _read_logged(state)
        finally:
            reset_current_env(env)
            reset_current_org(org)


def schedule(scheduler: Any) -> None:
    """Read the indexes again every :data:`MINUTES` minutes, in every worker: each holds its own."""
    from apscheduler.triggers.interval import IntervalTrigger

    scheduler.add_job(
        read_every_runtime,
        trigger=IntervalTrigger(minutes=MINUTES),
        id=JOB_ID,
        name="sources:indexes",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
