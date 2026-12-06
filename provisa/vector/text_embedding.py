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

A refresh embeds only what changed: a row whose text hash differs from the stored one, or a new
row; a row gone from the table leaves the companion. A model change rebuilds every row
(:func:`provisa.vector.scheduled_refresh.plan_refresh`). Texts are embedded once per text hash,
so a library section shared by several domains (its hash is its ``content_sha256``) is embedded
once per cycle and written to each domain's companion.

Every companion stands in the store's manifest (``embeddings.companions``), so one dropped from
the model by any route -- the tag removed, the table deleted -- is dropped by the next
reconciliation, as removing the tag drops it at once.

Statements are built as PostgreSQL-dialect SQLGlot trees (REQ-913); the :class:`Store` lowers
each tree to its own dialect with no text read.
"""

# Requirements: REQ-427, REQ-428, REQ-2282

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from sqlglot import exp

from provisa.vector.scheduled_refresh import RefreshMode, plan_refresh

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
#: Where the manifest of every companion table stands in the store.
MANIFEST_SCHEMA = "embeddings"
MANIFEST_TABLE = "companions"
MANIFEST_COLUMNS: tuple[tuple[str, exp.DataType], ...] = (
    ("domain_id", exp.DataType(this=exp.DType.TEXT)),
    ("table_id", exp.DataType(this=exp.DType.BIGINT)),
    ("table_name", exp.DataType(this=exp.DType.TEXT)),
    ("column_name", exp.DataType(this=exp.DType.TEXT)),
)
#: Rows per INSERT statement.
_INSERT_BATCH = 200

Embed = Callable[[list[str]], Awaitable[list[list[float]]]]


class Store(Protocol):
    """The materialization store the companions are written to: each table and schema as the
    store names it, as a node; each statement a PostgreSQL-dialect tree it lowers (REQ-913)."""

    def table(self, schema_name: str, table_name: str) -> exp.Table: ...
    def schema(self, schema_name: str) -> exp.Table: ...
    async def run(self, statement: exp.Expr) -> None: ...
    async def read(self, statement: exp.Expr) -> list[tuple]: ...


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


@dataclass
class RefreshOutcome:
    """What one refresh of a companion did."""

    mode: RefreshMode
    embedded: int = 0
    removed: int = 0
    kept: int = 0
    reason: str = ""


@dataclass
class EmbedCache:
    """Vectors by (model, text hash) for one refresh cycle: a text shared by several companions
    (a library section related to several domains) is embedded once."""

    vectors: dict[tuple[str, str], list[float]] = field(default_factory=dict)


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
    """``CAST(ARRAY[...] AS REAL[])``."""
    return exp.Cast(
        this=exp.Array(expressions=[exp.Literal.number(repr(float(v))) for v in vector]),
        to=COMPANION_COLUMNS[1][1].copy(),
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
    table = store.table(MANIFEST_SCHEMA, MANIFEST_TABLE)
    await store.run(_create(table.copy(), MANIFEST_COLUMNS))
    return table


async def declare(store: Store, companion: Companion) -> None:  # REQ-2282
    """Create ``companion``'s table and record it in the manifest (a declared one is kept)."""
    manifest = await _prepare_manifest(store)
    await store.run(_create_schema(store.schema(companion.schema_name)))
    await store.run(_create(store.table(companion.schema_name, companion.name), COMPANION_COLUMNS))
    await store.run(_delete(manifest.copy(), _manifest_match(companion)))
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


def _manifest_match(companion: Companion) -> exp.Expr:
    return exp.and_(
        _equal("domain_id", companion.domain_id),
        _equal("table_name", companion.table_name),
        _equal("column_name", companion.column_name),
    )


async def drop(store: Store, companion: Companion) -> None:  # REQ-2282
    """Drop ``companion``'s table and its manifest entry."""
    manifest = await _prepare_manifest(store)
    await store.run(
        exp.Drop(
            tables=[store.table(companion.schema_name, companion.name)], kind="TABLE", exists=True
        )
    )
    await store.run(_delete(manifest, _manifest_match(companion)))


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


async def stored(store: Store, companion: Companion) -> dict[str, tuple[str, str]]:
    """``companion``'s rows: (text hash, model) by row key."""
    rows = await store.read(
        exp.select(exp.column("row_key"), exp.column("text_hash"), exp.column("model")).from_(
            store.table(companion.schema_name, companion.name)
        )
    )
    return {str(r[0]): (str(r[1]), str(r[2])) for r in rows}


