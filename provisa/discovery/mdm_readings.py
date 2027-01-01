# Copyright (c) 2026 Kenneth Stott
# Canary: 0c6b1f92-7e43-4d58-9a1d-b35e80f7c264
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2371 (amended 2026-12-24, THE KEY'S ENCODING IS WORKED OUT FROM THE REAL KEYS; AN ENCODED KEY
MAY CARRY ITS LOCATION): how the key texts of a table that looks like an MDM's crosswalk read as the
keys of the registered tables that feed one entity. Nothing here reads a table: it is given rows
already read and the keys found to exist (:data:`Known`).

A **form** (:class:`Form`) is one way a text holds a key: a fixed text before it (a prefix, or the
location the text carries, as in ``ERP|vendors|``), a separator between the values of a key of
several columns and the order they are written in, and leading zeros. A cast is no form of its own:
a key is compared as its column's type, so ``01007`` is 1007 of a numeric column.

A **place** (:class:`Place`) is one location's rows: the values of the location columns they share
and the fixed text before the key. A form reads a place only when nearly all of its values become
keys that exist. The simplest form of a table is taken; where two tables, or two orders of one
key, read a place, both are kept (:attr:`Place.options`) and nothing here chooses.

Two layouts are read (:func:`by_system`, :func:`by_column`): one row per system's record, and one
row per real thing with a column of keys for each system. :func:`judged` then makes the three checks
of KEY OVERLAP ONLY MAKES A CANDIDATE."""

# Requirements: REQ-2371, REQ-2281

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import combinations, permutations

from provisa.entities.crosswalk import compared_text
from provisa.entities.weights import NEAR_BANDS, near_band, similarity

#: The share of a place's values that must become keys that exist ("nearly all").
NEARLY_ALL = 0.9
#: The fewest different values a place is judged on, and the fewest pairs of records compared:
#: one or two agreeing by chance say nothing.
LEAST = 3
#: The share of the compared pairs that must agree on a name or an identifier.
AGREEING = 0.7
#: The least share of a place's rows that hold different master ids: a system may hold one
#: customer twice, never most of them.
MASTERS_APART = 0.8
#: The most places a table is read as: a text cut into more is not a location.
MOST_PLACES = 50
#: The most columns whose values name a location (database, schema, table).
MOST_LOCATION_COLUMNS = 3
#: The most columns of a key read from one text, and the most points one text is cut at.
MOST_KEY_COLUMNS = 4
_MOST_CUTS = 16

#: The kinds of key column (``crosswalk.KINDS``) a text is read as.
READ_KINDS = ("integer", "number", "uuid", "text")
_SHAPES = {
    "integer": re.compile(r"-?[0-9]{1,19}"),
    "number": re.compile(r"-?[0-9]{1,30}(?:\.[0-9]+)?"),
    "uuid": re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"),
}
_RUN = re.compile(r"[^\w]+|_+")
_ZEROS = re.compile(r"^0+(.)")

Key = tuple[str, ...]
#: The keys found to exist, by table id, each value as it is compared (``compared_text``).
Known = Mapping[int, frozenset[Key]]
Row = Mapping[str, str | None]


@dataclass(frozen=True)
class KeyColumn:
    """A key column: its registered name, the name SQL serves it by and how it is compared."""

    registered: str
    served: str
    kind: str


@dataclass(frozen=True)
class Target:
    """A table that feeds the entity, by its id, its key columns and what it is called."""

    table_id: int
    label: str
    keys: tuple[KeyColumn, ...]

    @property
    def readable(self) -> bool:
        return 0 < len(self.keys) <= MOST_KEY_COLUMNS and all(
            k.kind in READ_KINDS for k in self.keys
        )


@dataclass(frozen=True)
class Form:
    """How a text holds a key. ``order``: for each key column, which of the parts holds it.
    ``zeros``: the leading zeros of a text part are dropped."""

    prefix: str = ""
    separator: str | None = None
    order: tuple[int, ...] = (0,)
    zeros: bool = False

    def parts(self, text: str) -> tuple[str, ...] | None:
        """The key's values as the text writes them, in the key's order; None where the text is
        not of this form."""
        if not text.startswith(self.prefix):
            return None
        rest = text[len(self.prefix) :]
        cut = [rest] if self.separator is None else rest.split(self.separator)
        if len(cut) != len(self.order) or not all(cut):
            return None
        return tuple(cut[i] for i in self.order)

    def key(self, text: str, target: Target) -> Key | None:
        """The key of ``target`` the text reads as, each value as it is compared."""
        parts = self.parts(text)
        if parts is None or len(parts) != len(target.keys):
            return None
        out: list[str] = []
        for part, column in zip(parts, target.keys, strict=True):
            if column.kind == "text":
                out.append(_ZEROS.sub(r"\1", part) if self.zeros else part)
                continue
            if _SHAPES[column.kind].fullmatch(part) is None:
                return None
            out.append(compared_text(column.kind, part))
        return tuple(out)


@dataclass(frozen=True)
class Option:
    """One reading of a place: the table, the form, and how many of the place's different values
    (``of``) are keys of it (``found``). ``agree`` and ``compared``: of the records it pairs with
    the other places', how many agree (:func:`judged`)."""

    table_id: int
    form: Form
    found: int
    of: int
    agree: int = 0
    compared: int = 0


