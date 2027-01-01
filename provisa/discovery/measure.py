# Copyright (c) 2026 Kenneth Stott
# Canary: 3e8a1c57-6b24-4d90-a7f3-9c2e5b81d406
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every pair a discovery run proposes, measured on its data (REQ-413).

A run measures every pair that would start selected, whether or not Key value overlap is chosen
(amended 2026-12-23: a declared foreign key, a key name match and a pair the model rated at or above
the threshold), and with it chosen also the pairs from the measure cutoff up
(:func:`provisa.discovery.runner.judged`, :func:`provisa.discovery.run.checked`). For each, one query
counts the overlap in the engine (:func:`join_count_sql`), through the one governed pipeline as the
person who started the run (:func:`governed_reader`). Each column's non-null values are read up to
the run's sample size (set in the discover dialog; :data:`DISTINCT_BOUND` prefills it), as a
limit the engine stops at, and joined to the other column's non-null values: how many of the source's distinct
values read find a match in the target, and the reverse. Whether a column is distinct (a key) is
judged on the rows read: no value read repeats. No distinct count over a whole column is taken and
no column's values leave the engine. A column holding more non-null values than the sample size is
counted on the rows read, and the measure says so (``more``). A null never counts toward the
overlap, toward a column being a key, or toward the sample size.

The measure decides the pair's cardinality (:meth:`Measure.cardinality`): many-to-one when the
target is distinct, one-to-one when both are, many-to-many when neither is. A semantic pair whose
source alone is distinct is turned round, so it starts at the referring column; a foreign key is
declared and keeps its direction. Its score is given by the measure
(:func:`provisa.discovery.context.measured_score`); the model's own confidence is kept beside it.

A foreign key of several columns is one pair, measured by its columns together: a value of a side
is one row's values of all its columns, in order, and a row where any is null holds none (REQ-413).

A table that requires a parameter is never read (REQ-1986): the pair is measured on what its other
column gives, and says which side was not read. A column the person cannot read is not measured
either, and the pair says so. Such a pair's score is the model's: no values were compared.

A pair starts selected only when its measure passes (:attr:`Measure.passed`): the target is a key
and holds the run's share of the source's values. One that fails, or whose values were not
compared, does not, however strong its other scores.

A whole-number column's sample is also read as a serial key (REQ-413, amended 2026-11-30): its
values read are unique and the column's non-null values fill at least :data:`SERIAL_DENSITY` of the
range from its least to its greatest (counted in the engine; neither bound leaves it). Small
integers of any child are found among a serial parent's 1..N whether or not they refer to it, so
for a serial parent a high share found is not evidence of the pair. Two
statistics tell such pairs apart: how many of the child's distinct values read lie beyond the
parent's greatest, and how many distinct values the child's rows read hold (a key's spread, or a
few codes repeated).
"""

# Requirements: REQ-413, REQ-1986

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal, Protocol

from provisa.discovery.columns import WHOLE, TableFacts
from provisa.discovery.context import (
    Scoring,
    likely_coincidence,
    measured_score,
    own_surrogate_key,
)
from provisa.discovery.gather import TableUnreadable

if TYPE_CHECKING:
    from provisa.discovery.direction import ColumnRef, Edge, Proposal

#: The sample size's default (REQ-413, amended 2026-11-18): it only prefills the discover dialog,
#: where a run's own is set: the most non-null values read of one column for a pair's measure.
DISTINCT_BOUND = 10_000

#: Why a column was not measured: its table requires a parameter and is never read
#: (REQ-1986); or the person who started the run cannot read it.
NOT_READ = "not_read"
NOT_READABLE = "not_readable"
#: The pair's query could not be read (a table of it refused or failed the read): the reason is
#: on the measure (:attr:`Measure.unreadable`).
UNREADABLE = "unreadable"
#: The run was stopped before the pair was measured (REQ-413, amended 2026-12-23).
STOPPED = "stopped"
Unmeasured = Literal["not_read", "not_readable", "unreadable", "stopped"]

#: The least share of the range from a whole-number column's least value to its greatest that its
#: non-null values fill for it to be read as a serial key (REQ-413, amended 2026-11-30): dense
#: enough that a few deleted rows do not hide an auto-incrementing id.
SERIAL_DENSITY = 0.9

Cardinality = Literal["many-to-one", "one-to-one", "many-to-many", "one-to-many"]


@dataclass(frozen=True)
class Values:
    """A column's distinct non-null values as read: at most the run's sample size, most repeated
    first. ``more``: the column holds more distinct values than were read. ``distinct``: no value
    occurs twice in the whole column."""

    read: tuple[Any, ...]
    more: bool
    distinct: bool

    @property
    def keys(self) -> frozenset[Any]:
        return frozenset(comparable_value(v) for v in self.read)


def comparable_value(value: Any) -> Any:
    """``value`` as two columns' values are compared: a uuid as its text, an integral decimal as
    the integer it is, so the same value read from two sources compares equal."""
    from decimal import Decimal
    from uuid import UUID

    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal) and value == value.to_integral_value():
        return int(value)
    return value


@dataclass(frozen=True)
class Column:
    """A column as the run's role reads it: its quoted relation and its quoted column name."""

    relation: str
    name: str


