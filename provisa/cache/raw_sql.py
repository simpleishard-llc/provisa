# Copyright (c) 2026 Kenneth Stott
# Canary: 4c8e1f27-9a3d-4b50-8e6f-2d7a1c9b5e30
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Raw-SQL response-cache entries (REQ-1897, REQ-1867): the entry format, and the write-through tee.

Every plan the one pipeline executes (pgwire, Flight SQL, /data/sql, gRPC, Bolt, REST, GraphQL)
reads and writes the one response cache under ``cache.key.raw_sql_cache_key``. An entry holds the
result, never a surface's own response shape, and is ONE Arrow IPC stream (its buffers
zstd-compressed once the result is large, ``_COMPRESS_FROM``) of one of two explicitly tagged kinds (schema metadata ``provisa.cache.kind``):

* ``arrow`` — the result's record batches. A miss whose terminal had the engine's Arrow (the
  buffered chokepoint, pgwire's ENGINE sink, gRPC's stream, Flight SQL's Arrow terminal) keeps
  those batches as they are, before the types its own client is streamed (REQ-1867, amended 2026-11-23: never pickled or per-value encoded
  Python rows); a miss whose terminal drained Python rows (a DIRECT stream, Flight's Cypher
  terminal) keeps them as the Arrow ``ir_arrow.row_batch`` holds them, which reads back the values
  it was given, a column Arrow does not read back so as ``held_values`` writes it. The engine's declared ``column_types`` travel in the schema metadata, and beside
  the engine's own batches the name of the reader the miss's rows are built from them by
  (``_READERS``): an engine's Arrow carries some of its types as its own bytes, which only that
  reader knows, so a hit's rows are built by the one reader the miss's were. A hit is an
  ``ArrowResult`` over the stored batches (a row result where a column is held as text): pgwire and gRPC hand them to their Arrow encoders and
  Flight SQL streams them, with no value converted;
* ``pg_datarows`` — pgwire's Postgres passthrough (REQ-1863): the source's raw, wire-framed
  DataRow messages (one binary column) with the column names/types it advertised and the client's
  result format codes, replayed byte-for-byte by the passthrough terminal (a hit skips decode
  exactly as the miss did). Its bytes are specific to those format codes, so it lives under its
  own key (``wire_formats``) and only the passthrough terminal reads it.

A decoded reader handed a ``pg_datarows`` entry — or any reader handed an unknown kind — raises;
there is no defaulted read.

The tee (``ResponseCacheTee``) forwards every batch the moment it arrives — no added latency to the
first byte — and keeps a copy only while the result is within the bound: the org's large-result
threshold (``RedirectConfig.threshold``, the same inline-vs-redirect line the buffered transports
use). Past it the copy is dropped at once and nothing is written; a stream that fails, is closed
early, or is cut off by the request deadline writes nothing either. Only a stream drained to its
end within the bound is stored.

A GraphQL answer over HTTP is not kept here (REQ-2399): it is kept as its parts in the same Redis
store (``cache.parts``), bounded by the store's maxmemory rather than by rows.
"""

# Requirements: REQ-1897, REQ-1867

from __future__ import annotations

import functools
import importlib
import json
import logging
from collections.abc import Callable, Coroutine, Iterable, Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pyarrow as pa

from provisa.cache.held_values import NotHeld, held_texts, values_of
from provisa.executor.result import (
    ArrowResult,
    ArrowStreamResult,
    DataRowResult,
    QueryResult,
    ResultStream,
    StreamingQueryResult,
    is_arrow,
    rewrapped,
)

KIND_ARROW = "arrow"
KIND_PG_DATAROWS = "pg_datarows"

# Where a miss's batches came from: the engine's Arrow, or Python rows built into Arrow.
ORIGIN_ARROW = "arrow"
ORIGIN_ROWS = "rows"

log = logging.getLogger(__name__)

_KIND = b"provisa.cache.kind"
_ORIGIN = b"provisa.cache.origin"
_TYPES = b"provisa.cache.column_types"
_NAMES = b"provisa.cache.column_names"
_FORMATS = b"provisa.cache.wire_formats"
# The type oid PostgreSQL gave each column, where it ran the statement (REQ-2190).
_OIDS = b"provisa.cache.column_type_oids"
# Rows-origin only: the columns that held a Decimal, which Flight reads as it reads a live row
# stream's (runtime_support.arrow_array_for_rows) whatever form row_batch kept them in.
_DECIMALS = b"provisa.cache.decimal_columns"
# Rows-origin only: the columns whose values Arrow does not read back as they were, each held as
# the texts of cache.held_values.
_VALUES = b"provisa.cache.held_columns"
# Arrow-origin only: what builds the result's rows from its batches, as [name, arguments].
_READER = b"provisa.cache.rows_reader"
_OURS = frozenset({_KIND, _ORIGIN, _TYPES, _NAMES, _FORMATS, _DECIMALS, _VALUES, _READER, _OIDS})

_Rows = Callable[[Any], list[tuple]]
_Export = Callable[[pa.Schema], tuple[pa.Schema, Callable[[Any], Any] | None]]

# Every reader a driver or an engine builds the rows of its Arrow by (an Arrow result's
# ``to_rows``), by the name an entry keeps: (its module, its function). A result read by any other
# is refused (_reader_named): its entry could not answer as the miss did.
_READERS: dict[str, tuple[str, str]] = {
    "source": ("provisa.executor.drivers.arrow_result", "arrow_table_rows"),
    "duckdb": ("provisa.executor.drivers.duckdb_arrow", "arrow_rows"),
    "duckdb-engine": ("provisa.executor.drivers.duckdb_arrow", "engine_rows"),
    "trino": ("provisa.executor.trino_flight", "trino_rows"),
    "oracle": ("provisa.executor.drivers.oracle_arrow", "oracle_rows"),
    "clickhouse": ("provisa.executor.drivers.clickhouse", "typed_rows"),
    "postgres": ("provisa.federation.pg_runtime", "postgres_rows"),
    "code": ("provisa.codesource.direct", "code_rows"),
}
_READER_OF = {function: name for name, function in _READERS.items()}
# The readers whose batches are not what an Arrow encoder writes the miss's rows as: the PostgreSQL
# engine's cast ADBC read holds an int4 as 64 bits, a numeric as its text, a timetz as text, where
# its rows (psycopg2's) are an int4, a Decimal, a time. A hit on such an entry is its rows, by that
# reader, with the type oids the miss described (REQ-1867).
_ANSWERED_AS_ROWS = frozenset({"postgres"})
# The engines and sources whose rows are read from another Arrow form than their Arrow clients are streamed:
# what gives the batches the rows are read from in that form.
_STREAMED_AS: dict[str, tuple[str, str]] = {
    "duckdb": ("provisa.executor.drivers.duckdb_arrow", "client_export"),
    "duckdb-engine": ("provisa.executor.drivers.duckdb_arrow", "client_export"),
}

_DATAROW = "datarow"
_IPC_OPTIONS = pa.ipc.IpcWriteOptions(compression="zstd")
_IPC_PLAIN = pa.ipc.IpcWriteOptions()
# REQ-1867 (a hit is never slower than its miss): zstd compresses each buffer of each column on
# its own, so a small result pays one decompression per buffer on every hit (a 26-column point
# lookup: ~200 us of its ~230 us decode) to save a few hundred bytes. Results of fewer bytes than
# this are kept uncompressed; the reader takes either form, and the decoded table is the same.
_COMPRESS_FROM = 64 * 1024


@dataclass(frozen=True)
class CacheEntry:
    """A decoded response-cache entry. ``table`` is the result (``arrow``) or the DataRow
    messages, one per row of its one binary column (``pg_datarows``); its schema carries the
    miss's own metadata, never the entry's."""

    kind: str
    table: pa.Table
    column_types: list[str] | None
    origin: str | None = None
    column_names: list[str] | None = None
    wire_formats: list[int] | None = None
    decimal_columns: frozenset[int] = frozenset()
    held_columns: frozenset[int] = frozenset()
    # [name, arguments] of the reader of the miss's rows (_READERS). None for a rows entry.
    rows_reader: tuple[str, dict[str, Any]] | None = None
    column_type_oids: list[int] | None = None


def _name_of(function: Any) -> str | None:  # noqa: ANN401 — a reader, or a test's own
    return _READER_OF.get((function.__module__, function.__qualname__))


def _reader_named(to_rows: _Rows) -> tuple[str, dict[str, Any]]:
    """What an entry keeps of ``to_rows``, an Arrow result's reader: its name (``_READERS``) and
    the arguments it was bound with."""
    bound: dict[str, Any] = {}
    function: Any = to_rows
    if isinstance(function, functools.partial):
        bound, function = dict(function.keywords), function.func
    name = _name_of(function)
    if name is None:
        raise ValueError(
            f"the response cache has no name for the reader {function.__module__}."
            f"{function.__qualname__}; a driver's reader is named in cache.raw_sql._READERS"
        )
    return name, bound


def _named(function: tuple[str, str]) -> Any:  # noqa: ANN401 — one of the functions named above
    module, name = function
    return getattr(importlib.import_module(module), name)


def _reader(kept: tuple[str, dict[str, Any]]) -> _Rows:
    """The reader an entry names (:func:`_reader_named`)."""
    name, bound = kept
    function = _named(_READERS[name])
    return functools.partial(function, **bound) if bound else function


def streamed_form(
    schema: pa.Schema, batches: Iterator[Any], reader: str | None
) -> tuple[pa.Schema, Iterator[Any]]:
    """``batches``, which the reader named ``reader`` builds rows from, in the form that engine's
    Arrow clients are streamed (``_STREAMED_AS``): as they are, for every engine but those."""
    if reader is None or reader not in _STREAMED_AS:
        return schema, batches
    export: _Export = _named(_STREAMED_AS[reader])
    exported, convert = export(schema)
    return exported, batches if convert is None else _converted(convert, batches)


def _converted(
    convert: Callable[[pa.RecordBatch], pa.RecordBatch], batches: Iterator[Any]
) -> Iterator[Any]:
    """``batches``, each through ``convert``. Closed before its last batch it closes them: a client
    that stops early has the source's cursor closed as the stream ends, on the loop it runs on."""
    try:
        for batch in batches:
            yield convert(batch)
    finally:
        close = getattr(batches, "close", None)
        if close is not None:
            close()


def arrow_client_stream(stream: ArrowResult | ArrowStreamResult) -> tuple[pa.Schema, Iterator[Any]]:
    """An Arrow result's batches as an Arrow client (Flight SQL) is streamed them, the form a hit
    on its entry is (:func:`entry_as_arrow`). A reader the cache has no name for is of no engine
    streamed in another form than its own (``_STREAMED_AS`` names those), and nothing is kept here."""
    to_rows = stream._to_rows
    reader = _name_of(to_rows.func if isinstance(to_rows, functools.partial) else to_rows)
    schema = stream.schema if isinstance(stream, ArrowStreamResult) else stream.table.schema
    return streamed_form(schema, _of_schema(schema, stream.arrow_batches()), reader)


def _of_schema(schema: pa.Schema, batches: Iterator[Any]) -> Iterator[Any]:
    """``batches`` as an Arrow client takes them, all of the one schema it was told. ClickHouse's
    text that is bytes in a later batch (``clickhouse_runtime.bytes_stream``) is refused naming its
    column (``ColumnTypeMismatch``), where Flight would end the stream with no reason."""
    from provisa.federation.runtime_support import cast_arrow_column

    try:
        for batch in batches:
            if batch.schema.types != schema.types:
                columns = [
                    c if c.type == field.type else cast_arrow_column(c, field.type, field.name)
                    for c, field in zip(batch.columns, schema, strict=True)
                ]
                batch = pa.RecordBatch.from_arrays(columns, schema=schema)
            yield batch
    finally:
        close = getattr(batches, "close", None)
        if close is not None:
            close()


def decimal_text_as_doubles(
    schema: pa.Schema, batches: Iterator[Any], column_types: list[str] | None
) -> tuple[pa.Schema, Iterator[Any]]:  # REQ-1867, REQ-1961
    """An engine's Arrow stream with each column it gives as the exact text of a decimal of no
    stated size, and that no registration typed (``declared_arrow_stream``), as floating point:
    what the rows of such a column are typed as (``arrow_array_for_rows``), by way of the same
    text. The PostgreSQL engine's ADBC read gives a numeric so (``pg_runtime.run_arrow_read``);
    its registered decimals were read exact from that text."""
    from provisa.federation.runtime_support import _UNSIZED_DECIMAL

    def _text(t: pa.DataType) -> bool:
        storage = t.storage_type if isinstance(t, pa.BaseExtensionType) else t
        return pa.types.is_string(storage) or pa.types.is_large_string(storage)

    doubles = [
        i
        for i, field in enumerate(schema)
        if column_types is not None
        and _UNSIZED_DECIMAL.match(column_types[i])
        and _text(field.type)
    ]
    if not doubles:
        return schema, batches
    floating = pa.schema(
        [
            field.with_type(pa.float64()) if i in doubles else field
            for i, field in enumerate(schema)
        ],
        metadata=schema.metadata,
    )

    def _as_doubles() -> Iterator[Any]:
        try:
            for batch in batches:
                columns = list(batch.columns)
                for i in doubles:
                    column = columns[i]
                    if isinstance(column, pa.ExtensionArray):
                        column = column.storage
                    columns[i] = column.cast(pa.float64())
                yield pa.RecordBatch.from_arrays(columns, schema=floating)
        finally:
            close = getattr(batches, "close", None)
            if close is not None:
                close()

    return floating, _as_doubles()


def _encode(schema: pa.Schema, batches: Iterable[pa.RecordBatch], meta: dict[bytes, Any]) -> bytes:
    own = {k: v for k, v in (schema.metadata or {}).items() if k not in _OURS}
    tagged = schema.with_metadata({**own, **{k: json.dumps(v) for k, v in meta.items()}})
    batches = list(batches)
    size = sum(batch.get_total_buffer_size() for batch in batches)
    options = _IPC_OPTIONS if size >= _COMPRESS_FROM else _IPC_PLAIN
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, tagged, options=options) as writer:
        for batch in batches:
            # The batch's schema metadata is the stream's: only its columns are written.
            try:
                kept = pa.RecordBatch.from_arrays(batch.columns, schema=tagged)
            except pa.ArrowInvalid as unlike:
                # ClickHouse's text that is not UTF-8 is bytes in the batches it is in (REQ-2194).
                raise NotHeld(f"a batch is not of its stream's types: {unlike}") from unlike
            writer.write_batch(kept)
    return sink.getvalue().to_pybytes()