@dataclass(frozen=True)
class Place:
    """One location's rows in a table: the column its key texts are in, the location columns'
    values they share, the text before the key, and every reading that fits. ``things``: for each
    different text, the master ids (or the row) it stands beside."""

    column: str
    where: tuple[tuple[str, str | None], ...]
    prefix: str
    options: tuple[Option, ...]
    rows: int
    things: Mapping[str, tuple[str, ...]] = field(repr=False, default_factory=dict)

    @property
    def example(self) -> str:
        return min(self.things)


@dataclass(frozen=True)
class Layout:
    """A table read as a crosswalk. ``by_column``: a column of keys for each system, one row per
    real thing; otherwise one row per system's record, tied by ``master``."""

    by_column: bool
    master: str
    places: tuple[Place, ...]


def cuts(text: str) -> list[int]:
    """Where a key may start in ``text``: at its start, after a character that is no letter or
    digit, and where a digit follows a letter."""
    out = [0]
    for i in range(1, len(text)):
        before, here = text[i - 1], text[i]
        if not before.isalnum() or (before.isalpha() and here.isdigit()):
            out.append(i)
            if len(out) == _MOST_CUTS:
                break
    return out


def readings(text: str, target: Target) -> Iterator[tuple[Form, Key]]:
    """Every form ``text`` could hold a key of ``target`` in, with the key it reads as."""
    n = len(target.keys)
    zeros = (False, True) if any(k.kind == "text" for k in target.keys) else (False,)
    for at in cuts(text):
        prefix, rest = text[:at], text[at:]
        separators: Iterable[str | None] = (None,) if n == 1 else sorted(set(_RUN.findall(rest)))
        for separator in separators:
            if separator is not None and len(rest.split(separator)) != n:
                continue
            for order in permutations(range(n)):
                plain: Key | None = None
                for drop in zeros:
                    form = Form(prefix, separator, order, drop)
                    key = form.key(text, target)
                    if key is None or (drop and key == plain):
                        continue
                    if not drop:
                        plain = key
                    yield form, key


class Readings:
    """The readings of each text that give a key that exists, worked out once a text."""

    def __init__(self, targets: Sequence[Target], known: Known) -> None:
        self.targets = {t.table_id: t for t in targets}
        self._known = known
        self._of: dict[str, tuple[tuple[int, Form], ...]] = {}

    def of(self, text: str) -> tuple[tuple[int, Form], ...]:
        if text not in self._of:
            self._of[text] = tuple(
                (t.table_id, form)
                for t in self.targets.values()
                for form, key in readings(text, t)
                if key in self._known[t.table_id]
            )
        return self._of[text]

    def options(self, texts: Iterable[str]) -> list[tuple[str, tuple[Option, ...]]]:
        """The fixed texts before the key that ``texts`` split by, the shortest first, each with
        every reading of its texts that fits."""
        different = sorted(set(texts))
        found = Counter(r for text in different for r in self.of(text))
        fits: dict[str, list[Option]] = {}
        held: dict[str, int] = {}
        for (table_id, form), n in found.items():
            if n < LEAST:
                continue
            if form.prefix not in held:
                held[form.prefix] = sum(1 for t in different if t.startswith(form.prefix))
            if n >= NEARLY_ALL * held[form.prefix]:
                fits.setdefault(form.prefix, []).append(
                    Option(table_id, form, n, held[form.prefix])
                )
        out: list[tuple[str, tuple[Option, ...]]] = []
        for prefix in sorted(fits, key=lambda p: (len(p), p)):
            if not any(prefix.startswith(taken) for taken, _ in out):
                out.append((prefix, _simplest(fits[prefix])))
        return out


