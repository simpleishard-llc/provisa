# Copyright (c) 2026 Kenneth Stott
# Canary: 7cf6a92f-9888-4e6f-aa03-a6862a501c43
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The generated embedding of a ``natural_language`` column (REQ-427, REQ-2282).

Tagging a column ``natural_language`` declares an embedding of it with the org's vector model. The
embedding is a companion table in the materialization store, ``<table>__<column>_embedding`` in
the table's domain schema, holding one row per chunk of each row's text (REQ-427,
:mod:`provisa.vector.chunks`; a text no longer than a chunk is one): the row's key, the chunk's
number from 0, where it starts and stops in the text, its vector, the hash of the whole text, the
model that made it and when. The chunk's text is not kept. The table's own source and column list
are never changed.

A row is embedded once its chunk 0 stands, which is written after its others: a write cut short
leaves the row to be embedded again. So what is counted here, and what is told of a row, is read of
chunk 0.

A refresh (:mod:`provisa.vector.text_refresh`) reads the rows that are new or changed and embeds
those whose text hash differs from the stored one. ``embeddings.following`` holds how far it has
read each column (the greatest change time), how its edits are followed, and what its last cleanup
of the deleted rows did; ``embeddings.changed`` holds the row keys change events named since. A
text the model's service refuses is kept in ``embeddings.refused`` with the reason, and is not sent
again until the text or the model changes. ``embeddings.progress`` holds each column's number of
texts as its last refresh counted them, so how much of it is embedded can be read while one runs
(:func:`progress`).

Every companion stands in the store's manifest (``embeddings.companions``), so one dropped from
the model by any route -- the tag removed, the table deleted -- is dropped by the next
reconciliation, as removing the tag drops it at once.