class Reader(Protocol):
    """How a run reaches columns for the measure."""

    def column(self, table: TableFacts, column: str) -> Column | Unmeasured:
        """The column as the run's role reads it, or why it is not measured."""
        ...

    async def rows(self, tables: Sequence[TableFacts], sql: str) -> list[tuple]:
        """The rows of one read of ``tables`` through the governed pipeline as the run's role."""
        ...


#: One side of a pair as it is read: its column, or a key's columns in order, all of one relation.
Key = tuple[Column, ...]


def _values(key: Key) -> tuple[str, ...]:
    """What a side's values are read as: ``v``, or ``v1``, ``v2`` ... for a key of several columns."""
    return ("v",) if len(key) == 1 else tuple(f"v{i}" for i in range(1, len(key) + 1))


def _projected(key: Key) -> str:
    """The side's values as the run's role reads them (:func:`_values`). A column is only
    projected, never named in a WHERE: a masked column is read under its mask, and the mask is
    what is compared (REQ-413); a filter on the column itself is refused (V005)."""
    named = ", ".join(f"{c.name} AS {v}" for c, v in zip(key, _values(key), strict=True))
    return f"SELECT {named} FROM {key[0].relation}"


def _sample(key: Key, bound: int) -> str:
    """Up to ``bound`` of the side's non-null values, as rows read: a limit the engine stops at."""
    values = _values(key)
    held = " AND ".join(f"{v} IS NOT NULL" for v in values)
    return f"SELECT {', '.join(values)} FROM ({_projected(key)}) AS r WHERE {held} LIMIT {bound}"


def _distinct(alias: str, key: Key, joined: str, named: str) -> str:
    """How many distinct values of ``alias`` (a side's sample) the rows of ``alias`` and what
    ``joined`` joins to it hold; ``named``: what a key's distinct values are counted under."""
    values = [f"{alias}.{v}" if joined else v for v in _values(key)]
    if len(values) == 1:
        return f"(SELECT COUNT(DISTINCT {values[0]}) FROM {alias}{joined})"
    return (
        f"(SELECT COUNT(*) FROM (SELECT DISTINCT {', '.join(values)} FROM {alias}{joined}) "
        f"AS {named})"
    )


