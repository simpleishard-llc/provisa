# Copyright (c) 2026 Kenneth Stott
# Canary: 9bce9c4e-bb27-4271-bb29-cd8a1ec6e6ef
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A session's temporary tables written in place (REQ-2176): rows added and removed by key, a
column added or widened, and each table's key indexed -- without landing the table again whole.

A store whose engine backend offers this face (:meth:`EngineBackend.session_rows`) writes a
session's tables through it: the embedded DuckDB store through its broker, as every write to that
file is, and a PostgreSQL or other SQLAlchemy store on its own connection. Any other store has no
such face, and a session's table is landed whole there on every change
(:mod:`provisa.pgwire.temp_exec`)."""

# Requirements: REQ-2176

from __future__ import annotations

from typing import Any, Protocol

import sqlglot.expressions as exp


class SessionRows(Protocol):
    """In-place writes to a session's temporary table ``schema.table``."""

    async def insert(
        self, schema: str, table: str, columns: list[tuple[str, str]], batch: Any
    ) -> None:
        """Add the Arrow ``batch``'s rows, in ``columns``' order."""
        ...

    async def delete(
        self, schema: str, table: str, key_columns: tuple[str, ...], keys: list[tuple]
    ) -> None:
        """Remove the rows whose ``key_columns`` hold one of ``keys``."""
        ...

    async def add_column(self, schema: str, table: str, column: str, kind: str) -> None:
        """Add the column ``column`` of the landed type ``kind``, NULL in every row."""
        ...

    async def retype(self, schema: str, table: str, column: str, kind: str) -> None:
        """Widen ``column`` to the landed type ``kind``, each value cast to it."""
        ...

    async def index(self, schema: str, table: str, key_columns: tuple[str, ...]) -> None:
        """Index the table on its key ``key_columns``, which no two rows share."""
        ...

    async def lookup_index(self, schema: str, table: str, columns: tuple[str, ...]) -> None:
        """Index the table on ``columns``, which a read looks rows up by (REQ-2176: a
        relationship by either end or its type, a node by its label); rows may share them."""
        ...

    async def drop_lookup_index(self, schema: str, table: str, columns: tuple[str, ...]) -> None:
        """Drop the index :meth:`lookup_index` made on ``columns`` (REQ-2176: DROP INDEX)."""
        ...


def _name(name: str) -> exp.Identifier:
    return exp.to_identifier(name, quoted=True)


def _columns(names: tuple[str, ...] | list[str], table: str | None = None) -> list[exp.Column]:
    return [exp.column(n, table=table, quoted=True) for n in names]


def _create_index(
    name: str, target: exp.Table, columns: tuple[str, ...], *, unique: bool
) -> exp.Create:
    """``CREATE [UNIQUE] INDEX IF NOT EXISTS name ON target (columns)``."""
    index = exp.Index(
        this=_name(name), table=target, params=exp.IndexParameters(columns=_columns(columns))
    )
    return exp.Create(this=index, kind="INDEX", exists=True, unique=unique)


def _add_column(target: exp.Table, column: str, kind: exp.DataType) -> exp.Alter:
    """``ALTER TABLE target ADD COLUMN column kind``."""
    added = exp.ColumnDef(this=_name(column), kind=kind)
    return exp.Alter(this=target, kind="TABLE", actions=[added])


def _index_name(table: str) -> str:
    import hashlib

    # Short and fixed, as a build table's name is: a long table name cannot run it past the
    # store's identifier limit.
    return "key__" + hashlib.sha256(table.encode()).hexdigest()[:24]


def _lookup_index_name(table: str, columns: tuple[str, ...]) -> str:
    import hashlib

    # As _index_name, one per table and column list: a schema holds one index of each name.
    return "on__" + hashlib.sha256("|".join((table, *columns)).encode()).hexdigest()[:24]


def _column_type(kind: str, dialect: Any, *, dialect_name: str | None = None) -> str:
    """The store's DDL type of the landed type ``kind``, as a landing creates the column."""
    from provisa.federation.materialize_exec import build_table

    table = build_table("s", "t", [("c", kind)], (), dialect_name=dialect_name)
    return table.c["c"].type.compile(dialect=dialect)