def encode_arrow_entry(
    schema: pa.Schema,
    batches: Iterable[pa.RecordBatch],
    column_types: list[str] | None,
    *,
    origin: str = ORIGIN_ARROW,
    decimal_columns: Iterable[int] = (),
    held_columns: Iterable[int] = (),
    to_rows: _Rows | None = None,
    column_type_oids: list[int] | None = None,
) -> bytes:
    """An ``arrow`` entry: ``batches`` as they are, in one Arrow IPC stream. ``to_rows`` is the
    Arrow result's own reader of its rows; None for batches that are no row result's."""
    return _encode(
        schema,
        batches,
        {
            _KIND: KIND_ARROW,
            _ORIGIN: origin,
            _TYPES: column_types,
            _DECIMALS: sorted(decimal_columns),
            _VALUES: sorted(held_columns),
            _READER: None if to_rows is None else _reader_named(to_rows),
            _OIDS: column_type_oids,
        },
    )


def encode_rows_entry(
    rows: list[tuple],
    column_names: list[str],
    column_types: list[str] | None,
    column_type_oids: list[int] | None = None,
) -> bytes:
    """An ``arrow`` entry of a miss that drained Python rows: the rows as ``ir_arrow.row_batch``
    holds them, and a column it does not read back as it was given as ``held_values`` holds it."""
    from provisa.core.ir_arrow import reads_back, row_batch

    batch = row_batch(rows, column_names, column_types)
    columns = list(batch.columns)
    decimals, held = [], []
    for i, column in enumerate(columns):
        values = [row[i] for row in rows]
        if any(isinstance(v, Decimal) for v in values) and all(
            v is None or isinstance(v, Decimal) for v in values
        ):
            decimals.append(i)
        elif not reads_back(column, values):
            held.append(i)
            columns[i] = pa.array(held_texts(values), pa.string())
    batch = pa.RecordBatch.from_arrays(columns, names=list(column_names))
    return encode_arrow_entry(
        batch.schema,
        [batch],
        column_types,
        origin=ORIGIN_ROWS,
        decimal_columns=decimals,
        held_columns=held,
        column_type_oids=column_type_oids,
    )


