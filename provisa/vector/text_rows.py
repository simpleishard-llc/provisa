# Copyright (c) 2026 Kenneth Stott
# Canary: 3a8f1c52-7e0b-4d96-a1c4-58b2e9d7f063
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The rows of a ``natural_language`` column as its embedding reads them (REQ-427, REQ-2282).

The texts are read as the system, a page at a time in the order of their row keys: a table's
declared key (its key columns in column order). A table with no key is not embedded. A row with an
empty text has nothing to embed, nor has one its table's soft-delete column marks deleted.

:func:`table_reads` says how a table's edits are followed, by what the table already declares:

* its change events, where Provisa lands them by key (Kafka, Debezium): each landed batch is noted
  (:func:`provisa.vector.text_runtime.rows_changed`);
* else its change time: the column tagged ``nl_timestamp``, or with no such tag its watermark
  column (REQ-924);
* else not at all until a full check.

A column tagged ``nl_timestamp`` can be given another type later, by an edit or because its source
changed. Its type is checked here, where it is read: one that holds no date and time follows no
edit, and the column's status says so.
"""

# Requirements: REQ-427, REQ-428, REQ-2282

from __future__ import annotations

import ast
import json
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from provisa.vector import text_embedding as companions
from provisa.vector.text_embedding import KeyedText, key_values, row_key
from provisa.vector.text_refresh import ChangedRows, GoOn, RowRef, Texts

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.entities.text.scope import ScanTarget
    from provisa.federation.key_compare import Key, KeyReader

#: The reason every statement on the engine runs under.
REASON = "natural_language embeddings"
#: The rows of one page of a column's texts.
PAGE_ROWS = 5_000
#: The rows of one page of keys alone.
KEY_PAGE_ROWS = 50_000
#: A key compared as its row key's text, where a column of it is of a type two databases hold
#: differently (``key_compare.comparable``).
_AS_TEXT = [("row_key", "text")]


@dataclass(frozen=True)
class KeyColumn:
    name: str
    data_type: str | None  # as registered


@dataclass(frozen=True)
class TableRead:
    """How a table's texts are read: its key columns, in column order; the column that says which
    rows are newest, where it has one; how its edits are followed and the column of its change
    time; and the soft-delete column that marks a row deleted."""

    keys: tuple[KeyColumn, ...]
    newest: str | None = None
    edits: str = companions.NOT_FOLLOWED
    change_time: KeyColumn | None = None
    tombstone: KeyColumn | None = None


async def table_reads(conn: "Connection", table_ids: list[int]) -> dict[int, TableRead]:
    """How each table's texts are read; a table with no declared key is absent. Its newest rows
    are told by its recorded time (REQ-2109), else by its change time."""
    from sqlalchemy import select

    from provisa.core.ir_types import to_ir
    from provisa.core.nl_timestamp import DATE_AND_TIME_IR, NL_TIMESTAMP_TAG
    from provisa.core.schema_org import registered_tables, table_columns, tag_assignments

    if not table_ids:
        return {}
    columns: dict[int, dict[str, Any]] = {}
    for c in (
        await conn.execute_core(
            select(
                table_columns.c.table_id,
                table_columns.c.column_name,
                table_columns.c.data_type,
                table_columns.c.is_primary_key,
                table_columns.c.retired,
            )
            .where(table_columns.c.table_id.in_(table_ids))
            .order_by(table_columns.c.table_id, table_columns.c.id)
        )
    ).fetchall():
        columns.setdefault(int(c.table_id), {})[str(c.column_name)] = c
    tagged = {
        int(t.table_id): str(t.column_name)
        for t in (
            await conn.execute_core(
                select(tag_assignments.c.table_id, tag_assignments.c.column_name).where(
                    tag_assignments.c.base_tag_id == NL_TIMESTAMP_TAG,
                    tag_assignments.c.table_id.in_(table_ids),
                )
            )
        ).fetchall()
        if not columns[int(t.table_id)][str(t.column_name)].retired
    }
    reads: dict[int, TableRead] = {}
    for t in (
        await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.recorded_time,
                registered_tables.c.watermark_column,
                registered_tables.c.live,
                registered_tables.c.delta,
            ).where(registered_tables.c.id.in_(list(columns)))
        )
    ).fetchall():
        held = columns[int(t.id)]

        def column(name: str) -> KeyColumn:
            return KeyColumn(name, held[name].data_type)

        keys = tuple(column(name) for name, c in held.items() if c.is_primary_key)
        if not keys:
            continue
        name = tagged.get(int(t.id)) or t.watermark_column or (t.live or {}).get("watermark_column")
        change_time = None if name is None else column(name)
        edits = companions.NOT_FOLLOWED if change_time is None else companions.BY_TIME
        if int(t.id) in tagged and to_ir(held[tagged[int(t.id)]].data_type) not in DATE_AND_TIME_IR:
            edits = companions.NOT_FOLLOWED_RETYPED
        tombstone = None
        if t.delta is not None and t.delta["deletes"] == "tombstone":
            tombstone = column(t.delta["tombstone_column"])
        followed = name if edits == companions.BY_TIME else None
        reads[int(t.id)] = TableRead(
            keys=keys,
            newest=t.recorded_time or followed,
            edits=edits,
            change_time=change_time,
            tombstone=tombstone,
        )
    return reads


def value_of(text: str, data_type: str | None) -> object:
    """The value ``text`` writes, of a column registered as ``data_type``: what a row key or a
    stored change time holds, to compare the column with."""
    from provisa.core.ir_types import to_ir

    kind = to_ir(data_type or "text")
    if kind in ("smallint", "integer", "bigint"):
        return int(text)
    if kind == "numeric":
        return Decimal(text)
    if kind in ("timestamp", "timestamptz"):
        return datetime.fromisoformat(text)
    if kind == "date":
        return datetime.fromisoformat(text).date()
    if kind in ("float", "double"):
        return float(text)
    if kind == "boolean":
        return text.lower() == "true"
    if kind == "bytea":
        return ast.literal_eval(text)  # a row key writes bytes as Python does
    return text


def _mark(value: object) -> str:
    """A change time as it is stored, written as a replica's cursor is (``replica_state``)."""
    return json.dumps(value, default=str)


