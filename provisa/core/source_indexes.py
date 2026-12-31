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
  again every :data:`MINUTES` minutes while the source is in use, so an index added or dropped at
  the source is followed. An index counts if it is valid, covers every row and is one equality is
  looked up in; the columns it includes beyond its key, and those after an expression, do not.
  Beside each column of it is read which types a value may have to be looked up there
  (:class:`IndexedColumn`): a text index finds no integer, and a bigint one no numeric, for
  PostgreSQL compares those as the other type; and, of a B-tree of the column's own operator class,
  the order it keeps the column in, which a list ordered by it and limited is walked in per parent;
* a copy of Provisa's own in the PostgreSQL engine's store (a replica, a materialized view,
  REQ-2015), from the copy's own record: its indexes are built after it lands, and only one
  recorded as built counts. Each build of one records with it what the store's catalog tells of
  the copy, as above; a copy with none recorded yet is known by its indexes' columns alone. Each
  change of a record moves the ``indexes`` stamp, which every process watches
  (``core.config_watch``).

Each process holds them on its org's runtime and replaces them only when they changed, which makes
every plan they decided again (:func:`turn`; ``core.model_epochs``), and no plan of another source
(:func:`turns`). No request reads or waits for
any of it. A source whose indexes cannot be read has none, and :func:`unread` says why. A read the
source did not answer -- its pool's connections were all in use, or the statement was cancelled
(``DirectDriver.unanswered``) -- learned nothing of it: what was known before stands, and the next
scheduled read asks again. Where nothing was known, its next query asks again, as a quiet one's does.

Beside its indexes, each table of a PostgreSQL source is read for what states a nested list as rows
(:class:`TableValues`): which of its columns the encoder reads as PostgreSQL sends them, and which
of its keys name one row. Of its foreign keys are read those that hold every row of it to a row of
another table (:class:`Reference`), which a graph pattern then need not read for its key alone
(``transpiler.key_only_nodes``). One dropped at the source is followed as an index is: a row it let
in since is answered for up to :data:`MINUTES` minutes as if the key still held.

A source whose dialect has no words for the place of nulls in an order (SQL Server's and MySQL's
families) is read, on the same schedule, for the columns of its own tables that are declared NOT
NULL: an ORDER BY of one needs no key for its nulls, and so can follow an index
(``transpiler.null_order``). No view's column counts: both families keep a view's columns as they
were when it was made. Where they cannot be read none counts, and the log says why.

A SQLite source's file is read, on the same schedule, for the types it declares, which decide what
of it is read from the file directly (REQ-1660, ``transpiler.sqlite_direct``). Reading it wakes no
one, so it is never quiet. A change of them is a change of the model: its routes are decided again.

A source is read on the schedule only when it answered a query since it was last read (each direct
statement of it asks its :func:`turn`, and each read of it the compiled adapter serves is counted by
:func:`answered_in`, REQ-2404 amended 2026-12-23): one that pauses when idle and bills while awake (Azure SQL,
Synapse, Fabric, a warehouse) is not woken by Provisa alone. A source nobody queried in a period
is quiet: what was read of it is dropped, so a plan keeps the form that needs none of it, and the
next query of it reads it again beside itself, detached; the plans made before that read lands keep
that form, and its landing makes them again. A build of the model reads no quiet source.
"""

# Requirements: REQ-2404, REQ-2015

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from itertools import takewhile
from typing import TYPE_CHECKING, Any, Protocol, TypeVar

from provisa.core import config_stamp, model_epochs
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
    from provisa.transpiler.sqlite_direct import Declared, FileDeclared

log = logging.getLogger(__name__)

_T = TypeVar("_T")


@dataclass(frozen=True)
class ColumnType:
    """What decides the operator a column is compared by: its type (a domain's is the one it is
    over) and its collation, 0 for a type that has none, both as ``pg_catalog`` numbers them."""

    oid: str
    collation: int


#: The collation ``default``, which yields to any other a comparison is given.
_DEFAULT_COLLATION = 100


@dataclass(frozen=True)
class IndexedColumn:
    """A column of an index's key, and what it is looked up by."""

    name: str
    #: The types whose values PostgreSQL compares with the column through the index's operators.
    types: frozenset[str]
    #: The collation the index is ordered by; 0 for one that has none.
    collation: int
    #: Whether a B-tree keeps the column descending and its nulls first, read forward
    #: (``pg_index.indoption``), where its order is the column's own (its type's default operator
    #: class); None for an index that keeps no order an ORDER BY of the column reads (a hash).
    order: tuple[bool, bool] | None = None

    def finds(self, own: ColumnType, value: ColumnType) -> bool:
        """Whether ``column = value`` is looked up in the index, ``own`` being the column's type."""
        return value.oid in self.types and self.collation in (0, _compared_under(own, value))