def _simplest(options: list[Option]) -> tuple[Option, ...]:
    """The options with, for each table, only its simplest forms: leading zeros are dropped only
    where the text as it is written is no key."""
    plain = {o.table_id for o in options if not o.form.zeros}
    kept = [o for o in options if not o.form.zeros or o.table_id not in plain]
    return tuple(sorted(kept, key=lambda o: (o.table_id, o.form.separator or "", o.form.order)))


def _places(
    column: str,
    where: tuple[tuple[str, str | None], ...],
    held: Sequence[tuple[str, str]],
    read: Readings,
) -> list[Place]:
    """The places of the rows ``held`` (each its key text and the thing it stands beside)."""
    out: list[Place] = []
    for prefix, options in read.options(text for text, _ in held):
        things: dict[str, tuple[str, ...]] = {}
        rows = 0
        for text, thing in held:
            if text.startswith(prefix):
                things[text] = (*things.get(text, ()), thing)
                rows += 1
        out.append(Place(column, where, prefix, options, rows, things))
    return out


def by_system(
    rows: Sequence[Row],
    *,
    key: str,
    master: str,
    locations: Sequence[str],
    read: Readings,
) -> Layout | None:
    """``rows`` as one row per system's record: the fewest of the ``locations`` columns that let
    the most rows be read. None where no rows are."""
    best: tuple[int, list[Place]] = (0, [])
    for size in range(min(len(locations), MOST_LOCATION_COLUMNS) + 1):
        for chosen in combinations(locations, size):
            groups: dict[tuple[str | None, ...], list[tuple[str, str]]] = {}
            for row in rows:
                text, thing = row[key], row[master]
                if text and thing is not None:
                    groups.setdefault(tuple(row[c] for c in chosen), []).append((text, thing))
            if len(groups) > MOST_PLACES:
                continue
            places = [
                p
                for values, held in sorted(
                    groups.items(), key=lambda g: tuple(v or "" for v in g[0])
                )
                for p in _places(key, tuple(zip(chosen, values, strict=True)), held, read)
            ]
            covered = sum(p.rows for p in places)
            if covered > best[0] and len(places) <= MOST_PLACES:
                best = (covered, places)
    return Layout(False, master, tuple(best[1])) if best[1] else None


def by_column(
    rows: Sequence[Row], *, keys: Sequence[str], master: str, read: Readings
) -> Layout | None:
    """``rows`` as one row per real thing, each of the ``keys`` columns holding one system's
    keys. A row is itself what ties its keys."""
    places: list[Place] = []
    for column in keys:
        held = [(text, str(i)) for i, row in enumerate(rows) if (text := row[column])]
        places += _places(column, (), held, read)
    return Layout(True, master, tuple(places)) if places and len(places) <= MOST_PLACES else None


# -- the three checks ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Record:
    """What a record of a table is called, as the entity's own rules compare it: its normalized
    names, its normalized identifiers (each its kind and value), a name as it is written, and the
    domain that holds it."""

    names: frozenset[str] = frozenset()
    identifiers: frozenset[tuple[str, str]] = frozenset()
    shown: str = ""
    domain: str = ""


#: Each record read, by its table and key.
Records = Mapping[tuple[int, Key], Record]


def agree(a: Record, b: Record) -> bool | None:
    """Whether two records are one thing by the entity's rules: a shared identifier says so; two
    of one domain holding a kind and sharing no value of it are two things whatever they are called
    (REQ-2373); else a name of one is a name of the other, or near it where no identifier of one kind
    differs. None: neither can be compared."""
    if a.identifiers & b.identifiers:
        return True
    apart = {kind for kind, _ in a.identifiers} & {kind for kind, _ in b.identifiers}
    if apart and a.domain == b.domain:
        return False
    if not a.names or not b.names:
        return False if apart else None
    if apart:
        return bool(a.names & b.names)
    far = NEAR_BANDS[-1][0]
    return any(x == y or near_band(similarity(x, y))[0] != far for x in a.names for y in b.names)


@dataclass(frozen=True)
class Verdict:
    """What the three checks found: the layout with each option's agreement, the tables it ties
    together, the least share of a place's rows whose key appears once, the pairs compared and how
    many agree, and sample pairs as written."""

    layout: Layout
    tables: tuple[int, ...]
    once: float
    agreeing: int
    compared: int
    pairs: tuple[tuple[str, str, bool], ...]


#: How many pairs of records are shown, and the most compared between two places.
_SHOWN = 5
_PAIRS = 200