def _marked(stored: str, data_type: str | None) -> object:
    """The change time ``stored`` writes (:func:`_mark`): one the source keeps as a number (an
    epoch, REQ-1908) is that number."""
    value = json.loads(stored)
    return value_of(value, data_type) if isinstance(value, str) else value


def _literal(value: object, data_type: str | None) -> exp.Expr:
    """``value``, as the engine returned it, to compare its column with. A UUID is typed: an
    engine may return one as text and refuse to compare text with a UUID (Trino)."""
    from provisa.compiler.sql_literals import literal_expr

    node = literal_expr(value)
    if isinstance(value, uuid.UUID) or (data_type or "").lower() == "uuid":
        return exp.Cast(this=node, to=exp.DataType(this=exp.DType.UUID))
    return node


def _after(columns: Sequence[tuple[exp.Expr, exp.Expr, bool]]) -> exp.Expr:
    """The rows after the one whose ``columns`` hold the values given, in their order: each a
    column, its value there, and whether it descends. ``a > 1 OR (a = 1 AND b > 2)``."""
    (column, value, descends), *rest = columns
    further = exp.LT if descends else exp.GT
    past = further(this=column.copy(), expression=value.copy())
    if not rest:
        return past
    level = exp.EQ(this=column.copy(), expression=value.copy())
    return exp.or_(past, exp.and_(level, _after(rest)))


def _column(name: str) -> exp.Column:
    return exp.column(name, quoted=True)


def _present(name: str) -> exp.Expr:
    return exp.Not(this=exp.Is(this=_column(name), expression=exp.Null()))


def _not_deleted(tombstone: KeyColumn) -> exp.Expr:
    """A row its soft-delete column does not mark deleted. The column marks a row when its value
    is true as a replica's delta reads one (``federation.delta``): a true flag, a number other
    than 0, a text that is not empty, or any time."""
    from provisa.core.ir_types import to_ir

    kind = to_ir(tombstone.data_type or "text")
    unmarked: exp.Expr | None = None
    if kind == "boolean":
        unmarked = exp.false()
    elif kind in ("smallint", "integer", "bigint", "numeric", "float", "double"):
        unmarked = exp.Literal.number(0)
    elif kind == "text":
        unmarked = exp.Literal.string("")
    empty = exp.Is(this=_column(tombstone.name), expression=exp.Null())
    if unmarked is None:
        return empty
    return exp.paren(exp.or_(empty, exp.EQ(this=_column(tombstone.name), expression=unmarked)))