def _compared_under(own: ColumnType, value: ColumnType) -> int | None:
    """The collation two columns are compared under; None where PostgreSQL refuses to choose."""
    told = {c for c in (own.collation, value.collation) if c not in (0, _DEFAULT_COLLATION)}
    if len(told) > 1:
        return None
    return told.pop() if told else _DEFAULT_COLLATION


@dataclass(frozen=True)
class TableIndexes:
    """The indexes of one table of a source, and the types of its columns."""

    #: The columns of each index, in the index's order.
    indexes: tuple[tuple[IndexedColumn, ...], ...]
    types: Mapping[str, ColumnType]

    def finds(self, keys: Iterable[tuple[str, ColumnType]]) -> bool:
        """Whether one index begins with the columns of ``keys`` and is looked up by the value
        each is compared with."""
        values = dict(keys)
        for index in self.indexes:
            first = {column.name: column for column in index[: len(values)]}
            if first.keys() == values.keys() and all(
                first[name].finds(self.types[name], value) for name, value in values.items()
            ):
                return True
        return False

    def exact(self, keys: Iterable[tuple[str, ColumnType]]) -> bool:
        """Whether no value ``keys`` are compared with equals two of a column's that differ, as a
        double equals every bigint it rounds."""
        return all(_exact(self.types[name], value) for name, value in keys)

    def of_columns(self, built: Iterable[tuple[str, ...]]) -> TableIndexes:
        """These, of the indexes on the column lists ``built`` alone."""
        kept = set(built)
        return replace(
            self, indexes=tuple(i for i in self.indexes if tuple(c.name for c in i) in kept)
        )

    def as_record(self) -> dict[str, Any]:
        """These as JSON, for the record of a copy (``replica_state``)."""
        return {
            "types": {name: [t.oid, t.collation] for name, t in self.types.items()},
            "indexes": [
                [
                    {
                        "name": c.name,
                        "types": sorted(c.types),
                        "collation": c.collation,
                        "order": None if c.order is None else list(c.order),
                    }
                    for c in index
                ]
                for index in self.indexes
            ],
        }

    @classmethod
    def from_record(cls, rec: dict[str, Any]) -> TableIndexes:
        return cls(
            tuple(
                tuple(
                    IndexedColumn(
                        c["name"],
                        frozenset(c["types"]),
                        c["collation"],
                        None if c["order"] is None else (c["order"][0], c["order"][1]),
                    )
                    for c in index
                )
                for index in rec["indexes"]
            ),
            {name: ColumnType(oid, collation) for name, (oid, collation) in rec["types"].items()},
        )


#: The types, as ``pg_catalog`` numbers them, whose values are equal across them by one rule that
#: loses nothing: int8, int2, int4 and numeric; text and varchar.
_EXACT = (frozenset({"20", "21", "23", "1700"}), frozenset({"25", "1043"}))
#: The first number PostgreSQL gives to what a user makes. Every collation below it tells apart any
#: two texts that differ; one a user made may not.
_FIRST_MADE = 16384


def _exact(own: ColumnType, value: ColumnType) -> bool:
    if own.oid != value.oid and not any({own.oid, value.oid} <= alike for alike in _EXACT):
        return False
    return own.collation == value.collation or max(own.collation, value.collation) < _FIRST_MADE


#: What is known of the indexes of each table, by its (schema, name), with its columns' types. A copy
#: of Provisa's own none of whose indexes is recorded with them is told by the columns of each alone.
Indexes = Mapping[tuple[str, str], TableIndexes | tuple[tuple[str, ...], ...]]

#: How often the indexes are read again (REQ-2404, amended 2026-12-13).
MINUTES = 5
#: Names another period, in minutes, for a test of what the schedule does over several of them.
MINUTES_ENV = "PROVISA_SOURCE_INDEXES_MINUTES"
JOB_ID = "source_indexes"

#: The turn of Provisa's own copies, beside each source's by its id.
_COPIES = ""