def encode_datarows_entry(
    datarows: list[bytes],
    column_names: list[str],
    column_types: list[str] | None,
    wire_formats: list[int],
) -> bytes:
    """A ``pg_datarows`` entry: the raw DataRow messages, undecoded."""
    column = pa.array([bytes(m) for m in datarows], pa.binary())
    schema = pa.schema([pa.field(_DATAROW, pa.binary())])
    return _encode(
        schema,
        [pa.RecordBatch.from_arrays([column], schema=schema)],
        {
            _KIND: KIND_PG_DATAROWS,
            _TYPES: column_types,
            _NAMES: column_names,
            _FORMATS: wire_formats,
        },
    )


def decode_entry(data: bytes) -> CacheEntry:
    """An entry written by one of the ``encode_*`` functions. An entry with no kind raises."""
    table = pa.ipc.open_stream(data).read_all()
    meta = table.schema.metadata or {}
    if _KIND not in meta:
        raise ValueError("response-cache entry carries no kind")
    tag = {k: json.loads(meta[k]) for k in _OURS if k in meta}
    own = {k: v for k, v in meta.items() if k not in _OURS}
    reader = tag.get(_READER)
    table = table.replace_schema_metadata(own or None)
    return CacheEntry(
        kind=tag[_KIND],
        table=table,
        column_types=tag.get(_TYPES),
        origin=tag.get(_ORIGIN),
        column_names=tag.get(_NAMES),
        wire_formats=tag.get(_FORMATS),
        decimal_columns=frozenset(tag.get(_DECIMALS, ())),
        held_columns=frozenset(tag.get(_VALUES, ())),
        rows_reader=None if reader is None else (reader[0], reader[1]),
        column_type_oids=tag.get(_OIDS),
    )


