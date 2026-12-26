# Copyright (c) 2026 Kenneth Stott
# Canary: 6d1f3b82-5a7c-4e90-b4d2-8f0c6e1a3b57
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The keys a source declares for a table (REQ-2170): its primary key, its unique (alternate)
keys and its foreign keys, read from the source's own catalog over its pooled driver, with the
columns it declares NOT NULL (REQ-2190).

Registration records them into the model (``table_columns.is_primary_key`` and
``is_alternate_key``) and discovery offers the foreign keys as relationship candidates, so every
key-dependent feature reads the source's own declaration. A source that declares no keys records
none; nothing is guessed from data. A type with no reader here, or a source with no driver in the
pool, is not read: :func:`declared_keys` answers None, never an empty declaration.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import sqlglot
import sqlglot.expressions as exp

from provisa.core.canonical_mail import key_columns
from provisa.federation import jira
from provisa.federation.servicenow import RECORD_KEY
from provisa.transpiler.catalog_read import catalog_read

if TYPE_CHECKING:
    from provisa.core.models import Table


@dataclass(frozen=True)
class ForeignKey:
    """One foreign key constraint of the table: its columns in order, each paired by position with
    the column of the other table it references."""

    columns: tuple[str, ...]
    referenced_table: str
    referenced_columns: tuple[str, ...]

    @property
    def pairs(self) -> tuple[tuple[str, str], ...]:
        """Each of its columns with the column it references."""
        return tuple(zip(self.columns, self.referenced_columns, strict=True))


@dataclass(frozen=True)
class UniqueKey:
    """A unique constraint the source declares (not its primary key), its columns in order."""

    name: str
    columns: tuple[str, ...]


@dataclass(frozen=True)
class DeclaredKeys:
    """What a source declares of one table's keys."""

    primary_key: tuple[str, ...] = ()
    unique: tuple[UniqueKey, ...] = ()
    foreign: tuple[ForeignKey, ...] = ()
    # REQ-2190: the columns it declares NOT NULL.
    not_null: frozenset[str] = frozenset()

    @property
    def alternate_columns(self) -> frozenset[str]:
        """The columns that are a unique key on their own: each one identifies a row."""
        return frozenset(key.columns[0] for key in self.unique if len(key.columns) == 1)


#: The source types whose mail tables are the canonical ones.
MAIL_SOURCES = frozenset({"google_workspace", "microsoft_365"})

#: The field every Salesforce object has and is keyed by, in lower case.
SALESFORCE_ID = "id"


def _built_in_key(source_type: str | None, table: "Table") -> tuple[str, ...] | None:
    """The key ``source_type`` itself gives ``table``: a canonical mail table's, as its columns
    are (REQ-1923), the key column every Jira form has (REQ-2069), the record key every ServiceNow
    table has (REQ-1954), and the ``Id`` every Salesforce object has (REQ-1946), as its reader
    spells it (the pgwire server ``Id``, Trino ``id``), none where it is registered without it.
    None for a table of any other source type."""
    if source_type in MAIL_SOURCES:
        return key_columns(table.table_name)
    if source_type == "jira":
        return jira.PRIMARY_KEY
    if source_type == "servicenow":
        return (RECORD_KEY,)
    if source_type == "salesforce":
        return tuple(c.name for c in table.columns if c.name.lower() == SALESFORCE_ID)
    return None


def canonical_keys(source_type: str | None, table: "Table") -> DeclaredKeys | None:
    """The keys of a table whose source type settles them (:func:`_built_in_key`); none of them
    where ``table`` states a key, which stays the only one. None for a table of any other source
    type. However the table is registered (admin, a configuration) its rows are told apart by
    this key, which search by meaning (REQ-2282) needs."""
    built_in = _built_in_key(source_type, table)
    if built_in is None:
        return None
    if any(c.is_primary_key for c in table.columns):
        return DeclaredKeys()
    return DeclaredKeys(primary_key=built_in)


Reader = Callable[[Any, str, str, str], Awaitable[DeclaredKeys]]

#: Each statement is authored once in PostgreSQL SQL, its values the schema ($1) and the table ($2),
#: and lowered for the source's dialect (REQ-913: ``catalog_read``).

#: The columns a source declares NOT NULL, from the standard information_schema.
_INFO_SCHEMA_NOT_NULL = """
SELECT column_name FROM information_schema.columns
WHERE table_schema = $1 AND table_name = $2 AND is_nullable = 'NO'
"""