class DuckDBSessionRows:
    """A session's tables in the embedded DuckDB store file, written through the store broker:
    one locked operation each, which the engine's copies of the file then see."""

    def __init__(self, broker: Any) -> None:
        self._broker = broker

    def _table(self, schema: str, table: str) -> exp.Table:
        from provisa.federation.materialize_broker import _store_table

        return _store_table(schema, table)

    @staticmethod
    def _sql(node: exp.Expr) -> str:
        from provisa.federation.materialize_broker import _duck

        return _duck(node)

    def _run(self, fn: Any, *changed: tuple[str, str]) -> Any:
        """Run ``fn(con)``, which changes the rows or columns of the tables ``changed`` alone; an
        index, which no copy of a table holds, changes none."""
        import asyncio

        from provisa.federation.store_changes import Written

        return asyncio.to_thread(self._broker._run, fn, written=Written(*changed))

    async def insert(
        self, schema: str, table: str, columns: list[tuple[str, str]], batch: Any
    ) -> None:
        import pyarrow as pa

        from provisa.federation.sql_nodes import insert_select

        copy = insert_select(
            self._table(schema, table),
            [n for n, _ in columns],
            exp.table_("_session_rows", quoted=True),
        )
        statement = self._sql(copy)

        def _do(con: Any) -> None:
            con.register("_session_rows", pa.Table.from_batches([batch]))
            try:
                con.execute(statement)
            finally:
                con.unregister("_session_rows")

        await self._run(_do, (schema, table))

    async def delete(
        self, schema: str, table: str, key_columns: tuple[str, ...], keys: list[tuple]
    ) -> None:
        import pyarrow as pa

        held = pa.table({c: [k[i] for k in keys] for i, c in enumerate(key_columns)})
        same = exp.and_(
            *(
                exp.column(c, table="k", quoted=True).eq(exp.column(c, table="t", quoted=True))
                for c in key_columns
            )
        )
        matched = (
            exp.select(exp.Literal.number(1))
            .from_(exp.table_("_session_keys", quoted=True).as_("k", quoted=True))
            .where(same)
        )
        target = self._table(schema, table).as_("t", quoted=True)
        statement = self._sql(
            exp.Delete(this=target, where=exp.Where(this=exp.Exists(this=matched)))
        )

        def _do(con: Any) -> None:
            con.register("_session_keys", held)
            try:
                con.execute(statement)
            finally:
                con.unregister("_session_keys")

        await self._run(_do, (schema, table))

    def _alter(self, schema: str, table: str, alter: exp.Alter) -> Any:
        """Run the ``ALTER TABLE`` ``alter``. DuckDB alters no table an index stands on, so the
        table's indexes are dropped first and built again after, in the one operation."""
        from provisa.federation.materialize_broker import _MAT_STORE_ALIAS

        sql = self._sql(alter)

        def _do(con: Any) -> None:
            held = con.execute(
                "SELECT index_name, sql FROM duckdb_indexes() WHERE database_name = ? "
                "AND schema_name = ? AND table_name = ?",
                [_MAT_STORE_ALIAS, schema, table],
            ).fetchall()
            for name, _ in held:
                con.execute(self._sql(exp.Drop(tables=[self._table(schema, name)], kind="INDEX")))
            con.execute(sql)
            if not held:
                return
            # An index's own DDL names its table by schema alone: built with the store current.
            was = con.execute("SELECT current_database()").fetchone()[0]
            con.execute(self._sql(exp.Use(this=exp.table_(exp.to_identifier(_MAT_STORE_ALIAS)))))
            try:
                for _, ddl in held:
                    con.execute(ddl)
            finally:
                con.execute(self._sql(exp.Use(this=exp.table_(_name(was)))))

        return self._run(_do, (schema, table))

    async def add_column(self, schema: str, table: str, column: str, kind: str) -> None:
        from provisa.federation.store_connection import _duckdb_dialect

        kind_type = exp.DataType.build(_column_type(kind, _duckdb_dialect()), dialect="duckdb")
        await self._alter(schema, table, _add_column(self._table(schema, table), column, kind_type))

    async def retype(self, schema: str, table: str, column: str, kind: str) -> None:
        from provisa.federation.store_connection import _duckdb_dialect

        kind_type = exp.DataType.build(_column_type(kind, _duckdb_dialect()), dialect="duckdb")
        retyped = exp.AlterColumn(this=_name(column), dtype=kind_type)
        alter = exp.Alter(this=self._table(schema, table), kind="TABLE", actions=[retyped])
        await self._alter(schema, table, alter)

    async def index(self, schema: str, table: str, key_columns: tuple[str, ...]) -> None:
        target = self._table(schema, table)
        sql = self._sql(_create_index(_index_name(table), target, key_columns, unique=True))
        await self._run(lambda con: con.execute(sql))

    async def lookup_index(self, schema: str, table: str, columns: tuple[str, ...]) -> None:
        name = _lookup_index_name(table, columns)
        target = self._table(schema, table)
        sql = self._sql(_create_index(name, target, columns, unique=False))
        await self._run(lambda con: con.execute(sql))

    async def drop_lookup_index(self, schema: str, table: str, columns: tuple[str, ...]) -> None:
        index = self._table(schema, _lookup_index_name(table, columns))
        sql = self._sql(exp.Drop(tables=[index], kind="INDEX", exists=True))
        await self._run(lambda con: con.execute(sql))