async def vectors(store: Store, companion: Companion, model_id: str) -> dict[str, list[float]]:
    """``companion``'s vectors made by ``model_id``, by row key. A row another model made is not
    comparable with this model's question vector and is left out until the rebuild replaces it."""
    rows = await store.read(
        exp.select(exp.column("row_key"), exp.column("vector"))
        .from_(store.table(companion.schema_name, companion.name))
        .where(_equal("model", model_id))
    )
    return {str(r[0]): [float(v) for v in r[1]] for r in rows}


async def refresh(  # REQ-427, REQ-428, REQ-2282
    store: Store,
    companion: Companion,
    texts: Sequence[KeyedText],
    model_id: str,
    dimensions: int,
    embed: Embed,
    *,
    now: str,
    cache: EmbedCache | None = None,
) -> RefreshOutcome:
    """Bring ``companion`` up to ``texts``, the table's rows now: embed the rows whose text hash
    changed or that are new, remove the rows gone, and rebuild every row when the model changed.
    ``embed`` embeds texts with model ``model_id`` of ``dimensions``; ``now`` is the
    ``embedded_at`` of what is written."""
    table = store.table(companion.schema_name, companion.name)
    held = await stored(store, companion)
    old_model = _held_model({m for _, m in held.values()})
    current = {t.row_key: t for t in texts}
    changed = [k for k, t in current.items() if held.get(k, (None, None))[0] != t.text_hash]
    plan = plan_refresh(changed, model_id, dimensions, old_model_id=old_model, old_dimensions=None)
    if plan.mode == RefreshMode.FULL:
        await store.run(_delete(table.copy()))
        todo = sorted(current)
        gone: list[str] = []
        stale: list[str] = []
    else:
        todo = sorted(plan.pks)
        gone = sorted(k for k in held if k not in current)
        stale = sorted(set(gone) | {k for k in todo if k in held})
    for i in range(0, len(stale), _INSERT_BATCH):
        keys = [_text(k) for k in stale[i : i + _INSERT_BATCH]]
        await store.run(_delete(table.copy(), exp.In(this=exp.column("row_key"), expressions=keys)))
    by_hash = await _vectors_for(
        [current[k] for k in todo], model_id, dimensions, embed, cache or EmbedCache()
    )
    for i in range(0, len(todo), _INSERT_BATCH):
        rows = [
            [
                _text(k),
                _vector(by_hash[current[k].text_hash]),
                _text(current[k].text_hash),
                _text(model_id),
                exp.Cast(this=_text(now), to=COMPANION_COLUMNS[4][1].copy()),
            ]
            for k in todo[i : i + _INSERT_BATCH]
        ]
        await store.run(_insert(table.copy(), COMPANION_COLUMNS, rows))
    return RefreshOutcome(
        mode=plan.mode,
        embedded=len(todo),
        removed=len(gone),
        kept=len(current) - len(todo),
        reason=plan.reason,
    )


def _held_model(models: set[str]) -> str | None:
    """The one model a companion's rows were made by; None for an empty companion. Rows of
    several models (a rebuild cut short) name no one model, so the refresh rebuilds them all."""
    if not models:
        return None
    if len(models) == 1:
        return next(iter(models))
    return " + ".join(sorted(models))


async def _vectors_for(
    rows: Sequence[KeyedText], model_id: str, dimensions: int, embed: Embed, cache: EmbedCache
) -> dict[str, list[float]]:
    """The vector of each of ``rows``' text hashes, each hash embedded at most once per cache."""
    out: dict[str, list[float]] = {}
    pending: dict[str, str] = {}
    for row in rows:
        held = cache.vectors.get((model_id, row.text_hash))
        if held is not None:
            out[row.text_hash] = held
        else:
            pending.setdefault(row.text_hash, row.text)
    if pending:
        hashes = sorted(pending)
        made = await embed([pending[h] for h in hashes])
        if len(made) != len(hashes):
            raise ValueError(f"model {model_id!r} gave {len(made)} vectors for {len(hashes)} texts")
        for h, vector in zip(hashes, made):
            if len(vector) != dimensions:
                raise ValueError(
                    f"model {model_id!r} gave a vector of {len(vector)} dimensions; it is "
                    f"registered with {dimensions}"
                )
            values = [float(v) for v in vector]
            cache.vectors[(model_id, h)] = values
            out[h] = values
    return out