Statements are built as PostgreSQL-dialect SQLGlot trees (REQ-913); the :class:`Store` lowers
each tree to its own dialect with no text read. The vectors are no part of a statement where the
store's engine takes a batch as Arrow or a bulk load (``Store.takes_arrow``, REQ-990): they are
handed over as one Arrow batch. On any other engine they are written into an INSERT, off the event
loop (REQ-2404).
"""

# Requirements: REQ-427, REQ-428, REQ-2282

from __future__ import annotations

import asyncio
import json
from array import array
from collections.abc import AsyncIterator, Iterable, Sequence
from dataclasses import dataclass
from itertools import accumulate
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Protocol

from sqlglot import exp

from provisa.vector.chunks import Span

if TYPE_CHECKING:
    import pyarrow as pa

_VECTOR = exp.DataType(
    this=exp.DType.ARRAY, expressions=[exp.DataType(this=exp.DType.FLOAT)], nested=True
)
#: The companion table's columns, in order.
COMPANION_COLUMNS: tuple[tuple[str, exp.DataType], ...] = (
    ("row_key", exp.DataType(this=exp.DType.TEXT)),
    ("chunk", exp.DataType(this=exp.DType.BIGINT)),
    ("chunk_start", exp.DataType(this=exp.DType.BIGINT)),
    ("chunk_stop", exp.DataType(this=exp.DType.BIGINT)),
    ("vector", _VECTOR),
    ("text_hash", exp.DataType(this=exp.DType.TEXT)),
    ("model", exp.DataType(this=exp.DType.TEXT)),
    ("embedded_at", exp.DataType(this=exp.DType.TIMESTAMP)),
)
#: Their IR types (``core.ir_types``), as a batch of them is loaded.
COMPANION_IR: tuple[tuple[str, str], ...] = (
    ("row_key", "text"),
    ("chunk", "bigint"),
    ("chunk_start", "bigint"),
    ("chunk_stop", "bigint"),
    ("vector", "vector"),
    ("text_hash", "text"),
    ("model", "text"),
    ("embedded_at", "timestamp"),
)
#: Where the manifest of every companion table stands in the store.
MANIFEST_SCHEMA = "embeddings"
MANIFEST_TABLE = "companions"
MANIFEST_COLUMNS: tuple[tuple[str, exp.DataType], ...] = (
    ("domain_id", exp.DataType(this=exp.DType.TEXT)),
    ("table_id", exp.DataType(this=exp.DType.BIGINT)),
    ("table_name", exp.DataType(this=exp.DType.TEXT)),
    ("column_name", exp.DataType(this=exp.DType.TEXT)),
)
_COLUMN_OF: tuple[tuple[str, exp.DataType], ...] = (
    ("domain_id", exp.DataType(this=exp.DType.TEXT)),
    ("table_name", exp.DataType(this=exp.DType.TEXT)),
    ("column_name", exp.DataType(this=exp.DType.TEXT)),
)
#: The texts a model's service refused, beside the manifest: a row is here or in its companion.
REFUSED_TABLE = "refused"
REFUSED_COLUMNS: tuple[tuple[str, exp.DataType], ...] = (
    *_COLUMN_OF,
    ("row_key", exp.DataType(this=exp.DType.TEXT)),
    ("text_hash", exp.DataType(this=exp.DType.TEXT)),
    ("model", exp.DataType(this=exp.DType.TEXT)),
    ("reason", exp.DataType(this=exp.DType.TEXT)),
)
#: Each column's texts as its last refresh counted them, when it started and when it ended.
PROGRESS_TABLE = "progress"
PROGRESS_COLUMNS: tuple[tuple[str, exp.DataType], ...] = (
    *_COLUMN_OF,
    ("texts", exp.DataType(this=exp.DType.BIGINT)),
    ("model", exp.DataType(this=exp.DType.TEXT)),
    ("started_at", exp.DataType(this=exp.DType.TIMESTAMP)),
    ("finished_at", exp.DataType(this=exp.DType.TIMESTAMP)),
)
#: The row keys a table's change events named and no refresh has read since: ``noted`` is the batch
#: that named one last.
CHANGED_TABLE = "changed"
CHANGED_COLUMNS: tuple[tuple[str, exp.DataType], ...] = (
    *_COLUMN_OF,
    ("row_key", exp.DataType(this=exp.DType.TEXT)),
    ("noted", exp.DataType(this=exp.DType.TEXT)),
)
#: How each column's rows are followed (:class:`Following`).
FOLLOWING_TABLE = "following"
FOLLOWING_COLUMNS: tuple[tuple[str, exp.DataType], ...] = (
    *_COLUMN_OF,
    ("edits", exp.DataType(this=exp.DType.TEXT)),
    ("change_time", exp.DataType(this=exp.DType.TEXT)),
    ("read_to", exp.DataType(this=exp.DType.TEXT)),
    ("checked_at", exp.DataType(this=exp.DType.TIMESTAMP)),
    ("cleaned_at", exp.DataType(this=exp.DType.TIMESTAMP)),
    ("cleaned", exp.DataType(this=exp.DType.BIGINT)),
    ("not_cleaned", exp.DataType(this=exp.DType.TEXT)),
)

#: How a column's edits are followed (``Following.edits``). By change events; by the table's
#: change time; by the fingerprint each library section is stored with; or not until a full check:
#: the table has none of these, or the column tagged ``nl_timestamp`` was since given a type that
#: holds no date and time.
BY_EVENTS = "events"
BY_TIME = "change_time"
BY_FINGERPRINT = "fingerprint"
NOT_FOLLOWED = "not_followed"
NOT_FOLLOWED_RETYPED = "not_followed_change_time_retyped"
#: Those whose edits wait for a full check.
UNFOLLOWED = frozenset({NOT_FOLLOWED, NOT_FOLLOWED_RETYPED})

#: Rows per INSERT statement, and row keys per condition.
_INSERT_BATCH = 200
#: Row keys read from a companion in one statement.
KEY_ROWS = 50_000
#: Vector elements per INSERT statement: an engine limits a statement's length (Trino, by its
#: ``query.max-length``, to 1,000,000 characters), and an element is written in 20 or fewer.
_INSERT_ELEMENTS = 40_000


class Store(Protocol):
    """The materialization store the companions are written to: each table and schema as the
    store names it, as a node; each statement a PostgreSQL-dialect tree it lowers (REQ-913).
    ``takes_arrow``: whether it takes rows as an Arrow batch (:meth:`load`)."""

    @property
    def takes_arrow(self) -> bool: ...
    def table(self, schema_name: str, table_name: str) -> exp.Table: ...
    def schema(self, schema_name: str) -> exp.Table: ...
    async def run(self, statement: exp.Expr) -> None: ...
    async def read(self, statement: exp.Expr) -> list[tuple]: ...
    async def exists(self, schema_name: str, table_name: str) -> bool: ...
    async def columns(self, schema_name: str, table_name: str) -> list[str] | None:
        """The table's column names; None where it does not stand."""
        ...

    async def load(
        self,
        schema_name: str,
        table_name: str,
        columns: Sequence[tuple[str, str]],
        batch: pa.RecordBatch,
    ) -> None: ...


def companion_name(table_name: str, column_name: str) -> str:
    """The companion table of ``table_name``'s column ``column_name``."""
    # naming-ok: a store table no client is served (REQ-427 names it)
    return f"{table_name}__{column_name}_embedding"


@dataclass(frozen=True)
class Companion:
    """The embedding of one ``natural_language`` column: registered table ``table_id`` of domain
    ``domain_id``, named ``table_name``, its column ``column_name``."""

    table_id: int
    domain_id: str
    table_name: str
    column_name: str

    @property
    def schema_name(self) -> str:
        return self.domain_id

    @property
    def name(self) -> str:
        return companion_name(self.table_name, self.column_name)