async def _info_schema_not_null(
    pool: Any, source_id: str, values: tuple[str, str]
) -> frozenset[str]:
    statement = catalog_read(pool, source_id, _INFO_SCHEMA_NOT_NULL, values)
    rows = (await pool.execute(source_id, statement)).rows
    return frozenset(row[0] for row in rows)


def _grouped(rows: list) -> tuple[UniqueKey, ...]:
    """``(constraint name, column)`` rows in key order, as one key per constraint."""
    keys: dict[str, list[str]] = {}
    for name, column in rows:
        keys.setdefault(name, []).append(column)
    return tuple(UniqueKey(name, tuple(columns)) for name, columns in keys.items())


def foreign_keys(rows: Iterable[Sequence[Any]]) -> tuple[ForeignKey, ...]:
    """``(constraint, column, referenced table, referenced column)`` rows in key order, as one key
    per constraint. A constraint references one table, so a name two tables of a schema share is
    never read as one key over both."""
    keys: dict[tuple[Any, str], list[tuple[str, str]]] = {}
    for constraint, column, referenced_table, referenced_column in rows:
        keys.setdefault((constraint, referenced_table), []).append((column, referenced_column))
    return tuple(
        ForeignKey(tuple(c for c, _ in pairs), table, tuple(r for _, r in pairs))
        for (_constraint, table), pairs in keys.items()
    )


# --- PostgreSQL and the systems that speak its catalog -------------------------------------------

_INFO_SCHEMA_KEYS = """
SELECT tc.constraint_type, tc.constraint_name, kcu.column_name
FROM information_schema.table_constraints AS tc
JOIN information_schema.key_column_usage AS kcu
  ON tc.constraint_name = kcu.constraint_name
 AND tc.table_schema = kcu.table_schema
 AND tc.table_name = kcu.table_name
WHERE tc.table_schema = $1 AND tc.table_name = $2
  AND tc.constraint_type IN ('PRIMARY KEY', 'UNIQUE')
ORDER BY tc.constraint_name, kcu.ordinal_position
"""

# A foreign key's columns with the columns they reference, paired by the referenced key's own
# position (PostgreSQL's position_in_unique_constraint; SQL Server, which has none, lists a foreign
# key's columns in the order of the key it references: :func:`_info_schema_foreign`).
_INFO_SCHEMA_FOREIGN = """
SELECT kcu.constraint_name, kcu.column_name, pk.table_name, pk.column_name
FROM information_schema.referential_constraints AS rc
JOIN information_schema.key_column_usage AS kcu
  ON kcu.constraint_name = rc.constraint_name
 AND kcu.constraint_schema = rc.constraint_schema
JOIN information_schema.key_column_usage AS pk
  ON pk.constraint_name = rc.unique_constraint_name
 AND pk.constraint_schema = rc.unique_constraint_schema
 AND pk.ordinal_position = kcu.position_in_unique_constraint
WHERE kcu.table_schema = $1 AND kcu.table_name = $2
ORDER BY kcu.constraint_name, kcu.ordinal_position
"""


_POSITION_IN_KEY = "position_in_unique_constraint"


def _info_schema_foreign(paired: str) -> exp.Expr:
    """:data:`_INFO_SCHEMA_FOREIGN` with a foreign key's column paired by ``paired``, a column of
    ``key_column_usage``."""
    # REQ-913: the author's statement, read once where it is authored.
    tree = sqlglot.parse_one(_INFO_SCHEMA_FOREIGN, read="postgres")
    if paired != _POSITION_IN_KEY:
        for column in tree.find_all(exp.Column):
            if column.name == _POSITION_IN_KEY:
                column.set("this", exp.to_identifier(paired))
    return tree


def _info_schema_reader(paired: str) -> Reader:
    """The keys from the standard ``information_schema`` (CockroachDB, SQL Server)."""

    async def read(pool: Any, source_id: str, schema: str, table: str) -> DeclaredKeys:
        values = (schema, table)
        keys = await pool.execute(
            source_id, catalog_read(pool, source_id, _INFO_SCHEMA_KEYS, values)
        )
        primary = [(name, col) for kind, name, col in keys.rows if kind == "PRIMARY KEY"]
        unique = [(name, col) for kind, name, col in keys.rows if kind == "UNIQUE"]
        foreign = await pool.execute(
            source_id, catalog_read(pool, source_id, _info_schema_foreign(paired), values)
        )
        return DeclaredKeys(
            primary_key=tuple(col for _name, col in primary),
            unique=_grouped(unique),
            foreign=foreign_keys(foreign.rows),
            not_null=await _info_schema_not_null(pool, source_id, values),
        )

    return read