def _counted(alias: str, column: Key, bound: int, whole: bool) -> list[str]:
    """The rows read of ``alias`` (a column's sample), its distinct values among them, and the
    rows found up to one past ``bound`` (more than ``bound``: the column holds more). A
    whole-number column (``whole``) also gives its non-null values and the width of the range
    from its least to its greatest, over the column (REQ-413, amended 2026-11-30): counts only,
    neither bound leaves the engine."""
    out = [
        f"(SELECT COUNT(*) FROM {alias})",
        _distinct(alias, column, "", f"{alias}_distinct"),
        f"(SELECT COUNT(*) FROM ({_sample(column, bound + 1)}) AS {alias}_more)",
    ]
    if whole:
        out += [
            f"(SELECT COUNT(v) FROM ({_projected(column)}) AS {alias}_all)",
            f"(SELECT MAX(v) - MIN(v) + 1 FROM ({_projected(column)}) AS {alias}_span)",
        ]
    return out


def _matched(alias: str, other: Key) -> str:
    """How many distinct values of ``alias`` (a side's sample) find a match in ``other``: a key's
    row matches one row of the other on every column."""
    on = " AND ".join(f"{alias}.{v} = {alias}_in.{v}" for v in _values(other))
    joined = f" JOIN ({_projected(other)}) AS {alias}_in ON {on}"
    return _distinct(alias, other, joined, f"{alias}_matched")


def _beyond(alias: str, other: Key) -> str:
    """How many distinct values of ``alias`` (a whole-number column's sample) are greater than
    ``other``'s greatest value (REQ-413, amended 2026-11-30)."""
    return (
        f"(SELECT COUNT(DISTINCT {alias}.v) FROM {alias} "
        f"WHERE {alias}.v > (SELECT MAX(v) FROM ({_projected(other)}) AS {alias}_max))"
    )


def join_count_sql(
    source: Key | None, target: Key | None, bound: int, *, whole: tuple[bool, bool]
) -> str:
    """The one query that measures a pair in the engine. Per side read (None: not measured), in
    order source then target: its rows read, its distinct values read, its rows up to
    ``bound + 1``, and for a whole-number side (``whole``: source's, target's) its non-null
    values and its range's width; then, both read, the source's distinct values read found in
    the target and the target's found in the source, and, both whole numbers, the source's
    distinct values read beyond the target's greatest and the target's beyond the source's. A
    side of several columns (never ``whole``) is counted by its columns together."""
    sides = [(a, c, w) for a, c, w in (("s", source, whole[0]), ("t", target, whole[1])) if c]
    assert sides, "a pair with neither column read is not queried"
    ctes = ", ".join(f"{a} AS ({_sample(c, bound)})" for a, c, _ in sides)
    out = [item for a, c, w in sides for item in _counted(a, c, bound, w)]
    if source is not None and target is not None:
        out += [_matched("s", target), _matched("t", source)]
        if all(whole):
            out += [_beyond("s", target), _beyond("t", source)]
    return f"WITH {ctes} SELECT {', '.join(out)}"


def governed_reader(state: Any, role: str) -> Reader:
    """The reader of a run's measure: each pair's query through the governed pipeline as ``role``,
    the role of the person who started the run. A table that requires a parameter is never read
    (REQ-1986); a table or column ``role`` cannot read is not measured. Either is said on the
    pair."""
    from provisa.discovery import gather

    class _Reader:
        def column(self, table: TableFacts, column: str) -> Column | Unmeasured:
            if table.reduced:
                return NOT_READ
            published = gather._published_as(state, role, table.table_id)
            if published is None or column not in published[1]:
                return NOT_READABLE
            relation, exposed = published
            return Column(relation, gather._quote(exposed[column]))

        async def rows(self, tables: Sequence[TableFacts], sql: str) -> list[tuple]:
            names = ", ".join(dict.fromkeys(t.table_name for t in tables))
            return await gather._reading(names, gather._measured_as(sql, role))

    return _Reader()


@dataclass(frozen=True)
class Side:
    """One column of a measured pair: how many distinct values were read (``more``: it holds
    more), whether its values are distinct, why it was not measured (None: it was), how many
    non-null rows were read, and whether it is a serial key (REQ-413, amended 2026-11-30: a whole
    number, distinct, filling :data:`SERIAL_DENSITY` of its range; None: not measured)."""

    values: int | None
    more: bool
    distinct: bool | None
    unmeasured: Unmeasured | None
    rows: int | None
    serial: bool | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "values": self.values,
            "more": self.more,
            "distinct": self.distinct,
            "unmeasured": self.unmeasured,
            "rows": self.rows,
            "serial": self.serial,
        }


