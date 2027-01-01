# Copyright (c) 2026 Kenneth Stott
# Canary: 6c1f9a83-2d47-4e15-9a08-7b3e0d6c1f52
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""ClickHouse federation runtime — ties the connectors and execution together (REQ-909, REQ-912).

ClickHouse is one SQL engine delivered two ways, and this runtime supports both behind a single
backend seam (REQ-912):

- SERVER (HTTP)   — a running ClickHouse server over HTTP via clickhouse-connect (local or remote).
- SERVER (native) — a running server over the native TCP protocol via clickhouse-driver; lower
                    framing overhead on large transfers, needs the native port (9000/9440) open.
- EMBEDDED        — chdb, the ClickHouse engine linked into this process (no server, like DuckDB).
                    A path makes it persistent; without one the session is in-memory and per-process.

All three expose the identical SQL surface and the identical integration engines (PostgreSQL/MySQL/
S3/URL/File/MongoDB), so the connector/DDL/capability layer is shared — only ``command``/``query``
differ. Backend is chosen by the engine URL scheme (``clickhouse://`` → HTTP, ``clickhouse+native://``
→ native TCP, ``chdb://`` → embedded); ``from_url`` is the one selection point.

Each registered source is exposed at its PHYSICAL ``schema.table`` name (what
rewrite_semantic_to_physical emits). ClickHouse is a flat ``database.table`` namespace, so the
two-level physical name is modelled as a database named after the source's schema holding a view
named after the table:

- Relational sources (postgresql/mysql) mount as a DATABASE engine that auto-exposes every remote
  table; the physical view selects from ``local_schema.table``.
- File sources (csv/parquet) and MongoDB mount as a per-table TABLE engine; the physical view
  selects from that engine-backed table. File engines infer their columns; MongoDB needs a column
  list supplied from registry metadata.

execute() runs governed physical SQL through transpile("clickhouse"). This is the engine primitive
a live EngineRuntime dispatch calls; routing/HTTP wiring is separate — mirrors DuckDBFederationRuntime.
"""

from __future__ import annotations

import contextlib
import functools
import re
import threading
import uuid
from typing import TYPE_CHECKING, Any, Protocol, cast
from urllib.parse import unquote, urlparse

from provisa.core import request_deadline
from provisa.core.session_time_zone import clickhouse_spelling, told_as
import sqlglot.expressions as exp
from sqlglot.dialects.clickhouse import ClickHouse

from provisa.federation.attach_connection import (
    AttachedElsewhere,
    connection_mark,
    connection_marked,
    is_prods,
    mark_at,
    one_at_a_time,
    refuse_moved_on,
)
from provisa.federation.clickhouse_answer_types import (
    asks_types,
    described,
    may_need,
    retypes,
    typed_stream,
    typed_table,
)
from provisa.federation.clickhouse_quoting import bind_table, ch_ident, ch_lit
from provisa.federation.clickhouse_store import (
    deletes_by_its_own_row,
    drop_table_ddl,
    exchange_tables_ddl,
    existing_columns,
    kept_rows,
    system_rows,
    table_like_ddl,
    updated_rows,
)
from provisa.federation.execution_auth import kept_write, write_held
from provisa.federation.file_locks import ReadersWriterGate
from provisa.federation.sql_nodes import insert_select, select_all
from provisa.federation.sql_nodes import table as table_node
from provisa.federation.land_guard import LandGuard
from provisa.federation import clickhouse_condition_cache, clickhouse_outer_joins
from provisa.executor.drivers.clickhouse import read_rows
from provisa.executor.result import QueryResult, ResultStream

if TYPE_CHECKING:
    from clickhouse_driver.errors import ServerException
    from collections.abc import Callable, Iterable, Iterator, Sequence

    import pyarrow as pa

    from provisa.transpiler.bind_style import BoundStatement
from provisa.federation.engine import build_clickhouse_engine
from provisa.federation.runtime_support import (
    columns_from_describe,
    run_async_materialized,
    stream_rows_from_arrow,
)
from provisa.security.source_errors import SaidByDatabase
from provisa.transpiler import bind_style
from provisa.transpiler.bind_style import Statement, clickhouse_typed
from provisa.transpiler.sqlglot_nodes import StatementSettings
from provisa.transpiler.transpile import lowered_statement


def _parameter_type(value: Any) -> str:
    """The ClickHouse type a bound value is sent as (``{pN:Type}``)."""
    import datetime as _dt
    from decimal import Decimal

    if value is None:
        return "Nullable(String)"
    if isinstance(value, bool):  # before int: a bool is an int
        return "Bool"
    if isinstance(value, int):
        return "Int64"
    if isinstance(value, float):
        return "Float64"
    if isinstance(value, Decimal):
        exponent = value.as_tuple().exponent
        scale = -exponent if isinstance(exponent, int) and exponent < 0 else 0
        params = [exp.DataTypeParam(this=exp.Literal.number(n)) for n in (38, scale)]
        return exp.DataType(this=exp.DataType.Type.DECIMAL, expressions=params, nullable=False).sql(
            "clickhouse"
        )
    if isinstance(value, _dt.datetime):  # before date: a datetime is a date
        return "DateTime64(6)"
    if isinstance(value, _dt.date):
        # Date32: Date holds 1970-01-01..2149-06-06 alone and saturates a day outside it
        # (REQ-1877, amended 2026-12-21).
        return "Date32"
    if isinstance(value, str):
        return "String"
    if isinstance(value, (list, tuple)):
        return _list_type(value)
    raise TypeError(f"ClickHouse cannot bind a value of type {type(value).__name__!r}")


def _list_type(values: Sequence[Any]) -> str:
    """The ClickHouse type a bound list is sent as: an array of the one type that holds each of
    its values, nullable where one is null."""
    from decimal import Decimal

    held = [value for value in values if value is not None]
    decimals = [value for value in held if isinstance(value, Decimal)]
    if decimals and all(type(value) in (int, Decimal) for value in held):
        # One scale holds each: that of the value with the most digits after its point.
        types = {_parameter_type(min(decimals, key=lambda value: int(value.as_tuple().exponent)))}
    else:
        types = {_parameter_type(value) for value in held}
    if len(types) > 1 and types <= {"Int64", "Float64"}:
        types = {"Float64"}
    if len(types) > 1:
        raise TypeError(f"ClickHouse cannot bind a list of values of {', '.join(sorted(types))}")
    # A list of no value has no type of its own: '[]' is read as one of text, which casts to any.
    (element,) = types or {"String"}
    of = exp.DataType.build(element, dialect="clickhouse")
    of.set("nullable", len(held) < len(values))
    listed = exp.DataType(this=exp.DataType.Type.ARRAY, expressions=[of], nested=True)
    return listed.sql("clickhouse")


#: How the engine takes a statement's values (REQ-913, REQ-1194): each parameter a typed
#: ClickHouse server-side parameter (``{pN:Type}``), written at the one render, its value sent by
#: name as data, never written into the text; a repeated parameter names its one value each time.
TYPED_PARAMETERS = clickhouse_typed(_parameter_type, compiled=True)


class _SentAsWritten:
    """A value's text as the server reads it. Each client sends what it has no form for as its
    ``str``."""

    def __init__(self, text: str) -> None:
        self._text = text

    def __str__(self) -> str:
        return self._text


def _list_text(values: Sequence[Any]) -> _SentAsWritten:
    """A bound list as the text the server reads an array from. Neither client writes a list with
    a null in it as the server reads one."""
    import datetime as _dt

    from clickhouse_connect.driver.binding import str_query_value

    def written(value: Any) -> str:
        if isinstance(value, _dt.datetime):  # to the microsecond its type holds
            held = value if value.tzinfo is None else value.astimezone(_dt.UTC)
            return f"'{held.strftime('%Y-%m-%d %H:%M:%S.%f')}'"
        return str_query_value(value)

    return _SentAsWritten(f"[{', '.join(map(written, values))}]")


def _native_values(params: dict | None) -> dict | None:
    """``params`` as clickhouse-driver takes them: it puts a value it has no form for within
    quotes and escapes nothing in it, and writes a null as the text NULL, which the server reads
    as that text."""
    from clickhouse_driver.util.escape import escape_chars_map

    if not params:
        return None

    def sent(value: Any) -> Any:
        text = "\\N" if value is None else str(value)
        if value is None or isinstance(value, _SentAsWritten):
            return _SentAsWritten("".join(escape_chars_map.get(c, c) for c in text))
        return value

    return {name: sent(value) for name, value in params.items()}


def _server_text(params: dict | None) -> dict[str, str] | None:
    """``params`` as the escaped text the server reads a parameter value from."""
    from clickhouse_connect.driver.binding import format_bind_value

    if not params:
        return None
    return {name: format_bind_value(value, top_level=True) for name, value in params.items()}


class _CHBackend(Protocol):
    """The minimal execute seam shared by the server and embedded ClickHouse backends."""

    #: The backend takes no settings beside a statement, so a request's zone is written into the
    #: statement itself (``ClickHouseFederationRuntime._driven``).
    zone_in_statement: bool

    def command(self, sql: str, params: dict | None = None) -> None:
        """Run a statement for its effect (DDL/INSERT); no result is returned. ``params`` are
        its server-side parameters by name (:data:`TYPED_PARAMETERS`)."""
        ...

    def write(self, sql: str, params: dict | None = None) -> None:
        """:meth:`command` of a statement a request sent the engine: in the request's zone and
        held to its deadline, as its :meth:`query` is, where the backend takes them."""
        ...

    def query(self, sql: str, params: dict | None = None) -> tuple[list[tuple], list[str]]:
        """Run a query, returning ``(rows, column_names)``."""
        ...

    def query_arrow(self, sql: str, params: dict | None = None) -> pa.Table:
        """Run a query, returning a materialized Arrow table (REQ-986)."""
        ...

    def query_arrow_stream(
        self, sql: str, params: dict | None = None
    ) -> tuple[pa.Schema, Iterator[pa.RecordBatch]]:
        """Run a query, returning ``(schema, lazy RecordBatch iterator)`` (REQ-986)."""
        ...

    def insert_arrow(
        self, database: str, table: str, columns: list[tuple[str, str]], batch: pa.RecordBatch
    ) -> None:
        """Append one Arrow record batch to ``database.table`` as a bulk insert (REQ-1915).
        ``columns`` are the table's (name, IR type) pairs, in the batch's column order."""
        ...

    def close(self) -> None: ...


#: The longest statement ClickHouse parses: a form may write a long answer into its text (REQ-2167:
#: table_to_xml's document of pg_class passed the default 256 KiB, run 43410717058).
MAX_QUERY_SIZE = 64 * 1024 * 1024


def _request_settings(sql: str) -> dict[str, str]:
    """A statement's settings. ``session_timezone`` is a setting of this request alone, so nothing
    keeps it (REQ-2171). It is what timezone() and an instant read without a zone go by, and no
    more: what a statement reads of a stored column has the zone written into it
    (transpiler.zoned_instants). ``max_query_size`` is read before the statement is parsed."""
    settings = {"max_query_size": str(MAX_QUERY_SIZE)}
    zone = told_as(sql, clickhouse_spelling, "ClickHouse")
    return settings if zone is None else {**settings, "session_timezone": zone}


def _settings(qid: str, sql: str) -> dict[str, str]:
    """:func:`_request_settings` and the statement's id, which the HTTP client takes among them."""
    return {"query_id": qid, **_request_settings(sql)}


def _with_setting(tree: exp.Expr, name: str, value: str) -> exp.Expr:
    """``tree`` with the setting ``name = 'value'`` among its SETTINGS (REQ-913): added to the
    statement's own clause where its node takes one (a query, an INSERT), else written after the
    statement (:class:`StatementSettings`)."""
    setting = exp.EQ(this=exp.column(name), expression=exp.Literal.string(value))
    if isinstance(tree, exp.Query) and "settings" in type(tree).arg_types:
        tree.set("settings", [*(tree.args.get("settings") or []), setting])
        return tree
    if isinstance(tree, exp.Insert):
        if isinstance(tree.expression, exp.Query):
            _with_setting(tree.expression, name, value)
            return tree
        held = tree.args.get("settings")
        settings = [*(held.expressions if held else []), setting]
        tree.set("settings", exp.SettingsProperty(expressions=settings))
        return tree
    return StatementSettings(this=Statement(this=tree), expressions=[setting])


def _statement_settings_sql(self: Any, node: StatementSettings) -> str:  # noqa: ANN401
    settings = self.expressions(node, flat=True)
    # REQ-913: writer -- a statement whose node takes no SETTINGS clause, written once at
    # emission with its settings after it.
    return f"{self.sql(node, 'this')} SETTINGS {settings}"


bind_style.register_writer(ClickHouse, StatementSettings, _statement_settings_sql)


class _ServerBackend:
    """A running ClickHouse server reached over HTTP (clickhouse-connect)."""

    zone_in_statement = False  # sent among the request's settings (_settings)

    def __init__(self, *, host: str, port: int, username: str, password: str) -> None:
        import clickhouse_connect

        # No server session. clickhouse-connect otherwise gives each client one session id and sends
        # it with every statement, and a ClickHouse session admits ONE statement at a time: a second
        # statement on this runtime -- another request's, or the next one sent the moment a stream's
        # rows were read -- was refused "Session ... is locked by a concurrent client"
        # (SESSION_IS_LOCKED). Nothing here keeps state in a session (no temporary table, no SET);
        # the HTTP client's pool carries concurrent statements once none is named.
        self._conn_args = {
            "host": host,
            "port": port,
            "username": username,
            "password": password,
            "autogenerate_session_id": False,
        }
        self._client = clickhouse_connect.get_client(
            **self._conn_args,
            settings={clickhouse_outer_joins.SETTING: clickhouse_outer_joins.ON},
        )
        clickhouse_condition_cache.turn_off(self._client)

    def _kill(self, query_id: str) -> None:
        # Request-deadline cancel (REQ-1882): the query's own HTTP connection is busy, so the KILL
        # goes over a separate short-lived client.
        import clickhouse_connect

        killer = clickhouse_connect.get_client(**self._conn_args)
        try:
            killer.command(_kill_query(query_id))
        finally:
            killer.close()

    # Values travel as the server's typed query parameters ({pN:Type}, TYPED_PARAMETERS):
    # clickhouse-connect sends them as param_pN, never in the SQL text.
    # A landing, its DDL and an exchange run here whichever request asked for them: in no request's
    # zone, which a timestamp with none is read in, and past its deadline, which would leave a
    # table emptied and not yet filled.
    def command(self, sql: str, params: dict | None = None) -> None:
        self._client.command(sql, parameters=params or None)

    def write(self, sql: str, params: dict | None = None) -> None:
        qid = str(uuid.uuid4())
        with request_deadline.cancel_on_deadline(lambda: self._kill(qid)):
            self._client.command(sql, parameters=params or None, settings=_settings(qid, sql))

    def query(self, sql: str, params: dict | None = None) -> tuple[list[tuple], list[str]]:
        # Read as Arrow, its values those the row read gives (read_rows): clickhouse-connect's row
        # read (client.query) takes any text holding "INSERT INTO" -- a string literal -- for an
        # INSERT and asks the server for no output format.
        qid = str(uuid.uuid4())
        settings = _settings(qid, sql)
        with request_deadline.cancel_on_deadline(lambda: self._kill(qid)):
            return read_rows(
                self._client, sql, params or None, settings, settings.get("session_timezone")
            )

    def query_arrow(self, sql: str, params: dict | None = None) -> pa.Table:
        # clickhouse-connect requests FORMAT Arrow and returns a native pyarrow Table — no row
        # materialization (REQ-986). use_strings maps ClickHouse String to Arrow utf8, not binary.
        qid = str(uuid.uuid4())
        with request_deadline.cancel_on_deadline(lambda: self._kill(qid)):
            return self._client.query_arrow(
                sql, parameters=params or None, settings=_settings(qid, sql), use_strings=True
            )

    def query_arrow_stream(
        self, sql: str, params: dict | None = None
    ) -> tuple[pa.Schema, Iterator[pa.RecordBatch]]:
        # FORMAT ArrowStream: the server streams IPC blocks and clickhouse-connect wraps them in a
        # StreamContext over a pyarrow RecordBatchStreamReader. The context must stay open for the
        # lifetime of the iterator, so the generator owns enter/exit (REQ-986).
        import pyarrow as pa

        qid = str(uuid.uuid4())
        with request_deadline.cancel_on_deadline(lambda: self._kill(qid)):
            stream_ctx = self._client.query_arrow_stream(
                sql, parameters=params or None, settings=_settings(qid, sql), use_strings=True
            )
            reader: Any = stream_ctx.gen  # the pyarrow RecordBatchStreamReader the context wraps
            schema = reader.schema  # available before consumption; GeneratorStream needs it
        stream_ctx.__enter__()

        def _batches() -> Iterator[pa.RecordBatch]:
            try:
                for chunk in stream_ctx:
                    # clickhouse-connect yields one Arrow object per IPC block — normalize either a
                    # Table or a RecordBatch to the record batches the Flight stream expects.
                    if isinstance(chunk, pa.Table):
                        yield from chunk.to_batches()
                    else:
                        yield chunk
            finally:
                stream_ctx.__exit__(None, None, None)

        return schema, _batches()

    def insert_arrow(
        self, database: str, table: str, columns: list[tuple[str, str]], batch: pa.RecordBatch
    ) -> None:
        # One HTTP insert in the Arrow format: the server reads the batch itself, from memory.
        import pyarrow as pa

        del columns  # the batch's own column names address the table's columns
        self._client.insert_arrow(table, pa.Table.from_batches([batch]), database=database)

    def close(self) -> None:
        self._client.close()


def _engine_exception(buf: Any) -> ServerException:  # noqa: ANN401 -- the driver's buffered reader
    """An EXCEPTION packet as clickhouse-driver's readhelpers.read_exception reads it, its text
    decoded with the bytes that are not UTF-8 as backslash escapes. The driver decodes it as
    strict UTF-8, and ClickHouse's message echoes a statement's constants, so a constant whose
    bytes are not UTF-8 raised UnicodeDecodeError in place of the engine's error (REQ-2167:
    PostgreSQL's error a raise carries is read from that message). Only an EXCEPTION packet is
    read here: a String column's value is read by the driver's own column reader, unchanged."""
    from clickhouse_driver.errors import ServerException
    from clickhouse_driver.reader import read_binary_bytes, read_binary_int32, read_binary_uint8

    def text() -> str:
        # A decode of the engine's diagnostic text, not a fallback for a missing value.
        return read_binary_bytes(buf).decode("utf-8", errors="backslashreplace")

    code = read_binary_int32(buf)
    name, message, stack_trace = text(), text(), text()
    nested = _engine_exception(buf) if read_binary_uint8(buf) else None
    prefix = "" if name == "DB::Exception" else name + ". "
    return ServerException(f"{prefix}{message}. Stack trace:\n\n{stack_trace}", code, nested=nested)


@functools.cache
def _engine_text_connection() -> type:
    """clickhouse-driver's Connection, its EXCEPTION packet read by :func:`_engine_exception`."""
    from clickhouse_driver.connection import Connection

    class _EngineTextConnection(Connection):
        def receive_exception(self) -> ServerException:
            return _engine_exception(self.fin)

    return _EngineTextConnection


def _engine_text_connections(client: Any) -> None:  # noqa: ANN401 -- clickhouse_driver.Client
    """Each of ``client``'s connections reading an EXCEPTION packet by :func:`_engine_exception`:
    the one it holds, and those it rotates to (alt_hosts)."""
    for connection in (client.connection, *client.connections):
        connection.__class__ = _engine_text_connection()


class _NativeBackend:
    """A running ClickHouse server reached over the native TCP protocol (clickhouse-driver).

    Lower framing overhead than HTTP on large transfers; needs the native port (9000/9440) open.
    """

    zone_in_statement = False  # sent among the request's settings (_request_settings)

    def __init__(self, *, host: str, port: int, username: str, password: str) -> None:
        from clickhouse_driver import Client

        self._conn_args = {"host": host, "port": port, "user": username, "password": password}
        # server_side_params: the driver sends {pN:Type} values to the server as typed query
        # parameters instead of formatting them into the SQL text itself.
        # These settings go with every statement. The driver does not mark the condition cache's
        # important, and a server that has no such setting (before 25.3) passes over one so sent.
        self._client = Client(
            **self._conn_args,
            settings={
                "server_side_params": True,
                clickhouse_condition_cache.SETTING: 0,
                clickhouse_outer_joins.SETTING: clickhouse_outer_joins.ON,
            },
        )
        _engine_text_connections(self._client)

    def _kill(self, query_id: str) -> None:
        # Request-deadline cancel (REQ-1882): the query's own TCP connection is busy, so the KILL
        # goes over a separate short-lived client.
        from clickhouse_driver import Client

        killer = Client(**self._conn_args)
        try:
            killer.execute(_kill_query(query_id))
        finally:
            killer.disconnect()

    def command(self, sql: str, params: dict | None = None) -> None:
        self._client.execute(sql, _native_values(params))

    def write(self, sql: str, params: dict | None = None) -> None:
        qid = str(uuid.uuid4())
        with request_deadline.cancel_on_deadline(lambda: self._kill(qid)):
            self._client.execute(
                sql, _native_values(params), query_id=qid, settings=_request_settings(sql)
            )

    def query(self, sql: str, params: dict | None = None) -> tuple[list[tuple], list[str]]:
        # with_column_types=True → (rows, [(name, type), ...]); the driver stub types execute() as a
        # union (row-count int for DDL), so narrow it explicitly.
        qid = str(uuid.uuid4())
        with request_deadline.cancel_on_deadline(lambda: self._kill(qid)):
            result = self._client.execute(
                sql,
                _native_values(params),
                with_column_types=True,
                query_id=qid,
                settings=_request_settings(sql),
            )
        rows, cols = cast("tuple[list[tuple], list[tuple[str, str]]]", result)
        return [tuple(r) for r in rows], [c[0] for c in cols]

    def query_arrow(self, sql: str, params: dict | None = None) -> pa.Table:
        raise NotImplementedError(
            "the ClickHouse native TCP transport (clickhouse-driver) has no Arrow format; "
            "use clickhouse:// (HTTP) or chdb:// for the Arrow Flight ENGINE path"
        )

    def query_arrow_stream(
        self, sql: str, params: dict | None = None
    ) -> tuple[pa.Schema, Iterator[pa.RecordBatch]]:
        raise NotImplementedError(
            "the ClickHouse native TCP transport (clickhouse-driver) has no Arrow format; "
            "use clickhouse:// (HTTP) or chdb:// for the Arrow Flight ENGINE path"
        )

    def insert_arrow(
        self, database: str, table: str, columns: list[tuple[str, str]], batch: pa.RecordBatch
    ) -> None:
        # The native protocol has no Arrow format: the batch goes as one columnar block, each
        # column as the Python values the driver's column types take.
        from provisa.federation.clickhouse_store import native_column

        names = ", ".join(ch_ident(name) for name, _ in columns)
        data = [
            native_column(batch.column(i).to_pylist(), ir_type)
            for i, (_, ir_type) in enumerate(columns)
        ]
        # REQ-913: writer, the native driver's columnar insert is a VALUES with no rows, which
        # SQLGlot cannot write; names are ch_ident.
        insert = "INSERT INTO " + ch_ident(database, table) + " (" + names + ") VALUES"
        self._client.execute(insert, data, columnar=True)

    def close(self) -> None:
        self._client.disconnect()


def _answer_of(raw: bytes) -> pa.Table:
    """The table of a chdb answer. A statement that failed leaves its stream, a schema and no rows,
    in the session's buffer ahead of the next statement's: the answer is the last stream."""
    import pyarrow as pa

    buffer = pa.BufferReader(raw)
    table = pa.ipc.open_stream(buffer).read_all()
    while buffer.tell() < len(raw):
        table = pa.ipc.open_stream(buffer).read_all()
    return table


class ChdbRefused(SaidByDatabase, RuntimeError):
    """chdb refused a statement. chdb raises a bare RuntimeError, which says nothing of who did."""


@contextlib.contextmanager
def _engine_text() -> Iterator[None]:
    """chdb's error with its message as text. chdb decodes the engine's message as strict UTF-8,
    and ClickHouse's message echoes a statement's constants, so a constant whose bytes are not
    UTF-8 makes chdb raise UnicodeDecodeError in place of the error (REQ-2167: PostgreSQL's error
    a raise carries is read from that message)."""
    try:
        yield
    except UnicodeDecodeError as undecoded:
        # A decode of the engine's diagnostic text, not a fallback for a missing value: the bytes
        # it echoes stay as backslash escapes.
        message = undecoded.object.decode("utf-8", errors="backslashreplace")
        raise ChdbRefused(message) from undecoded
    except RuntimeError as refused:
        raise ChdbRefused(str(refused)) from refused


def _require_unicode(*texts: str) -> None:
    """Refuse text with a lone surrogate, which has no UTF-8. chdb takes it for an argument of
    another type and repeats every argument in its error: the statement, and the rows an INSERT
    writes in it (REQ-2087)."""
    try:
        for text in texts:
            text.encode()
        return
    except UnicodeEncodeError:
        pass  # refused below: the encoder's own error holds the whole text
    raise ValueError("the statement holds text that is not Unicode (a lone surrogate)")


class _EmbeddedBackend:
    """chdb — the ClickHouse engine in-process. ``path`` persists the store; None is in-memory."""

    zone_in_statement = True  # chdb takes no settings beside a statement

    def __init__(self, *, path: str | None = None) -> None:
        from chdb import session

        # chdb reads results in a named format; ArrowStream round-trips through pyarrow losslessly.
        self._session = session.Session(path) if path else session.Session()
        # Read before a statement is parsed, so a setting of the session, not of the statement.
        self._set("max_query_size", str(MAX_QUERY_SIZE))
        self._set(clickhouse_outer_joins.SETTING, clickhouse_outer_joins.ON)
        # A chdb older than the setting refuses its name. This process owns the engine, so nothing
        # keeps it from being changed.
        known = clickhouse_condition_cache.held("value").sql("clickhouse")
        if self._session.query(known, "TabSeparated").bytes():
            self._set(clickhouse_condition_cache.SETTING, "0")

    def _set(self, name: str, value: str) -> None:
        item = exp.SetItem(this=exp.column(name).eq(exp.Literal.number(value)))
        self._session.query(exp.Set(expressions=[item]).sql("clickhouse"))

    # chdb binds {pN:Type} values as the server's typed query parameters (Session.query params).
    # It passes each value's text to the server as given, and the server reads parameter text in
    # its escaped form, so each value is formatted the way clickhouse-connect formats one for the
    # server (a backslash or a tab in a string survives as itself).
    def command(self, sql: str, params: dict | None = None) -> None:
        self._ask(sql, params=params)

    def _ask(self, sql: str, *form: str, params: dict | None) -> Any:
        """chdb's answer of ``sql``, in the format ``form`` names."""
        given = _server_text(params)
        _require_unicode(sql, *(given or {}).values())
        with _engine_text():
            return self._session.query(sql, *form, params=given)

    #: The request's zone is in the statement (:attr:`zone_in_statement`); chdb takes no cancel.
    write = command

    # chdb runs the query in-process inside one blocking C call and exposes no cancel/interrupt API
    # (chdb/session/state.py: query/send_query only), so the request deadline cannot pre-empt it.
    def query(self, sql: str, params: dict | None = None) -> tuple[list[tuple], list[str]]:
        raw = self._ask(sql, "ArrowStream", params=params).bytes()
        if not raw:
            return [], []
        table = _answer_of(raw)
        cols = table.column_names
        rows = [tuple(d[c] for c in cols) for d in table.to_pylist()]
        return rows, list(cols)

    def query_arrow(self, sql: str, params: dict | None = None) -> pa.Table:
        import pyarrow as pa

        raw = self._ask(sql, "ArrowStream", params=params).bytes()
        if not raw:
            return pa.table({})
        return _answer_of(raw)

    def query_arrow_stream(
        self, sql: str, params: dict | None = None
    ) -> tuple[pa.Schema, Iterator[pa.RecordBatch]]:
        # chdb hands back the whole ArrowStream buffer at once, so this is pseudo-streaming: the
        # result is already materialized in-process. We still expose it as a batch iterator so the
        # Flight ARROW_STREAM transport is uniform across backends (REQ-986).
        import pyarrow as pa

        raw = self._ask(sql, "ArrowStream", params=params).bytes()
        if not raw:
            empty = pa.table({})
            return empty.schema, iter(())
        table = _answer_of(raw)
        return table.schema, iter(table.to_batches())

    def insert_arrow(
        self, database: str, table: str, columns: list[tuple[str, str]], batch: pa.RecordBatch
    ) -> None:
        # chdb reads a pyarrow table in this process through its Python() table function, which
        # finds the table by the name of the local variable holding it.
        import pyarrow as pa

        _replica_batch = pa.Table.from_batches([batch])
        batch_reader = exp.Table(
            this=exp.Anonymous(this="Python", expressions=[exp.column("_replica_batch")])
        )
        insert = insert_select(table_node(database, table), [n for n, _ in columns], batch_reader)
        with _engine_text():
            self._session.query(insert.sql("clickhouse", normalize_functions=False))
        del _replica_batch

    def close(self) -> None:
        self._session.close()


def _kill_query(query_id: str) -> str:
    """``KILL QUERY WHERE query_id = 'id' ASYNC``."""
    # REQ-913: writer, SQLGlot cannot parse KILL QUERY WHERE; the id is a ch_lit literal.
    return "KILL QUERY WHERE query_id = " + ch_lit(query_id) + " ASYNC"


def _create_database(name: str) -> str:
    """``CREATE DATABASE IF NOT EXISTS "name"``, written for ClickHouse."""
    return exp.Create(this=table_node(name), kind="DATABASE", exists=True).sql("clickhouse")


def _create_view(schema: str, name: str, source: exp.Table) -> str:
    """``CREATE OR REPLACE VIEW "schema"."name" AS SELECT * FROM source``: a view keeps the
    columns its table had when it was made, and the table may be made again (REQ-1914)."""
    view = exp.Create(
        this=table_node(schema, name), kind="VIEW", replace=True, expression=select_all(source)
    )
    return view.sql("clickhouse")


def _marked(ddl: str, mark: str) -> str:
    """``ddl``, a CREATE DATABASE or CREATE TABLE whose last clause is its ENGINE, carrying the
    connection mark ``mark`` as its comment."""
    # REQ-913: writer, a connector's ENGINE clause is written as given; the mark is a ch_lit literal.
    return f"{ddl} COMMENT {ch_lit(mark)}"


class ClickHouseFederationRuntime:  # REQ-825, REQ-840, REQ-909, REQ-912
    def __init__(self, backend: _CHBackend) -> None:
        self._backend = backend
        self._engine = build_clickhouse_engine()
        self._staging = "_provisa_attach"  # database holding engine-backed tables before the view
        self._backend.command(_create_database(self._staging))
        # One store connection, so one write on it at a time (two lands interleaving on it was a
        # confirmed regression). A lock serializes it, and each write runs on the thread that asked
        # for it — a read-triggered land stays on its request's thread (REQ-1882), where a
        # one-worker pool took it off.
        self._land_guard = LandGuard("ClickHouse store client")
        # What attach_source made for each source, by source id and catalog (an environment's own,
        # REQ-1529): its live views, its staged engine tables and the databases its relational
        # engine mounted (drop_source, release_source).
        self._made_lock = threading.Lock()
        self._made: dict[tuple[str, str], set[tuple[str, tuple[str, ...]]]] = {}
        # REQ-1914: the mark of the connection each of those was made of.
        self._marks: dict[tuple[str, str], str] = {}
        # REQ-1895: no attach of this process moves while a governed write runs (write_held);
        # another worker's waits for this one to record the move (``core.admitted_writes``).
        self._attach_gate = ReadersWriterGate()

    # -- backend selection (REQ-912) -------------------------------------------

    @classmethod
    def from_url(cls, url: str) -> ClickHouseFederationRuntime:
        """Build a runtime from an engine URL, selecting the backend by scheme:

        - ``chdb://`` / ``chdb:///path``            → embedded chdb (no server; path persists it)
        - ``clickhouse://user:pass@host:port``      → a ClickHouse server over HTTP (default 8123)
        - ``clickhouse+native://user:pass@host:port`` → a server over native TCP (default 9000)
        """
        u = urlparse(url)
        base, _, variant = u.scheme.partition("+")
        if base == "chdb":
            # chdb:///var/lib/x → persistent at /var/lib/x; chdb:// → in-memory. The chdb DSN uses
            # the 3-slash=absolute convention, so u.path IS the filesystem path — except on Windows,
            # where urlparse leaves a leading slash on a drive-letter path (chdb:///C:\x → /C:\x),
            # which chdb reads as a //C: UNC network path. Strip it only for a drive-letter path so
            # the POSIX absolute path (/var/lib/x) is untouched.
            path = u.path or None
            if path and re.match(r"^/[A-Za-z]:", path):
                path = path[1:]
            return cls(_EmbeddedBackend(path=path))
        if base == "clickhouse":
            if variant == "native":
                return cls(
                    _NativeBackend(
                        host=u.hostname or "localhost",
                        port=u.port or 9000,
                        # urlparse does not percent-decode; a DSN encodes reserved chars in
                        # credentials, so decode them back before connecting.
                        username=unquote(u.username) if u.username else "default",
                        password=unquote(u.password) if u.password else "",
                    )
                )
            if variant in ("", "http", "https"):
                return cls(
                    _ServerBackend(
                        host=u.hostname or "localhost",
                        port=u.port or 8123,
                        username=unquote(u.username) if u.username else "default",
                        password=unquote(u.password) if u.password else "",
                    )
                )
        raise ValueError(
            f"unknown ClickHouse engine URL scheme {u.scheme!r}; "
            "use clickhouse:// (HTTP), clickhouse+native:// (TCP), or chdb:// (embedded)"
        )

    @classmethod
    def server(
        cls,
        *,
        host: str = "localhost",
        port: int = 8123,
        username: str = "default",
        password: str = "",
    ) -> ClickHouseFederationRuntime:
        """A runtime against a running ClickHouse server (clickhouse-connect)."""
        return cls(_ServerBackend(host=host, port=port, username=username, password=password))

    @classmethod
    def native(
        cls,
        *,
        host: str = "localhost",
        port: int = 9000,
        username: str = "default",
        password: str = "",
    ) -> ClickHouseFederationRuntime:
        """A runtime against a running ClickHouse server over native TCP (clickhouse-driver)."""
        return cls(_NativeBackend(host=host, port=port, username=username, password=password))

    @classmethod
    def embedded(cls, *, path: str | None = None) -> ClickHouseFederationRuntime:
        """A runtime against embedded chdb — in-process, no server. ``path`` persists the store."""
        return cls(_EmbeddedBackend(path=path))

    @property
    def engine_kind(self) -> str:
        """The ClickHouse product this runtime runs on (REQ-2236): chDB when its backend is the
        embedded engine, a ClickHouse server otherwise (HTTP or native TCP)."""
        from provisa.transpiler import clickhouse_case_fold

        if isinstance(self._backend, _EmbeddedBackend):
            return clickhouse_case_fold.EMBEDDED
        return clickhouse_case_fold.SERVER

    @staticmethod
    def engine_kind_of(url: str | None) -> str:
        """The :attr:`engine_kind` of the runtime the ClickHouse engine builds for its engine URL
        ``url`` (``ClickHouseBackend._new_runtime``): chDB with none or a ``chdb`` one
        (:meth:`embedded`, :meth:`from_url`), a ClickHouse server otherwise."""
        from provisa.transpiler import clickhouse_case_fold

        if not url or urlparse(url).scheme == "chdb":
            return clickhouse_case_fold.EMBEDDED
        return clickhouse_case_fold.SERVER

    # -- source exposure -------------------------------------------------------

    def attach_source(self, source: Any, columns: list[tuple[str, str]] | None = None) -> None:
        """Expose an ATTACH source at its physical ``schema.table`` via the engine's connector.

        ``columns`` (name, clickhouse_type) is required only for engines that cannot infer their
        schema (MongoDB); file/relational engines ignore it.

        The view lives at ``live_view_schema(source.catalog, schema_name)``: the schema the engine
        route's SQL names it by on this catalog-incapable engine (``catalog_folded_into_schema``,
        REQ-1730), and a name carrying the source's org and environment (its catalog name,
        REQ-1266/1529), as every database the engine keeps for the source does.

        REQ-1914: ClickHouse has no lock to offer, and what it made is found and replaced in
        several statements: the workers take turns by a lock of their control plane, and whether
        this one's connection is the source's still is asked inside it. Not while a governed
        write of this process runs (``write_held``).
        """
        with self._attach_gate.write(), one_at_a_time(source.catalog):
            refuse_moved_on(source.id)
            self._attach(source, columns)

    def _attach(self, source: Any, columns: list[tuple[str, str]] | None) -> None:
        from provisa.compiler.naming import live_view_schema
        from provisa.federation.replica_guard import refuse_live_in_write_surface

        # REQ-1266/1529/1730: under the source's catalog name, which carries its org and
        # environment — where the engine route's folded SQL reads it.
        schema = live_view_schema(source.catalog, source.schema_name)
        refuse_live_in_write_surface(schema, source.table_name)  # REQ-1912
        entry = self._engine.resolve(source)  # picks the (clickhouse, source_type) connector
        details = entry.details
        # REQ-2267: for code sources the DATABASE is created with its PostgreSQL ENGINE in the
        # attach_ddl branch below; creating it here (no ENGINE) would prevent the ENGINE from
        # being set by the subsequent CREATE DATABASE IF NOT EXISTS (which would be a no-op).
        if not details.get("is_code_source"):
            self._backend.command(_create_database(schema))
        if "attach_ddl" in details:  # relational DATABASE engine (postgresql/mysql)
            if details.get("is_code_source"):
                # REQ-2267: create the DATABASE at the live-view-schema path directly so
                # ClickHouse queries the sidecar table with WHERE conditions pushed through.
                # A VIEW wrapper prevents ClickHouse from pushing predicates to its PostgreSQL
                # DATABASE engine in a JOIN, so parameter _nf_ conditions must reach the sidecar
                # directly — the DATABASE name IS the live-view schema, no VIEW needed.
                from provisa.federation.clickhouse_connectors import database_ddl

                endpoint = details["endpoint"]
                self._own(source, "database", (schema,), endpoint)
                self._backend.command(
                    _marked(
                        database_ddl(schema, details["database_engine"]),
                        mark_at(connection_mark(source), endpoint),
                    )
                )
                return
            self._own(source, "database", (details["local_schema"],))
            *before, mount = details["attach_ddl"]
            for stmt in before:
                self._backend.command(stmt)
            self._backend.command(_marked(mount, connection_mark(source)))
            remote = table_node(details["local_schema"], source.table_name)
            self._backend.command(_create_view(schema, source.table_name, remote))
            self._made_for(source, "view", (schema, source.table_name))
            return
        # per-table TABLE engine (file S3/URL/File, or MongoDB)
        from provisa.compiler.naming import store_scoped_table

        staged_parts = (self._staging, store_scoped_table(schema, source.table_name))
        mark = connection_mark(source)
        clause = bind_table(details["engine_clause"], source.table_name)
        staged = ch_ident(self._staging, f"{schema}__{source.table_name}")
        if details.get("requires_columns"):
            if not columns:
                raise ValueError(
                    f"source {source.id!r} ({source.type.value}) needs a column list to attach; "
                    "MongoDB's ClickHouse engine cannot infer its schema"
                )
            col_ddl = ", ".join(f"{ch_ident(n)} {t}" for n, t in columns)
            self._own(source, "table", staged_parts)
            # REQ-913: writer, the connector's table ENGINE clause (bind_table) is written as given.
            self._backend.command(
                _marked(f"CREATE TABLE IF NOT EXISTS {staged} ({col_ddl}) ENGINE = {clause}", mark)
            )
        else:  # file engine — ClickHouse infers the columns
            self._own(source, "table", staged_parts)
            # REQ-913: writer, the connector's table ENGINE clause (bind_table) is written as given.
            self._backend.command(
                _marked(f"CREATE TABLE IF NOT EXISTS {staged} ENGINE = {clause}", mark)
            )
        staged_node = table_node(*staged_parts)
        self._backend.command(_create_view(schema, source.table_name, staged_node))
        self._made_for(source, "view", (schema, source.table_name))

    def _own(
        self, source: Any, kind: str, parts: tuple[str, ...], endpoint: str | None = None
    ) -> None:
        """REQ-1914: leave ``parts`` (a database or a staged table) only if it was made of
        ``source``'s connection. It outlives the process that made it, and its DDL makes only what
        is not there: one made of another connection is dropped first. Each carries its
        connection's mark as its comment; one with none was made of an unknown connection.

        ``endpoint``: where the server of this process's own listens that the source is read
        through (a code source's sidecar). One left by a process that has gone dials where nothing
        listens now, or another source's server does: it is made again, once in each process."""
        with self._made_lock:
            if (kind, parts) in self._made.get((source.id, source.catalog), ()):
                return
        held = self._mark_held(kind, parts)
        mark = connection_mark(source)
        if held is not None and held != mark_at(mark, endpoint):
            if connection_marked(held) != mark and is_prods(source.catalog):
                raise AttachedElsewhere(source.id)
            self._drop(kind, parts)
        self._made_for(source, kind, parts)

    def _mark_held(self, kind: str, parts: tuple[str, ...]) -> str | None:
        """The connection mark ``parts`` carries, empty for none; None when it is not there."""
        if kind == "database":
            rows = system_rows(self._backend, "databases", "comment", name=parts[0])
        else:
            rows = system_rows(self._backend, "tables", "comment", database=parts[0], name=parts[1])
        return rows[0][0] if rows else None

    def _drop(self, kind: str, parts: tuple[str, ...]) -> None:
        gone = exp.Drop(tables=[table_node(*parts)], kind=kind.upper(), exists=True)
        self._backend.command(gone.sql("clickhouse"))

    def _made_for(self, source: Any, kind: str, parts: tuple[str, ...]) -> None:
        key = (source.id, source.catalog)
        with self._made_lock:
            self._made.setdefault(key, set()).add((kind, parts))
            self._marks[key] = connection_mark(source)

    def drop_source(self, source_id: str) -> None:
        """Drop what attach_source made for ``source_id``: a deleted source's, or one whose
        server is gone for good (REQ-2267: a dev-mode code source's sidecar stopped), so the next
        attach mounts the source as it is then. Not while a governed write runs, and one worker
        at a time in each catalog it was made under (``one_at_a_time``)."""
        with self._attach_gate.write():
            with self._made_lock:
                keys = [key for key in self._made if key[0] == source_id]
            for key in keys:
                with one_at_a_time(key[1]):
                    self._drop_made(key)

    def release_source(self, source_id: str, catalog: str) -> None:
        """REQ-1914: drop what attach_source made for ``source_id`` under ``catalog``, whose
        connection has changed -- unless another process has made it again since, of the new
        connection. Not while a governed write of this process runs (``write_held``)."""
        key = (source_id, catalog)
        with self._attach_gate.write(), one_at_a_time(catalog):
            with self._made_lock:
                made, mark = set(self._made.get(key, ())), self._marks.get(key)
            mounted = [self._mark_held(kind, parts) for kind, parts in made if kind != "view"]
            if any(held is not None and connection_marked(held) != mark for held in mounted):
                self._forget_made(key)
                return
            self._drop_made(key)

    def _drop_made(self, key: tuple[str, str]) -> None:
        """Its views first, then its staged tables, then the databases its relational engine
        mounted; forgotten once all are gone."""
        with self._made_lock:
            made = set(self._made.get(key, ()))
        for kind in ("view", "table", "database"):
            for parts in sorted(n for k, n in made if k == kind):
                self._drop(kind, parts)
        self._forget_made(key)

    def _forget_made(self, key: tuple[str, str]) -> None:
        with self._made_lock:
            self._made.pop(key, None)
            self._marks.pop(key, None)

    def detach_source(self, source: Any) -> None:
        """Remove the live view of ``source``'s table. Called when the table's reads move to its
        replica (REQ-1912): no query can then read the source through this engine."""
        from provisa.compiler.naming import live_view_schema

        schema = live_view_schema(source.catalog, source.schema_name)
        rows = system_rows(
            self._backend, "tables", "engine", database=schema, name=source.table_name
        )
        if rows and rows[0][0] == "View":  # only what a live attach created is dropped
            dropped = exp.Drop(tables=[table_node(schema, source.table_name)], kind="VIEW")
            self._backend.command(dropped.sql("clickhouse"))

    def drop_attached(self, prefixes: Iterable[str]) -> list[str]:
        """Drop what this engine keeps for the catalog names starting with any of ``prefixes``
        (an org's, or one of its environments', REQ-1921/1922): the databases a source is exposed
        under (``naming.ATTACH_KINDS``), its live-view databases (``live_view_schema``) and its
        staged engine tables. Returns the names dropped."""
        from provisa.compiler.naming import ATTACH_KINDS

        catalogs = tuple(prefixes)
        owned = tuple(f"{kind}_{p}" for kind in ATTACH_KINDS for p in catalogs) + catalogs
        dropped: list[str] = []
        rows, _ = self._backend.query("SELECT name FROM system.databases")
        for name in sorted(r[0] for r in rows if r[0].startswith(owned)):
            gone = exp.Drop(tables=[table_node(name)], kind="DATABASE", exists=True)
            self._backend.command(gone.sql("clickhouse"))
            dropped.append(name)
        rows = system_rows(self._backend, "tables", "name", database=self._staging)
        for name in sorted(r[0] for r in rows if r[0].startswith(catalogs)):
            self._backend.command(drop_table_ddl((self._staging, name)))
            dropped.append(f"{self._staging}.{name}")
        return dropped

    # -- replica terminals (REQ-1730/REQ-1633) ----------------------------------

    async def reconcile_replica(
        self,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        pk_columns: list[str] | None = None,
    ) -> str:
        """Eager reconcile (boot/registration): converge the replica ``schema.table`` WITHOUT
        copying data (DDL only), so the store is complete at startup and survives restart.
        ``schema`` is the replicas schema (REQ-1912) — a ClickHouse database that holds only
        replicas."""

        from provisa.federation.clickhouse_store import reconcile_clickhouse_native

        parts = (schema, table)
        return await self._land_guard.run(
            lambda: reconcile_clickhouse_native(
                self._backend, parts=parts, columns=columns, pk_columns=pk_columns
            ),
        )

    async def landed_table_exists(self, *, schema: str, table: str) -> bool:
        """Whether ``schema.table`` (``schema`` is the database) exists, from ClickHouse's own
        listing (``system.tables``). Absent is False; a listing that cannot be read raises."""

        def _run() -> bool:
            return bool(system_rows(self._backend, "tables", "1", database=schema, name=table))

        return await self._land_guard.run(_run)

    async def land_table(
        self,
        *,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        rows: list[dict],
        change_signal: str = "ttl",
        watermark_column: str | None = None,
        pk_columns: list[str] | None = None,
        match_floor: float = 0.0,
        shape: str | None = None,
    ) -> str:
        """The ``NativeEngineBackend.land_source_table``/``hasattr(runtime, "land_table")`` seam
        every other native engine's runtime uses (REQ-1730) — before this, ``ClickHouseFederationRuntime``
        had no landing terminal at all (REQ-1633), so this seam silently fell through to the BASE
        ``EngineBackend`` default: landing through ``store_writer``'s async path against
        ``self.engine.materialize_store()`` — the PLATFORM Postgres by default
        (``build_clickhouse_engine``'s old ``_platform_db_materialize_default``, also fixed by this
        change to ``_own_warehouse_materialize_default``), not ClickHouse itself, and ClickHouse has
        no automatic bridge reading FROM a separate Postgres landing table.

        ``schema`` is the replicas schema (REQ-1912), used directly as the database."""

        from provisa.core.change_signal import CDC, select_landing_shape
        from provisa.federation.clickhouse_store import land_clickhouse_native

        del match_floor
        landing_shape = shape or select_landing_shape(change_signal, watermark_column)
        if landing_shape == CDC:
            raise NotImplementedError(
                "ClickHouse native landing has no CDC shape; use replace or append"
            )
        parts = (schema, table)
        return await self._land_guard.run(
            lambda: land_clickhouse_native(
                self._backend, parts=parts, columns=columns, rows=rows, shape=landing_shape
            ),
        )

    async def append_arrow(
        self,
        *,
        schema: str,
        table: str,
        columns: Sequence[tuple[str, str]],
        batch: pa.RecordBatch,
    ) -> None:  # REQ-990, REQ-2404
        """Append ``batch`` to the table ``schema.table`` as one bulk insert."""
        pairs = list(columns)
        await self._land_guard.run(lambda: self._backend.insert_arrow(schema, table, pairs, batch))

    # -- metadata --------------------------------------------------------------

    def introspect_columns(self, source: Any) -> dict[str, str]:
        """Column types as the ClickHouse engine reports them for a registered source — the engine's
        metadata view (attach the source, DESCRIBE the physical relation). Returns
        ``{column_name: clickhouse_type_name}``. This is the ClickHouse implementation of the
        engine-introspection seam (REQ-825/840); callers reach it via EngineRuntime."""
        from provisa.compiler.naming import live_view_schema
        from provisa.federation.pgwire_replica import asked_read_of

        self.attach_source(source)
        phys = ch_ident(live_view_schema(source.catalog, source.schema_name), source.table_name)
        with asked_read_of(source):  # REQ-788: a file's columns are what it names
            rows, _ = self._backend.query(f"DESCRIBE TABLE {phys}")
        # DESCRIBE columns: name, type, default_type, default_expression, ...
        return columns_from_describe(rows)

    # -- execution -------------------------------------------------------------

    async def execute(self, physical_or_governed_sql: str, *, generated: bool) -> QueryResult:
        """Execute physical SQL (post-governance) on the engine (transpiled to ClickHouse)."""
        lowered = lowered_statement(
            physical_or_governed_sql,
            "clickhouse",
            generated=generated,
            engine_kind=self.engine_kind,
        )
        return await self.run(lowered.bound(TYPED_PARAMETERS, ()))

    # -- NativeEngineBackend runtime protocol ----------------------------------

    def _driven(self, statement: BoundStatement) -> tuple[str, dict | None]:
        """What the backend runs ``statement`` with: its text and its values by name. A backend
        that takes no settings beside a statement (chdb) has the request's zone written into the
        statement from its tree (:func:`_with_setting`); a SET on its one session would be every
        later statement's."""
        if self._backend.zone_in_statement:
            zone = told_as(statement.text, clickhouse_spelling, "ClickHouse")
            if zone is not None:
                statement = statement.wrapped(
                    lambda tree: _with_setting(tree, "session_timezone", zone)
                )
        named = statement.parameters if statement.values else None
        if named is not None and not isinstance(named, dict):
            raise TypeError(f"a ClickHouse statement's values are by name, not {type(named)}")
        if named is not None:
            named = {
                name: _list_text(value) if isinstance(value, (list, tuple)) else value
                for name, value in named.items()
            }
        return statement.text, named

    def run_sync(self, statement: BoundStatement) -> ResultStream:
        """Execute a statement ALREADY in the ClickHouse dialect (written by the backend seam) and
        STREAM it.

        Built on the lazy ``query_arrow_stream`` terminal (``run_arrow_stream``) so the pgwire ENGINE
        route stays memory-bounded — no full ``QueryResult`` materialization (REQ-1217, Defect 3).
        A governed write is read whole, inside its hold (``write_held``)."""
        ask = kept_write()
        if ask is not None:
            with write_held(self._attach_gate, ask):
                return self._whole(statement, self._driven(statement), ask)
        schema, batches = self.run_arrow_stream(statement)
        return stream_rows_from_arrow(
            *bytes_stream(schema, batches),
            on_release=getattr(batches, "close", None),
            declared=schema,
        )

    def _write(
        self,
        statement: BoundStatement,
        driven: tuple[str, dict | None],
        ask: Callable[[], None] | None,
    ) -> bool:
        """Run ``statement`` (as ``driven``) for its effect if it changes the database, which its
        tree says (REQ-913), and say whether it did. ClickHouse answers such a statement no
        columns, not even an empty Arrow stream: a server's answer to one read as Arrow holds no
        schema and raised ArrowInvalid. ``ask`` is the governed write under way
        (:func:`kept_write`), None for the system's own statement."""
        tree = statement.lowered
        if isinstance(tree, exp.Command) and tree.name.upper() == "SHOW":
            return False  # sqlglot reads ClickHouse's SHOW as a Command; it answers rows
        if not statement.writes:
            return False
        if ask is not None or not self._written_whole(statement):
            self._backend.write(*driven)
        return True

    def _written_whole(self, statement: BoundStatement) -> bool:
        """Run ``statement`` as the table's rows written again where it is an UPDATE of a table in
        a replicas schema, or a DELETE from one by a subquery of the row itself, and say whether it
        did. ClickHouse updates no row of a table made without row numbers, and neither updates nor
        deletes one by a subquery of the row itself, as an entity's hub is written (REQ-2281,
        REQ-2394); any other DELETE it runs as written, for its table may have another writer. The
        rows as the statement leaves them are written beside the table
        and the two exchanged, so a reader is served the rows before or the rows after. What else
        wrote the table meanwhile would be lost, so it is the system's own statement alone, on the
        tables Provisa writes: an entity's hub has one writer, the refresh that holds its view's
        claim (``mv.coordination.claim_refresh``)."""
        from provisa.federation.replica_address import is_replicas_schema
        from provisa.federation.replica_target import build_table_name

        tree = statement.lowered
        if isinstance(tree, exp.Update):
            left = updated_rows
        elif isinstance(tree, exp.Delete) and deletes_by_its_own_row(tree):
            left = kept_rows
        else:
            return False
        if not is_replicas_schema(tree.this.db):
            return False
        database, name = tree.this.db, tree.this.name
        table, beside = (database, name), (database, build_table_name(name))
        self._backend.command(drop_table_ddl(beside))
        self._backend.command(table_like_ddl(beside, table))
        columns = existing_columns(self._backend, beside)
        rows = statement.wrapped(lambda written: left(written, columns, beside))
        self._backend.write(*self._driven(rows))
        self._backend.command(exchange_tables_ddl(beside, table))
        self._backend.command(drop_table_ddl(beside))
        return True

    def _whole(
        self,
        statement: BoundStatement,
        driven: tuple[str, dict | None],
        ask: Callable[[], None] | None,
    ) -> ResultStream:
        """The answer of ``statement`` (run as ``driven``) read whole, so a String column is text
        or bytes in all of it."""
        import pyarrow as pa

        if self._write(statement, driven, ask):
            return stream_rows_from_arrow(pa.schema([]), iter(()))
        schema, batches = self._backend.query_arrow_stream(*driven)
        table = pa.Table.from_batches(batches, schema=schema)
        typed = typed_table(table, self._retypes(statement, schema))
        held = table_bytes_where_not_text(typed)
        return stream_rows_from_arrow(held.schema, iter(held.to_batches()), declared=typed.schema)

    def _retypes(
        self, statement: BoundStatement, schema: pa.Schema
    ) -> dict[int, tuple[pa.DataType, Any]]:
        """The columns of the answer of ``statement`` (``schema`` its Arrow)
        that are of a type ClickHouse's Arrow has no form of, read of the statement's own types
        (clickhouse_answer_types)."""
        if not (asks_types(statement) and may_need(schema)):
            return {}
        rows, _ = self._backend.query(*self._driven(described(statement)))
        return retypes(schema, [str(row[1]) for row in rows])

    async def run(self, statement: BoundStatement) -> QueryResult:
        sql, params = self._driven(statement)
        ask = kept_write()  # on the request's own context: the executor thread has another

        def _held(sql: str, params: dict | None) -> ResultStream:
            # REQ-1895: a governed write is asked again once it has its turn on the executor.
            with write_held(self._attach_gate, ask):
                return self._whole(statement, (sql, params), ask)

        return await run_async_materialized(_held, sql, params)

    def run_arrow(self, statement: BoundStatement) -> pa.Table:
        """Execute a ClickHouse-dialect statement and return a native Arrow table — the ENGINE
        ARROW terminal the Flight server calls (REQ-986). Mirrors run_sync but keeps results
        columnar end-to-end; its values go as typed server-side parameters
        (:data:`TYPED_PARAMETERS`), by name."""
        import pyarrow as pa

        ask = kept_write()
        with write_held(self._attach_gate, ask):
            driven = self._driven(statement)
            if self._write(statement, driven, ask):
                return pa.table({})
            table = self._backend.query_arrow(*driven)
            return typed_table(table, self._retypes(statement, table.schema))

    def run_arrow_stream(
        self, statement: BoundStatement
    ) -> tuple[pa.Schema, Iterator[pa.RecordBatch]]:
        """Execute a ClickHouse-dialect statement and return ``(schema, lazy RecordBatch
        iterator)`` — the ENGINE ARROW_STREAM terminal for the Flight server (REQ-986). A
        governed write is read whole, inside its hold (``write_held``)."""
        import pyarrow as pa

        ask = kept_write()
        driven = self._driven(statement)
        if ask is None:
            if self._write(statement, driven, None):
                return pa.schema([]), iter(())
            schema, batches = self._backend.query_arrow_stream(*driven)
            return typed_stream(schema, batches, self._retypes(statement, schema))
        with write_held(self._attach_gate, ask):
            if self._write(statement, driven, ask):
                return pa.schema([]), iter(())
            table = self._backend.query_arrow(*driven)
            table = typed_table(table, self._retypes(statement, table.schema))
        return table.schema, iter(table.to_batches())

    @property
    def connection(self):
        """The ClickHouse backend (command/query). Used by the cache terminal, which is not yet wired
        for ClickHouse — see ensure_materialize_attached."""
        return self._backend

    @property
    def connection_lock(self) -> contextlib.AbstractContextManager[Any]:
        """The lock the API-result cache terminal (``NativeEngineBackend.isolated_sync``) holds on
        ``connection`` for its block: none, since run() holds no lock on ``connection`` either."""
        return contextlib.nullcontext()

    def ensure_materialize_attached(self) -> str:
        """ClickHouse reaches an external materialization store via CREATE DATABASE ENGINE=PostgreSQL,
        and the API-result cache write expects a cursor-style terminal — not yet wired for ClickHouse.
        Federated execution (run) works; the API-cache terminal is explicit follow-up, not a fallback."""
        raise NotImplementedError(
            "clickhouse materialization-store cache terminal is not wired (execution works)"
        )

    def close(self) -> None:
        self._backend.close()


def _utf8(column: pa.Array | pa.ChunkedArray) -> bool:
    """Whether a utf8 column's bytes are UTF-8: Arrow's own full validation of it."""
    import pyarrow as pa

    try:
        column.validate(full=True)
    except pa.ArrowInvalid:
        return False
    return True


def _retyped(schema: pa.Schema, columns: Iterable[int], to: pa.DataType) -> pa.Schema:
    for i in columns:
        schema = schema.set(i, schema.field(i).with_type(to))
    return schema


def _not_text(data: pa.RecordBatch | pa.Table) -> list[int]:
    """The String columns of ``data`` whose bytes are not UTF-8."""
    import pyarrow as pa

    return [
        i
        for i, column in enumerate(data.columns)
        if pa.types.is_string(column.type) and not _utf8(column)
    ]


def _as_bytes(batch: pa.RecordBatch, held: Iterable[int]) -> pa.RecordBatch:
    import pyarrow as pa

    columns = list(batch.columns)
    for i in held:
        columns[i] = columns[i].view(pa.binary())
    return pa.RecordBatch.from_arrays(columns, schema=_retyped(batch.schema, held, pa.binary()))


def bytes_where_not_text(batch: pa.RecordBatch) -> pa.RecordBatch:
    """``batch`` with each String column whose bytes are not UTF-8 read as the bytes it is
    (REQ-2167). A ClickHouse String is bytes, which chdb and the server write to Arrow as utf8
    (output_format_arrow_string_as_string), whatever they are: a send function's answer
    (int4send(255) is 00 00 00 ff) holds no text. The setting stays on, as a String written as
    binary is a bare NULL's type (Nothing) too. Every other column is as it came."""
    held = _not_text(batch)
    return _as_bytes(batch, held) if held else batch


def table_bytes_where_not_text(table: pa.Table) -> pa.Table:
    """:func:`bytes_where_not_text` of a whole answer: a column is bytes in all of it, or text."""
    import pyarrow as pa

    held = _not_text(table)
    if not held:
        return table
    return pa.Table.from_batches(
        [_as_bytes(batch, held) for batch in table.to_batches()],
        schema=_retyped(table.schema, held, pa.binary()),
    )


def bytes_stream(
    schema: pa.Schema, batches: Iterator[pa.RecordBatch]
) -> tuple[pa.Schema, Iterator[pa.RecordBatch]]:
    """A stream's batches, each :func:`bytes_where_not_text`, under the schema they have. The first
    batch is read here, as its schema is said before any is sent: a column that is bytes in it is
    bytes in every later one. One that is text in it and bytes in a later one is bytes there, in a
    batch that is not of the schema, as no more of the stream than a batch is held."""
    import pyarrow as pa

    first = next(batches, None)
    if first is None:
        return schema, iter(())
    first = bytes_where_not_text(first)
    held = [i for i, field in enumerate(first.schema) if pa.types.is_binary(field.type)]

    def rest() -> Iterator[pa.RecordBatch]:
        yield first
        for batch in batches:
            text = [i for i in held if pa.types.is_string(batch.schema.field(i).type)]
            yield bytes_where_not_text(_as_bytes(batch, text) if text else batch)

    return first.schema, rest()


def driver_errors() -> tuple[tuple[type[BaseException], ...], tuple[type[BaseException], ...]]:
    """REQ-778: clickhouse-connect says a statement the server refused as a DatabaseError (its
    "Code: N." text) and a lost server as an OperationalError, which is read first."""
    import clickhouse_connect.driver.exceptions as ch

    return (ch.OperationalError, ch.InterfaceError), (ch.DatabaseError,)


def attach_errors() -> tuple[type[BaseException], ...]:
    """What an attach this engine could not make raises (``NativeEngineBackend._attach_errors``):
    the error of each of the three ways it is reached, and of the control plane whose lock the
    workers take turns by (``attach_connection.one_at_a_time``)."""
    from clickhouse_connect.driver.exceptions import ClickHouseError
    from clickhouse_driver.errors import Error
    from sqlalchemy.exc import DBAPIError

    from provisa.core.database import AdvisoryLockTimeout, PoolBusy

    return ClickHouseError, Error, ChdbRefused, DBAPIError, AdvisoryLockTimeout, PoolBusy