# PostgreSQL's own catalog, found by the schema's and table's names. Its information_schema views
# compute every constraint in the database before the table's name narrows them: on a database
# holding tens of thousands of tables (a control plane with an org schema per organization, which
# a PostgreSQL source may be) one foreign-key read took seconds, and a boot that read the keys of
# each registered table never answered (REQ-2170). The catalog also names the keys of a table its
# reader may only SELECT, which information_schema hides from it.
_PG_CATALOG_KEYS = """
SELECT CASE c.contype WHEN 'p' THEN 'PRIMARY KEY' ELSE 'UNIQUE' END, c.conname, a.attname
FROM pg_catalog.pg_constraint AS c
JOIN pg_catalog.pg_class AS t ON t.oid = c.conrelid
JOIN pg_catalog.pg_namespace AS n ON n.oid = t.relnamespace
CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k(attnum, pos)
JOIN pg_catalog.pg_attribute AS a ON a.attrelid = c.conrelid AND a.attnum = k.attnum
WHERE n.nspname = $1 AND t.relname = $2 AND c.contype IN ('p', 'u')
ORDER BY c.conname, k.pos
"""

# conkey and confkey list a foreign key's columns and the columns they reference pair by pair.
_PG_CATALOG_FOREIGN = """
SELECT c.conname, a.attname, rt.relname, ra.attname
FROM pg_catalog.pg_constraint AS c
JOIN pg_catalog.pg_class AS t ON t.oid = c.conrelid
JOIN pg_catalog.pg_namespace AS n ON n.oid = t.relnamespace
JOIN pg_catalog.pg_class AS rt ON rt.oid = c.confrelid
CROSS JOIN LATERAL unnest(c.conkey, c.confkey) WITH ORDINALITY AS k(attnum, refnum, pos)
JOIN pg_catalog.pg_attribute AS a ON a.attrelid = c.conrelid AND a.attnum = k.attnum
JOIN pg_catalog.pg_attribute AS ra ON ra.attrelid = c.confrelid AND ra.attnum = k.refnum
WHERE n.nspname = $1 AND t.relname = $2 AND c.contype = 'f'
ORDER BY c.conname, k.pos
"""


_PG_CATALOG_NOT_NULL = """
SELECT a.attname
FROM pg_catalog.pg_attribute AS a
JOIN pg_catalog.pg_class AS t ON t.oid = a.attrelid
JOIN pg_catalog.pg_namespace AS n ON n.oid = t.relnamespace
WHERE n.nspname = $1 AND t.relname = $2
  AND a.attnum > 0 AND a.attnotnull AND NOT a.attisdropped
"""


async def _pg_catalog(pool: Any, source_id: str, schema: str, table: str) -> DeclaredKeys:
    values = (schema, table)
    keys = await pool.execute(source_id, catalog_read(pool, source_id, _PG_CATALOG_KEYS, values))
    primary = [(name, col) for kind, name, col in keys.rows if kind == "PRIMARY KEY"]
    unique = [(name, col) for kind, name, col in keys.rows if kind == "UNIQUE"]
    foreign = await pool.execute(
        source_id, catalog_read(pool, source_id, _PG_CATALOG_FOREIGN, values)
    )
    required = await pool.execute(
        source_id, catalog_read(pool, source_id, _PG_CATALOG_NOT_NULL, values)
    )
    return DeclaredKeys(
        primary_key=tuple(col for _name, col in primary),
        unique=_grouped(unique),
        foreign=foreign_keys(foreign.rows),
        not_null=frozenset(row[0] for row in required.rows),
    )


# --- MySQL and the systems that speak its catalog ------------------------------------------------

# MySQL names every primary key PRIMARY and records a foreign key's target on the column itself.
_MYSQL_KEYS = """
SELECT tc.constraint_type, tc.constraint_name, kcu.column_name
FROM information_schema.table_constraints AS tc
JOIN information_schema.key_column_usage AS kcu
  ON tc.constraint_name = kcu.constraint_name
 AND tc.table_schema = kcu.table_schema
 AND tc.table_name = kcu.table_name
WHERE tc.table_schema = $1 AND tc.table_name = $2
  AND tc.constraint_type IN ('PRIMARY KEY', 'UNIQUE')
ORDER BY tc.constraint_name, kcu.ordinal_position
"""