def _unmeasured(why: Unmeasured) -> Side:
    return Side(None, False, None, why, None, None)


def _read(counts: Sequence[Any], bound: int, whole: bool) -> Side:
    """A side read, from its rows read, distinct values read and rows up to ``bound + 1``, and for
    a whole-number column its non-null values and its range's width (:func:`_counted`)."""
    rows, distinct, upto = (int(c) for c in counts[:3])
    unique = rows == distinct
    serial = False
    if whole:
        filled, span = counts[3], counts[4]
        serial = unique and bool(span) and int(filled) / int(span) >= SERIAL_DENSITY
    return Side(distinct, upto > bound, unique, None, rows, serial)


def _width(whole: bool) -> int:
    """How many of the query's columns one side read takes (:func:`_counted`)."""
    return 5 if whole else 3


@dataclass(frozen=True)
class Measure:
    """A proposed pair measured on its data. ``source_in_target``: how many of the source's
    distinct values read occur in the target; ``target_in_source`` the reverse. Both None when a
    side was not measured. ``unreadable``: why the pair's query could not be read (None: it was
    read)."""

    source: Side
    target: Side
    source_in_target: int | None
    target_in_source: int | None
    bound: int
    #: The run's measured-score settings (REQ-413, amended 2026-11-18).
    scoring: Scoring
    unreadable: str | None = None
    #: Both columns are their own tables' surrogate keys by name and type
    #: (:func:`provisa.discovery.context.own_surrogate_key`, REQ-413 amended 2026-11-28).
    surrogate_keys: bool = False
    #: How many of the source's distinct values read are greater than the target's greatest
    #: value, and the reverse (REQ-413, amended 2026-11-30); None unless both columns are whole
    #: numbers and both were read.
    source_beyond_target: int | None = None
    target_beyond_source: int | None = None

    def likely_coincidence(self, named: bool) -> bool:
        """Whether the pair's values likely only coincide
        (:func:`provisa.discovery.context.likely_coincidence`); ``named``: the model named it."""
        return likely_coincidence(
            self.surrogate_keys, self.source.distinct, self.target.distinct, named
        )

    @property
    def compared(self) -> bool:
        """Whether values of both columns were compared: both read, the source holding some."""
        return self.source_in_target is not None and bool(self.source.values)

    @property
    def contained(self) -> float | None:
        """The share of the source's distinct values read that occur in the target."""
        if not self.compared:
            return None
        assert self.source.values is not None and self.source_in_target is not None
        return self.source_in_target / self.source.values

    @property
    def back(self) -> float | None:
        """The share of the target's distinct values read that occur in the source."""
        if self.target_in_source is None or not self.target.values:
            return None
        return self.target_in_source / self.target.values

    @property
    def passed(self) -> bool | None:
        """Whether the data bears the pair out, so it may start selected (REQ-413, amended
        2026-12-23): the target's values are distinct and hold at least the run's share
        (``contained_at``) of the source's. None: no values were compared, so it is not checked."""
        contained = self.contained
        if contained is None:
            return None
        return bool(self.target.distinct) and contained >= self.scoring.contained_at

    def cardinality(self) -> Cardinality | None:
        """Many-to-one when the target is distinct, one-to-one when both are, many-to-many when
        neither is, one-to-many when the source alone is. None: the target was not measured, or
        it repeats and the source was not measured, so the data does not say. A side that holds
        no value says nothing either: an empty column is no key."""
        target = self.target.distinct if self.target.values else None
        source = self.source.distinct if self.source.values else None
        if target is None:
            return None
        if target:
            return "one-to-one" if source else "many-to-one"
        if source is None:
            return None
        return "one-to-many" if source else "many-to-many"

    def score(self) -> float | None:
        """The pair's score by the measure (:func:`provisa.discovery.context.measured_score`);
        None when no values were compared and the measure gives none."""
        contained = self.contained
        if contained is None:
            return None
        assert self.target.distinct is not None
        return measured_score(contained, self.back or 0.0, self.target.distinct, self.scoring)

    def turned(self) -> Measure:
        """The measure of the same pair read the other way round."""
        return Measure(
            self.target,
            self.source,
            self.target_in_source,
            self.source_in_target,
            self.bound,
            self.scoring,
            self.unreadable,
            self.surrogate_keys,
            self.target_beyond_source,
            self.source_beyond_target,
        )

    def statistics(self) -> dict[str, Any]:
        """The measured overlap as Jev is shown it for a band pair (REQ-1789, amended 2026-11-30):
        the share of the child's (source's) distinct values read found among the parent's
        (target's), the distinct values read on each side (``more``: the column holds more),
        whether the parent's values read are unique, and whether the parent is a serial key. Two
        statistics tell a serial parent's coincidental match from a reference (REQ-413, amended
        2026-11-30): the child's distinct values read beyond the parent's greatest, and the share
        of the child's rows read that are distinct values (a key's spread near 1, a few codes near
        0). A side not measured says why; no value is shown."""
        rows = self.source.rows
        return {
            "child_in_parent": self.contained,
            "child_distinct": self.source.values,
            "child_more": self.source.more,
            "child_distinct_share": (
                None if not rows or self.source.values is None else self.source.values / rows
            ),
            "child_beyond_parent_max": self.source_beyond_target,
            "parent_distinct": self.target.values,
            "parent_more": self.target.more,
            "parent_unique": self.target.distinct,
            "parent_serial": self.target.serial,
            "child_unmeasured": self.source.unmeasured,
            "parent_unmeasured": self.target.unmeasured,
            "unreadable": self.unreadable,
        }

    def as_dict(self) -> dict[str, Any]:
        return {
            "bound": self.bound,
            "source": self.source.as_dict(),
            "target": self.target.as_dict(),
            "source_in_target": self.source_in_target,
            "target_in_source": self.target_in_source,
            "unreadable": self.unreadable,
            "surrogate_keys": self.surrogate_keys,
            "source_beyond_target": self.source_beyond_target,
            "target_beyond_source": self.target_beyond_source,
            "score": self.score(),
            "passed": self.passed,
        }