@dataclass(frozen=True)
class KeyedText:
    """One row's text: its row key (:func:`row_key`), the text and the hash it is embedded by."""

    row_key: str
    text: str
    text_hash: str


@dataclass(frozen=True)
class Chunk:  # REQ-427
    """One chunk of a text, ``text[start:stop]``, as its vector."""

    start: int
    stop: int
    vector: list[float]


#: A row embedded: its row key, the hash of its text and its text's chunks, in order.
Made = tuple[str, str, list[Chunk]]


@dataclass(frozen=True)
class _Line:
    """One line of a companion table, without the model and the time of its write."""

    row_key: str
    text_hash: str
    number: int
    chunk: Chunk


def _lines(made: Sequence[Made]) -> list[_Line]:
    """The lines of ``made``, each row's chunk 0 after every other chunk: a row whose chunk 0
    stands has them all, wherever a write of several statements stopped."""
    lines = [_Line(k, h, n, c) for k, h, chunks in made for n, c in enumerate(chunks)]
    return sorted(lines, key=lambda line: line.number == 0)


@dataclass(frozen=True)
class Following:  # REQ-2282
    """How a column's rows are followed: how its ``edits`` are (:data:`BY_EVENTS` and the rest);
    the column its change time is read from, or was before it was retyped; ``read_to``, the
    greatest change time read; when every text was last read (``checked_at``); when its deleted
    rows' embeddings were last removed and how many (``cleaned_at``, ``cleaned``), and why a later
    cleanup removed none (``not_cleaned``, in words)."""

    edits: str
    change_time: str | None
    read_to: str | None
    checked_at: datetime | str
    cleaned_at: datetime | str | None = None
    cleaned: int = 0
    not_cleaned: str | None = None


@dataclass(frozen=True)
class Progress:  # REQ-2282
    """How much of a column is embedded: its ``texts`` as its last refresh counted them, those
    embedded by ``model`` (``made`` of them by that refresh), those its service refused, and when
    that refresh started and ended in UTC (``finished_at`` None while it runs, or where it stopped
    short); and how its rows are followed (None until every text was read once)."""

    companion: Companion
    texts: int
    embedded: int
    made: int
    refused: int
    model: str
    started_at: datetime
    finished_at: datetime | None
    following: Following | None


def row_key(values: Sequence[object]) -> str:
    """The row key of a row whose key columns hold ``values``: the one value as text, or, for a
    key of several columns, their texts as a JSON array."""
    if len(values) == 1:
        return str(values[0])
    return json.dumps([str(v) for v in values])


def key_values(key: str, width: int) -> list[str]:
    """The key column texts of row key ``key`` of a key ``width`` columns wide."""
    if width == 1:
        return [key]
    values = json.loads(key)
    assert isinstance(values, list) and len(values) == width, key
    return [str(v) for v in values]


def lit(value: str) -> str:
    """``value`` as a SQL text literal."""
    return "'" + value.replace("'", "''") + "'"


def _text(value: str) -> exp.Literal:
    return exp.Literal.string(value)


def _vector(vector: Sequence[float]) -> exp.Cast:
    """``CAST(ARRAY[...] AS REAL[])``, each number in the nine digits that tell one REAL from the
    next: a model's answer may carry seventeen. The numbers are one node, spelled alike in every
    dialect: a node each made every step of the lowering walk all of a batch's (REQ-2404)."""
    numbers = ", ".join(repr(float(f"{v:.9g}")) for v in array("f", vector))
    return exp.Cast(this=exp.Array(expressions=[exp.var(numbers)]), to=_VECTOR.copy())


def _offsets(lengths: Iterable[int]) -> pa.Buffer:
    """The int32 offsets of values of ``lengths`` laid end to end, as a buffer."""
    import pyarrow as pa

    return pa.py_buffer(array("i", accumulate(lengths, initial=0)))


def _vector_column(vectors: Iterable[list[float]]) -> pa.Array:
    """``vectors`` as one Arrow column. Each is packed on its own: Arrow reads a whole
    batch's lists in one call that lets no other thread run, the event loop's included."""
    import pyarrow as pa

    packed = [array("f", vector) for vector in vectors]
    offsets = pa.Array.from_buffers(
        pa.int32(), len(packed) + 1, [None, _offsets(len(p) for p in packed)]
    )
    numbers = b"".join(packed)
    values = pa.Array.from_buffers(
        pa.float32(), len(numbers) // array("f").itemsize, [None, pa.py_buffer(numbers)]
    )
    return pa.ListArray.from_arrays(offsets, values)


