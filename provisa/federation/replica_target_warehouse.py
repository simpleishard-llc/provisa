# Copyright (c) 2026 Kenneth Stott
# Canary: 2f3af646-81e4-4c24-a4d2-7a3b773d034b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Where a replica's rows are written in a cloud warehouse (REQ-1915, REQ-1912).

The write faces of the warehouses that are their own store: Microsoft Fabric Warehouse,
Snowflake, Databricks and BigQuery. Each fills a build beside the replica through the
warehouse's own bulk path and then replaces the replica's ROWS in one statement or one
transaction, keeping the replica's own table: its key, comments, tags and grants are put there
by the reconcile and the catalog export, and a swap of tables would hand them to the build.

No file is written on this host: a batch is encoded in memory and sent to the warehouse or to
a stage inside it, and what was staged is removed after the load.
"""

# Requirements: REQ-1915, REQ-1912

from __future__ import annotations

import asyncio
from typing import Any

import pyarrow as pa
import sqlglot.expressions as exp

from provisa.core import request_deadline
from provisa.core.ir_arrow import arrow_schema, rows_to_batch
from provisa.federation.data_replicator import TargetCaps, TargetLoad, TargetWrite
from provisa.federation.replica_decimals import declared_size, staged_decimal
from provisa.federation.replica_target import build_table_name
from provisa.federation.sql_nodes import columns as column_nodes
from provisa.federation.sql_nodes import create_schema, drop_table, insert_select, placeholders
from provisa.federation.sql_nodes import schema as schema_node
from provisa.federation.sql_nodes import table as table_node

#: The Arrow type a ``numeric`` column is ingested as: the size Snowflake holds it at (REQ-826),
#: NUMBER(38,9) for one that declares none.
_SNOWFLAKE_DECIMAL = staged_decimal("snowflake", pa.decimal128(38, 9))
#: The Arrow type a ``numeric`` column is staged as: the size Delta holds it at, DECIMAL(38,9) for
#: one that declares none.
_DELTA_DECIMAL = staged_decimal("databricks", pa.decimal128(38, 9))

# BigQuery's Storage Write API learns of a table a little after the DDL that created it returns: a
# stream asked for in that window is answered "Requested entity was not found" for a table that
# exists. The table was created by the statement before, so that answer means "not yet": the stream
# is asked for again until it opens, within this bound. The bound holds only for a name the API has
# never known: for one dropped and created again it went on giving that answer past 60 s (warehouse
# run 48960940263), so every build's table has a name of its own (BigQueryStoreTarget).
_STREAM_OPEN_SECONDS = 60.0
_STREAM_OPEN_INTERVAL = 2.0


def _open_pending_stream(writer: Any, parent: str, stream: Any) -> Any:
    """A pending write stream on the table ``parent`` names, which the caller has just created."""
    import time

    from google.api_core.exceptions import NotFound

    deadline = time.monotonic() + _STREAM_OPEN_SECONDS
    while True:
        try:
            return writer.create_write_stream(parent=parent, write_stream=stream)
        except NotFound:
            request_deadline.check()
            if time.monotonic() >= deadline:
                raise
            time.sleep(_STREAM_OPEN_INTERVAL)


class MssqlWarehouseStoreTarget:
    """A replica in a T-SQL warehouse (Microsoft Fabric Warehouse), written by bulk parameter
    arrays over ODBC.

    One connection of the build's own carries it. Each batch is inserted into a build table
    beside the replica and committed. The swap is one transaction that deletes the replica's
    rows and inserts the build table's: the warehouse commits both or neither, so a reader sees
    the previous rows until the commit, and the replica's own table is kept. The build table is
    dropped after the swap.

    ``transactional`` is the engine's declaration that its store commits such a transaction as
    one; a store that does not (Synapse serverless, which is read-only) declares no atomic swap
    and no method builds a replica in it."""

    def __init__(
        self,
        connect: Any,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        transactional: bool,
    ) -> None:
        self._connect = connect
        self._schema = schema
        self._table = table
        self._columns = columns
        self._build = build_table_name(table)
        self._conn: Any = None
        self._begun = False
        self.caps = TargetCaps(
            frozenset({TargetWrite.BULK_BATCH}), atomic_swap=transactional, load=TargetLoad.ROW_COPY
        )

    def _ref(self, table: str) -> str:
        return self._tsql(self._node(table))

    def _node(self, table: str) -> exp.Table:
        return table_node(self._schema, table)

    @staticmethod
    def _tsql(node: exp.Expr) -> str:
        """``node`` written for SQL Server, where the warehouse executes it (REQ-913)."""
        return node.sql("tsql")

    def _ddl(self, table: str) -> str:
        from provisa.federation.mssql_warehouse_runtime import _tsql_name, _tsql_type

        cols = ", ".join(
            f"{_tsql_name(name)} {_tsql_type(ir_type)}" for name, ir_type in self._columns
        )
        return f"CREATE TABLE {self._ref(table)} ({cols})"

    def _exists(self, cur: Any, table: str) -> bool:
        cur.execute(
            "SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ?",
            (self._schema, table),
        )
        return cur.fetchone() is not None

    def _begin(self) -> None:
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            self._conn = self._connect()
        cur = self._conn.cursor()
        try:
            cur.execute(
                "SELECT 1 FROM INFORMATION_SCHEMA.SCHEMATA WHERE SCHEMA_NAME = ?", (self._schema,)
            )
            if cur.fetchone() is None:
                cur.execute(self._tsql(exp.Create(this=table_node(self._schema), kind="SCHEMA")))
            if self._exists(cur, self._build):
                cur.execute(f"DROP TABLE {self._ref(self._build)}")
            cur.execute(self._ddl(self._build))
            self._conn.commit()
        finally:
            cur.close()
        self._begun = True

    async def begin(self) -> None:
        from provisa.federation.replica_guard import require_replicas_schema

        require_replicas_schema(self._schema, self._table, action="build the replica at")
        await asyncio.to_thread(self._begin)

    def _write(self, rows: list[dict]) -> None:
        from provisa.federation.mssql_warehouse_runtime import _coerce

        names = [name for name, _ in self._columns]
        types = dict(self._columns)
        values = exp.Values(expressions=[placeholders(len(names))])
        insert = exp.Insert(this=schema_node(self._node(self._build), names), expression=values)
        cur = self._conn.cursor()
        try:
            cur.fast_executemany = True
            cur.executemany(
                self._tsql(insert),
                [
                    tuple(_coerce(row.get(name), types[name], name) for name in names)
                    for row in rows
                ],
            )
            self._conn.commit()
        finally:
            cur.close()

    async def write(self, batch: pa.RecordBatch, rows: list[dict]) -> None:
        del batch  # this face writes rows
        if rows:
            await asyncio.to_thread(self._write, rows)

    def _swap(self) -> None:
        shield = request_deadline.shielded()
        conn = self._conn
        try:
            cur = conn.cursor()
            try:
                if not self._exists(cur, self._table):
                    cur.execute(self._ddl(self._table))
                    conn.commit()
                names = [name for name, _ in self._columns]
                # One transaction (the connection is not in autocommit): both statements commit
                # together or not at all.
                cur.execute(self._tsql(exp.Delete(this=self._node(self._table))))
                copy = insert_select(self._node(self._table), names, self._node(self._build))
                cur.execute(self._tsql(copy))
                conn.commit()
                cur.execute(self._tsql(exp.Drop(tables=[self._node(self._build)], kind="TABLE")))
                conn.commit()
                self._begun = False
            finally:
                cur.close()
        finally:
            with shield.lock:
                shield.settle()
                self._conn = None
                conn.close()

    async def swap(self) -> None:
        await asyncio.to_thread(self._swap)

    def _abort(self) -> None:
        shield = request_deadline.shielded()
        conn = self._conn
        if conn is None:
            return
        try:
            conn.rollback()
            if self._begun:
                self._begun = False
                cur = conn.cursor()
                try:
                    if self._exists(cur, self._build):
                        cur.execute(f"DROP TABLE {self._ref(self._build)}")
                    conn.commit()
                finally:
                    cur.close()
        finally:
            with shield.lock:
                shield.settle()
                self._conn = None
                conn.close()

    def _drop(self) -> None:
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            conn = self._connect()
        try:
            cur = conn.cursor()
            try:
                for name in (self._build, self._table):
                    if self._exists(cur, name):
                        cur.execute(f"DROP TABLE {self._ref(name)}")
                conn.commit()
            finally:
                cur.close()
        finally:
            with shield.lock:
                shield.settle()
                conn.close()

    async def drop(self) -> None:
        """Remove the replica and any build table left beside it."""
        from provisa.federation.replica_guard import require_replicas_schema

        require_replicas_schema(self._schema, self._table, action="drop the replica at")
        await asyncio.to_thread(self._drop)

    async def abort(self) -> None:
        await asyncio.to_thread(self._abort)


def _bigquery_arrow_type(ir_type: str) -> pa.DataType:
    """The Arrow type the Storage Write API takes for the BigQuery column of an IR type."""
    from provisa.core.ir_types import to_ir
    from provisa.federation.bigquery_store import bq_type

    by_column: dict[str, pa.DataType] = {
        "INT64": pa.int64(),
        "STRING": pa.string(),
        "BOOL": pa.bool_(),
        "FLOAT64": pa.float64(),
        "DATE": pa.date32(),
        "TIMESTAMP": pa.timestamp("us", tz="UTC"),
        "TIME": pa.time64("us"),
        "BYTES": pa.binary(),
        "JSON": pa.string(),
    }
    if to_ir(ir_type) == "numeric":
        size = declared_size(ir_type, "bigquery")
        if size is None:
            return pa.decimal128(38, 9)  # a NUMERIC with no declared size
        # The Storage Write API takes a NUMERIC as a 128-bit decimal, a BIGNUMERIC as a 256-bit one.
        big = bq_type(ir_type).startswith("BIGNUMERIC")
        return pa.decimal256(*size) if big else pa.decimal128(*size)
    column = bq_type(ir_type)
    if column not in by_column:
        raise ValueError(f"no Arrow type for BigQuery column type {column!r} ({to_ir(ir_type)})")
    return by_column[column]


def _bigquery_value(value: Any, arrow_type: pa.DataType, *, is_json: bool) -> Any:
    """A row value as its BigQuery column's Arrow type takes it."""
    import datetime
    import json
    from decimal import Decimal

    if value is None:
        return None
    if is_json:
        return value if isinstance(value, str) else json.dumps(value)
    if pa.types.is_decimal(arrow_type):
        return Decimal(str(value))
    if isinstance(value, str):
        if pa.types.is_timestamp(arrow_type):
            return datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if pa.types.is_date(arrow_type):
            return datetime.date.fromisoformat(value)
        if pa.types.is_time(arrow_type):
            return datetime.time.fromisoformat(value)
    elif pa.types.is_string(arrow_type):
        return str(value)  # a UUID
    return value