#: Each column of each table (``index_id`` null), then the key of each index, column by column. The
#: types looked up in an index's column are those PostgreSQL compares with it by an operator of the
#: index's family: one the family names, the column's own, or one that is turned into the column's.
#: Of two types each turned into the other and each with an equality (text and char), the preferred
#: one is compared.
_CATALOG_OF = """
WITH tables AS (
  SELECT c.oid, n.nspname::text AS schema_name, c.relname::text AS table_name
  FROM pg_catalog.pg_class c
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
  WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
    AND {chosen}
), columns AS (
  SELECT a.attrelid, a.attnum, a.attname::text AS column_name, a.attcollation AS collation_id,
         CASE WHEN t.typtype = 'd' THEN t.typbasetype ELSE t.oid END AS type_id
  FROM pg_catalog.pg_attribute a
  JOIN pg_catalog.pg_type t ON t.oid = a.atttypid
  WHERE a.attnum > 0 AND NOT a.attisdropped
), equal AS (
  SELECT e.amopfamily, e.amoplefttype, e.amoprighttype
  FROM pg_catalog.pg_amop e
  JOIN pg_catalog.pg_am m ON m.oid = e.amopmethod
  JOIN pg_catalog.pg_operator o ON o.oid = e.amopopr
  WHERE e.amoppurpose = 's' AND o.oprname = '='
    AND (m.amname, e.amopstrategy) IN (('btree', 3), ('hash', 1))
)
SELECT r.schema_name, r.table_name, NULL::bigint AS index_id, 0::bigint AS place,
       a.column_name, a.type_id::text AS types, a.collation_id::bigint AS collation_id,
       NULL::bigint AS options
FROM tables r
JOIN columns a ON a.attrelid = r.oid
UNION ALL
SELECT r.schema_name, r.table_name, i.indexrelid::bigint, k.place, a.column_name,
       (SELECT string_agg(DISTINCT f.type_id::text, ' ')
        FROM (
          SELECT e.amoprighttype
          FROM equal e
          WHERE e.amopfamily = p.opcfamily AND e.amoplefttype = p.opcintype
          UNION ALL
          SELECT a.type_id
          FROM equal e
          WHERE e.amopfamily = p.opcfamily
            AND e.amoplefttype = p.opcintype AND e.amoprighttype = p.opcintype
          UNION ALL
          SELECT t.castsource
          FROM pg_catalog.pg_cast t
          JOIN pg_catalog.pg_type own ON own.oid = t.casttarget
          JOIN equal e ON e.amopfamily = p.opcfamily
            AND e.amoplefttype = p.opcintype AND e.amoprighttype = p.opcintype
          WHERE t.casttarget = p.opcintype AND t.castcontext = 'i' AND a.type_id = p.opcintype
            AND (own.typispreferred OR NOT EXISTS (
              SELECT 1 FROM pg_catalog.pg_cast back
              JOIN pg_catalog.pg_operator o ON o.oprname = '='
                AND o.oprleft = t.castsource AND o.oprright = t.castsource
              WHERE back.castsource = t.casttarget AND back.casttarget = t.castsource
                AND back.castcontext = 'i'))
            AND NOT EXISTS (
              SELECT 1 FROM pg_catalog.pg_operator o
              WHERE o.oprname = '=' AND o.oprleft = t.casttarget AND o.oprright = t.castsource)
        ) AS f(type_id)),
       i.indcollation[(k.place - 1)::int]::bigint,
       CASE WHEN m.amname = 'btree' AND p.opcdefault
            THEN i.indoption[(k.place - 1)::int]::bigint END
FROM tables r
JOIN pg_catalog.pg_index i ON i.indrelid = r.oid
JOIN pg_catalog.pg_class x ON x.oid = i.indexrelid
JOIN pg_catalog.pg_am m ON m.oid = x.relam
CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, place)
LEFT JOIN columns a ON a.attrelid = r.oid AND a.attnum = k.attnum
LEFT JOIN pg_catalog.pg_opclass p ON p.oid = i.indclass[(k.place - 1)::int]
WHERE i.indisvalid AND i.indisready AND i.indpred IS NULL
  AND m.amname IN ('btree', 'hash')
  AND k.place <= i.indnkeyatts
ORDER BY schema_name, table_name, index_id, place
"""
#: Of every table of a database, and of the one named by (schema, name).
_CATALOG = _CATALOG_OF.format(
    chosen="n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')"
)
CATALOG_OF_ONE = _CATALOG_OF.format(chosen="n.nspname = %s AND c.relname = %s")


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