def _text_column(texts: Sequence[str]) -> pa.Array:
    """``texts`` as one Arrow string column, built from its buffers."""
    import pyarrow as pa

    encoded = [text.encode() for text in texts]
    return pa.StringArray.from_buffers(
        len(encoded), _offsets(len(e) for e in encoded), pa.py_buffer(b"".join(encoded))
    )


def _whole_numbers(numbers: Sequence[int]) -> pa.Array:
    """``numbers`` as one Arrow bigint column, built from its buffer."""
    import pyarrow as pa

    return pa.Array.from_buffers(
        pa.int64(), len(numbers), [None, pa.py_buffer(array("q", numbers))]
    )


def _batch(made: Sequence[Made], model_id: str, now: str) -> pa.RecordBatch:
    """``made``, the vectors ``model_id`` made at ``now``, as the companion's columns.

    Every column is built from its buffers, never converted from Python objects: Arrow's first
    conversion in a process imports pandas, and an import holds the interpreter, the event loop's
    thread included, for as long as it takes (REQ-2282: the loop answers while a batch is stored).
    """
    import pyarrow as pa

    stamp = (datetime.fromisoformat(now) - datetime(1970, 1, 1)) // timedelta(microseconds=1)
    lines = _lines(made)
    stamps = pa.py_buffer(array("q", [stamp]) * len(lines))
    return pa.RecordBatch.from_arrays(
        [
            _text_column([line.row_key for line in lines]),
            _whole_numbers([line.number for line in lines]),
            _whole_numbers([line.chunk.start for line in lines]),
            _whole_numbers([line.chunk.stop for line in lines]),
            _vector_column(line.chunk.vector for line in lines),
            _text_column([line.text_hash for line in lines]),
            _text_column([model_id] * len(lines)),
            pa.Array.from_buffers(pa.timestamp("us"), len(lines), [None, stamps]),
        ],
        names=[name for name, _ in COMPANION_IR],
    )


def _names(columns: Iterable[tuple[str, exp.DataType]]) -> list[exp.Identifier]:
    return [exp.to_identifier(n) for n, _ in columns]


def _create(table: exp.Table, columns: Iterable[tuple[str, exp.DataType]]) -> exp.Create:
    defs = [exp.ColumnDef(this=exp.to_identifier(n), kind=t.copy()) for n, t in columns]
    return exp.Create(this=exp.Schema(this=table, expressions=defs), kind="TABLE", exists=True)


def _create_schema(schema: exp.Table) -> exp.Create:
    return exp.Create(this=schema, kind="SCHEMA", exists=True)


def _insert(
    table: exp.Table, columns: Iterable[tuple[str, exp.DataType]], rows: Iterable[list[exp.Expr]]
) -> exp.Insert:
    return exp.Insert(
        this=exp.Schema(this=table, expressions=_names(columns)),
        expression=exp.Values(expressions=[exp.Tuple(expressions=r) for r in rows]),
    )


def _delete(table: exp.Table, where: exp.Expr | None = None) -> exp.Delete:
    statement = exp.Delete(this=table)
    return statement if where is None else statement.where(where)


def _equal(column: str, value: str) -> exp.EQ:
    return exp.EQ(this=exp.column(column), expression=_text(value))


async def _prepare_manifest(store: Store) -> exp.Table:
    await store.run(_create_schema(store.schema(MANIFEST_SCHEMA)))
    for name, columns in (
        (REFUSED_TABLE, REFUSED_COLUMNS),
        (PROGRESS_TABLE, PROGRESS_COLUMNS),
        (CHANGED_TABLE, CHANGED_COLUMNS),
        (FOLLOWING_TABLE, FOLLOWING_COLUMNS),
        (MANIFEST_TABLE, MANIFEST_COLUMNS),
    ):
        await store.run(_create(store.table(MANIFEST_SCHEMA, name), columns))
    return store.table(MANIFEST_SCHEMA, MANIFEST_TABLE)


async def declare(store: Store, companion: Companion) -> None:  # REQ-2282
    """Create ``companion``'s table and record it in the manifest (a declared one is kept)."""
    manifest = await _prepare_manifest(store)
    await store.run(_create_schema(store.schema(companion.schema_name)))
    await store.run(_create(store.table(companion.schema_name, companion.name), COMPANION_COLUMNS))
    await store.run(_delete(manifest.copy(), _column_match(companion)))
    await store.run(
        _insert(
            manifest,
            MANIFEST_COLUMNS,
            [
                [
                    _text(companion.domain_id),
                    exp.Literal.number(int(companion.table_id)),
                    _text(companion.table_name),
                    _text(companion.column_name),
                ]
            ],
        )
    )


def _column_match(companion: Companion) -> exp.Expr:
    return exp.and_(
        _equal("domain_id", companion.domain_id),
        _equal("table_name", companion.table_name),
        _equal("column_name", companion.column_name),
    )