_MYSQL_FOREIGN = """
SELECT constraint_name, column_name, referenced_table_name, referenced_column_name
FROM information_schema.key_column_usage
WHERE table_schema = $1 AND table_name = $2
  AND referenced_table_name IS NOT NULL
ORDER BY constraint_name, ordinal_position
"""


async def _mysql(pool: Any, source_id: str, schema: str, table: str) -> DeclaredKeys:
    values = (schema, table)
    keys = await pool.execute(source_id, catalog_read(pool, source_id, _MYSQL_KEYS, values))
    primary = [(name, col) for kind, name, col in keys.rows if kind == "PRIMARY KEY"]
    unique = [(name, col) for kind, name, col in keys.rows if kind == "UNIQUE"]
    foreign = await pool.execute(source_id, catalog_read(pool, source_id, _MYSQL_FOREIGN, values))
    return DeclaredKeys(
        primary_key=tuple(col for _name, col in primary),
        unique=_grouped(unique),
        foreign=foreign_keys(foreign.rows),
        not_null=await _info_schema_not_null(pool, source_id, values),
    )


# --- Oracle: its ALL_ dictionary views -------------------------------------------------------------

# Oracle has no information_schema. A constraint's type is P (primary), U (unique) or R (foreign),
# and a foreign key names the key it references, whose columns pair with its own by position.
_ORACLE_KEYS = """
SELECT c.constraint_type, c.constraint_name, k.column_name
FROM all_constraints AS c
JOIN all_cons_columns AS k
  ON k.owner = c.owner AND k.constraint_name = c.constraint_name
WHERE c.owner = $1 AND c.table_name = $2 AND c.constraint_type IN ('P', 'U')
ORDER BY c.constraint_name, k.position
"""

_ORACLE_FOREIGN = """
SELECT c.constraint_name, k.column_name, r.table_name, r.column_name
FROM all_constraints AS c
JOIN all_cons_columns AS k
  ON k.owner = c.owner AND k.constraint_name = c.constraint_name
JOIN all_cons_columns AS r
  ON r.owner = c.r_owner AND r.constraint_name = c.r_constraint_name AND r.position = k.position
WHERE c.owner = $1 AND c.table_name = $2 AND c.constraint_type = 'R'
ORDER BY c.constraint_name, k.position
"""

_ORACLE_NOT_NULL = """
SELECT column_name FROM all_tab_columns
WHERE owner = $1 AND table_name = $2 AND nullable = 'N'
"""


async def _oracle(pool: Any, source_id: str, schema: str, table: str) -> DeclaredKeys:
    values = (schema, table)
    keys = await pool.execute(source_id, catalog_read(pool, source_id, _ORACLE_KEYS, values))
    foreign = await pool.execute(source_id, catalog_read(pool, source_id, _ORACLE_FOREIGN, values))
    required = await pool.execute(
        source_id, catalog_read(pool, source_id, _ORACLE_NOT_NULL, values)
    )
    return DeclaredKeys(
        primary_key=tuple(col for kind, _name, col in keys.rows if kind == "P"),
        unique=_grouped([(name, col) for kind, name, col in keys.rows if kind == "U"]),
        foreign=foreign_keys(foreign.rows),
        not_null=frozenset(row[0] for row in required.rows),
    )


# --- SQLite: its PRAGMAs ---------------------------------------------------------------------------


# Each PRAGMA is read through its table-valued form, its one value the table or index (REQ-913).
#: cid, name, type, notnull, dflt_value, pk (its position in the key, 0 if none).
_SQLITE_TABLE_INFO = 'SELECT cid, name, type, "notnull", dflt_value, pk FROM pragma_table_info($1)'
#: seq, name, unique, origin ('u' a UNIQUE constraint), partial.
_SQLITE_INDEX_LIST = 'SELECT seq, name, "unique", origin, partial FROM pragma_index_list($1)'
#: seqno, cid, name.
_SQLITE_INDEX_INFO = "SELECT seqno, cid, name FROM pragma_index_info($1)"
#: id, seq, table, from, to, ... ; ``to`` empty means the target's key.
SQLITE_FOREIGN_KEYS = (
    'SELECT id, seq, "table", "from", "to", on_update, on_delete, "match" '
    "FROM pragma_foreign_key_list($1)"
)