class BigQueryStoreTarget:
    """A replica in a BigQuery dataset, written as Arrow through the Storage Write API.

    The batches go into one PENDING write stream on a build table beside the replica: nothing
    is visible until the stream is committed, and a stream never committed is discarded by
    BigQuery. The swap is one ``MERGE`` that deletes the replica's rows and inserts the build
    table's, a single statement BigQuery applies atomically: a reader sees the previous rows
    until it commits, and the replica's own table (its key, descriptions and labels) is kept.
    The build table is deleted after the swap.

    Each build's table has a name no build had before: the replica's build name and a token. The
    Storage Write API goes on answering "not found" for a dropped name after a table is created
    under it again. One build of a replica runs at a time (the replica lock, ``replica_locks``),
    so a table of the replica's build name that stands when a build begins was left by a build
    that died, and the beginning build drops it."""

    caps = TargetCaps(
        frozenset({TargetWrite.BULK_BATCH}), atomic_swap=True, load=TargetLoad.BULK_STREAM
    )

    def __init__(
        self,
        client: Any,
        *,
        project: str,
        dataset: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str],
    ) -> None:
        import secrets

        from provisa.core.ir_types import to_ir

        self._client = client
        self._project = project
        self._dataset = dataset
        self._table = table
        self._columns = columns
        self._pk = list(pk_columns)
        # What the name of each of this replica's build tables begins with.
        self._builds = build_table_name(table)
        self._build = f"{self._builds}_{secrets.token_hex(8)}"
        self._json = frozenset(name for name, ir_type in columns if to_ir(ir_type) == "json")
        self._arrow = pa.schema(
            [(name, _bigquery_arrow_type(ir_type)) for name, ir_type in columns]
        )
        self._writer: Any = None
        self._stream: Any = None
        self._stream_name = ""
        self._begun = False

    def _ref(self, table: str) -> str:
        from provisa.federation.bigquery_store import qualified

        return qualified((self._project, self._dataset, table))

    def _drop_ddl(self, table: str) -> str:
        """``DROP TABLE IF EXISTS`` the dataset's ``table``, written for BigQuery."""
        from provisa.federation.bigquery_store import table_path

        return drop_table(table_path(self._project, self._dataset, table)).sql("bigquery")

    def _drop_builds(self) -> None:
        """Drop every build table of this replica, whichever build made it."""
        for item in self._client.list_tables(f"{self._project}.{self._dataset}"):
            if item.table_id.startswith(self._builds):
                self._client.query(self._drop_ddl(item.table_id)).result()

    def _begin(self) -> None:
        from google.cloud import bigquery, bigquery_storage_v1
        from google.cloud.bigquery_storage_v1 import types, writer

        from provisa.federation.bigquery_store import create_ddl

        self._client.create_dataset(
            bigquery.Dataset(f"{self._project}.{self._dataset}"), exists_ok=True
        )
        self._drop_builds()  # left by a build of this replica that died
        self._client.query(
            create_ddl((self._project, self._dataset, self._build), self._columns, None)
        ).result()
        self._begun = True
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            self._writer = bigquery_storage_v1.BigQueryWriteClient(
                credentials=self._client._credentials
            )
        parent = self._writer.table_path(self._project, self._dataset, self._build)
        pending = _open_pending_stream(
            self._writer, parent, types.WriteStream(type_=types.WriteStream.Type.PENDING)
        )
        self._stream_name = pending.name
        template = types.AppendRowsRequest()
        template.write_stream = pending.name
        arrow_rows = types.AppendRowsRequest.ArrowData()
        arrow_rows.writer_schema.serialized_schema = self._arrow.serialize().to_pybytes()
        template.arrow_rows = arrow_rows
        self._stream = writer.AppendRowsStream(self._writer, template)

    async def begin(self) -> None:
        from provisa.federation.replica_guard import require_replicas_schema

        require_replicas_schema(self._dataset, self._table, action="build the replica at")
        await asyncio.to_thread(self._begin)

    def _write(self, rows: list[dict]) -> None:
        from google.cloud.bigquery_storage_v1 import types

        arrays = [
            pa.array(
                [
                    _bigquery_value(
                        row.get(field.name), field.type, is_json=field.name in self._json
                    )
                    for row in rows
                ],
                type=field.type,
            )
            for field in self._arrow
        ]
        batch = pa.RecordBatch.from_arrays(arrays, schema=self._arrow)
        request = types.AppendRowsRequest()
        arrow_rows = types.AppendRowsRequest.ArrowData()
        arrow_rows.rows.serialized_record_batch = batch.serialize().to_pybytes()
        request.arrow_rows = arrow_rows
        self._stream.send(request).result()  # raises what the service refused

    async def write(self, batch: pa.RecordBatch, rows: list[dict]) -> None:
        del batch
        if rows:
            await asyncio.to_thread(self._write, rows)

    def _close_stream(self) -> None:
        """Close the append stream's connection. It has one only from its first send (a build of no
        rows never opens it) until the service ends it, and the client refuses to close a stream
        that has none. No row is lost with it: each batch was acknowledged as it was sent."""
        stream, self._stream = self._stream, None
        if stream is not None and stream.is_active:
            stream.close()

    def _close_writer(self) -> None:
        self._close_stream()
        writer_client, self._writer = self._writer, None
        if writer_client is not None:
            writer_client.transport.close()

    def _swap(self) -> None:
        from google.cloud.bigquery_storage_v1 import types

        from provisa.federation.bigquery_store import create_ddl

        shield = request_deadline.shielded()
        try:
            self._close_stream()
            self._writer.finalize_write_stream(name=self._stream_name)
            commit = types.BatchCommitWriteStreamsRequest()
            commit.parent = self._writer.table_path(self._project, self._dataset, self._build)
            commit.write_streams = [self._stream_name]
            committed = self._writer.batch_commit_write_streams(commit)
            if committed.stream_errors:
                raise RuntimeError(
                    f"BigQuery refused the build of {self._ref(self._table)}: "
                    + "; ".join(str(error.error_message) for error in committed.stream_errors)
                )
            self._client.query(
                create_ddl((self._project, self._dataset, self._table), self._columns, self._pk)
            ).result()
            self._client.query(self._replace_merge()).result()
            self._client.query(self._drop_ddl(self._build)).result()
            self._begun = False
        finally:
            with shield.lock:
                shield.settle()
                self._close_writer()

    def _replace_merge(self) -> str:
        """``MERGE replica USING build ON FALSE``: every replica row deleted and every build row
        inserted, in one statement, written for BigQuery."""
        from provisa.federation.bigquery_store import table_path

        names = [name for name, _ in self._columns]
        insert = exp.Insert(
            this=exp.Tuple(expressions=column_nodes(names)),
            expression=exp.Tuple(expressions=column_nodes(names)),
        )
        merge = exp.Merge(
            this=table_path(self._project, self._dataset, self._table).as_("replica"),
            using=table_path(self._project, self._dataset, self._build).as_("build"),
            on=exp.false(),
            whens=exp.Whens(
                expressions=[
                    exp.When(matched=False, source=True, then=exp.var("DELETE")),
                    exp.When(matched=False, source=False, then=insert),
                ]
            ),
        )
        return merge.sql("bigquery")

    async def swap(self) -> None:
        await asyncio.to_thread(self._swap)

    def _abort(self) -> None:
        shield = request_deadline.shielded()
        try:
            if self._begun:
                self._begun = False
                # The uncommitted stream goes with its table.
                self._client.query(self._drop_ddl(self._build)).result()
        finally:
            with shield.lock:
                shield.settle()
                self._close_writer()

    def _drop(self) -> None:
        self._client.query(self._drop_ddl(self._table)).result()
        self._drop_builds()

    async def drop(self) -> None:
        """Remove the replica and any build table left beside it."""
        from provisa.federation.replica_guard import require_replicas_schema

        require_replicas_schema(self._dataset, self._table, action="drop the replica at")
        await asyncio.to_thread(self._drop)

    async def abort(self) -> None:
        await asyncio.to_thread(self._abort)