async def drop(store: Store, companion: Companion) -> None:  # REQ-2282
    """Drop ``companion``'s table, its manifest entry and what is recorded of its refreshes."""
    manifest = await _prepare_manifest(store)
    await store.run(
        exp.Drop(
            tables=[store.table(companion.schema_name, companion.name)], kind="TABLE", exists=True
        )
    )
    recorded = (_refused(store), _progress(store), _changed(store), _following(store))
    for table in (*recorded, manifest):
        await store.run(_delete(table, _column_match(companion)))


async def declared(store: Store) -> list[Companion]:
    """Every companion the manifest records."""
    manifest = await _prepare_manifest(store)
    rows = await store.read(
        exp.select(*(exp.column(n) for n, _ in MANIFEST_COLUMNS))
        .from_(manifest)
        .order_by(exp.column("domain_id"), exp.column("table_name"), exp.column("column_name"))
    )
    return [Companion(int(r[1]), str(r[0]), str(r[2]), str(r[3])) for r in rows]


async def reconcile(store: Store, wanted: Iterable[Companion]) -> list[Companion]:  # REQ-2282
    """Declare each of ``wanted`` the manifest lacks and drop each it holds that is not wanted;
    the dropped, in manifest order."""
    want = set(wanted)
    held = await declared(store)
    have = set(held)
    for companion in sorted(want - have, key=lambda c: (c.domain_id, c.table_name, c.column_name)):
        await declare(store, companion)
    dropped = [c for c in held if c not in want]
    for companion in dropped:
        await drop(store, companion)
    return dropped


async def drop_outdated(store: Store) -> None:  # REQ-427
    """Drop each companion standing without the columns a refresh writes now, for the next
    reconciliation to declare anew and the next refresh to fill: a derived table, replaced (V1: no
    migrations)."""
    for companion in await declared(store):
        standing = await store.columns(companion.schema_name, companion.name)
        if standing is not None and any(n not in standing for n, _ in COMPANION_COLUMNS):
            await drop(store, companion)


def _rows(store: Store, companion: Companion) -> exp.Table:
    return store.table(companion.schema_name, companion.name)


def _refused(store: Store) -> exp.Table:
    return store.table(MANIFEST_SCHEMA, REFUSED_TABLE)


def _progress(store: Store) -> exp.Table:
    return store.table(MANIFEST_SCHEMA, PROGRESS_TABLE)


def _changed(store: Store) -> exp.Table:
    return store.table(MANIFEST_SCHEMA, CHANGED_TABLE)


def _following(store: Store) -> exp.Table:
    return store.table(MANIFEST_SCHEMA, FOLLOWING_TABLE)


def _in(column: str, values: Iterable[str]) -> exp.In:
    return exp.In(this=exp.column(column), expressions=[_text(v) for v in values])


def _not_model(model_id: str) -> exp.NEQ:
    return exp.NEQ(this=exp.column("model"), expression=_text(model_id))


def _instant(at: datetime | str | None) -> exp.Cast:
    value = exp.Null() if at is None else _text(str(at))
    return exp.Cast(this=value, to=exp.DataType(this=exp.DType.TIMESTAMP))


def _text_or_null(value: str | None) -> exp.Expr:
    if value is not None:
        return _text(value)
    return exp.Cast(this=exp.Null(), to=exp.DataType(this=exp.DType.TEXT))


def _first_chunk() -> exp.EQ:
    """One line of each row a companion holds whole: its chunk 0 (:func:`_lines`)."""
    return exp.EQ(this=exp.column("chunk"), expression=exp.Literal.number(0))


async def _count(store: Store, table: exp.Table, where: exp.Expr) -> int:
    counted = exp.select(exp.Count(this=exp.Star())).from_(table).where(where)
    return int((await store.read(counted))[0][0])


async def stored(store: Store, companion: Companion) -> dict[str, tuple[str, str]]:
    """``companion``'s rows: (text hash, model) by row key."""
    rows = await store.read(
        exp.select(exp.column("row_key"), exp.column("text_hash"), exp.column("model"))
        .from_(_rows(store, companion))
        .where(_first_chunk())
    )
    return {str(r[0]): (str(r[1]), str(r[2])) for r in rows}


async def embedded_hashes(
    store: Store, companion: Companion, keys: Sequence[str]
) -> dict[str, str]:  # REQ-2282
    """The text hash of each row of ``keys`` ``companion`` holds the vectors of, by row key."""
    rows = await store.read(
        exp.select(exp.column("row_key"), exp.column("text_hash"))
        .from_(_rows(store, companion))
        .where(_first_chunk(), _in("row_key", keys))
    )
    return {str(r[0]): str(r[1]) for r in rows}


