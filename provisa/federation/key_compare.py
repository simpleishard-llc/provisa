# Copyright (c) 2026 Kenneth Stott
# Canary: 9f2e5cb4-95eb-40ea-8ad6-5d67814cc275
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Rows deleted at the source leave its copy, found by comparing keys alone (REQ-926).

A read of the rows past a watermark never names a deleted one. :func:`remove_gone` finds them
without reading a row: the two counts first (once the changed rows are applied, equal counts mean
nothing was deleted), then the counts of each range of keys, one statement a side, then the keys
of only the ranges whose counts differ. Each side is a :class:`KeyReader`; :class:`SqlKeys` is the
one over a relation that answers SQL: a table, or a select over one. :class:`ListedKeys` is the one
over keys held as a list (an embeddings table's, REQ-2282).

Two databases need not sort keys alike (a text key under two collations), so a range may hold
different keys on each side. The ranges therefore only choose what is read: a key leaves the copy
only after the source, asked for it by value, does not answer it."""

# Requirements: REQ-926

from __future__ import annotations

import bisect
import datetime
import itertools
import logging
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

import sqlglot.expressions as exp

log = logging.getLogger(__name__)

Key = tuple[Any, ...]

#: The most ranges the keys are counted in. Their bounds nest as a binary search of CASEs, nine
#: deep here: SQL Server takes ten.
MAX_RANGES = 500
#: The fewest keys worth a range of their own.
RANGE_KEYS = 1000
#: The most keys held from one side at a time, beyond one range.
HELD_KEYS = 100_000
#: Keys asked for by value in one statement: Oracle takes 1000 items in a list.
ASKED_KEYS = 1000

#: The key types one value of which is the same value in every database, so a key read from one
#: side can be asked of the other.
_EXACT = frozenset({"smallint", "integer", "bigint", "numeric", "date", "text", "uuid", "bytea"})
#: Those every database also sorts alike.
_SORTED_ALIKE = frozenset({"smallint", "integer", "bigint", "date"})
#: A time is read to the microsecond by every driver, and a database may hold it finer: two reads
#: of one agree, and asking for it by value may miss it.
_READ_ALIKE = frozenset({"timestamp", "timestamptz"})


def _kinds(key_columns: Sequence[tuple[str, str]]) -> list[str]:
    from provisa.core.ir_types import to_ir

    return [to_ir(ir_type) for _, ir_type in key_columns]


def comparable(key_columns: Sequence[tuple[str, str]]) -> bool:
    """Whether a table's copy can be compared with its source by this key: it has one, and no
    column of it is of a type two databases hold differently (a float, a JSON document)."""
    kinds = _kinds(key_columns)
    return bool(kinds) and all(kind in _EXACT | _READ_ALIKE for kind in kinds)


def ranged_by(key_columns: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The key columns ranges are drawn on: all of them when each is exact, so that a key the
    two sides put in different ranges is still found by its value; else the leading ones both
    sides sort alike, so that none is."""
    kinds = _kinds(key_columns)
    if all(kind in _EXACT for kind in kinds):
        return key_columns
    leading = itertools.takewhile(lambda k: k in _SORTED_ALIKE, kinds)
    return key_columns[: len(list(leading))]


class SourceAnsweredNoRows(RuntimeError):
    """The source answers no rows and its copy holds some. An outage is never read as every row
    deleted (REQ-926), so the copy keeps its rows and the comparison says so."""

    def __init__(self, what: str, held: int) -> None:
        super().__init__(
            f"{what}: the source answers no rows and its copy holds {held}: the copy keeps them. "
            "If the source is meant to be empty, build the copy again from its page."
        )


class KeyReader(Protocol):
    """One side of the comparison. A range is numbered from 0 in the order of ``bounds``: range
    ``i`` is the keys past bound ``i - 1`` up to and including bound ``i``."""

    async def count(self) -> int: ...

    async def bounds(self, every: int) -> list[Key]:
        """What ends each range: the part of every ``every``-th key that ranges are drawn on, in
        order. None when the key has no such part: the keys are then one range."""
        ...

    async def range_counts(self, bounds: Sequence[Key]) -> dict[int, int]: ...

    async def keys(self, bounds: Sequence[Key], ranges: Sequence[int]) -> set[Key]: ...

    async def holds(self, keys: Sequence[Key]) -> set[Key]:
        """Those of ``keys`` this side holds, asked for by value."""
        ...


def key_value(value: Any, ir_type: str) -> Any:
    """``value`` of a key column of ``ir_type`` as one value whichever driver read it: a UUID, an
    instant or a decimal comes as an object from one and as text from another."""
    from provisa.core.ir_types import to_ir

    if value is None:
        return None
    kind = to_ir(ir_type)
    if kind == "uuid":
        return uuid.UUID(str(value))
    if kind in ("timestamp", "timestamptz"):
        at = datetime.datetime.fromisoformat(value) if isinstance(value, str) else value
        # REQ-2050: an instant given with no zone is UTC.
        return at.replace(tzinfo=datetime.UTC) if at.tzinfo is None else at.astimezone(datetime.UTC)
    if kind == "date":
        day = datetime.datetime.fromisoformat(value) if isinstance(value, str) else value
        return day.date() if isinstance(day, datetime.datetime) else day
    if kind in ("smallint", "integer", "bigint", "numeric", "float", "double"):
        return Decimal(value) if isinstance(value, str) else value  # 5 == 5.0 == Decimal(5)
    if kind == "bytea":
        return bytes(value)
    if kind == "text":
        return value if isinstance(value, str) else str(value)
    return value


#: Runs a tree with its values ($1 first) and answers its rows.
RunTree = Callable[[exp.Expr, list[Any]], Awaitable[Sequence[Sequence[Any]]]]


@dataclass(frozen=True)
class SqlKeys:
    """The keys of ``relation`` (a table, or a subquery under an alias), read through ``run``.
    ``key_columns`` are its key columns with their types, in order."""

    run: RunTree
    relation: exp.Expr
    key_columns: list[tuple[str, str]]

    def _columns(self) -> list[exp.Expr]:
        return [exp.column(name, quoted=True) for name, _ in self.key_columns]

    def _key(self, row: Sequence[Any]) -> Key:
        return tuple(key_value(v, t) for v, (_, t) in zip(row, self.key_columns, strict=True))

    async def count(self) -> int:
        rows = await self.run(
            exp.select(exp.Count(this=exp.Star())).from_(self.relation.copy()), []
        )
        return int(rows[0][0])

    async def bounds(self, every: int) -> list[Key]:
        ranged = ranged_by(self.key_columns)
        if not ranged:
            return []
        place = exp.column("place", quoted=True)
        order = exp.Order(expressions=[exp.Ordered(this=c) for c in self._columns()])
        numbered = exp.select(
            *self._columns(),
            exp.alias_(exp.Window(this=exp.RowNumber(), order=order), "place", quoted=True),
        ).from_(self.relation.copy())
        tree = (
            exp.select(*(exp.column(name, quoted=True) for name, _ in ranged))
            .from_(numbered.subquery("numbered"))
            .where(
                exp.EQ(
                    this=exp.Mod(this=place, expression=exp.Literal.number(every)),
                    expression=exp.Literal.number(0),
                )
            )
            .order_by(place.copy())
        )
        return [
            tuple(key_value(v, t) for v, (_, t) in zip(row, ranged, strict=True))
            for row in await self.run(tree, [])
        ]

    def _up_to(self, bound: int) -> exp.Expr:
        """Whether a row's key is at or before bound ``bound``: column by column, as few
        databases compare a whole key at once."""
        ranged = ranged_by(self.key_columns)
        width = len(ranged)
        held: exp.Expr | None = None
        for at in reversed(range(width)):
            column = exp.column(ranged[at][0], quoted=True)
            value = exp.Parameter(this=exp.Literal.number(bound * width + at + 1))
            if held is None:
                held = exp.LTE(this=column, expression=value)
                continue
            held = exp.paren(
                exp.or_(
                    exp.LT(this=column, expression=value),
                    exp.and_(exp.EQ(this=column.copy(), expression=value.copy()), held),
                )
            )
        assert held is not None  # a key has a column
        return held

    def _range(self, low: int, high: int) -> exp.Expr:
        """The number of the range a row's key is in, of those ``low`` to ``high``."""
        if low == high:
            return exp.Literal.number(low)
        middle = (low + high) // 2
        return (
            exp.Case()
            .when(self._up_to(middle), self._range(low, middle))
            .else_(self._range(middle + 1, high))
        )

    def _ranged(self, bounds: Sequence[Key]) -> exp.Subquery:
        number = exp.alias_(self._range(0, len(bounds)), "key_range", quoted=True)
        return exp.select(*self._columns(), number).from_(self.relation.copy()).subquery("ranged")

    async def range_counts(self, bounds: Sequence[Key]) -> dict[int, int]:
        number = exp.column("key_range", quoted=True)
        tree = (
            exp.select(number, exp.Count(this=exp.Star()))
            .from_(self._ranged(bounds))
            .group_by(number.copy())
        )
        values = [v for bound in bounds for v in bound]
        return {int(n): int(count) for n, count in await self.run(tree, values)}

    async def keys(self, bounds: Sequence[Key], ranges: Sequence[int]) -> set[Key]:
        number = exp.column("key_range", quoted=True)
        tree = (
            exp.select(*self._columns())
            .from_(self._ranged(bounds))
            .where(exp.In(this=number, expressions=[exp.Literal.number(r) for r in ranges]))
        )
        values = [v for bound in bounds for v in bound]
        return {self._key(row) for row in await self.run(tree, values)}

    async def holds(self, keys: Sequence[Key]) -> set[Key]:
        from provisa.events.source_loader import _pk_in

        names = [name for name, _ in self.key_columns]
        found: set[Key] = set()
        for start in range(0, len(keys), ASKED_KEYS):
            asked = list(keys[start : start + ASKED_KEYS])
            tree = (
                exp.select(*self._columns()).from_(self.relation.copy()).where(_pk_in(names, asked))
            )
            found.update(self._key(row) for row in await self.run(tree, []))
        return found


@dataclass
class ListedKeys:
    """One side whose keys are listed, not read by SQL: an embeddings table holds its source
    row's key as one text (REQ-2282). ``key_columns`` are the key's columns with their types, as
    the other side's. The keys are loaded only once the two counts differ."""

    key_columns: list[tuple[str, str]]
    counted: Callable[[], Awaitable[int]]
    listed: Callable[[], Awaitable[Sequence[Key]]]
    _loaded: list[Key] | None = None

    async def _sorted(self) -> list[Key]:
        if self._loaded is None:
            self._loaded = sorted(await self.listed())
        return self._loaded

    async def count(self) -> int:
        return await self.counted()

    async def bounds(self, every: int) -> list[Key]:
        width = len(ranged_by(self.key_columns))
        if not width:
            return []
        return [key[:width] for key in (await self._sorted())[every - 1 :: every]]

    def _range_of(self, bounds: Sequence[Key], key: Key) -> int:
        return bisect.bisect_left(bounds, key[: len(bounds[0])]) if bounds else 0

    async def range_counts(self, bounds: Sequence[Key]) -> dict[int, int]:
        return dict(Counter(self._range_of(bounds, key) for key in await self._sorted()))

    async def keys(self, bounds: Sequence[Key], ranges: Sequence[int]) -> set[Key]:
        asked = set(ranges)
        return {key for key in await self._sorted() if self._range_of(bounds, key) in asked}

    async def holds(self, keys: Sequence[Key]) -> set[Key]:
        return set(keys) & set(await self._sorted())


async def added_keys(
    source: KeyReader, copy: KeyReader, *, there: int
) -> AsyncIterator[list[Key]]:  # REQ-2282
    """The keys ``source`` holds and ``copy`` does not, in parts; ``there`` is how many the source
    holds. Only the ranges whose counts differ are read, and the last one, where the keys of a
    table that counts its rows up are added. A key added in another range that lost one as well is
    not seen here: :func:`remove_gone` with ``add`` finds it."""
    held = await copy.count()
    every = max(RANGE_KEYS, -(-held // MAX_RANGES))
    bounds = (await copy.bounds(every))[: MAX_RANGES - 1]
    ranges, alike = [0], []
    if bounds:
        in_copy = await copy.range_counts(bounds)
        in_source = await source.range_counts(bounds)
        last = len(bounds)
        ranges = [r for r in range(last) if in_copy.get(r, 0) != in_source.get(r, 0)] + [last]
        alike = [r for r in range(last) if r not in set(ranges)]
    at_once = max(1, HELD_KEYS // every)
    found = 0
    for part in (ranges, alike):
        # The two sides may sort the keys differently: what the counts still owe is then in a
        # range that counted alike.
        if part is alike and held + found >= there:
            return
        for start in range(0, len(part), at_once):
            read = part[start : start + at_once]
            absent = list(await source.keys(bounds, read) - await copy.keys(bounds, read))
            if absent:
                there_already = await copy.holds(absent)
                added = [key for key in absent if key not in there_already]
                found += len(added)
                yield added


async def remove_gone(
    source: KeyReader,
    copy: KeyReader,
    remove: Callable[[list[Key]], Awaitable[None]],
    *,
    what: str,
    add: Callable[[list[Key]], Awaitable[None]] | None = None,
    believe_no_rows: bool = False,
) -> int:
    """Remove from ``copy``, through ``remove``, every key ``source`` no longer holds, and answer
    how many. The changed rows are applied before this is called: the counts prove nothing
    otherwise. ``what`` names the table in the refusal of a source that answers no rows
    (:class:`SourceAnsweredNoRows`); ``believe_no_rows`` takes that answer as every row deleted
    (REQ-926: an empty answer is believed the second time, ``replica_state.believes_no_rows``).

    A caller that cannot say the added rows were applied gives ``add`` (REQ-2282): counts that
    agree then prove nothing, as one key added hides one deleted, so every range's keys are
    read, and ``add`` takes those the copy lacks."""
    held = await copy.count()
    there = await source.count()
    if held == 0 or (held == there and add is None):
        return 0
    if there == 0 and not believe_no_rows:
        raise SourceAnsweredNoRows(what, held)
    every = max(RANGE_KEYS, -(-held // MAX_RANGES))
    bounds = (await copy.bounds(every))[: MAX_RANGES - 1]
    every_range = range(len(bounds) + 1)
    differ = list(every_range)
    if add is None:
        in_copy = await copy.range_counts(bounds)
        in_source = await source.range_counts(bounds)
        differ = [r for r in every_range if in_copy.get(r, 0) != in_source.get(r, 0)]
    at_once = max(1, HELD_KEYS // every)

    async def clear(ranges: list[int]) -> int:
        removed = 0
        for start in range(0, len(ranges), at_once):
            read = ranges[start : start + at_once]
            in_copy, in_source = await copy.keys(bounds, read), await source.keys(bounds, read)
            if add is not None and (more := in_source - in_copy):
                # The two sides may sort the keys differently: one held in another range is asked
                # for by value.
                await add(list(more - await copy.holds(list(more))))
            absent = list(in_copy - in_source)
            if absent:
                there_still = await source.holds(absent)
                gone = [key for key in absent if key not in there_still]
                if gone:
                    await remove(gone)
                    removed += len(gone)
        return removed

    removed = await clear(differ)
    if held - removed > there:
        # The two sides sort the keys differently, and a range that counted alike held others.
        alike = [r for r in every_range if r not in set(differ)]
        removed += await clear(alike)
    log.info("%s: %d rows deleted at the source left its copy", what, removed)
    return removed