def entry_as_datarows(entry: CacheEntry, wire_formats: list[int]) -> QueryResult:
    """A ``pg_datarows`` entry as the passthrough result it replays: raw DataRow messages
    (``RawDataRowBytes``) that pgwire forwards without decoding, under the columns the miss
    advertised. Any other kind, or other format codes, raises."""
    from buenavista.core import RawDataRowBytes

    if entry.kind != KIND_PG_DATAROWS:
        raise ValueError(f"passthrough replay needs a pg_datarows entry, got {entry.kind!r}")
    if entry.wire_formats != wire_formats:
        raise ValueError(
            f"pg_datarows entry was written for format codes {entry.wire_formats!r}, "
            f"not {wire_formats!r}"
        )
    assert entry.column_names is not None  # encode_datarows_entry always writes them
    # A RawDataRowBytes stands in the row slot, as it does on the live passthrough stream
    # (FederationEngine._pg_passthrough_stream): buenavista's send_data_rows forwards it verbatim.
    datarows: list[Any] = [RawDataRowBytes(m) for m in entry.table.column(_DATAROW).to_pylist()]
    return DataRowResult(
        rows=datarows,
        column_names=entry.column_names,
        column_types=entry.column_types,
    )


def _decoded_only(kind: str) -> ValueError:
    if kind == KIND_PG_DATAROWS:
        return ValueError(
            "a pg_datarows entry holds pgwire passthrough wire bytes; only the passthrough "
            "terminal replays it"
        )
    return ValueError(f"raw-SQL response-cache entry has unknown kind {kind!r}")