async def refused_hashes(
    store: Store, companion: Companion, keys: Sequence[str]
) -> dict[str, str]:  # REQ-2282
    """The text hash of each row of ``keys`` whose text was refused, by row key."""
    rows = await store.read(
        exp.select(exp.column("row_key"), exp.column("text_hash"))
        .from_(_refused(store))
        .where(_column_match(companion), _in("row_key", keys))
    )
    return {str(r[0]): str(r[1]) for r in rows}


def _reals(numbers: Iterable[float]) -> list[float]:
    """``numbers``, a stored vector as its store's client answers it, as the REALs the column holds:
    one client answers a REAL's exact value, another the shortest digits that name it."""
    return list(array("f", numbers))


async def vectors_by_hash(
    store: Store, companion: Companion, model_id: str, hashes: Sequence[str]
) -> dict[str, dict[Span, list[float]]]:  # REQ-427, REQ-2282
    """The vectors ``companion`` holds of the texts of ``hashes`` made by ``model_id``, by hash,
    each by where its chunk is. Two texts of one hash may be laid out apart (a library section's
    leaves its whitespace out), so a text takes only the vectors of its own chunks."""
    rows = await store.read(
        exp.select(*(exp.column(n) for n in ("text_hash", "chunk_start", "chunk_stop", "vector")))
        .from_(_rows(store, companion))
        .where(_equal("model", model_id), _in("text_hash", hashes))
    )
    found: dict[str, dict[Span, list[float]]] = {}
    for text_hash, start, stop, vector in rows:
        found.setdefault(str(text_hash), {})[Span(int(start), int(stop))] = _reals(vector)
    return found


async def vectors(
    store: Store, companion: Companion, model_id: str
) -> dict[str, list[list[float]]]:
    """``companion``'s vectors made by ``model_id``, by row key, one to each chunk in order. A row
    another model made is not comparable with this model's question vector and is left out until
    the rebuild replaces it."""
    rows = await store.read(
        exp.select(exp.column("row_key"), exp.column("vector"))
        .from_(store.table(companion.schema_name, companion.name))
        .where(_equal("model", model_id))
        .order_by(exp.column("row_key"), exp.column("chunk"))
    )
    found: dict[str, list[list[float]]] = {}
    for key, vector in rows:
        found.setdefault(str(key), []).append(_reals(vector))
    return found


async def models_of(store: Store, companion: Companion) -> set[str]:
    """The models ``companion``'s rows were made by, or refused by."""
    model = exp.column("model")
    made = await store.read(exp.select(model).distinct().from_(_rows(store, companion)))
    refused = await store.read(
        exp.select(model.copy()).distinct().from_(_refused(store)).where(_column_match(companion))
    )
    return {str(r[0]) for r in (*made, *refused)}


async def drop_other_models(store: Store, companion: Companion, model_id: str) -> None:
    """Remove every row of ``companion`` another model than ``model_id`` made or refused."""
    await store.run(_delete(_rows(store, companion), _not_model(model_id)))
    await store.run(
        _delete(_refused(store), exp.and_(_column_match(companion), _not_model(model_id)))
    )


@dataclass(frozen=True)
class Embedded:
    """What a batch of rows came to: each row embedded (:data:`Made`), and each refused one's (row
    key, text hash, reason)."""

    made: list[Made]
    refused: list[tuple[str, str, str]]


async def write(  # REQ-2282
    store: Store,
    companion: Companion,
    model_id: str,
    batch: Embedded,
    *,
    held: Sequence[str],
    held_refused: Sequence[str],
    now: str,
) -> None:
    """Store ``batch``, made by ``model_id`` at ``now``, replacing the rows of it the companion
    holds (``held``) and those recorded as refused (``held_refused``)."""
    made, refused = batch.made, batch.refused
    replaced = dict.fromkeys(held)
    if not store.takes_arrow:
        # A row of several chunks may be written by several statements: what a write cut short
        # left of one is no row held, and goes before the row is written again.
        replaced |= dict.fromkeys(k for k, _, chunks in made if len(chunks) > 1)
    await remove(store, companion, held=list(replaced), held_refused=held_refused)
    if made and store.takes_arrow:
        rows_made = await asyncio.to_thread(_batch, made, model_id, now)
        await store.load(companion.schema_name, companion.name, COMPANION_IR, rows_made)
    elif made:
        await _insert_made(store, companion, model_id, made, now)
    for i in range(0, len(refused), _INSERT_BATCH):
        rows = [
            [*_column_values(companion), _text(k), _text(h), _text(model_id), _text(reason)]
            for k, h, reason in refused[i : i + _INSERT_BATCH]
        ]
        await store.run(_insert(_refused(store), REFUSED_COLUMNS, rows))