def _things(place: Place, option: Option, target: Target) -> dict[str, Key]:
    """The key ``option`` reads for each thing of ``place``."""
    out: dict[str, Key] = {}
    for text in sorted(place.things):
        key = option.form.key(text, target)
        if key is not None:
            for thing in place.things[text]:
                out.setdefault(thing, key)
    return out


_Pairs = list[tuple[Record, Record, bool]]
_At = tuple[int, int]


def _compared(
    a: tuple[Option, dict[str, Key]], b: tuple[Option, dict[str, Key]], records: Records
) -> _Pairs:
    """The records two readings pair, the first :data:`_PAIRS`, each with whether they agree."""
    out: _Pairs = []
    for thing in sorted(a[1].keys() & b[1].keys()):
        if a[0].table_id == b[0].table_id and a[1][thing] == b[1][thing]:
            continue  # one record, not a pair
        ours = records.get((a[0].table_id, a[1][thing]))
        theirs = records.get((b[0].table_id, b[1][thing]))
        same = None if ours is None or theirs is None else agree(ours, theirs)
        if ours is not None and theirs is not None and same is not None:
            out.append((ours, theirs, same))
            if len(out) == _PAIRS:
                break
    return out


def _standing(
    n: int, read: Sequence[Sequence[object]], tallies: Mapping[tuple[_At, _At], _Pairs]
) -> dict[int, int]:
    """The option each place stands for in the third check: the two whose records agree most,
    then for each other place the one that agrees most with those already standing."""

    def agreeing(pairs: _Pairs) -> int:
        return sum(same for *_, same in pairs)

    (i, a), (j, b) = max(tallies, key=lambda at: agreeing(tallies[at]))
    out = {i: a, j: b}
    for place in range(n):
        if place in out:
            continue

        def score(option: int) -> int:
            at = (place, option)
            return sum(
                agreeing(pairs)
                for (x, y), pairs in tallies.items()
                if (x == at and out.get(y[0]) == y[1]) or (y == at and out.get(x[0]) == x[1])
            )

        out[place] = max(range(len(read[place])), key=score)
    return out


def judged(layout: Layout, targets: Mapping[int, Target], records: Records) -> Verdict | None:
    """The three checks: the places' tables are at least two of those feeding the entity; each key
    appears about once and each place's things are about all different; and the records the rows
    pair agree. None where one fails, so nothing is suggested.

    A place read two ways is not decided here: the reading whose records agree most with the other
    places' stands for it in the third check, and is listed first."""
    places = layout.places
    once = min(len(p.things) / p.rows for p in places)
    if once < NEARLY_ALL:
        return None
    if any(
        len({t for held in p.things.values() for t in held}) < MASTERS_APART * p.rows
        for p in places
    ):
        return None
    read = [[(o, _things(p, o, targets[o.table_id])) for o in p.options] for p in places]
    tallies = {
        ((i, a), (j, b)): _compared(mine, theirs, records)
        for (i, ours), (j, others) in combinations(enumerate(read), 2)
        for a, mine in enumerate(ours)
        for b, theirs in enumerate(others)
    }
    if len(places) < 2 or len({o.table_id for p in places for o in p.options}) < 2:
        return None
    standing = _standing(len(places), read, tallies)
    scored: list[Place] = []
    for i, place in enumerate(places):
        options = []
        for a, (option, _) in enumerate(read[i]):
            # Against the other places as they stand.
            told = [
                pair
                for (x, y), pairs in tallies.items()
                for mine, other in ((x, y), (y, x))
                if mine == (i, a) and standing[other[0]] == other[1]
                for pair in pairs
            ]
            options.append(replace(option, agree=sum(p[2] for p in told), compared=len(told)))
        options.sort(key=lambda o: -o.agree)
        scored.append(replace(place, options=tuple(options)))
    found = [
        pair
        for ((i, a), (j, b)), pairs in tallies.items()
        if standing[i] == a and standing[j] == b
        for pair in pairs
    ]
    agreeing = sum(1 for *_, same in found if same)
    if len(found) < LEAST or agreeing < AGREEING * len(found):
        return None
    tables = tuple(sorted({read[i][a][0].table_id for i, a in standing.items()}))
    if len(tables) < 2:
        return None
    # Every pair that disagrees is worth a look before one that agrees.
    shown = sorted(((a.shown, b.shown, same) for a, b, same in found), key=lambda s: s[2])
    return Verdict(
        replace(layout, places=tuple(scored)),
        tables,
        once,
        agreeing,
        len(found),
        tuple(shown[:_SHOWN]),
    )