class TableTexts:
    """The texts of ``target``'s column, read as the system by its table's key (:class:`Texts`)."""

    def __init__(self, state: Any, target: "ScanTarget", read: TableRead) -> None:
        self._runtime = state.federation_engine
        self._target = target
        self._read = read
        self.edits = read.edits
        self.change_time = None if read.change_time is None else read.change_time.name
        self.newest_first = read.newest is not None
        self.what = target.source_ref
        self.key_columns = _AS_TEXT if self._by_text() else self._typed_keys()

    def _typed_keys(self) -> list[tuple[str, str]]:
        return [(k.name, k.data_type or "text") for k in self._read.keys]

    def _by_text(self) -> bool:
        from provisa.core.ir_types import to_ir
        from provisa.federation.key_compare import comparable

        typed = self._typed_keys()
        return not comparable(typed) or any(to_ir(kind) == "bytea" for _, kind in typed)

    async def _rows(self, statement: exp.Select, values: Sequence[Any] = ()) -> list[tuple]:
        from provisa.federation.execution_auth import run_as_system

        runtime = self._runtime
        physical = runtime.engine_physical(statement)
        return (await run_as_system(runtime, physical, REASON, tuple(values))).rows

    async def _keyed(self, columns: Sequence[exp.Expr]) -> exp.Select:
        """``SELECT columns`` of the rows with a key."""
        from provisa.mv.models import TableIdentity

        target = self._target
        table = await self._runtime.read_table(
            TableIdentity(target.source_id, target.schema_name, target.table_name)
        )
        return exp.select(*columns).from_(table).where(*(_present(k.name) for k in self._read.keys))

    async def _from(self, columns: Sequence[exp.Expr]) -> exp.Select:
        """``SELECT columns`` of the rows with a key and a text, not marked deleted."""
        statement = await self._keyed(columns)
        text = _column(self._target.column_name)
        statement = statement.where(
            exp.GT(this=exp.Length(this=text), expression=exp.Literal.number(0))
        )
        if self._read.tombstone is not None:
            statement = statement.where(_not_deleted(self._read.tombstone))
        return statement

    def _text(self, row: Sequence[Any]) -> KeyedText:
        """A row read as its key columns and its text."""
        from provisa.entities.text.scanner import content_key

        *keys, text = row
        return KeyedText(row_key(keys), str(text), content_key(str(text)))

    async def count(self) -> int:
        counted = await self._from([exp.Count(this=exp.Star())])
        return int((await self._rows(counted))[0][0])

    async def pages(self) -> AsyncIterator[list[KeyedText]]:
        async for rows in self._pages(await self._from([]), [self._target.column_name]):
            yield [self._text(r) for r in rows]

    async def newest(self) -> AsyncIterator[list[KeyedText]]:
        newest = self._read.newest
        assert newest is not None, "the table has a recorded or a change time"
        statement = (await self._from([])).where(_present(newest))
        first = (KeyColumn(newest, None), True)
        async for rows in self._pages(statement, [self._target.column_name], first=first):
            yield [self._text(r[1:]) for r in rows]

    async def latest(self) -> str | None:
        at = self._change_time()
        read = await self._keyed([exp.Max(this=_column(at.name))])
        ((value,),) = await self._rows(read)
        return None if value is None else _mark(value)

    async def since(self, read_to: str | None) -> AsyncIterator[ChangedRows]:
        from provisa.core.ir_types import to_ir

        at = self._change_time()
        statement = (await self._keyed([])).where(_present(at.name))
        if read_to is not None:
            # A date says only the day: a second change of that day is not past the first.
            past = exp.GTE if to_ir(at.data_type or "text") == "date" else exp.GT
            mark = _literal(_marked(read_to, at.data_type), at.data_type)
            statement = statement.where(past(this=_column(at.name), expression=mark))
        width = len(self._read.keys)
        more = [self._target.column_name]
        if self._read.tombstone is not None:
            more.append(self._read.tombstone.name)
        async for rows in self._pages(statement, more, first=(at, False)):
            if not rows:
                return
            texts, gone = [], []
            for row in rows:
                keys, text, marks = row[1 : 1 + width], row[1 + width], row[2 + width :]
                if text is None or str(text) == "" or any(marks):
                    gone.append(row_key(keys))
                else:
                    texts.append(self._text((*keys, text)))
            yield ChangedRows(texts, gone, read_to=_mark(rows[-1][0]))

    def _change_time(self) -> KeyColumn:
        assert self._read.change_time is not None, "a table read by its change time has one"
        return self._read.change_time

    async def keys(self) -> AsyncIterator[list[RowRef]]:
        async for rows in self._pages(await self._from([]), [], limit=KEY_PAGE_ROWS):
            yield [RowRef(row_key(r), tuple(r)) for r in rows]

    async def named(self, rows: Sequence[RowRef]) -> list[KeyedText]:
        if not rows:
            return []
        keys = self._read.keys
        columns = [_column(k.name) for k in keys]
        asked = [
            [_literal(v, k.data_type) for v, k in zip(r.values, keys, strict=True)] for r in rows
        ]
        statement = await self._from([*columns, _column(self._target.column_name)])
        if len(keys) == 1:
            among = exp.In(this=columns[0].copy(), expressions=[v for (v,) in asked])
        else:
            among = exp.In(
                this=exp.Tuple(expressions=[c.copy() for c in columns]),
                expressions=[exp.Tuple(expressions=values) for values in asked],
            )
        return [self._text(r) for r in await self._rows(statement.where(among))]

    def ref(self, row_key: str) -> RowRef:
        keys = self._read.keys
        texts = key_values(row_key, len(keys))
        values = (value_of(t, k.data_type) for t, k in zip(texts, keys, strict=True))
        return RowRef(row_key, tuple(values))

    def key_of(self, row_key: str) -> "Key":
        from provisa.federation.key_compare import key_value

        if self.key_columns is _AS_TEXT:
            return (row_key,)
        values = self.ref(row_key).values
        return tuple(
            key_value(v, kind) for v, (_, kind) in zip(values, self.key_columns, strict=True)
        )

    def ref_of(self, key: "Key") -> RowRef:
        from provisa.core.ir_types import to_ir

        if self.key_columns is _AS_TEXT:
            return self.ref(key[0])
        # A key read to compare holds a local time as an instant (``key_compare.key_value``).
        values = [
            v.replace(tzinfo=None) if to_ir(kind) == "timestamp" else v
            for v, (_, kind) in zip(key, self.key_columns, strict=True)
        ]
        return RowRef(row_key(values), tuple(values))

    async def source_keys(self, go_on: GoOn) -> "KeyReader":
        from provisa.federation.key_compare import ListedKeys, SqlKeys

        if self.key_columns is _AS_TEXT:

            async def listed() -> "list[Key]":
                return await _listed(self.keys(), go_on)

            return ListedKeys(self.key_columns, self.count, listed)
        relation = (await self._from([_column(k.name) for k in self._read.keys])).subquery("kept")
        return SqlKeys(self._rows_of, relation, self.key_columns)

    async def _rows_of(self, tree: exp.Expr, values: list[Any]) -> Sequence[Sequence[Any]]:
        assert isinstance(tree, exp.Select), "the keys are read with SELECTs"
        return await self._rows(tree, values)

    async def _pages(
        self,
        statement: exp.Select,
        more: Sequence[str],
        *,
        first: tuple[KeyColumn, bool] | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[list[tuple]]:
        """``statement``'s rows in pages, in key order, each its key columns and the columns
        ``more``; or in the order of ``first`` (a column, and whether it descends), which each row
        then begins with, and by key within it."""
        size = PAGE_ROWS if limit is None else limit
        order = [(k, False) for k in self._read.keys]
        if first is not None:
            order.insert(0, first)
        by = [_column(k.name) for k, _ in order]
        width = len(order)
        statement = (
            statement.select(*(c.copy() for c in by), *(_column(name) for name in more))
            .order_by(*(exp.Ordered(this=c.copy(), desc=d) for c, (_, d) in zip(by, order)))
            .limit(size)
        )
        last: tuple | None = None
        while True:
            page = statement
            if last is not None:
                at = [
                    (c, _literal(v, k.data_type), descends)
                    for c, v, (k, descends) in zip(by, last, order)
                ]
                page = statement.where(_after(at))
            rows = await self._rows(page.copy())
            if rows and last is not None and tuple(rows[-1][:width]) == last:
                raise RuntimeError(
                    f"{self._target.source_ref}: the rows after key {row_key(list(last))} cannot "
                    "be read: the engine returns the key less exactly than it holds it"
                )
            yield [r for r in rows if last is None or tuple(r[:width]) != last]
            if len(rows) < size:
                return
            last = tuple(rows[-1][:width])


async def _listed(pages: AsyncIterator[list[RowRef]], go_on: GoOn) -> "list[Key]":
    """The row keys of ``pages``, ``go_on`` asked at each."""
    keys: list[Key] = []
    async for page in pages:
        await go_on()
        keys.extend((r.row_key,) for r in page)
    return keys


class SectionTexts:
    """The texts of a domain's library sections table, read where its rows are written from, each
    keyed by its id and hashed by its ``content_sha256``: the fingerprint its edits are followed
    by (:class:`Texts`)."""

    edits: str = companions.BY_FINGERPRINT
    change_time: str | None = None
    newest_first: bool = False
    key_columns: list[tuple[str, str]] = _AS_TEXT

    def __init__(self, state: Any, target: "ScanTarget") -> None:
        from provisa.api._entity_text import EngineTextSource

        self._source = EngineTextSource(state)
        self._target = target
        self.what = target.source_ref

    def key_of(self, row_key: str) -> "Key":
        return (row_key,)

    async def count(self) -> int:
        return await self._source.section_count(self._target)

    async def pages(self) -> AsyncIterator[list[KeyedText]]:
        last: str | None = None
        while True:
            rows = await self._source.section_page(self._target, after=last, limit=PAGE_ROWS)
            yield [KeyedText(str(r.section_id), r.text, r.content_key) for r in rows]
            if len(rows) < PAGE_ROWS:
                return
            last = rows[-1].section_id

    def newest(self) -> AsyncIterator[list[KeyedText]]:
        raise AssertionError("library sections have no order of their own")

    async def latest(self) -> str | None:
        raise AssertionError("library sections are followed by their fingerprint")

    def since(self, read_to: str | None) -> AsyncIterator[ChangedRows]:
        raise AssertionError("library sections are followed by their fingerprint")

    async def keys(self) -> AsyncIterator[list[RowRef]]:
        last: str | None = None
        while True:
            rows = await self._source.section_fingerprints(
                self._target, after=last, limit=KEY_PAGE_ROWS
            )
            yield [RowRef(key, (key,), fingerprint) for key, fingerprint in rows]
            if len(rows) < KEY_PAGE_ROWS:
                return
            last = rows[-1][0]

    async def named(self, rows: Sequence[RowRef]) -> list[KeyedText]:
        if not rows:
            return []
        found = await self._source.sections_named(self._target, [r.row_key for r in rows])
        return [KeyedText(str(r.section_id), r.text, r.content_key) for r in found]

    def ref(self, row_key: str) -> RowRef:
        return RowRef(row_key, (row_key,))

    def ref_of(self, key: "Key") -> RowRef:
        return self.ref(key[0])

    async def source_keys(self, go_on: GoOn) -> "KeyReader":
        from provisa.federation.key_compare import ListedKeys

        async def listed() -> "list[Key]":
            return await _listed(self.keys(), go_on)

        return ListedKeys(self.key_columns, self.count, listed)


def column_texts(state: Any, target: "ScanTarget", read: TableRead) -> Texts:
    """``target``'s texts with their row keys, read as the system (:class:`Texts`)."""
    if target.sections:
        return SectionTexts(state, target)
    return TableTexts(state, target, read)