async def _insert_made(
    store: Store,
    companion: Companion,
    model_id: str,
    made: Sequence[Made],
    now: str,
) -> None:
    """``made`` written as INSERT statements, for a store that takes no batch."""

    def statement(part: Sequence[_Line]) -> exp.Insert:
        rows: list[list[exp.Expr]] = [
            [
                _text(line.row_key),
                exp.Literal.number(line.number),
                exp.Literal.number(line.chunk.start),
                exp.Literal.number(line.chunk.stop),
                _vector(line.chunk.vector),
                _text(line.text_hash),
                _text(model_id),
                _instant(now),
            ]
            for line in part
        ]
        return _insert(_rows(store, companion), COMPANION_COLUMNS, rows)

    lines = _lines(made)
    width = max((len(line.chunk.vector) for line in lines), default=1)
    step = max(1, min(_INSERT_BATCH, _INSERT_ELEMENTS // width))
    for i in range(0, len(lines), step):
        await store.run(await asyncio.to_thread(statement, lines[i : i + step]))


async def remove(
    store: Store, companion: Companion, *, held: Sequence[str], held_refused: Sequence[str]
) -> None:
    """Remove ``companion``'s rows of the keys ``held``, every chunk of each, and its refused ones
    of ``held_refused``."""
    for i in range(0, len(held), _INSERT_BATCH):
        keys = _in("row_key", held[i : i + _INSERT_BATCH])
        await store.run(_delete(_rows(store, companion), keys))
    for i in range(0, len(held_refused), _INSERT_BATCH):
        keys = _in("row_key", held_refused[i : i + _INSERT_BATCH])
        await store.run(_delete(_refused(store), exp.and_(_column_match(companion), keys)))


async def remove_unfinished(store: Store, companion: Companion) -> None:  # REQ-427
    """Remove what a write cut short left of a row: chunks without its chunk 0."""
    lowest = exp.Min(this=exp.column("chunk"))
    rows = await store.read(
        exp.select(exp.column("row_key"))
        .from_(_rows(store, companion))
        .group_by(exp.column("row_key"))
        .having(exp.GT(this=lowest, expression=exp.Literal.number(0)))
    )
    await remove(store, companion, held=[str(r[0]) for r in rows], held_refused=[])


def _column_values(companion: Companion) -> list[exp.Expr]:
    return [_text(companion.domain_id), _text(companion.table_name), _text(companion.column_name)]


async def _key_pages(store: Store, table: exp.Table, where: exp.Expr) -> AsyncIterator[list[str]]:
    last: str | None = None
    key = exp.column("row_key")
    while True:
        read = exp.select(key.copy()).from_(table.copy()).where(where.copy())
        if last is not None:
            read = read.where(exp.GT(this=key.copy(), expression=_text(last)))
        rows = await store.read(read.order_by(key.copy()).limit(KEY_ROWS))
        yield [str(r[0]) for r in rows]
        if len(rows) < KEY_ROWS:
            return
        last = str(rows[-1][0])


async def row_keys(store: Store, companion: Companion) -> AsyncIterator[list[str]]:  # REQ-2282
    """The row keys ``companion`` holds, in pages: those with a vector, then those refused."""
    async for page in _key_pages(store, _rows(store, companion), _first_chunk()):
        yield page
    async for page in _key_pages(store, _refused(store), _column_match(companion)):
        yield page


async def row_count(store: Store, companion: Companion) -> int:
    """How many rows ``companion`` holds, embedded or refused, whichever model made them."""
    made = await _count(store, _rows(store, companion), _first_chunk())
    return made + await _count(store, _refused(store), _column_match(companion))


async def note_changed(  # REQ-2282
    store: Store, companion: Companion, keys: Sequence[str], *, noted: str
) -> None:
    """Note that the rows ``keys`` were added, changed or deleted, as the batch ``noted``: the
    next refresh reads them. A key noted before is noted once, by the later batch."""
    await store.run(_create_schema(store.schema(MANIFEST_SCHEMA)))
    await store.run(_create(_changed(store), CHANGED_COLUMNS))
    for i in range(0, len(keys), _INSERT_BATCH):
        part = keys[i : i + _INSERT_BATCH]
        await store.run(
            _delete(_changed(store), exp.and_(_column_match(companion), _in("row_key", part)))
        )
        rows: list[list[exp.Expr]] = [
            [*_column_values(companion), _text(k), _text(noted)] for k in part
        ]
        await store.run(_insert(_changed(store), CHANGED_COLUMNS, rows))


async def changed_keys(store: Store, companion: Companion) -> dict[str, list[str]]:  # REQ-2282
    """The row keys noted since the last refresh, by the batch that noted each."""
    rows = await store.read(
        exp.select(exp.column("noted"), exp.column("row_key"))
        .from_(_changed(store))
        .where(_column_match(companion))
    )
    noted: dict[str, list[str]] = {}
    for batch, key in rows:
        noted.setdefault(str(batch), []).append(str(key))
    return noted


async def clear_changed(store: Store, companion: Companion, batches: Sequence[str]) -> None:
    """Forget the keys ``batches`` noted. One a later batch noted again stays."""
    for i in range(0, len(batches), _INSERT_BATCH):
        read = _in("noted", batches[i : i + _INSERT_BATCH])
        await store.run(_delete(_changed(store), exp.and_(_column_match(companion), read)))


async def following(store: Store) -> dict[tuple[str, str, str], Following]:  # REQ-2282
    """How each column's rows are followed, by domain, table and column name; a column whose
    texts were never all read is absent."""
    rows = await store.read(
        exp.select(*(exp.column(n) for n, _ in FOLLOWING_COLUMNS)).from_(_following(store))
    )
    return {
        (str(r[0]), str(r[1]), str(r[2])): Following(
            edits=str(r[3]),
            change_time=r[4],
            read_to=r[5],
            checked_at=r[6],
            cleaned_at=r[7],
            cleaned=int(r[8]),
            not_cleaned=r[9],
        )
        for r in rows
    }


async def forget_following(store: Store, companion: Companion) -> None:
    """Every text of ``companion``'s column is to be read again."""
    await store.run(_delete(_following(store), _column_match(companion)))


async def record_following(store: Store, companion: Companion, now: Following) -> None:
    """Record how ``companion``'s rows are followed, in place of what was recorded."""
    await forget_following(store, companion)
    row = [
        *_column_values(companion),
        _text(now.edits),
        _text_or_null(now.change_time),
        _text_or_null(now.read_to),
        _instant(now.checked_at),
        _instant(now.cleaned_at),
        exp.Literal.number(now.cleaned),
        _text_or_null(now.not_cleaned),
    ]
    await store.run(_insert(_following(store), FOLLOWING_COLUMNS, [row]))


async def counts(store: Store, companion: Companion, model_id: str) -> tuple[int, int]:  # REQ-2282
    """How many of the column's texts ``model_id`` embedded, and how many its service refused."""
    by_model = _equal("model", model_id)
    return (
        await _count(store, _rows(store, companion), exp.and_(by_model, _first_chunk())),
        await _count(store, _refused(store), exp.and_(_column_match(companion), by_model.copy())),
    )


async def record_progress(  # REQ-2282
    store: Store,
    companion: Companion,
    texts: int,
    model_id: str,
    *,
    started_at: str,
    finished_at: str | None,
) -> None:
    """Record the refresh of ``companion`` by ``model_id`` over ``texts``, in place of the one
    before: when it started, and when it ended (None: it runs)."""
    await store.run(_delete(_progress(store), _column_match(companion)))
    row = [
        *_column_values(companion),
        exp.Literal.number(texts),
        _text(model_id),
        _instant(started_at),
        _instant(finished_at),
    ]
    await store.run(_insert(_progress(store), PROGRESS_COLUMNS, [row]))


async def _made_since(store: Store, companion: Companion, model_id: str, since: datetime) -> int:
    """How many of ``companion``'s rows ``model_id`` embedded from ``since`` on."""
    recent = exp.GTE(
        this=exp.column("embedded_at"), expression=_instant(since.strftime("%Y-%m-%d %H:%M:%S"))
    )
    made = exp.and_(_equal("model", model_id), _first_chunk(), recent)
    return await _count(store, _rows(store, companion), made)


async def progress(  # REQ-2282
    store: Store, *, only: Iterable[Companion] | None = None
) -> list[Progress]:
    """How much of each ``natural_language`` column (of ``only``, when given) is embedded, in
    manifest order; a column no refresh has reached is absent."""
    wanted = None if only is None else set(only)
    held = {
        (c.domain_id, c.table_name, c.column_name): c
        for c in await declared(store)
        if wanted is None or c in wanted
    }
    rows = await store.read(
        exp.select(*(exp.column(n) for n, _ in PROGRESS_COLUMNS)).from_(_progress(store))
    )
    recorded = {(str(r[0]), str(r[1]), str(r[2])): r[3:] for r in rows}
    followed = await following(store)
    out = []
    for name, companion in held.items():
        if name not in recorded:
            continue
        texts, model, started_at, finished_at = recorded[name]
        embedded, refused = await counts(store, companion, str(model))
        made = await _made_since(store, companion, str(model), started_at)
        out.append(
            Progress(
                companion=companion,
                texts=int(texts),
                # The embeddings of rows deleted since the last cleanup are of no text counted.
                embedded=min(embedded, int(texts)),
                made=made,
                refused=refused,
                model=str(model),
                started_at=started_at,
                finished_at=finished_at,
                following=followed.get(name),
            )
        )
    return out
