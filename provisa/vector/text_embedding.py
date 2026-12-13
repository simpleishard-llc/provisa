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
the table's domain schema, holding one row per row of the table: its row key, its vector, the hash
of the text it was made from, the model that made it and when. The table's own source and column
list are never changed.

A refresh (:mod:`provisa.vector.text_refresh`) embeds only what changed: a row whose text hash
differs from the stored one, or a new row; a row gone from the table leaves the companion. A text
the model's service refuses is kept in ``embeddings.refused`` with the reason, and is not sent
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
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import accumulate
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from sqlglot import exp

if TYPE_CHECKING:
    import pyarrow as pa

#: The companion table's columns, in order.
COMPANION_COLUMNS: tuple[tuple[str, exp.DataType], ...] = (
    ("row_key", exp.DataType(this=exp.DType.TEXT)),
    (
        "vector",
        exp.DataType(
            this=exp.DType.ARRAY, expressions=[exp.DataType(this=exp.DType.FLOAT)], nested=True
        ),
    ),
    ("text_hash", exp.DataType(this=exp.DType.TEXT)),
    ("model", exp.DataType(this=exp.DType.TEXT)),
    ("embedded_at", exp.DataType(this=exp.DType.TIMESTAMP)),
)
#: Their IR types (``core.ir_types``), as a batch of them is loaded.
COMPANION_IR: tuple[tuple[str, str], ...] = (
    ("row_key", "text"),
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
#: Rows per INSERT statement, and row keys per condition.
_INSERT_BATCH = 200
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
class Progress:  # REQ-2282
    """How much of a column is embedded: its ``texts`` as its last refresh counted them, those
    embedded by ``model`` (``made`` of them by that refresh), those its service refused, and when
    that refresh started and ended in UTC (``finished_at`` None while it runs, or where it stopped
    short)."""

    companion: Companion
    texts: int
    embedded: int
    made: int
    refused: int
    model: str
    started_at: datetime
    finished_at: datetime | None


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
    return exp.Cast(
        this=exp.Array(expressions=[exp.var(numbers)]), to=COMPANION_COLUMNS[1][1].copy()
    )


def _vector_column(made: Sequence[tuple[str, str, list[float]]]) -> pa.Array:
    """The vectors of ``made`` as one Arrow column. Each is packed on its own: Arrow reads a whole
    batch's lists in one call that lets no other thread run, the event loop's included."""
    import pyarrow as pa

    packed = [array("f", vector) for _, _, vector in made]
    offsets = pa.array(list(accumulate((len(p) for p in packed), initial=0)), pa.int32())
    numbers = b"".join(packed)
    values = pa.Array.from_buffers(
        pa.float32(), len(numbers) // array("f").itemsize, [None, pa.py_buffer(numbers)]
    )
    return pa.ListArray.from_arrays(offsets, values)


def _batch(made: Sequence[tuple[str, str, list[float]]], model_id: str, now: str) -> pa.RecordBatch:
    """``made``, the vectors ``model_id`` made at ``now``, as the companion's columns."""
    import pyarrow as pa

    stamp = datetime.fromisoformat(now)
    return pa.RecordBatch.from_arrays(
        [
            pa.array([k for k, _, _ in made], pa.string()),
            _vector_column(made),
            pa.array([h for _, h, _ in made], pa.string()),
            pa.array([model_id] * len(made), pa.string()),
            pa.array([stamp] * len(made), pa.timestamp("us")),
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
    for table in (_refused(store), _progress(store), manifest):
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


def _rows(store: Store, companion: Companion) -> exp.Table:
    return store.table(companion.schema_name, companion.name)


def _refused(store: Store) -> exp.Table:
    return store.table(MANIFEST_SCHEMA, REFUSED_TABLE)


def _progress(store: Store) -> exp.Table:
    return store.table(MANIFEST_SCHEMA, PROGRESS_TABLE)


def _in(column: str, values: Iterable[str]) -> exp.In:
    return exp.In(this=exp.column(column), expressions=[_text(v) for v in values])


def _not_model(model_id: str) -> exp.NEQ:
    return exp.NEQ(this=exp.column("model"), expression=_text(model_id))


def _instant(text: str) -> exp.Cast:
    return exp.Cast(this=_text(text), to=exp.DataType(this=exp.DType.TIMESTAMP))


async def _count(store: Store, table: exp.Table, where: exp.Expr) -> int:
    counted = exp.select(exp.Count(this=exp.Star())).from_(table).where(where)
    return int((await store.read(counted))[0][0])


async def stored(store: Store, companion: Companion) -> dict[str, tuple[str, str]]:
    """``companion``'s rows: (text hash, model) by row key."""
    rows = await store.read(
        exp.select(exp.column("row_key"), exp.column("text_hash"), exp.column("model")).from_(
            _rows(store, companion)
        )
    )
    return {str(r[0]): (str(r[1]), str(r[2])) for r in rows}


async def embedded_hashes(
    store: Store, companion: Companion, keys: Sequence[str]
) -> dict[str, str]:  # REQ-2282
    """The text hash of each row of ``keys`` ``companion`` holds a vector for, by row key."""
    rows = await store.read(
        exp.select(exp.column("row_key"), exp.column("text_hash"))
        .from_(_rows(store, companion))
        .where(_in("row_key", keys))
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
) -> dict[str, list[float]]:  # REQ-2282
    """The vectors ``companion`` holds of the texts of ``hashes`` made by ``model_id``, by hash."""
    rows = await store.read(
        exp.select(exp.column("text_hash"), exp.column("vector"))
        .from_(_rows(store, companion))
        .where(_equal("model", model_id), _in("text_hash", hashes))
    )
    return {str(r[0]): _reals(r[1]) for r in rows}


async def vectors(store: Store, companion: Companion, model_id: str) -> dict[str, list[float]]:
    """``companion``'s vectors made by ``model_id``, by row key. A row another model made is not
    comparable with this model's question vector and is left out until the rebuild replaces it."""
    rows = await store.read(
        exp.select(exp.column("row_key"), exp.column("vector"))
        .from_(store.table(companion.schema_name, companion.name))
        .where(_equal("model", model_id))
    )
    return {str(r[0]): _reals(r[1]) for r in rows}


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
    """What a batch of rows came to: each row's (row key, text hash, vector), and each refused
    one's (row key, text hash, reason)."""

    made: list[tuple[str, str, list[float]]]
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
    await remove(store, companion, held=held, held_refused=held_refused)
    made, refused = batch.made, batch.refused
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
    made: Sequence[tuple[str, str, list[float]]],
    now: str,
) -> None:
    """``made`` written as INSERT statements, for a store that takes no batch."""

    def statement(part: Sequence[tuple[str, str, list[float]]]) -> exp.Insert:
        rows: list[list[exp.Expr]] = [
            [_text(k), _vector(vector), _text(h), _text(model_id), _instant(now)]
            for k, h, vector in part
        ]
        return _insert(_rows(store, companion), COMPANION_COLUMNS, rows)

    width = max((len(vector) for _, _, vector in made), default=1)
    step = max(1, min(_INSERT_BATCH, _INSERT_ELEMENTS // width))
    for i in range(0, len(made), step):
        await store.run(await asyncio.to_thread(statement, made[i : i + step]))


async def remove(
    store: Store, companion: Companion, *, held: Sequence[str], held_refused: Sequence[str]
) -> None:
    """Remove ``companion``'s rows of the keys ``held`` and its refused ones of ``held_refused``."""
    for i in range(0, len(held), _INSERT_BATCH):
        keys = _in("row_key", held[i : i + _INSERT_BATCH])
        await store.run(_delete(_rows(store, companion), keys))
    for i in range(0, len(held_refused), _INSERT_BATCH):
        keys = _in("row_key", held_refused[i : i + _INSERT_BATCH])
        await store.run(_delete(_refused(store), exp.and_(_column_match(companion), keys)))


def _column_values(companion: Companion) -> list[exp.Expr]:
    return [_text(companion.domain_id), _text(companion.table_name), _text(companion.column_name)]


async def row_keys(store: Store, companion: Companion) -> tuple[list[str], list[str]]:
    """The row keys ``companion`` holds a vector for, and those whose text was refused."""
    key = exp.column("row_key")
    made = await store.read(exp.select(key).from_(_rows(store, companion)))
    refused = await store.read(
        exp.select(key.copy()).from_(_refused(store)).where(_column_match(companion))
    )
    return [str(r[0]) for r in made], [str(r[0]) for r in refused]


async def counts(store: Store, companion: Companion, model_id: str) -> tuple[int, int]:  # REQ-2282
    """How many of the column's texts ``model_id`` embedded, and how many its service refused."""
    by_model = _equal("model", model_id)
    return (
        await _count(store, _rows(store, companion), by_model),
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
    ended = (
        exp.Cast(this=exp.Null(), to=exp.DataType(this=exp.DType.TIMESTAMP))
        if finished_at is None
        else _instant(finished_at)
    )
    row = [
        *_column_values(companion),
        exp.Literal.number(texts),
        _text(model_id),
        _instant(started_at),
        ended,
    ]
    await store.run(_insert(_progress(store), PROGRESS_COLUMNS, [row]))


async def _made_since(store: Store, companion: Companion, model_id: str, since: datetime) -> int:
    """How many of ``companion``'s rows ``model_id`` embedded from ``since`` on."""
    recent = exp.GTE(
        this=exp.column("embedded_at"), expression=_instant(since.strftime("%Y-%m-%d %H:%M:%S"))
    )
    return await _count(store, _rows(store, companion), exp.and_(_equal("model", model_id), recent))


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
    out = []
    for name, companion in held.items():
        if name not in recorded:
            continue
        texts, model, started_at, finished_at = recorded[name]
        embedded, refused = await counts(store, companion, str(model))
        made = await _made_since(store, companion, str(model), started_at)
        out.append(
            Progress(
                companion,
                int(texts),
                embedded,
                made,
                refused,
                str(model),
                started_at,
                finished_at,
            )
        )
    return out