#: The Unity Catalog volume, in the replicas schema, that holds a build's staged batches.
DATABRICKS_BUILD_VOLUME = "provisa_replica_builds"


class DatabricksStoreTarget:
    """A replica in a Unity Catalog Delta table, written from Parquet staged in a volume.

    The build has no build table: its staging directory in the replicas schema's volume is the
    build. Each batch is encoded to Parquet in memory and uploaded there as a stream, never to a
    file on this host. The swap is one ``INSERT OVERWRITE`` of the replica from every staged
    file, a single Delta commit: a reader sees the previous rows until it lands, and the
    replica's own table (its key, comments, tags and grants) is kept. The staged files are
    removed after the swap, or on abort; files left by a build that died are removed by the
    next build of the same replica."""

    caps = TargetCaps(
        frozenset({TargetWrite.BULK_BATCH}), atomic_swap=True, load=TargetLoad.BULK_STREAM
    )

    def __init__(
        self,
        connect: Any,
        *,
        catalog: str,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str],
    ) -> None:
        import secrets

        self._connect = connect
        self._catalog = catalog
        self._schema = schema
        self._table = table
        self._columns = columns
        self._pk = list(pk_columns)
        self._arrow = arrow_schema(columns, decimal=_DELTA_DECIMAL)
        self._root = (
            f"/Volumes/{catalog}/{schema}/{DATABRICKS_BUILD_VOLUME}/{build_table_name(table)}"
        )
        self._dir = f"{self._root}/{secrets.token_hex(8)}"
        self._conn: Any = None
        self._staged: list[str] = []

    def _execute(self, sql: str, **kwargs: Any) -> list:
        cur = self._conn.cursor()
        try:
            cur.execute(sql, **kwargs)
            return cur.fetchall() if cur.description else []
        finally:
            cur.close()

    def _remove_under(self, directory: str) -> None:
        """Remove every file under ``directory`` of the volume (one level of build directories,
        each holding only files)."""
        for entry in self._execute(f"LIST '{directory}'"):
            path, name = str(entry[0]), str(entry[1])
            if name.endswith("/"):
                self._remove_under(path.rstrip("/"))
            else:
                self._execute(f"REMOVE '{path}'")

    def _begin(self) -> None:
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            self._conn = self._connect()
        self._execute(create_schema(table_node(self._catalog, self._schema)).sql("databricks"))
        volume = table_node(self._catalog, self._schema, DATABRICKS_BUILD_VOLUME)
        self._execute(exp.Create(this=volume, kind="VOLUME", exists=True).sql("databricks"))
        volume_root = f"/Volumes/{self._catalog}/{self._schema}/{DATABRICKS_BUILD_VOLUME}"
        builds = {str(entry[1]).rstrip("/") for entry in self._execute(f"LIST '{volume_root}'")}
        if build_table_name(self._table) in builds:
            self._remove_under(self._root)  # left by a build of this replica that died

    async def begin(self) -> None:
        from provisa.federation.replica_guard import require_replicas_schema

        require_replicas_schema(self._schema, self._table, action="build the replica at")
        await asyncio.to_thread(self._begin)

    def _write(self, rows: list[dict]) -> None:
        import io

        import pyarrow.parquet as pq

        batch = rows_to_batch(rows, self._columns, self._arrow, decimal=_DELTA_DECIMAL)
        buffer = io.BytesIO()
        pq.write_table(pa.Table.from_batches([batch]), buffer)
        buffer.seek(0)
        path = f"{self._dir}/part-{len(self._staged):08d}.parquet"
        self._execute(f"PUT '__input_stream__' INTO '{path}' OVERWRITE", input_stream=buffer)
        self._staged.append(path)

    async def write(self, batch: pa.RecordBatch, rows: list[dict]) -> None:
        del batch
        if rows:
            await asyncio.to_thread(self._write, rows)

    def _unstage(self) -> None:
        staged, self._staged = self._staged, []
        for path in staged:
            self._execute(f"REMOVE '{path}'")

    def _swap(self) -> None:
        from provisa.federation.databricks_store import _create_ddl, _ddl_type

        shield = request_deadline.shielded()
        try:
            self._execute(
                _create_ddl(self._catalog, self._schema, self._table, self._columns, self._pk)
            )
            target = table_node(self._catalog, self._schema, self._table)
            if self._staged:
                names = [name for name, _ in self._columns]
                projection = [
                    exp.cast(
                        exp.column(name, quoted=True),
                        exp.DataType.build(_ddl_type(ir_type), dialect="databricks"),
                    )
                    for name, ir_type in self._columns
                ]
                # read_files is Databricks' table function over the staged Parquet directory.
                files = exp.func(
                    "read_files",
                    exp.Literal.string(f"{self._dir}/"),
                    exp.Kwarg(this=exp.var("format"), expression=exp.Literal.string("parquet")),
                )
                query = exp.select(*projection).from_(files)
                insert = exp.Insert(
                    this=schema_node(target, names), expression=query, overwrite=True
                )
                self._execute(insert.sql("databricks", normalize_functions=False))
                self._unstage()
            else:
                # the source has no rows
                self._execute(exp.TruncateTable(expressions=[target]).sql("databricks"))
        finally:
            with shield.lock:
                shield.settle()
                conn, self._conn = self._conn, None
                conn.close()

    async def swap(self) -> None:
        await asyncio.to_thread(self._swap)

    def _abort(self) -> None:
        shield = request_deadline.shielded()
        conn = self._conn
        if conn is None:
            return
        try:
            self._unstage()
        finally:
            with shield.lock:
                shield.settle()
                self._conn = None
                conn.close()

    def _drop(self) -> None:
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            self._conn = self._connect()
        try:
            target = table_node(self._catalog, self._schema, self._table)
            self._execute(drop_table(target).sql("databricks"))
        finally:
            with shield.lock:
                shield.settle()
                conn, self._conn = self._conn, None
                conn.close()

    async def drop(self) -> None:
        """Remove the replica. Files a build of it left staged are removed by the next build
        of the same replica, or go with the replicas schema's volume."""
        from provisa.federation.replica_guard import require_replicas_schema

        require_replicas_schema(self._schema, self._table, action="drop the replica at")
        await asyncio.to_thread(self._drop)

    async def abort(self) -> None:
        await asyncio.to_thread(self._abort)