def _whole(table: TableFacts, column: str) -> bool:
    """Whether ``column`` of ``table`` is a whole number (REQ-413, amended 2026-11-30): only such a
    column is read as a serial key. A key of several columns is none."""
    return any(c.name == column and WHOLE in c.groups for c in table.columns)


class Measurer:
    """Measures a run's proposed pairs, one engine query per pair. ``decided`` holds
    the pairs already registered (a junction's legs among them) or decided by a reviewer, in the
    direction stored: REQ-413 (amended 2026-11-16) never proposes one again, so none is measured
    as a new pair and each is left out for what it already is."""

    def __init__(
        self,
        reader: Reader,
        tables: dict[int, TableFacts],
        *,
        decided: Collection[Edge],
        bound: int,
        scoring: Scoring,
    ) -> None:
        self._reader = reader
        #: The run's sample size: the most non-null values read of each column.
        self._bound = bound
        #: The run's measured-score settings.
        self._scoring = scoring
        self._decided = decided
        self._tables = tables
        self._pairs: dict[tuple[ColumnRef, ColumnRef], Measure] = {}

    def _side(self, table: TableFacts, columns: Sequence[str]) -> Key | Unmeasured:
        """An end's column, or a key's columns, as the run's role reads them; or why the end is
        not measured, which any column of it not read is."""
        key: list[Column] = []
        for name in columns:
            read = self._reader.column(table, name)
            if isinstance(read, str):
                return read
            key.append(read)
        return tuple(key)

    async def _count(
        self, source: ColumnRef, target: ColumnRef, key: Sequence[tuple[str, str]]
    ) -> Measure:
        """The pair measured by one query in the engine (:func:`join_count_sql`); ``key``: the
        column pairs of a key of several columns, measured together."""
        tables = (self._tables[source[0]], self._tables[target[0]])
        s = self._side(tables[0], [a for a, _ in key] or [source[1]])
        t = self._side(tables[1], [b for _, b in key] or [target[1]])
        if isinstance(s, str) and isinstance(t, str):
            return Measure(_unmeasured(s), _unmeasured(t), None, None, self._bound, self._scoring)
        whole = (_whole(tables[0], source[1]), _whole(tables[1], target[1]))
        sql = join_count_sql(
            None if isinstance(s, str) else s,
            None if isinstance(t, str) else t,
            self._bound,
            whole=whole,
        )
        read = [tables[i] for i, c in enumerate((s, t)) if not isinstance(c, str)]
        try:
            row = (await self._reader.rows(read, sql))[0]
        except TableUnreadable as exc:
            # REQ-413 (amended 2026-11-18): a pair whose tables cannot be read is left
            # unmeasured, saying why; the run goes on.
            side = _unmeasured(UNREADABLE)
            return Measure(side, side, None, None, self._bound, self._scoring, str(exc))
        if isinstance(s, str):
            read = _read(row, self._bound, whole[1])
            return Measure(_unmeasured(s), read, None, None, self._bound, self._scoring)
        if isinstance(t, str):
            read = _read(row, self._bound, whole[0])
            return Measure(read, _unmeasured(t), None, None, self._bound, self._scoring)
        at = _width(whole[0])
        matched = at + _width(whole[1])
        beyond = row[matched + 2 : matched + 4] if all(whole) else (None, None)
        return Measure(
            _read(row[:at], self._bound, whole[0]),
            _read(row[at:matched], self._bound, whole[1]),
            int(row[matched]),
            int(row[matched + 1]),
            self._bound,
            self._scoring,
            source_beyond_target=None if beyond[0] is None else int(beyond[0]),
            target_beyond_source=None if beyond[1] is None else int(beyond[1]),
        )

    def stopped(self, proposal: Proposal) -> Proposal:
        """``proposal`` not measured, the run having been stopped before it was."""
        side = _unmeasured(STOPPED)
        return replace(
            proposal, measure=Measure(side, side, None, None, self._bound, self._scoring)
        )

    async def pair(
        self, source: ColumnRef, target: ColumnRef, key: Sequence[tuple[str, str]] = ()
    ) -> Measure:
        """The measure of ``source`` -> ``target``; ``key``: a key of several columns' pairs."""
        if (target, source) in self._pairs:
            return self._pairs[(target, source)].turned()
        if (source, target) not in self._pairs:
            counted = await self._count(source, target, key)
            surrogate = own_surrogate_key(self._tables[source[0]], source[1]) and (
                own_surrogate_key(self._tables[target[0]], target[1])
            )
            self._pairs[(source, target)] = replace(counted, surrogate_keys=surrogate)
        return self._pairs[(source, target)]

    async def measured(self, proposal: Proposal) -> Proposal:
        """``proposal`` with its measure and the score it gives. A semantic pair whose source
        alone is distinct is turned round to start at the referring column. A pair already
        registered or decided is returned as proposed, unmeasured."""
        from provisa.discovery.direction import turned

        start, end = proposal.start, proposal.end
        if proposal.edge in self._decided or (*end, *start) in self._decided:
            return proposal
        measure = await self.pair(proposal.start, proposal.end, proposal.key)
        measured = replace(proposal, measure=measure, score=measure.score())
        if proposal.kind == "semantics" and measure.cardinality() == "one-to-many":
            return turned(measured)
        return measured

    async def all(self, proposals: Sequence[Proposal]) -> list[Proposal]:
        return [await self.measured(p) for p in proposals]