#: The foreign keys that hold every row of their table to a row of the other, at every moment, whose
#: columns give the same values on both sides:
#:
#: * validated, not deferred, and enforced by triggers of which none is off (one stated NOT ENFORCED
#:   has none); neither table is written by a subscription, which checks no foreign key;
#: * neither table is partitioned or has others inherit from it, whose rows the key does not cover;
#: * it is a key as it was declared: one to a partitioned table has a row per partition too, whose
#:   parent is the key's own, and each row of the first names a row of one of them, not of each;
#: * every reader of the first may read every row of the second there;
#: * each column is NOT NULL and of the type, length and collation of the one it references, a type
#:   whose equal values are one value (1.0 and 1.00 are two numerics).
_REFERENCES = """
SELECT n.nspname::text AS schema_name, c.relname::text AS table_name, f.oid::bigint AS key_id,
       rn.nspname::text AS to_schema, r.relname::text AS to_table,
       a.attname::text AS column_name, ra.attname::text AS to_column,
       (a.attnotnull
        AND NOT EXISTS (
          SELECT 1 FROM pg_catalog.pg_constraint u
          WHERE u.conrelid = c.oid AND u.contype = 'n' AND NOT u.convalidated
            AND a.attnum = ANY (u.conkey))
        AND a.atttypid = ra.atttypid AND a.atttypmod = ra.atttypmod
        AND a.attcollation = ra.attcollation AND a.attcollation < {first_made}
        AND a.atttypid IN ('int2'::regtype, 'int4'::regtype, 'int8'::regtype, 'uuid'::regtype,
                           'text'::regtype, 'varchar'::regtype, 'date'::regtype,
                           'timestamp'::regtype, 'timestamptz'::regtype)) AS same
FROM pg_catalog.pg_constraint f
JOIN pg_catalog.pg_class c ON c.oid = f.conrelid
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
JOIN pg_catalog.pg_class r ON r.oid = f.confrelid
JOIN pg_catalog.pg_namespace rn ON rn.oid = r.relnamespace
CROSS JOIN LATERAL unnest(f.conkey, f.confkey) WITH ORDINALITY AS k(attnum, to_attnum, place)
JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.attnum
JOIN pg_catalog.pg_attribute ra ON ra.attrelid = r.oid AND ra.attnum = k.to_attnum
WHERE f.contype = 'f' AND f.convalidated AND NOT f.condeferrable AND f.conparentid = 0
  AND c.relkind = 'r' AND NOT c.relhassubclass AND r.relkind = 'r' AND NOT r.relhassubclass
  AND NOT r.relrowsecurity AND has_table_privilege(r.oid, 'SELECT')
  AND EXISTS (SELECT 1 FROM pg_catalog.pg_trigger g WHERE g.tgconstraint = f.oid)
  AND NOT EXISTS (
    SELECT 1 FROM pg_catalog.pg_trigger g
    WHERE g.tgconstraint = f.oid AND g.tgenabled NOT IN ('O', 'A'))
  AND NOT EXISTS (
    SELECT 1 FROM pg_catalog.pg_subscription_rel s WHERE s.srrelid IN (c.oid, r.oid))
ORDER BY n.nspname, c.relname, f.oid, k.place
""".format(first_made=_FIRST_MADE)


@dataclass(frozen=True)
class Reference:
    """A foreign key by which every row of its table names a row of another that is there."""

    #: The (schema, name) of the table it references.
    table: tuple[str, str]
    #: Each of its columns with the column it references, whose value it has.
    pairs: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class TableValues:
    """What of a table states a nested read of it as rows, and which reads beside it it spares
    (``transpiler.key_only_nodes``)."""

    #: How the encoder reads each column (:data:`KINDS`) whose text it reads, by the column's name.
    kinds: Mapping[str, str]
    #: What each column's values are equal by, by its name: two columns of one compare exactly.
    compares: Mapping[str, str]
    #: The columns of each key that names one row.
    unique: tuple[tuple[str, ...], ...] = ()
    #: Its foreign keys that hold for every row.
    references: tuple[Reference, ...] = ()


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


@dataclass
class _Use:
    """Which sources were queried and read, by id, as the schedule follows them (REQ-2404)."""

    #: Those that answered a query since their last read began.
    answered: set[str] = field(default_factory=set)
    #: Those read at least once.
    read: set[str] = field(default_factory=set)
    #: Those whose facts were dropped for want of a query, or that did not answer when nothing was
    #: held of them; the next query reads them again.
    quiet: set[str] = field(default_factory=set)
    #: The quiet ones a query has started a read of.
    reading: set[str] = field(default_factory=set)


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
    #: source id -> what a SQLite source's file declares of its tables.
    declared: Mapping[str, Declared] = field(default_factory=dict)
    #: The indexes built on Provisa's own copies, by the copy's address in the engine's store.
    copies: Indexes = field(default_factory=dict)
    #: How many times each of these changed, by source id (``_COPIES``: the copies).
    turns: Mapping[str, int] = field(default_factory=dict)
    #: Which sources are in use; carried by every replacement of these, the runtime's own.
    use: _Use = field(default_factory=_Use, compare=False, repr=False)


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