class SqlAlchemySessionRows:
    """A session's tables in a PostgreSQL or other SQLAlchemy store, written on the store's own
    connection (:func:`provisa.federation.store_writer.store_connection`)."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    async def _execute(self, statement: Any, rows: list[dict] | None = None) -> None:
        """One statement on its own connection, committed (the connection autocommits)."""
        from provisa.federation.store_writer import store_connection

        async with store_connection(self._dsn) as conn:
            if rows is None:
                await conn.execute_core(statement)
            else:
                await conn.execute_core_many(statement, rows)

    async def _dialect(self) -> Any:
        from sqlalchemy import make_url

        return make_url(self._dsn).get_dialect()()

    def _sqlglot_dialect(self) -> str:
        """The SQLGlot dialect of the store the DSN names (``source_registry.engine_dialect``)."""
        from sqlalchemy import make_url

        from provisa.core.source_registry import engine_dialect

        backend = make_url(self._dsn).get_backend_name()
        dialect = engine_dialect(backend)
        if dialect is None:
            raise ValueError(f"the session store {backend!r} has no SQLGlot dialect")
        return dialect

    async def _execute_tree(self, node: exp.Expr) -> None:
        """``node`` written for the store and run on its own connection."""
        from sqlalchemy import text

        await self._execute(text(node.sql(self._sqlglot_dialect())))

    async def _kind(self, kind: str) -> exp.DataType:
        """The store's column type of the landed type ``kind``, as a type node."""
        written = _column_type(kind, await self._dialect())
        return exp.DataType.build(written, dialect=self._sqlglot_dialect())

    async def insert(
        self, schema: str, table: str, columns: list[tuple[str, str]], batch: Any
    ) -> None:
        from provisa.federation.materialize_exec import build_table

        target = build_table(schema, table, columns, ())
        await self._execute(target.insert(), batch.to_pylist())

    async def delete(
        self, schema: str, table: str, key_columns: tuple[str, ...], keys: list[tuple]
    ) -> None:
        from sqlalchemy import Column, MetaData, Table, tuple_

        target = Table(table, MetaData(), *(Column(c) for c in key_columns), schema=schema)
        await self._execute(target.delete().where(tuple_(*target.c).in_(keys)))

    async def add_column(self, schema: str, table: str, column: str, kind: str) -> None:
        from provisa.federation.sql_nodes import table as table_node

        kind_type = await self._kind(kind)
        await self._execute_tree(_add_column(table_node(schema, table), column, kind_type))

    async def retype(self, schema: str, table: str, column: str, kind: str) -> None:
        from provisa.federation.sql_nodes import table as table_node

        kind_type = await self._kind(kind)
        retyped = exp.AlterColumn(
            this=_name(column),
            dtype=kind_type,
            using=exp.Cast(this=exp.column(column, quoted=True), to=kind_type.copy()),
        )
        await self._execute_tree(
            exp.Alter(this=table_node(schema, table), kind="TABLE", actions=[retyped])
        )

    async def index(self, schema: str, table: str, key_columns: tuple[str, ...]) -> None:
        from provisa.federation.sql_nodes import table as table_node

        target = table_node(schema, table)
        await self._execute_tree(
            _create_index(_index_name(table), target, key_columns, unique=True)
        )

    async def lookup_index(self, schema: str, table: str, columns: tuple[str, ...]) -> None:
        from provisa.federation.sql_nodes import table as table_node

        name = _lookup_index_name(table, columns)
        target = table_node(schema, table)
        await self._execute_tree(_create_index(name, target, columns, unique=False))

    async def drop_lookup_index(self, schema: str, table: str, columns: tuple[str, ...]) -> None:
        from provisa.federation.sql_nodes import table as table_node

        index = table_node(schema, _lookup_index_name(table, columns))
        await self._execute_tree(exp.Drop(tables=[index], kind="INDEX", exists=True))