def entry_as_result(entry: CacheEntry) -> QueryResult:
    """An ``arrow`` entry as the result a live execution returns: Arrow, its stored batches handed
    to an Arrow encoder as they are (REQ-2194); rows are built only for a consumer of rows, by the
    reader the miss's were, under the types the miss had (none, for a driver that names none). An
    entry holding a column as ``held_values`` does, or its Decimals as text, is the row result its
    miss was: an encoder of its Arrow would write the held text, not the value's form (REQ-1908)."""
    if entry.kind != KIND_ARROW:
        raise _decoded_only(entry.kind)
    from provisa.federation.runtime_support import arrow_type_name

    table = entry.table
    if entry.rows_reader is not None and entry.rows_reader[0] in _ANSWERED_AS_ROWS:
        return QueryResult(
            rows=_reader(entry.rows_reader)(table),
            column_names=list(table.column_names),
            column_types=entry.column_types,
            column_type_oids=entry.column_type_oids,
        )
    if entry.rows_reader is not None:
        return ArrowResult(table, entry.column_types, to_rows=_reader(entry.rows_reader))
    held_text = [i for i in entry.decimal_columns if pa.types.is_string(table.schema.field(i).type)]
    if entry.held_columns or held_text:
        return QueryResult(
            rows=_table_rows(table, held_text, entry.held_columns),
            column_names=list(table.column_names),
            column_types=entry.column_types,
            column_type_oids=entry.column_type_oids,
        )
    result = ArrowResult(
        table,
        entry.column_types
        if entry.column_types is not None
        else [arrow_type_name(f.type) for f in table.schema],
        to_rows=_table_rows,
    )
    result.column_type_oids = entry.column_type_oids
    return result