def declared_of(state: Any, source_id: str) -> FileDeclared | None:
    """What the file of the SQLite source ``source_id`` declares of its tables; None until it is
    read, or where it could not be. It may be replaced at any time, so a statement asks once, as
    it is routed, and its route carries the answer (``RouteDecision.declared``)."""
    from provisa.transpiler.sqlite_direct import FileDeclared

    held = _held(state)
    tables = held.declared.get(source_id)
    return None if tables is None else FileDeclared(tables, held.turns.get(source_id, 0))


def of_copies(state: Any) -> Indexes:
    """The indexes built on Provisa's own copies, by their address in the engine's store. A copy
    with none built yet is there with none."""
    return _held(state).copies


def turn(state: Any, source_id: str | None) -> int:
    """What a plan's statement is kept under beside its text: moved when the indexes it was stated
    by changed. ``source_id`` None: a statement of the engine, stated by the copies' indexes.

    Asked for each direct statement of ``source_id``, it counts the source as in use; one that was
    quiet is read again, detached, while this statement goes on without its facts."""
    held = _held(state)
    if source_id is None:
        return held.turns.get(_COPIES, 0)
    answered(state, source_id)
    return held.turns.get(source_id, 0)


def turns(state: Any) -> Mapping[str, int]:
    """Each source's :func:`turn` as it stands, none of them counted as in use: what a plan kept
    whole is of (``pgwire.served_plan``)."""
    return _held(state).turns


def answered(state: Any, source_id: str) -> None:
    """Counts ``source_id`` as in use: a read of it was served. One that was quiet is read again,
    detached."""
    held = _held(state)
    # A state that carries no runtime reads no source, so none is in use there (``_held``).
    if held is not _NONE:
        _answered(state, held.use, source_id)


def answered_in(state: Any, org_id: str, source_id: str) -> None:
    """A read of ``source_id`` served for ``org_id``'s production environment with no compile (the
    compiled adapter serves none of another, ``kept_reads.check_org``), counted as
    :func:`answered` (REQ-2404, amended 2026-12-23). An org dropped since has nothing to keep."""
    if state.org_registry.get(org_id) is None:
        return
    org = set_current_org(org_id)
    env = set_current_env(None)
    try:
        answered(state, source_id)
    finally:
        reset_current_env(env)
        reset_current_org(org)


def _answered(state: Any, use: _Use, source_id: str) -> None:
    use.answered.add(source_id)
    if source_id not in use.quiet:
        return
    with _replacing:
        if source_id in use.reading:
            return
        use.reading.add(source_id)
    spawn_background(_read_quiet(state, source_id), name="source-indexes")


async def _read_quiet(state: Any, source_id: str) -> None:
    runtime = state._active_runtime()
    try:
        await _read_chosen(state, runtime, lambda sid: sid == source_id)
    finally:
        with _replacing:
            runtime.source_indexes.use.reading.discard(source_id)


def unread(state: Any, source_id: str) -> str | None:
    """Why the indexes of ``source_id`` could not be read; None where they were."""
    return _held(state).unread.get(source_id)


#: The bits of ``pg_index.indoption``: the column is kept descending; its nulls come first.
_DESCENDING, _NULLS_FIRST = 1, 2


def _order_of(options: int | None) -> tuple[bool, bool] | None:
    """The order a B-tree keeps its column in, from its options; None for an index that keeps none
    an ORDER BY of the column reads."""
    if options is None:
        return None
    return bool(options & _DESCENDING), bool(options & _NULLS_FIRST)


async def read_catalog(conn: _Fetches) -> dict[tuple[str, str], TableIndexes]:
    """The indexes of every table of a PostgreSQL database, and its columns' types, in one query."""
    return indexes_told(await conn.fetch(_CATALOG))


