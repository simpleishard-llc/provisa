# Copyright (c) 2026 Kenneth Stott
# Canary: 16f749bb-b448-49a1-ba7b-6f679817be81
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""ClickHouse direct source driver (REQ-986).

Makes a ClickHouse server a first-class NAMED SOURCE reachable on ANY engine: Provisa reads it
directly (HTTP via clickhouse-connect) then lands a replica. The same client family the ClickHouse
federation engine uses. Port defaults to the HTTP interface (8123); ``secure`` (TLS) is an optional
``federation_hints`` flag. Reads use ClickHouse's native columnar output (REQ-986): every result is
read as Arrow (``query_arrow``, ``query_arrow_stream``), never as clickhouse-connect's Python rows
(REQ-2194). A whole result and a streamed one hold the same values, those clickhouse-connect's row
read gives (``clickhouse_arrow``).
Arrow output needs ClickHouse 26 or later -- earlier servers refuse UUID in it -- so a client that
reaches an older server is refused as it opens (:class:`ClickHouseServerTooOld`).

One clickhouse-connect client is one ClickHouse SESSION, and a session runs one query at a time:
a second query on it is refused ("Attempt to execute concurrent queries within the same
session"). Every request runs on its own thread (REQ-1882), so the driver holds a bounded pool of
clients — one per checkout, used by one request at a time — like every other direct driver, and
runs the query on the request's own thread.

The clients name NO session at all (``autogenerate_session_id=False``). One client per request
keeps two requests off one session, but not the next request off the last one's: the server
releases a session a moment after the client has read its answer, and a pooled client handed
straight to the next request was refused in that moment ("Session ... is locked by a concurrent
client", SESSION_IS_LOCKED -- seen on the engine's client, #189). Nothing here keeps state in a
session (no temporary table, no SET).
"""

from __future__ import annotations

import functools
import uuid
from collections.abc import Callable, Iterator, Sequence
from typing import Any

from sqlglot import exp

from provisa.core import request_deadline
from provisa.core.sync_pool import SOURCE_POOL_MAX, BlockingPool
from provisa.transpiler.bind_style import CLICKHOUSE_CONNECT, BindStyle, BoundStatement
from provisa.executor.drivers.arrow_result import arrow_table_rows, source_arrow_result
from provisa.federation import clickhouse_condition_cache, clickhouse_outer_joins
from provisa.executor.drivers.base import DirectDriver
from provisa.federation.clickhouse_condition_cache import ClickHouseConditionCacheForced
from provisa.executor.drivers.clickhouse_arrow import (
    ARROW_SETTINGS,
    CHType,
    needs_types,
    row_builder,
    row_values_batch,
    row_values_schema,
    row_values_table,
)
from provisa.executor.result import ArrowResult, QueryResult

#: The oldest ClickHouse major whose Arrow output holds every column type (REQ-2194): earlier
#: servers refuse UUID in Arrow output.
MINIMUM_SERVER_MAJOR = 26


class ClickHouseServerTooOld(RuntimeError):  # REQ-2194
    """A ClickHouse source's server is older than :data:`MINIMUM_SERVER_MAJOR`: its results are
    read as Arrow, which an older server cannot write for every type."""

    def __init__(self, version: str | None) -> None:
        self.version = version
        self.minimum = MINIMUM_SERVER_MAJOR
        needs = (
            f"a ClickHouse source is read as Arrow, which needs ClickHouse {MINIMUM_SERVER_MAJOR} "
            "or later (earlier servers refuse UUID in Arrow output)"
        )
        if _major(version) is None:
            super().__init__(
                f"ClickHouse server reported no readable version ({version!r}): {needs}"
            )
        else:
            super().__init__(
                f"ClickHouse server {version} is older than {MINIMUM_SERVER_MAJOR}: {needs}"
            )


def _major(version: str | None) -> int | None:
    """The major release of a ClickHouse ``server_version``, or None when it has none."""
    major = (version or "").split(".", 1)[0]
    return int(major) if major.isdigit() else None


def require_arrow_server(client: Any) -> None:  # noqa: ANN401 — a clickhouse-connect client
    """Refuse ``client`` by name when its server is older than :data:`MINIMUM_SERVER_MAJOR`, or
    reports no readable version. clickhouse-connect reads the server's version as the client
    opens (``server_version``)."""
    version: str | None = client.server_version
    major = _major(version)
    if major is None or major < MINIMUM_SERVER_MAJOR:
        raise ClickHouseServerTooOld(version)


def _is_broken(exc: BaseException) -> bool:
    """A failure after which the client's connection cannot be trusted: it is closed, not pooled."""
    from clickhouse_connect.driver.exceptions import InterfaceError, OperationalError

    return isinstance(exc, (OperationalError, InterfaceError))


def described_types(
    client: Any,  # noqa: ANN401 — a clickhouse-connect client
    sql: str,
    parameters: dict[str, Any] | None,
    settings: dict[str, str],
) -> list[CHType]:
    """The result columns' ClickHouse types, from ClickHouse's own ``DESCRIBE (query)``, as
    clickhouse-connect's registry parses them (the ``CHType`` ``clickhouse_arrow`` converts by).
    ``settings`` are those of the read that the types depend on (``clickhouse_outer_joins``).

    The description is read as Arrow, a read whose output format is named: clickhouse-connect's
    row read (``client.query``) takes any text holding "INSERT INTO" -- a string literal, a value
    bound into the query -- for an INSERT and asks the server for no format, so a query holding
    such a text was answered in one the client could not read."""
    from clickhouse_connect.datatypes.registry import get_from_name

    described = client.query_arrow(
        f"DESCRIBE ({sql})", parameters=parameters, use_strings=True, settings=settings
    )
    return [get_from_name(name) for name in described.column("type").to_pylist()]


def rows_reader(types: Sequence[CHType]) -> Callable[[Any], list[tuple]]:
    """``to_rows`` of a converted table (``row_builder``): :func:`typed_rows` of its ClickHouse
    types by their names, so the response cache can keep which reader an answer's rows are built
    by."""
    return functools.partial(typed_rows, types=[t.name for t in types])


def typed_rows(data: Any, *, types: Sequence[str]) -> list[tuple]:  # noqa: ANN401 — a pyarrow Table or RecordBatch
    """The rows of a converted table whose columns are of the ClickHouse ``types``."""
    return _builder(tuple(types))(data)


@functools.lru_cache(maxsize=256)
def _builder(types: tuple[str, ...]) -> Callable[[Any], list[tuple]]:
    """Worked out once for the batches of a stream."""
    from clickhouse_connect.datatypes.registry import get_from_name

    return row_builder([get_from_name(name) for name in types])


def _read_arrow(
    client: Any,  # noqa: ANN401 — a clickhouse-connect client
    sql: str,
    parameters: dict[str, Any] | None,
    settings: dict[str, str],
    zone: str | None = None,
) -> tuple[Any, list[Any] | None, Any]:
    """ClickHouse's Arrow output of ``sql`` (REQ-2194) under ``settings`` (its ``query_id`` among
    them), with the ClickHouse types of its columns (``DESCRIBE``) and the zone the row read gives
    each DateTime when ``needs_types`` says its schema is ambiguous, else None for both. ``zone``
    is the ``session_timezone`` the statement runs in, when it names one: the zone the row read
    takes from the server's answer. Every whole read converts it with :func:`_converted`; a
    streamed read converts each batch the same way (``_ArrowStreamCursor``)."""
    table = client.query_arrow(
        sql, parameters=parameters, use_strings=True, settings={**settings, **ARROW_SETTINGS}
    )
    if not needs_types(table.schema):
        return table, None, None
    # The query's id is its own read's.
    of_types = {name: value for name, value in settings.items() if name != "query_id"}
    types = described_types(client, sql, parameters, of_types)
    query = client.create_query_context(query=sql, parameters=parameters, query_tz=zone)
    return table, types, query.active_tz


def read_rows(
    client: Any,  # noqa: ANN401 — a clickhouse-connect client
    sql: str,
    parameters: dict[str, Any] | None,
    settings: dict[str, str],
    zone: str | None = None,
) -> tuple[list[tuple], list[str]]:
    """The rows of the query ``sql`` and its column names, each value as clickhouse-connect's row
    read gives it, read as Arrow (:func:`_read_arrow`, REQ-2194). An Arrow read names its output
    format, where the row read (``client.query``) takes any text holding "INSERT INTO" for an
    INSERT and asks for none; its schema names the columns of a result with no row."""
    table, types, zone_of = _read_arrow(client, sql, parameters, settings, zone)
    converted = _converted(table, types, zone_of)
    to_rows = arrow_table_rows if types is None else rows_reader(types)
    return to_rows(converted), list(converted.column_names)


def _converted(table: Any, types: list[Any] | None, zone_of: Any) -> Any:  # noqa: ANN401 — a pyarrow Table
    """``table`` holding the row read's values (``clickhouse_arrow``) when ``types`` is given, and
    a String whose bytes are not UTF-8 as binary (REQ-2194), as the ENGINE path's
    bytes_where_not_text reads it in run_sync."""
    import pyarrow as pa

    # Local import: clickhouse_runtime imports result_names from clickhouse.py at module level.
    from provisa.federation.clickhouse_runtime import bytes_where_not_text

    if types is not None:
        table = row_values_table(table, types, zone_of)
    if not table.num_rows:
        return table
    whole = table.combine_chunks().to_batches()[0]
    return pa.Table.from_batches([bytes_where_not_text(whole)])


def _client_args(statement: BoundStatement, style: BindStyle) -> tuple[str, dict[str, Any] | None]:
    """The statement's text and its values as clickhouse-connect's ``parameters`` (None: run
    unformatted)."""
    text, *values = statement.args(style)
    if not values:
        return text, None
    (parameters,) = values
    assert isinstance(parameters, dict)  # a named style's values (BoundStatement.parameters)
    return text, parameters


class ClickHouseDriver(DirectDriver):  # REQ-986
    # Bounded wait for a pooled client when all are checked out (request deadline permitting).
    _ACQUIRE_TIMEOUT = 10.0
    #: REQ-913: clickhouse-connect's client-side ``%(pN)s`` by name
    #: (``clickhouse_connect.driver.binding.finalize_query`` escapes each value).
    bind_style = CLICKHOUSE_CONNECT

    def __init__(self) -> None:
        self._pool: BlockingPool[Any] | None = None
        self._open: Callable[[], Any] | None = None
        self._extra: dict[str, str] = {}

    def configure(self, extra: dict[str, str]) -> None:
        """Optional ``secure`` (TLS 'true'/'false') from federation_hints."""
        self._extra = dict(extra)

    # Async only for the DirectDriver awaitable contract; connects synchronously in-thread.
    async def connect(
        self,
        host: str,
        port: int,
        database: str,
        user: str,
        password: str,
        min_pool: int = 1,
        max_pool: int = SOURCE_POOL_MAX,
    ) -> None:
        import clickhouse_connect

        secure = self._extra.get("secure", "").lower() in ("1", "true", "yes")

        def _open() -> Any:
            client = clickhouse_connect.get_client(
                host=host,
                port=port or (8443 if secure else 8123),
                username=user or "default",
                password=password or "",
                database=database or "default",
                secure=secure,
                # No server session (see the module note): a pooled client is taken by the next
                # request the moment the last one returns it.
                autogenerate_session_id=False,
            )
            try:
                require_arrow_server(client)
                clickhouse_condition_cache.turn_off(client)
            except (ClickHouseServerTooOld, ClickHouseConditionCacheForced):
                client.close()
                raise
            return client

        self._open = _open
        # min_pool clients open now, so an unreachable source, or a server too old to write
        # Arrow, fails at registration.
        self._pool = BlockingPool(
            _open,
            lambda c: c.close(),
            minsize=max(min_pool, 1),
            maxsize=max_pool,
            wait_s=self._ACQUIRE_TIMEOUT,
            name=f"clickhouse:{host}:{port}/{database}",
        )

    def _require_pool(self) -> BlockingPool[Any]:
        if self._pool is None:
            raise RuntimeError("ClickHouseDriver is not connected")
        return self._pool

    def _kill_query(self, query_id: str) -> None:
        """Cancel the query ``query_id`` from a second client (the first is blocked in it)."""
        assert self._open is not None
        killer = self._open()
        try:
            # query_id is this driver's own uuid4 hex, never caller text.
            # REQ-913: writer ClickHouse's KILL QUERY ... ASYNC is a driver call SQLGlot cannot
            # parse or build (its Kill node takes a connection id, not a WHERE).
            killer.command(f"KILL QUERY WHERE query_id = '{query_id}' ASYNC")
        finally:
            killer.close()

    # Async only for the DirectDriver awaitable contract; executes synchronously in-thread.
    async def execute(self, statement: BoundStatement) -> QueryResult:
        exec_sql, ch_params = _client_args(statement, self.bind_style)
        query_id = uuid.uuid4().hex
        joins = clickhouse_outer_joins.settings_of(statement)
        with self._require_pool().connection(is_broken=_is_broken) as client:
            with request_deadline.cancel_on_deadline(lambda: self._kill_query(query_id)):
                # REQ-913: what the statement is comes from its tree, never from
                # clickhouse-connect's reading of its text, which takes any text holding
                # "INSERT INTO" (a string literal, a bound value) for an INSERT.
                if statement.writes:
                    answered = client.command(
                        exec_sql, parameters=ch_params, settings={"query_id": query_id, **joins}
                    )
                    if isinstance(statement.lowered, exp.Insert):
                        # REQ-586: an INSERT answers no columns.
                        return QueryResult(rows=[], column_names=[])
                    return _command_answer(answered)
                # The result as Arrow (REQ-2194), its values those the row read gives.
                table, types, zone_of = _read_arrow(
                    client, exec_sql, ch_params, {"query_id": query_id, **joins}
                )
        converted = _converted(table, types, zone_of)
        if types is None:
            return source_arrow_result(converted)
        return ArrowResult(converted, to_rows=rows_reader(types))

    # Async only for the awaitable call-site contract; executes synchronously in-thread.
    @property
    def supports_streaming(self) -> bool:  # REQ-1190
        return True

    async def open_stream(self, statement: BoundStatement) -> Any:  # REQ-1190
        """The result a batch at a time: ClickHouse's Arrow stream (REQ-2194), read batch by batch
        as a fetch asks, on a pooled client, each batch converted as ``execute`` converts a whole
        result, so both reads give the same values; ``KILL QUERY`` by the statement's id stops one
        still sending batches."""
        from provisa.executor.drivers.cursor_stream import PooledArrowCursorStream

        exec_sql, ch_params = _client_args(statement, self.bind_style)
        query_id = uuid.uuid4().hex
        joins = clickhouse_outer_joins.settings_of(statement)
        # The stream's one cursor: its rows are built with the types it resolved as it opened.
        opened: list[_ArrowStreamCursor] = []

        def open_cursor(client: Any) -> _ArrowStreamCursor:  # noqa: ANN401 — a clickhouse-connect client
            cursor = _ArrowStreamCursor(client)
            opened.append(cursor)
            return cursor

        stream = PooledArrowCursorStream(
            self._require_pool(),
            open_cursor=open_cursor,
            execute=lambda cur: cur.execute(exec_sql, ch_params, query_id, joins),
            columns=lambda cur: list(cur.schema.names),
            cancel=lambda _client, _cur: self._kill_query(query_id),
            to_rows=arrow_table_rows,
        )
        stream.to_rows = opened[0].to_rows
        return stream

    async def execute_arrow(self, statement: BoundStatement) -> Any:
        """Run ``statement`` (written for this driver, REQ-913) and return the result as a
        ``pyarrow.Table`` from ClickHouse's native Arrow format -- no per-row Python objects
        (REQ-1865: a keyed row-materialize fetch lands millions of rows columnar), converted as
        ``execute`` converts a result (REQ-2194): each column holds what the row read gives of its
        ClickHouse type, a String whose bytes are not UTF-8 as binary. Its values fill its
        ``%(pN)s`` placeholders through the driver's own binding, which escapes each value for
        ClickHouse."""
        sql, params = _client_args(statement, self.bind_style)
        query_id = uuid.uuid4().hex
        joins = clickhouse_outer_joins.settings_of(statement)
        with self._require_pool().connection(is_broken=_is_broken) as client:
            with request_deadline.cancel_on_deadline(lambda: self._kill_query(query_id)):
                table, types, zone_of = _read_arrow(
                    client, sql, params, {"query_id": query_id, **joins}
                )
        return _converted(table, types, zone_of)

    def iter_arrow_batches(self, statement: BoundStatement) -> Iterator[Any]:
        """Run ``statement`` (written for this driver, REQ-913) and yield its result as Arrow
        record batches while the server streams them (REQ-1915): one block is held at a time,
        each converted as ``open_stream`` converts it (REQ-2194). The pooled client is kept for
        the life of the iteration and returned when it ends or is closed."""
        sql, params = _client_args(statement, self.bind_style)
        query_id = uuid.uuid4().hex
        joins = clickhouse_outer_joins.settings_of(statement)
        with self._require_pool().connection(is_broken=_is_broken) as client:
            cursor = _ArrowStreamCursor(client)
            try:
                cursor.execute(sql, params, query_id, joins)
                while (batch := cursor.fetch_batch()) is not None:
                    yield batch
            finally:
                cursor.close()

    # Async only for the DirectDriver awaitable contract; closes synchronously in-thread.
    async def close(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            pool.closeall()

    @property
    def is_connected(self) -> bool:
        return self._pool is not None


def _command_answer(answered: Any) -> QueryResult:  # noqa: ANN401 — what client.command answers
    """What clickhouse-connect's ``command`` answers a statement that writes, as its ``query``
    answers one: the server's summary (each of its counts a column), or the text the server
    wrote."""
    from clickhouse_connect.driver.summary import QuerySummary

    if isinstance(answered, QuerySummary):
        res = answered.as_query_result()
        return QueryResult(
            rows=[tuple(r) for r in res.result_rows], column_names=list(res.column_names)
        )
    rows = [tuple(answered)] if isinstance(answered, list) else [(answered,)]
    return QueryResult(rows=rows, column_names=[])


class _ArrowStreamCursor:
    """A ClickHouse Arrow stream read for :class:`PooledArrowCursorStream` (REQ-2194):
    ``schema`` is the stream's Arrow schema, and ``fetch_batch`` hands on the server's next record
    batch, taken from the server only when it is asked for; never clickhouse-connect's rows.

    Each batch holds what ``execute`` gives of a whole result (``clickhouse_arrow``): when the
    server's Arrow schema is ambiguous, the ClickHouse types are read from ``DESCRIBE`` once, as
    the stream opens and before its first batch, and every batch is converted with them."""

    def __init__(self, client: Any) -> None:  # noqa: ANN401 — a clickhouse-connect client
        self._client = client
        self._context: Any = None
        self._batches: Iterator[Any] | None = None
        self._types: list[Any] | None = None
        self._zone_of: Any = None
        self.schema: Any = None
        self.description: list[tuple[str]] | None = None

    def execute(
        self,
        sql: str,
        parameters: dict[str, Any] | None,
        query_id: str,
        settings: dict[str, str],
    ) -> None:
        self._context = self._client.query_arrow_stream(
            sql,
            parameters=parameters,
            use_strings=True,
            settings={"query_id": query_id, **settings, **ARROW_SETTINGS},
        )
        stream = self._context.__enter__()
        # clickhouse-connect's Arrow stream is pyarrow's stream reader over the response
        # (``gen``), which has read the schema message as it opened.
        schema = stream.gen.schema
        if needs_types(schema):
            # The client names no server session (see the module note), so DESCRIBE runs beside
            # the open stream.
            self._types = described_types(self._client, sql, parameters, settings)
            query = self._client.create_query_context(query=sql, parameters=parameters)
            self._zone_of = query.active_tz
            schema = row_values_schema(schema, self._types, self._zone_of)
        self.schema = schema
        self.description = [(name,) for name in self.schema.names]
        self._batches = iter(stream)

    def fetch_batch(self) -> Any:  # noqa: ANN401 — a pyarrow RecordBatch, or None once exhausted
        if self._batches is None:
            return None
        batch = next(self._batches, None)
        if batch is None:
            self._batches = None
            return None
        # A String column whose bytes are not UTF-8 is returned as binary (REQ-2194): matches
        # the ENGINE path's bytes_where_not_text applied in run_sync.
        # Local import: clickhouse_runtime imports result_names from clickhouse.py at module level.
        from provisa.federation.clickhouse_runtime import bytes_where_not_text

        if self._types is None:
            return bytes_where_not_text(batch)
        return bytes_where_not_text(
            row_values_batch(batch, self._types, self._zone_of, self.schema)
        )

    @property
    def to_rows(self) -> Callable[[Any], list[tuple]]:
        """What builds a fetched batch's rows, each value as ``execute``'s rows hold it; known
        once the statement has run."""
        return arrow_table_rows if self._types is None else rows_reader(self._types)

    def close(self) -> None:
        context, self._context = self._context, None
        self._batches = None
        if context is not None:
            context.__exit__(None, None, None)