def entry_as_arrow(entry: CacheEntry, shape: list[tuple[str, str]] | None) -> pa.Table:
    """An ``arrow`` entry as the Arrow table Flight serves, typed as Flight's miss types it.
    ``shape`` is the governed statement's result shape, which types each registered column
    (REQ-1961): an engine-Arrow entry gets the cast Flight's ENGINE terminal applies
    (``declared_arrow_stream``, untouched where nothing differs), over the form that engine's Arrow
    clients are streamed (``_STREAMED_AS``); a rows entry gets Flight's
    rows->Arrow typing (``arrow_array_for_rows``/``typed_arrow_array``), column-wise."""
    if entry.kind != KIND_ARROW:
        raise _decoded_only(entry.kind)
    from provisa.federation.runtime_support import (
        arrow_array_for_rows,
        declared_arrow_stream,
        read_targets,
        typed_arrow_array,
    )

    table = entry.table
    if entry.origin == ORIGIN_ARROW:
        schema, batches = table.schema, iter(table.to_batches())
        if entry.rows_reader is not None:
            schema, batches = streamed_form(schema, batches, entry.rows_reader[0])
        schema, batches = declared_arrow_stream(schema, batches, shape)
        # As Flight's ENGINE terminal streamed the miss (server._as_declared_arrow).
        schema, batches = decimal_text_as_doubles(schema, batches, entry.column_types)
        return pa.Table.from_batches(list(batches), schema=schema)
    names = list(table.column_names)
    declared = entry.column_types if entry.column_types is not None else [None] * len(names)
    targets = read_targets(names, shape)

    def typed(i: int) -> Any:  # noqa: ANN401 — an Arrow array
        if i in entry.held_columns:
            values = values_of(table.column(i).to_pylist())
            if targets[i] is None:
                return arrow_array_for_rows(values, declared[i])
            return typed_arrow_array(values, targets[i], names[i])
        return _flight_column(
            table.column(i).combine_chunks(),
            declared[i],
            targets[i],
            names[i],
            i in entry.decimal_columns,
        )

    return pa.table([typed(i) for i in range(len(names))], names=names)


def _flight_column(
    column: pa.Array, declared: str | None, target: Any, name: str, held_decimals: bool
) -> pa.Array:
    """One rows-entry column as Flight's live row stream types it (runtime_support's
    ``typed_arrow_array`` for a registered column, else ``arrow_array_for_rows``), by Arrow
    casts over the stored column. A decimal becomes floating point through its text, as
    ``_doubles`` does (Arrow's direct cast is not correctly rounded)."""
    from provisa.federation.runtime_support import (
        _DECLARED_DECIMAL,
        _UNSIZED_DECIMAL,
        ColumnTypeMismatch,
    )

    def as_double(col: pa.Array) -> pa.Array:
        return col.cast(pa.string()).cast(pa.float64())

    def cast(col: pa.Array, to: Any) -> pa.Array:
        if col.type == to:
            return col
        try:
            if held_decimals and pa.types.is_floating(to):
                return as_double(col).cast(to)
            return col.cast(to)
        except (pa.ArrowInvalid, pa.ArrowNotImplementedError) as mismatch:
            raise ColumnTypeMismatch(name, to, col.type) from mismatch

    if target is not None:
        return cast(column, target)
    sized = _DECLARED_DECIMAL.match(declared) if declared else None
    if sized is not None:
        return cast(column, pa.decimal128(int(sized.group(1)), int(sized.group(2))))
    if held_decimals:
        return as_double(column)
    if declared and _UNSIZED_DECIMAL.match(declared):
        return cast(column, pa.float64())
    return column