async def _sqlite(pool: Any, source_id: str, _schema: str, table: str) -> DeclaredKeys:
    async def pragma(statement: str, name: str) -> list:
        return (
            await pool.execute(source_id, catalog_read(pool, source_id, statement, (name,)))
        ).rows

    info = await pragma(_SQLITE_TABLE_INFO, table)
    primary = [name for _pos, name in sorted((row[5], row[1]) for row in info if row[5])]
    unique: list[UniqueKey] = []
    for row in await pragma(_SQLITE_INDEX_LIST, table):
        if row[2] and row[3] == "u":
            columns = await pragma(_SQLITE_INDEX_INFO, row[1])
            unique.append(UniqueKey(row[1], tuple(r[2] for r in columns)))
    foreign = []
    # Each key's columns in its own order: by the key's id, then the column's place in it.
    for row in sorted(await pragma(SQLITE_FOREIGN_KEYS, table), key=lambda r: (r[0], r[1])):
        target = row[4]
        if not target:
            target_info = await pragma(_SQLITE_TABLE_INFO, row[2])
            keyed = sorted((r[5], r[1]) for r in target_info if r[5])
            target = keyed[row[1]][1]
        foreign.append((row[0], row[3], row[2], target))
    return DeclaredKeys(
        primary_key=tuple(primary),
        unique=tuple(unique),
        foreign=foreign_keys(foreign),
        not_null=frozenset(row[1] for row in info if row[3]),
    )


# --- DuckDB: its constraints table function -------------------------------------------------------

_DUCKDB_CONSTRAINTS = """
SELECT constraint_type, constraint_name, constraint_column_names, referenced_table,
       referenced_column_names
FROM duckdb_constraints()
WHERE schema_name = $1 AND table_name = $2
  AND constraint_type IN ('PRIMARY KEY', 'UNIQUE', 'FOREIGN KEY')
ORDER BY constraint_index
"""


async def _duckdb(pool: Any, source_id: str, schema: str, table: str) -> DeclaredKeys:
    values = (schema, table)
    rows = await pool.execute(source_id, catalog_read(pool, source_id, _DUCKDB_CONSTRAINTS, values))
    primary: tuple[str, ...] = ()
    unique: list[UniqueKey] = []
    foreign: list[ForeignKey] = []
    for kind, name, columns, referenced_table, referenced_columns in rows.rows:
        if kind == "PRIMARY KEY":
            primary = tuple(columns)
        elif kind == "UNIQUE":
            unique.append(UniqueKey(name, tuple(columns)))
        else:
            foreign.append(ForeignKey(tuple(columns), referenced_table, tuple(referenced_columns)))
    return DeclaredKeys(
        primary_key=primary,
        unique=tuple(unique),
        foreign=tuple(foreign),
        not_null=await _info_schema_not_null(pool, source_id, values),
    )


#: The source kinds whose catalog is read here, by the reader that reads it.
READERS: dict[str, Reader] = {
    **{kind: _pg_catalog for kind in ("postgresql", "postgres", "yugabytedb", "greenplum")},
    # CockroachDB's information_schema is its own virtual table, not PostgreSQL's view.
    "cockroachdb": _info_schema_reader(_POSITION_IN_KEY),
    "sqlserver": _info_schema_reader("ordinal_position"),
    **{kind: _mysql for kind in ("mysql", "mariadb", "singlestore", "tidb")},
    "oracle": _oracle,
    "sqlite": _sqlite,
    "duckdb": _duckdb,
}


async def declared_keys(
    pool: Any, source_type: str, source_id: str, schema: str, table: str
) -> DeclaredKeys | None:
    """What ``source_id`` declares of ``schema.table``'s keys, read over its pooled driver.
    None when it is not read here: a source kind with no reader, or no driver for it in the pool.
    A source that declares nothing answers an empty :class:`DeclaredKeys`."""
    reader = READERS.get(source_type.lower())
    if reader is None or not pool.has(source_id):
        return None
    return await reader(pool, source_id, schema, table)


__all__ = ["READERS", "DeclaredKeys", "ForeignKey", "UniqueKey", "declared_keys", "foreign_keys"]