def indexes_told(rows: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str], TableIndexes]:
    """The indexes of each table, and its columns' types, by the catalog's ``rows``."""
    types: dict[tuple[str, str], dict[str, ColumnType]] = {}
    indexes: dict[tuple[str, str], dict[int, list[IndexedColumn | None]]] = {}
    for row in rows:
        table, name = (row["schema_name"], row["table_name"]), row["column_name"]
        if row["index_id"] is None:
            types.setdefault(table, {})[name] = ColumnType(row["types"], row["collation_id"])
            continue
        # No name: an expression. No types: an operator class with no equality of its own.
        key = (
            None
            if name is None or row["types"] is None
            else IndexedColumn(
                name,
                frozenset(row["types"].split()),
                row["collation_id"],
                _order_of(row["options"]),
            )
        )
        indexes.setdefault(table, {}).setdefault(row["index_id"], []).append(key)
    return {
        table: TableIndexes(
            tuple(
                columns
                for key in indexes.get(table, {}).values()
                if (columns := tuple(c for c in takewhile(lambda c: c is not None, key) if c))
            ),
            columns_types,
        )
        for table, columns_types in types.items()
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
    references = _references_told(await conn.fetch(_REFERENCES))
    return {
        table: TableValues(
            named,
            compares[table],
            tuple(
                tuple(c for c in key if c is not None)
                for key in keys.get(table, {}).values()
                if None not in key
            ),
            references.get(table, ()),
        )
        for table, named in kinds.items()
    }


def _references_told(
    rows: Iterable[Mapping[str, Any]],
) -> dict[tuple[str, str], tuple[Reference, ...]]:
    """The foreign keys of each table every column of which counts, by the catalog's ``rows``."""
    keys: dict[tuple[str, str], dict[int, list[Mapping[str, Any]]]] = {}
    for row in rows:
        table_keys = keys.setdefault((row["schema_name"], row["table_name"]), {})
        table_keys.setdefault(row["key_id"], []).append(row)
    return {
        table: tuple(
            Reference(
                (key[0]["to_schema"], key[0]["to_table"]),
                tuple((row["column_name"], row["to_column"]) for row in key),
            )
            for key in of_table.values()
            if all(row["same"] for row in key)
        )
        for table, of_table in keys.items()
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


async def read_sources(state: Any) -> None:
    """Read the indexes of each PostgreSQL source of the bound runtime, and the NOT NULL columns
    of each whose dialect needs told, and put in force what changed. A quiet source is not read:
    its next query reads it."""
    runtime = state._active_runtime()
    use = runtime.source_indexes.use
    await _read_chosen(state, runtime, lambda sid: sid not in use.quiet)


async def read_answered(state: Any) -> None:
    """The scheduled read: each source that answered a query since it was last read, and each never
    read. One read before and not queried since is quiet from now: its facts are dropped and its
    next query reads it again."""
    runtime = state._active_runtime()
    use = runtime.source_indexes.use
    with _replacing:
        asked = set(use.answered)
        idle = use.read - asked - use.quiet

    def chosen(source_id: str) -> bool:
        return source_id in asked or (source_id not in use.read and source_id not in use.quiet)

    await _read_chosen(state, runtime, chosen, quieted=idle)


class _Unanswered(Exception):
    """The source did not answer what was asked of it (``DirectDriver.unanswered``)."""


async def _asked(driver: DirectDriver, reading: Callable[[DirectDriver], Awaitable[_T]]) -> _T:
    try:
        return await reading(driver)
    except Exception as error:
        if isinstance(error, driver.unanswered):
            raise _Unanswered(str(error) or type(error).__name__) from error
        raise


async def _facts(driver: DirectDriver) -> tuple[Indexes, Values]:
    return await driver.fetch_indexes(), await driver.fetch_values()  # pyright: ignore[reportAttributeAccessIssue]


async def _read_chosen(
    state: Any,
    runtime: OrgRuntime,
    chosen: Callable[[str], bool],
    quieted: set[str] | frozenset[str] = frozenset(),
) -> None:
    from provisa.api.org_runtime import sources_of

    use = runtime.source_indexes.use
    handles = state.source_pools.of(sources_of(state))
    present: set[str] = set()
    taken: set[str] = set()
    found: dict[str, Indexes] = {}
    values: dict[str, Values] = {}
    failed: dict[str, str] = {}
    required: dict[str, Required] = {}
    required_failed: dict[str, str] = {}
    unasked: set[str] = set()

    def stands(source_id: str, what: str, held: Mapping[str, Any], error: Exception) -> bool:
        """Whether what is ``held`` of the source stands after ``error``: it was asked and did not
        answer. It is in use still, so the next scheduled read asks it again; with nothing held,
        its next query does."""
        if not isinstance(error, _Unanswered):
            return False
        use.answered.add(source_id)
        if source_id not in held:
            unasked.add(source_id)
            return False
        taken.discard(source_id)
        log.warning(
            "%s of source %s could not be read; those read before stand: %s", what, source_id, error
        )
        return True

    for source_id, dialect in list(runtime.source_dialects.items()):
        # One with no connection of its own is answered by the engine, in the engine's dialect.
        if dialect not in _REQUIRED or not state.source_pools.has(source_id):
            continue
        present.add(source_id)
        if not chosen(source_id) or source_id in quieted:
            continue
        taken.add(source_id)
        use.answered.discard(source_id)
        try:
            required[source_id] = await _asked(
                handles.get(source_id), lambda driver, told=dialect: read_required(driver, told)
            )
        except Exception as error:  # allow-ble: REQ-2404 keeps the nulls' key for such a source, with the reason logged
            if stands(source_id, "the NOT NULL columns", runtime.source_indexes.required, error):
                continue
            required_failed[source_id] = str(error) or type(error).__name__
            if runtime.source_indexes.required_unread.get(source_id) != required_failed[source_id]:
                log.warning(
                    "the NOT NULL columns of source %s could not be read", source_id, exc_info=True
                )
    for source_id, kind in list(runtime.source_types.items()):
        if kind != "postgresql":
            continue
        present.add(source_id)
        if not state.source_pools.has(source_id):
            failed[source_id] = "the source has no connection of its own"
            continue
        if not chosen(source_id) or source_id in quieted:
            continue
        taken.add(source_id)
        use.answered.discard(source_id)
        try:
            found[source_id], values[source_id] = await _asked(handles.get(source_id), _facts)
        except Exception as error:  # allow-ble: REQ-2404 counts such a source as having no index, with the reason shown
            if stands(source_id, "the indexes", runtime.source_indexes.sources, error):
                continue
            failed[source_id] = str(error) or type(error).__name__
            if runtime.source_indexes.unread.get(source_id) != failed[source_id]:
                log.warning("the indexes of source %s could not be read", source_id, exc_info=True)
    declared, declared_present = await _read_declared(state, runtime, handles)
    present |= declared_present
    taken_files = declared_present  # read now, or not to be read: nothing of before is kept
    fresh = {
        "declared": declared,
        "sources": found,
        "values": values,
        "unread": failed,
        "required": required,
        "required_unread": required_failed,
    }
    # What was read replaces what was held of those sources alone; a quiet one's is dropped, and so
    # is that of one no longer read here. Under the lock: another read may have landed meanwhile.
    gone = taken | quieted | taken_files

    def merged(held: SourceIndexes) -> dict[str, Any]:
        use.read |= taken
        use.quiet -= taken
        use.quiet |= quieted | unasked
        out: dict[str, Any] = {}
        for name, read in fresh.items():
            kept = getattr(held, name)
            out[name] = {
                sid: was
                for sid, was in kept.items()
                if sid in present and sid not in gone and sid not in read
            } | read
        return out

    _put_from(runtime, merged)


async def _read_declared(
    state: Any, runtime: OrgRuntime, handles: Any
) -> tuple[dict[str, Declared], set[str]]:
    """What each SQLite source's file declares, and which sources those are. One that cannot be
    read (its file is gone) keeps nothing: its reads are the engine's, which says why they fail."""
    from provisa.core.source_type_descriptor import types_with
    from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver

    by_file = types_with("direct_by_declared_types")
    found: dict[str, Declared] = {}
    present: set[str] = set()
    for source_id, kind in list(runtime.source_types.items()):
        if kind not in by_file or not state.source_pools.has(source_id):
            continue
        driver = handles.get(source_id)
        if not isinstance(driver, SQLAlchemyDriver) or not driver.reads_local_file:
            continue  # REQ-1997: a remote file is the engine's
        present.add(source_id)
        try:
            found[source_id] = await driver.fetch_declared()
        except Exception as error:  # allow-ble: REQ-1660 leaves such a source's reads to the engine, with the reason logged
            log.warning("the file of source %s could not be read: %s", source_id, error)
    return found, present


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
    _put_from(runtime, lambda _held: {"copies": copies}, lambda changed: _copied(state, changed))
    runtime.index_stamp = stamp


def _copied(state: Any, addresses: Collection[tuple[str, str]]) -> set[int] | None:
    """The registered tables whose copies are at ``addresses``. None when one is no table's own: a
    stored view's answers reads of the tables it is built from, which do not name it. Every view is
    a table of the derived source, and an entity view is stored at the replica address of its own
    registration (``entities.views.stored_target``)."""
    from provisa.core.models import DERIVED_SOURCE_ID

    backend = state.federation_engine.engine.backend
    left, found = set(addresses), set()
    for table in state.tables:
        if table["source_id"] == DERIVED_SOURCE_ID:
            continue
        at = backend.replica_address(
            state,
            source_id=table["source_id"],
            schema_name=table["schema_name"],
            table_name=table["table_name"],
        )
        if (at.schema, at.table) in addresses:
            left.discard((at.schema, at.table))
            found.add(int(table["id"]))
    return None if left else found


def _put(runtime: OrgRuntime, **read: Any) -> None:
    _put_from(runtime, lambda _held: read)


def _put_from(
    runtime: OrgRuntime,
    reading: Callable[[SourceIndexes], dict[str, Any]],
    copied: Callable[[Collection[tuple[str, str]]], set[int] | None] = lambda _changed: None,
) -> None:
    """``copied``: the tables whose copies are at the addresses it is given (:func:`_copied`)."""
    with _replacing:
        held = runtime.source_indexes
        read = reading(held)
        changed = {name: value for name, value in read.items() if value != getattr(held, name)}
        if not changed:
            return
        turns = dict(held.turns)
        moved: set[str] = set()
        for name in ("sources", "values", "required"):
            was = getattr(held, name)
            now = changed.get(name, was)
            moved |= {sid for sid in now.keys() | was.keys() if now.get(sid) != was.get(sid)}
        declares = "declared" in changed
        if declares:
            was, now = held.declared, changed["declared"]
            moved |= {sid for sid in now.keys() | was.keys() if now.get(sid) != was.get(sid)}
        for source_id in moved:
            turns[source_id] = turns.get(source_id, 0) + 1
        if "copies" in changed:
            turns[_COPIES] = turns.get(_COPIES, 0) + 1
        runtime.source_indexes = replace(held, **changed, turns=turns)
    # REQ-2404: once in force. A copy's indexes state the engine's reads of its table, and what a
    # file declares decides its reads' route; the rest, its own source's direct reads.
    # A runtime no request reads yet has decided nothing (``OrgRuntime.__setattr__``).
    if runtime.served:
        tables: set[int] | None = set()
        if "copies" in changed:
            was, now = held.copies, changed["copies"]
            tables = copied({at for at in now.keys() | was.keys() if now.get(at) != was.get(at)})
        if declares or tables is None:
            model_epochs.moved()
        else:
            if tables:
                model_epochs.tables_moved(tables)
            if moved and runtime.env == PROD:
                model_epochs.sources_moved(runtime.org_id, moved)
    if declares:
        # REQ-1660: a route rests on what the file declares, and is kept by the model's version.
        from provisa.api.app import next_schema_version

        next_schema_version()


async def _read_logged(state: Any, reading: Callable[[Any], Any]) -> None:
    for read in (reading, read_copies):
        try:
            await read(state)
        except (
            Exception
        ):  # allow-ble: detached; what was read before stands and the next read tries again
            log.exception("the tables' indexes could not be read")


def start(state: Any) -> None:
    """Read the bound runtime's indexes after a build of its model, detached: no one waits."""
    spawn_background(_read_logged(state, read_sources), name="source-indexes")


async def read_every_runtime() -> None:
    """Read the indexes of each org environment this process serves, of the sources in use
    (:func:`read_answered`)."""
    from provisa.api.app import state

    for runtime in state.org_registry.runtimes():
        if runtime.model_db is None:
            continue  # dropped since listed
        org = set_current_org(runtime.org_id)
        env = set_current_env(None if runtime.env == PROD else runtime.env)
        try:
            await _read_logged(state, read_answered)
        finally:
            reset_current_env(env)
            reset_current_org(org)


def schedule(scheduler: Any) -> None:
    """Read the indexes of the sources in use again every :data:`MINUTES` minutes, in every
    worker: each holds its own."""
    from apscheduler.triggers.interval import IntervalTrigger

    scheduler.add_job(
        read_every_runtime,
        trigger=IntervalTrigger(seconds=period_s()),
        id=JOB_ID,
        name="sources:indexes",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )


def period_s() -> int:
    """The seconds the indexes are read again after: :data:`MINUTES`, which REQ-2404 states,
    unless :data:`MINUTES_ENV` names another number of minutes for a test."""
    named = os.environ.get(MINUTES_ENV)
    # REQ-2404 (amended 2026-12-13) states 5 minutes; the setting exists only for a test to run
    # several periods in its time (REQ-2404, amended 2026-12-23).
    return round((MINUTES if named is None else float(named)) * 60)