def snowflake_adbc_connect(url: str, database: str) -> Any:
    """An ADBC connection to ``database`` in the Snowflake account of the engine URL
    (``snowflake://user:pass@account/db/schema?warehouse=WH&role=ROLE``), each statement its own
    transaction. ADBC is the Arrow write path: a batch is encoded to Parquet in memory and sent
    to a stage of the account, never to a file on this host."""
    from urllib.parse import parse_qs, unquote, urlparse

    import adbc_driver_snowflake.dbapi as adbc

    u = urlparse(url)
    if not u.hostname or not u.username:
        raise ValueError("snowflake engine URL requires account host and user")
    query = parse_qs(u.query)
    kwargs = {
        "username": unquote(u.username),
        "password": unquote(u.password) if u.password else "",
        "adbc.snowflake.sql.account": u.hostname,
        "adbc.snowflake.sql.db": database,
    }
    for option in ("warehouse", "role"):
        if option in query:
            kwargs[f"adbc.snowflake.sql.{option}"] = query[option][0]
    return adbc.connect(db_kwargs=kwargs, autocommit=True)


class SnowflakeStoreTarget:
    """A replica in a Snowflake database, written by ADBC Arrow ingest.

    Each batch is ingested into a build table beside the replica: the driver encodes it to
    Parquet in memory, sends it to a stage of the account and copies it in. The swap is one
    ``INSERT OVERWRITE`` of the replica from the build table, which Snowflake applies as a
    single statement: a reader sees the previous rows until it commits. The replica's own table
    is kept, so its key, comments, tags and grants stay on it — a table swap
    (``ALTER TABLE ... SWAP WITH``) hands those to the build table and was measured to leave the
    replica's name without them. The build table is dropped after the swap."""

    caps = TargetCaps(
        frozenset({TargetWrite.BULK_BATCH}), atomic_swap=True, load=TargetLoad.BULK_STREAM
    )

    def __init__(
        self,
        connect: Any,
        *,
        database: str,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str],
    ) -> None:
        self._connect = connect
        self._database = database
        self._schema = schema
        self._table = table
        self._columns = columns
        self._pk = tuple(pk_columns)
        self._build = build_table_name(table)
        self._arrow = arrow_schema(columns, decimal=_SNOWFLAKE_DECIMAL)
        self._conn: Any = None
        self._ingested = False

    def _execute(self, sql: str) -> None:
        cur = self._conn.cursor()
        try:
            cur.execute(sql)
        finally:
            cur.close()

    def _begin(self) -> None:
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            self._conn = self._connect()
        namespace = table_node(self._database, self._schema)
        self._execute(_sf(create_schema(namespace)))
        # The driver's ingest names only the table: it lands in the session's schema.
        self._execute(_sf(exp.Use(kind=exp.var("SCHEMA"), this=namespace.copy())))
        self._execute(_sf(drop_table(table_node(self._database, self._schema, self._build))))

    async def begin(self) -> None:
        from provisa.federation.replica_guard import require_replicas_schema

        require_replicas_schema(self._schema, self._table, action="build the replica at")
        await asyncio.to_thread(self._begin)

    def _write(self, rows: list[dict]) -> None:
        # The source's batch is rebuilt to one schema per IR type, so the build table has the
        # same column types whichever driver produced the rows.
        batch = rows_to_batch(rows, self._columns, self._arrow, decimal=_SNOWFLAKE_DECIMAL)
        cur = self._conn.cursor()
        try:
            cur.adbc_ingest(
                self._build,
                batch,
                mode="append" if self._ingested else "create",
            )
        finally:
            cur.close()
        self._ingested = True

    async def write(self, batch: pa.RecordBatch, rows: list[dict]) -> None:
        del batch
        if rows:
            await asyncio.to_thread(self._write, rows)

    def _swap(self) -> None:
        from provisa.core.ir_types import to_ir
        from provisa.federation.snowflake_store import create_ddl, ddl_type

        shield = request_deadline.shielded()
        try:
            replica_parts = (self._database, self._schema, self._table)
            replica = table_node(*replica_parts)
            build = table_node(self._database, self._schema, self._build)
            self._execute(create_ddl(replica_parts, self._columns, self._pk))
            if self._ingested:
                names = [name for name, _ in self._columns]
                projection = [
                    exp.ParseJSON(this=exp.column(name, quoted=True))
                    if to_ir(ir_type) == "json"
                    else exp.cast(
                        exp.column(name, quoted=True),
                        exp.DataType.build(ddl_type(ir_type), dialect="snowflake"),
                    )
                    for name, ir_type in self._columns
                ]
                insert = exp.Insert(
                    this=schema_node(replica, names),
                    expression=exp.select(*projection).from_(build),
                    overwrite=True,
                )
                self._execute(_sf(insert))
                self._execute(_sf(drop_table(build.copy())))
                self._ingested = False
            else:
                self._execute(_sf(exp.Delete(this=replica)))  # the source has no rows
        finally:
            with shield.lock:
                shield.settle()
                conn, self._conn = self._conn, None
                conn.close()

    async def swap(self) -> None:
        await asyncio.to_thread(self._swap)

    def _abort(self) -> None:
        shield = request_deadline.shielded()
        conn = self._conn
        if conn is None:
            return
        try:
            if self._ingested:
                self._ingested = False
                build = table_node(self._database, self._schema, self._build)
                self._execute(_sf(drop_table(build)))
        finally:
            with shield.lock:
                shield.settle()
                self._conn = None
                conn.close()

    def _drop(self) -> None:
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            self._conn = self._connect()
        try:
            for name in (self._build, self._table):
                self._execute(_sf(drop_table(table_node(self._database, self._schema, name))))
        finally:
            with shield.lock:
                shield.settle()
                conn, self._conn = self._conn, None
                conn.close()

    async def drop(self) -> None:
        """Remove the replica and any build table left beside it."""
        from provisa.federation.replica_guard import require_replicas_schema

        require_replicas_schema(self._schema, self._table, action="drop the replica at")
        await asyncio.to_thread(self._drop)

    async def abort(self) -> None:
        await asyncio.to_thread(self._abort)


def _sf(node: exp.Expr) -> str:
    """``node`` written for Snowflake, where the warehouse executes it (REQ-913)."""
    return node.sql("snowflake", normalize_functions=False)