def _table_rows(
    table: Any,
    decimal_text: Iterable[int] = (),
    held: Iterable[int] = (),
) -> list[tuple]:
    """The rows of an entry that names no reader (Python rows kept as Arrow), each column's values as a live Arrow read gives them
    (ir_arrow.column_values, as stream_rows_from_arrow reads them): an interval as the IR
    interval, an infinite date or timestamp as the IR infinity -- so a hit answers as the miss
    did. ``decimal_text`` names the columns of a rows entry whose Decimals ``row_batch`` kept as
    numeric_out's text (mixed scales, NaN, the infinities): each is the Decimal it was;
    ``held`` those kept as ``held_values`` holds them, each value the one it was."""
    from provisa.core.ir_arrow import column_values

    cols = [column_values(col) for col in table.columns]
    for i in decimal_text:
        cols[i] = [None if v is None else Decimal(v) for v in cols[i]]
    for i in held:
        cols[i] = values_of(cols[i])
    return list(zip(*cols, strict=True)) if cols else []


def _releaser(stream: ResultStream) -> Callable[[], None] | None:
    """Closing the teed stream closes the source (its server-side cursor / pooled connection) —
    a live stream releases on close exactly as it did untee'd; a materialized result holds none."""
    return stream.close if isinstance(stream, StreamingQueryResult) else None


@dataclass
class _Target:
    """Where and how long a completed tee stores its entry."""

    store: Any
    key: str
    org_id: str | None
    ttl: int
    table_ids: set[int]
    # What the statement's rows were read from, asked once the stream has drained.
    read: Callable[[], dict[str, Any]]


class ResponseCacheTee:
    """Write-through capture of one streamed result (see the module docstring for the contract).

    ``run`` stores the entry from a synchronous terminal (it runs the store coroutine on the
    terminal's own loop, e.g. pgwire's ``cl.run``); a terminal already on its loop passes ``None``
    and awaits :meth:`commit` after the drain."""

    def __init__(
        self,
        target: _Target,
        bound: int,
        run: Callable[[Coroutine[Any, Any, Any]], Any] | None,
    ) -> None:
        self._target = target
        self.bound = bound
        self._run = run
        self._buffer: list[Any] | None = []
        self._buffered_rows = 0
        self.peak_buffered_rows = 0
        self._complete = False
        self._entry: bytes | None = None
        self._seen_rows = 0
        # REQ-1949: asked when the stream ends, with the rows it delivered: whether what was
        # captured is the statement's whole answer. A cut answer is not kept as the answer.
        self.whole: Callable[[int], bool] | None = None

    # -- capture -------------------------------------------------------------------------------

    def _keep(self, item: Any, n_rows: int) -> None:
        self._seen_rows += n_rows
        if self._buffer is None:
            return
        if self._buffered_rows + n_rows > self.bound:
            self._buffer = None  # over the bound: drop the copy, never write
            return
        self._buffer.append(item)
        self._buffered_rows += n_rows
        self.peak_buffered_rows = max(self.peak_buffered_rows, self._buffered_rows)

    def _finished(self, encode: Callable[[list[Any]], bytes]) -> None:
        if self.whole is not None and not self.whole(self._seen_rows):
            self._buffer = None
        if self._buffer is not None:
            try:
                self._entry = encode(self._buffer)
            except NotHeld as why:
                # The answer is served and not kept (REQ-1867: a hit answers exactly as its miss).
                log.warning("an answer is not cached: %s", why)
        self._buffer = None
        self._complete = True
        if self._run is not None:
            self._run(self.commit())

    def rows(self, stream: ResultStream) -> ResultStream:
        """``stream`` with every batch forwarded as it arrives and captured within the bound: an
        Arrow result's record batches as they are (REQ-1867: never turned into rows to be kept),
        a row result's rows built into Arrow once the stream has drained."""
        column_names = list(stream.column_names)
        column_types = stream.column_types
        column_type_oids = stream.column_type_oids
        if is_arrow(stream):
            schema = stream.schema if isinstance(stream, ArrowStreamResult) else stream.table.schema
            to_rows = stream._to_rows
            return rewrapped(
                stream,
                lambda batches: self._arrow(
                    schema, batches, column_types, to_rows, column_type_oids
                ),
                on_release=_releaser(stream),
            )

        def _batches(batches: Iterator[list[tuple]]) -> Iterator[list[tuple]]:
            for batch in batches:
                self._keep(batch, len(batch))
                yield batch
            self._finished(
                lambda kept: encode_rows_entry(
                    [r for b in kept for r in b], column_names, column_types, column_type_oids
                )
            )

        return rewrapped(stream, _batches, on_release=_releaser(stream))

    def result(self, result: QueryResult) -> None:
        """Capture a materialized ``result`` whole (the buffered chokepoint): an Arrow result's
        table as it is, a row result's rows. Nothing is iterated that the result does not hold."""
        if isinstance(result, ArrowResult) and result.table is not None:
            table = result.table
            self._keep(table, table.num_rows)
            self._finished(
                lambda kept: encode_arrow_entry(
                    table.schema,
                    table.to_batches(),
                    result.column_types,
                    to_rows=result._to_rows,
                    column_type_oids=result.column_type_oids,
                )
            )
            return
        rows = result.rows
        self._keep(rows, len(rows))
        self._finished(
            lambda kept: encode_rows_entry(
                rows, list(result.column_names), result.column_types, result.column_type_oids
            )
        )

    def datarows(self, stream: ResultStream, wire_formats: list[int]) -> ResultStream:
        """A passthrough ``stream`` of raw DataRow messages forwarded as each batch arrives and
        captured (still undecoded) within the bound — the ``pg_datarows`` entry."""
        column_names = list(stream.column_names)
        column_types = stream.column_types

        def _batches(batches: Iterator[list[tuple]]) -> Iterator[list[tuple]]:
            for batch in batches:
                self._keep(batch, len(batch))
                yield batch
            self._finished(
                lambda kept: encode_datarows_entry(
                    [m for b in kept for m in b], column_names, column_types, wire_formats
                )
            )

        return rewrapped(stream, _batches, on_release=_releaser(stream))

    def _arrow(
        self,
        schema: Any,
        batches: Iterable[Any],
        column_types: list[str] | None,
        to_rows: _Rows,
        column_type_oids: list[int] | None,
    ) -> Iterator[Any]:
        for batch in batches:
            self._keep(batch, batch.num_rows)
            yield batch
        self._finished(
            lambda kept: encode_arrow_entry(
                schema, kept, column_types, to_rows=to_rows, column_type_oids=column_type_oids
            )
        )

    # -- store ---------------------------------------------------------------------------------

    @property
    def stored_entry(self) -> CacheEntry | None:
        """The entry a completed, in-bound drain produced (None otherwise)."""
        return decode_entry(self._entry) if self._complete and self._entry is not None else None

    async def commit(self) -> None:
        """Store the entry — only after the stream drained to its end within the bound."""
        if not self._complete or self._entry is None:
            return
        from provisa.cache.middleware import store_result

        t = self._target
        await store_result(
            t.store,
            t.key,
            self._entry,
            ttl=t.ttl,
            table_ids=t.table_ids,
            org_id=t.org_id,
            reads=[t.read()],
        )


def new_tee(
    store: Any,
    key: str,
    org_id: str | None,
    ttl: int,
    table_ids: set[int],
    bound: int,
    run: Callable[[Coroutine[Any, Any, Any]], Any] | None,
    read: Callable[[], dict[str, Any]],
) -> ResponseCacheTee:
    return ResponseCacheTee(_Target(store, key, org_id, ttl, table_ids, read), bound, run)


__all__ = [
    "KIND_ARROW",
    "KIND_PG_DATAROWS",
    "ORIGIN_ARROW",
    "ORIGIN_ROWS",
    "CacheEntry",
    "ResponseCacheTee",
    "decode_entry",
    "encode_arrow_entry",
    "encode_datarows_entry",
    "encode_rows_entry",
    "entry_as_arrow",
    "entry_as_datarows",
    "entry_as_result",
    "new_tee",
]
