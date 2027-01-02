# Copyright (c) 2026 Kenneth Stott
# Canary: 720b3acc-7df7-48a1-8ab8-fa5117e96f13
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``search_text``: prose found by meaning and by keyword, read as the caller (REQ-2282, REQ-427).

Each ``natural_language`` column the caller may read is searched two ways:

* by meaning: the question's vector against the column's companion embeddings
  (:mod:`provisa.vector.text_embedding`), nearest row keys first, ranked by the store
  (:func:`_ranked`): no vector is read into Provisa. A long text is embedded in chunks (REQ-427):
  a row ranks by its best chunk, and its snippet is of that chunk;
* by keyword: a governed read of the rows whose text holds the question's words, less the
  words common in any UI language (:func:`words`), each in every form the dictionary gives it
  (:func:`provisa.core.inflection.word_forms`: deliveries finds delivery, paid finds paying). A
  row scores by the whole words it holds that are one of those forms. A word no dictionary lists
  (a name, a code, a word of another language) is looked for, and scored, as typed; where it is
  close to a name the reader may see (:func:`corrections`: an entity's name or alias, a glossary
  term), that name is looked for as well, as the same word, and the answer says so.

The rows either way finds are read as the caller through the governed pipeline, by their keys, so
a row the caller's row rules hide drops out, and the snippet is the text as the caller reads it.

The companion stands in the store and the caller's rules are applied where its table is read, so
neither can filter for the other in one statement. The nearest rows the caller reads are found all
the same (:func:`_by_meaning`): where the nearest rows hold too few of them, a caller who reads few
rows has exactly those ranked, and any other has the next nearest tried until there are enough or
every row was tried. A vector index ranks first and filters after, so its answer may hold fewer
rows than were asked for: only the first ranking may be read from one, and nothing is concluded
from how many rows it gave. The later ones are exact.

The columns are searched at once, by source (:mod:`provisa.vector.by_source`): each source's hits
are ready as soon as it has finished (:func:`stream`), and :func:`search` is their one ranked answer
within the operator's time limit. A column whose database fails or has not answered in time is listed
as not searched with the reason in fixed words, its error in the server's log; the search fails only
when no column was searched. A column whose embeddings table does not stand yet is listed the same
way, as not ready, and fails no search (:class:`NotReady`). A column whose read is refused under
the caller's rights is left out of the answer and never named.

A column the caller reads masked is not ranked by meaning (its vectors are of the real text); a
faked one is searched by keyword over the fake values it reads; one read masked takes no condition,
so it is listed as not searched, as is a table with no key to read rows back by.

The entity mentions of a hit are the rows of its domain's link table recorded for that text, read
as the caller: a caller who cannot read the link table sees none.
"""

# Requirements: REQ-427, REQ-2282

from __future__ import annotations

import asyncio
import functools
import heapq
import logging
import math
import unicodedata
from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Coroutine,
    Iterable,
    Mapping,
    Sequence,
)
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from sqlglot import exp

from provisa.compiler.complexity import ComplexityLimitExceeded
from provisa.core import request_deadline
from provisa.core.inflection import word_forms
from provisa.entities.weights import CORRECTION_SIMILARITY, similarity
from provisa.entities.sql_tree import (
    and_all,
    case,
    cast,
    eq,
    func,
    gt,
    in_values,
    like,
    lit,
    num,
    or_all,
    paren,
    row_number,
    select,
)
from provisa.vector.common_words import COMMON_WORDS
from provisa.vector.by_source import Piece, SourceAnswer, as_sources_finish
from provisa.vector.chunks import Span, chunks
from provisa.vector.similarity import distance_to
from provisa.vector.text_embedding import Companion, Store, key_values, row_key

log = logging.getLogger(__name__)

#: How a hit's score weighs meaning and keyword where both are searched.
MEANING_WEIGHT = 0.7
KEYWORD_WEIGHT = 0.3
#: Candidates per column, each way, for every hit asked for.
CANDIDATES_PER_HIT = 5
#: The share of its request's remaining time a search leaves for what follows it: ranking,
#: governing and sending what was found.
ANSWER_SHARE = 0.1
#: Row keys one read as the caller, or one ranking of the rows a caller reads, names.
KEYS_PER_READ = 1_000
#: The pages of KEYS_PER_READ rows a caller may read and still have exactly its own rows ranked.
OWN_ROWS_PAGES = 5
#: How many times as many rows each further ranking asks for as the one before.
WIDER = 10
#: The distance of a vector that has none (a zero vector): farther than any other, which is 1 off
#: at right angles and 2 at most.
NO_DISTANCE = 2
#: The characters a snippet holds.
SNIPPET_CHARS = 240
#: The shortest word a keyword search looks for.
MIN_WORD = 3

#: Why a column whose read did not answer is listed as not searched. Fixed words: a database's own
#: message may name what the caller does not read, and goes to the server's log.
FAILED = "its database answered with an error"
TOO_SLOW = "its database did not answer within the search's time limit"
#: Why a column whose embeddings table does not stand yet is listed as not searched.
NOT_READY = "its text is not ready to search yet: its embeddings have not been set up"

#: Raises the refusal a read would get under the caller's rights, and reads nothing.
AdmitRead = Callable[[str], Awaitable[None]]
#: Runs a statement as the caller through the governed pipeline, which reads it where a client's
#: statement enters (REQ-913: the client statement); the statements built here are trees, written
#: as PostgreSQL text only for that call (:func:`_as_caller`).
ReadAsCaller = Callable[[str], Awaitable[Sequence[Sequence[Any]]]]
ReadState = Literal["plain", "faked"]
#: A word of the question as it is searched: the word as typed, or the word and the names it was
#: corrected to (:func:`corrections`), which count as one word: a row holding any of them holds it.
Term = str | tuple[str, ...]
#: Each corrected word of a question, as typed, with the names it is searched for as well.
Corrected = Mapping[str, Sequence[str]]


@dataclass(frozen=True)
class LinkRef:
    """A domain's link table as the caller reads it: its table and the caller's columns a mention
    is read from (REQ-913: nodes, not text)."""

    ref: exp.Table
    source_table: exp.Column
    source_column: exp.Column
    raw_value: exp.Column
    entity: exp.Column
    hub_key: exp.Column
    norm_value: exp.Column
    score: exp.Column


@dataclass(frozen=True)
class SearchColumn:
    """One ``natural_language`` column the caller reads: its companion, the names it is shown by
    (domain, table, column), the caller's table, column and key columns as nodes (REQ-913), how
    the caller reads the text, its table's source (None for a library sections table: the library
    is one source), and the domain's link table where the caller reads it."""

    companion: Companion
    domain: str
    table: str
    column: str
    table_ref: exp.Table
    column_sql: exp.Column
    key_sql: tuple[exp.Column, ...]
    state: ReadState
    source: str | None
    link: LinkRef | None = None


@dataclass(frozen=True)
class NotSearched:
    domain: str
    table: str
    column: str
    reason: str

    def as_dict(self) -> dict[str, str]:
        return {
            "domain": self.domain,
            "table": self.table,
            "column": self.column,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class SourceFound:
    """What one source answered: its best hits in order, each with the exact ``_score`` it is
    ranked by, and its columns not searched. ``refused``: every read of it was refused under the
    caller's rights, so it is not to be named."""

    source: str | None
    hits: list[dict]
    not_searched: list[NotSearched]
    refused: bool = False


class NotReady(RuntimeError):
    """The embeddings table of a column does not stand yet: it is declared in the background once
    the column is tagged."""


class SearchFailed(RuntimeError):
    """No column was searched: every database failed or was too slow."""


@dataclass(frozen=True)
class _Near:
    """A row as the store ranks it: how similar its best chunk is to the question, where in its
    text that chunk is, and the hash of that text."""

    similarity: float
    chunk: Span
    text_hash: str


@dataclass(frozen=True)
class _Question:
    """What is searched for: its words, its vector and the model that made it, the hits asked
    for, and the candidates each column is searched for, each way."""

    terms: list[Term]
    vector: Sequence[float]
    model_id: str
    k: int
    limit: int


def _word_spans(text: str) -> list[tuple[int, str]]:
    """Each run of letters, marks, digits and underscores of ``text`` with where it starts: a word
    is not cut at a combining mark (a Devanagari vowel sign, for one)."""
    out: list[tuple[int, str]] = []
    start = None
    for at, ch in enumerate(text):
        if ch == "_" or unicodedata.category(ch)[0] in "LMN":
            if start is None:
                start = at
        elif start is not None:
            out.append((start, text[start:at]))
            start = None
    if start is not None:
        out.append((start, text[start:]))
    return out


def _tokens(text: str) -> list[str]:
    """The words of ``text`` (:func:`_word_spans`)."""
    return [w for _, w in _word_spans(text)]


def words(question: str) -> list[str]:  # REQ-2282
    """The question's words a keyword search looks for: lowercased, distinct, in order, without
    the common words of any UI language (:data:`provisa.vector.common_words.COMMON_WORDS`). A
    question made only of common words is searched by them."""
    found: list[str] = []
    for w in _tokens(question.lower()):
        if len(w) >= MIN_WORD and w not in found:
            found.append(w)
    plain = [w for w in found if w not in COMMON_WORDS]
    # REQ-2282: a search made only of common words still searches by them.
    return plain if plain else found


class KnownNames(Protocol):
    """The words of the names Provisa holds that one reader may see (REQ-2282 KEYWORD SEARCH):
    entities' names and aliases and glossary terms."""

    def of_length(self, length: int) -> Iterable[str]:
        """The words of ``length`` letters."""
        ...

    def sees(self, word: str) -> bool:
        """Whether ``word`` is one of them."""
        ...


def _near(word: str, names: KnownNames) -> tuple[str, ...]:
    """The words of ``names`` most like ``word``, at least CORRECTION_SIMILARITY alike. Two words
    that alike differ in length by no more than their distance, so only those lengths are read."""
    least = math.ceil(len(word) * CORRECTION_SIMILARITY)
    most = math.floor(len(word) / CORRECTION_SIMILARITY)
    best, found = CORRECTION_SIMILARITY, []
    for length in range(least, most + 1):
        for name in names.of_length(length):
            alike = similarity(word, name)
            if alike > best:
                best, found = alike, [name]
            elif alike == best:
                found.append(name)
    return tuple(sorted(found))


def corrections(question: str, names: KnownNames) -> dict[str, tuple[str, ...]]:  # REQ-2282
    """Each word of ``question``'s keyword search (:func:`words`) that is close to a name the
    reader may see, with the names it is closest to: only a word no dictionary lists and no name
    is spelled as (an ordinary word is never corrected), and only to a name of ``names``."""
    out: dict[str, tuple[str, ...]] = {}
    for word in words(question):
        if _forms(word)[1] or names.sees(word):
            continue
        found = _near(word, names)
        if found:
            out[word] = found
    return out


def asked_terms(question: str, corrected: Corrected) -> list[Term]:  # REQ-2282
    """``question``'s words (:func:`words`), each corrected one with the names it was corrected
    to."""
    return [(w, *corrected[w]) if w in corrected else w for w in words(question)]


def _spellings(term: Term) -> tuple[str, ...]:
    return (term,) if isinstance(term, str) else term


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


@functools.lru_cache(maxsize=4096)
def _forms(term: str) -> tuple[tuple[str, ...], bool]:  # REQ-2282
    """``term``'s dictionary forms and True; ``term`` alone and False for a word no dictionary
    lists."""
    forms = word_forms(term)
    if forms:
        return forms, True
    # REQ-2282: a word the dictionary does not know (a name, a code, a word of another language)
    # is searched as typed.
    return (term,), False


def _own_patterns(forms: Sequence[str]) -> list[str]:
    """``forms`` less a form that holds another of them (refund's pattern finds refunds and
    refunded)."""
    every = list(dict.fromkeys(forms))
    return [f for f in every if not any(o != f and o in f for o in every)]


def _term_forms(term: Term) -> list[str]:
    """Every form of each spelling of ``term``."""
    return [f for s in _spellings(term) for f in _forms(s)[0]]


def _patterns(terms: Sequence[Term]) -> list[str]:  # REQ-2282
    """What the keyword read looks for: every form of each of ``terms``, less a form that holds
    another (:func:`_own_patterns`)."""
    return _own_patterns([f for t in terms for f in _term_forms(t)])


def _spelling_at(low: str, spans: Sequence[tuple[int, str]], spelling: str) -> int | None:
    """Where lower-cased text ``low`` (its words ``spans``) first holds ``spelling``: a whole word
    that is one of its dictionary forms, or for a word no dictionary lists the word as typed
    anywhere (a name inside a longer one, a word of a script written without spaces)."""
    forms, known = _forms(spelling)
    if known:
        return next((at for at, w in spans if w in forms), None)
    at = low.find(spelling)
    return at if at >= 0 else None


def _first_at(low: str, spans: Sequence[tuple[int, str]], term: Term) -> int | None:
    """Where ``low`` first holds any spelling of ``term`` (:func:`_spelling_at`)."""
    found = [at for s in _spellings(term) if (at := _spelling_at(low, spans, s)) is not None]
    return min(found, default=None)


def _found_at(text: str, terms: Sequence[Term]) -> list[int]:
    """Where ``text`` first holds each of ``terms`` it holds (:func:`_first_at`)."""
    low = text.lower()
    spans = _word_spans(low)
    return [at for t in terms if (at := _first_at(low, spans, t)) is not None]


def keyword_score(text: str, terms: Sequence[Term]) -> float:
    """The share of ``terms`` ``text`` holds, each in any of its dictionary forms."""
    if not terms:
        return 0.0
    return len(_found_at(text, terms)) / len(terms)


def snippet(text: str, terms: Sequence[Term], chunk: Span | None = None) -> str:  # REQ-427
    """Up to SNIPPET_CHARS of ``text``, or of its ``chunk``, around the first of ``terms`` it
    holds."""
    within = Span(0, len(text)) if chunk is None else chunk
    start, stop = within
    if stop - start > SNIPPET_CHARS:
        at = start + min(_found_at(text[start:stop], terms), default=0)
        start = max(start, min(at - SNIPPET_CHARS // 4, stop - SNIPPET_CHARS))
        stop = start + SNIPPET_CHARS
    return ("…" if start > 0 else "") + text[start:stop] + ("…" if stop < len(text) else "")


def _hash_of(col: SearchColumn, text: str) -> str:
    """The hash ``col``'s companion holds ``text`` by: a library section's is its fingerprint,
    which leaves out how its whitespace is laid out."""
    if col.source is None:
        from provisa.reference_library.citations import text_hash

        return text_hash(text)
    from provisa.entities.text.scanner import content_key

    return content_key(text)


def _quoted(col: SearchColumn, text: str, near: _Near | None) -> Span | None:
    """The chunk of ``text``, a row as the caller reads it, that its snippet is of: its best one.
    None, for the whole text, where it has none: a row found by keyword that is not embedded yet,
    or whose column is not ranked by meaning."""
    # REQ-427: the best chunk is of the text that was embedded. Where the caller reads another (a
    # mask, or a change since), which chunk it is would tell of words the caller does not read.
    if near is None or near.text_hash != _hash_of(col, text):
        return None
    # A section laid out anew has the same fingerprint and other chunks until it is cut again.
    return near.chunk if near.chunk in chunks(text) else None


def _as_caller(statement: exp.Expr) -> str:
    """``statement`` as the text :data:`ReadAsCaller` takes."""
    return statement.sql(dialect="postgres")


def _cast_text(node: exp.Expr) -> exp.Cast:
    return cast(node.copy(), "TEXT")


def _select(col: SearchColumn, where: exp.Expr | None) -> exp.Select:
    """``SELECT keys, column FROM table WHERE where``."""
    columns = [k.copy() for k in col.key_sql] + [col.column_sql.copy()]
    return select(columns, col.table_ref.copy(), where=where)


def _keys_condition(col: SearchColumn, keys: Sequence[str]) -> exp.Expr:
    """The rows of ``keys``: ``CAST(key AS TEXT) IN (...)``, or for a key of several columns
    ``(CAST(k1 AS TEXT) = v1 AND ...) OR ...``."""
    width = len(col.key_sql)
    if width == 1:
        return in_values(_cast_text(col.key_sql[0]), [lit(k) for k in keys])
    rows = [
        paren(
            and_all(
                [
                    eq(_cast_text(name), lit(value))
                    for name, value in zip(col.key_sql, key_values(key, width))
                ]
            )
        )
        for key in keys
    ]
    return or_all(rows)


def _holds(col: SearchColumn, patterns: Sequence[str]) -> exp.Expr:
    """``LOWER(column) LIKE '%p%' OR ...``: the text holds one of ``patterns``."""
    return or_all([like(func("lower", col.column_sql.copy()), "%" + p + "%") for p in patterns])


def _words_held(col: SearchColumn, terms: Sequence[Term]) -> exp.Expr:
    """How many of ``terms`` the text holds, each in any of its forms: ``CASE WHEN LOWER(column)
    LIKE '%form%' OR ... THEN 1 ELSE 0 END + ...``. A form is held anywhere in the text, so this
    may count a word :func:`keyword_score` does not (pay in payroll); it orders what is read,
    and :func:`keyword_score` scores it."""
    held = [case([(_holds(col, _own_patterns(_term_forms(t))), num(1))], num(0)) for t in terms]
    total: exp.Expr = held[0]
    for each in held[1:]:
        total = exp.Add(this=total, expression=each)
    return total


def _keyword_read(col: SearchColumn, terms: Sequence[Term], limit: int) -> exp.Select:
    """The ``limit`` rows whose text holds the most of ``terms``, in any of their forms: ``...
    WHERE (LOWER(column) LIKE '%form%' OR ...) ORDER BY <words held> DESC, keys LIMIT limit``
    (REQ-2282: the rows that match the most words first), one pattern to each form no other form
    is part of (:func:`_patterns`). Ties go by the row key, so the same rows answer every time.

    What it costs on a large table: a pattern that starts with ``%`` uses no index, so every row
    is read and each pattern tested on its text, as before; and since the best rows may be
    anywhere, every matching row is now counted and sorted for the top ``limit`` (a top-N sort
    that holds ``limit`` rows), where the read without an order stopped at the first ``limit``
    matches. So the read now always scans the whole table, whether its words are common or rare;
    before, a word most rows hold let it stop early, with whichever rows came first.
    tests/integration/test_search_text_on_stores.py measures it on each engine."""
    statement = _select(col, paren(_holds(col, _patterns(terms))))
    # Neither the count nor a row key is ever NULL: each engine's own order of NULLs is kept.
    statement = statement.order_by(
        exp.Ordered(this=_words_held(col, terms), desc=True),
        *(exp.Ordered(this=k.copy(), desc=False) for k in col.key_sql),
    )
    statement.set("limit", exp.Limit(expression=exp.Literal.number(limit)))
    return statement


def _keyed(col: SearchColumn, rows: Sequence[Sequence[Any]]) -> dict[str, str | None]:
    """The text of each of ``rows`` by its row key."""
    width = len(col.key_sql)
    return {row_key(list(r[:width])): None if r[width] is None else str(r[width]) for r in rows}


def _ranking(
    store: Store,
    companion: Companion,
    question: _Question,
    limit: int,
    *,
    exact: bool,
    keys: Sequence[str] | None,
) -> exp.Select:
    """``SELECT row_key, chunk_start, chunk_stop, text_hash, <distance to the question> AS distance
    FROM companion WHERE model = m ORDER BY distance LIMIT limit``: the nearest chunks, in the
    order a vector index serves. ``exact`` ranks rows, each by its nearest chunk, and is written so
    that no index serves it, rows equally far in key order; ``keys`` ranks only the rows of those
    keys. A row another model made is not comparable with the question and is left out until it is
    replaced."""
    distance: exp.Expr = distance_to(exp.column("vector"), question.vector, question.model_id)
    if exact:
        distance = exp.Coalesce(this=distance, expressions=[exp.Literal.number(NO_DISTANCE)])
    where: exp.Expr = eq(exp.column("model"), lit(question.model_id))
    if keys is not None:
        where = and_all([where, in_values(exp.column("row_key"), [lit(k) for k in keys])])
    place = ("row_key", "chunk_start", "chunk_stop", "text_hash")
    by_chunk = (
        exp.select(*(exp.column(n) for n in place), exp.alias_(distance, "distance"))
        .from_(store.table(companion.schema_name, companion.name))
        .where(where)
    )

    def ascending(*names: str) -> list[exp.Ordered]:
        return [exp.Ordered(this=exp.column(n), desc=False) for n in names]

    if not exact:
        return by_chunk.order_by(*ascending("distance")).limit(limit)
    columns = (*place, "distance")
    nearest = row_number([exp.column("row_key")], ascending("distance", "chunk_start"))
    placed = exp.select(*(exp.column(n) for n in columns), exp.alias_(nearest, "nth")).from_(
        by_chunk.subquery("by_chunk")
    )
    return (
        exp.select(*(exp.column(n) for n in columns))
        .from_(placed.subquery("by_row"))
        .where(eq(exp.column("nth"), num(1)))
        .order_by(*ascending("distance", "row_key"))
        .limit(limit)
    )


async def of_companion[T](store: Store, companion: Companion, rows: Awaitable[T]) -> T:
    """``rows``, a read of ``companion``. Raises :class:`NotReady` where the companion does not
    stand: asked only of a read that failed, so a search pays nothing for it."""
    try:
        return await rows
    except Exception as exc:
        request_deadline.check()
        if await store.exists(companion.schema_name, companion.name):
            raise
        raise NotReady(f"{companion.schema_name}.{companion.name} does not stand yet") from exc


async def _ranked(  # REQ-2282
    store: Store,
    companion: Companion,
    question: _Question,
    limit: int,
    *,
    exact: bool = True,
    keys: Sequence[str] | None = None,
) -> dict[str, _Near]:
    """The ``limit`` rows of ``companion`` nearest the question, nearest first, by row key, each
    with its best chunk: computed and ranked by the store. Not ``exact``, they are the rows of the
    ``limit`` nearest chunks, and may be fewer."""
    ranking = _ranking(store, companion, question, limit, exact=exact, keys=keys)
    rows = await of_companion(store, companion, store.read(ranking))
    found: dict[str, _Near] = {}
    for key, start, stop, text_hash, distance in rows:
        chunk = Span(int(start), int(stop))
        found.setdefault(str(key), _Near(_similarity(distance), chunk, str(text_hash)))
    return found


def _similarity(distance: float | None) -> float:
    """The cosine similarity ``distance`` is one minus; 0 for a vector that has no distance (a
    zero vector), which a store answers as NULL or NaN."""
    if distance is None or math.isnan(distance):
        return 0.0
    return 1.0 - float(distance)


async def _rows_of(
    col: SearchColumn, keys: Sequence[str], read: ReadAsCaller
) -> dict[str, str | None]:
    """The text of each row of ``keys`` the caller reads, by row key. A key is known not to be
    read only when a read asking for it answers nothing: a row limit of the caller's may cut an
    answer short, and the keys it left out are asked for again."""
    held: dict[str, str | None] = {}
    asked = list(keys)
    while asked:
        held.update(_keyed(col, await read(_as_caller(_select(col, _keys_condition(col, asked))))))
        left = [k for k in asked if k not in held]
        if len(left) == len(asked):
            break
        asked = left
    return held


def _after(names: Sequence[exp.Expr], values: Sequence[str]) -> exp.Expr:
    """The rows past the one whose key columns hold ``values``, as text: ``a > 1 OR (a = 1 AND
    b > 2)``."""
    past = gt(_cast_text(names[0]), lit(values[0]))
    if len(names) == 1:
        return past
    level = eq(_cast_text(names[0]), lit(values[0]))
    return paren(or_all([past, paren(and_all([level, _after(names[1:], values[1:])]))]))


async def _own_rows(col: SearchColumn, read: ReadAsCaller) -> list[list[str]] | None:
    """The row keys of every row the caller reads, in pages, or None when they are more than
    OWN_ROWS_PAGES pages. They end at an empty page: a short one may be a row limit's."""
    pages: list[list[str]] = []
    by = [_cast_text(name) for name in col.key_sql]
    width = len(by)
    while len(pages) <= OWN_ROWS_PAGES:
        past = None if not pages else _after(col.key_sql, key_values(pages[-1][-1], width))
        statement = select([n.copy() for n in col.key_sql], col.table_ref.copy(), where=past)
        statement = statement.order_by(*(exp.Ordered(this=n.copy(), desc=False) for n in by)).limit(
            KEYS_PER_READ
        )
        rows = await read(_as_caller(statement))
        if not rows:
            return pages
        pages.append([row_key(list(r)) for r in rows])
    return None


async def _by_meaning(  # REQ-2282
    col: SearchColumn,
    question: _Question,
    store: Store,
    read: ReadAsCaller,
    near: dict[str, _Near],
    texts: dict[str, str | None],
) -> None:
    """Into ``near`` and ``texts``, the best chunk and the text of the rows nearest the question
    that the caller reads: the nearest ``question.k`` of them at least, or all there are.
    ``near`` holds the nearest rows of all, and ``texts`` the rows already read."""
    tried: set[str] = set()

    async def enough(ranked: dict[str, _Near]) -> bool:
        """Read the rows of ``ranked`` not tried yet, nearest first, until there are enough."""
        new = [key for key in ranked if key not in tried]
        for at in range(0, len(new), KEYS_PER_READ):
            part = new[at : at + KEYS_PER_READ]
            tried.update(part)
            wanted = [key for key in part if key not in texts]
            texts.update(await _rows_of(col, wanted, read))
            near.update((key, ranked[key]) for key in part if key in texts)
            if sum(1 for key in tried if texts.get(key) is not None) >= question.k:
                return True
        return False

    first = dict(near)
    near.clear()
    if await enough(first):
        return
    own = await _own_rows(col, read)
    if own is not None:
        # Every row the caller reads is ranked, and no other.
        ranked: dict[str, _Near] = {}
        for page in own:
            ranked.update(await _ranked(store, col.companion, question, question.limit, keys=page))
        best = heapq.nsmallest(
            question.limit, ranked, key=lambda key: (-ranked[key].similarity, key)
        )
        await enough({key: ranked[key] for key in best})
        return
    limit = question.limit
    while True:
        limit *= WIDER
        ranked = await _ranked(store, col.companion, question, limit)
        if await enough(ranked) or len(ranked) < limit:
            return


async def _together(work: Iterable[Coroutine[Any, Any, Any]]) -> list[Any]:
    """What each of ``work`` answers, run at once; the first failure stops the others."""
    tasks = [asyncio.ensure_future(w) for w in work]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


def _matched_by(meaning: bool, kw: float) -> list[str]:  # REQ-2282
    """What matched a row: ``meaning`` where it has a vector it was ranked by, ``keyword`` where
    the text, as the caller reads it, holds a word of the question (``kw``, its keyword score)."""
    if not meaning:
        # Only the keyword read finds a row with no vector, even one whose words score nothing:
        # the read finds a form inside a longer word (:func:`_words_held`).
        return ["keyword"]
    return ["meaning", "keyword"] if kw > 0 else ["meaning"]


async def _column_hits(
    col: SearchColumn, question: _Question, store: Store, read: ReadAsCaller
) -> list[dict]:
    by_meaning = col.state == "plain"
    terms = question.terms

    async def keyword() -> dict[str, str | None]:
        if not terms:
            return {}
        return _keyed(col, await read(_as_caller(_keyword_read(col, terms, question.limit))))

    async def nearest() -> dict[str, _Near] | NotReady:
        if not by_meaning:
            return {}
        try:
            return await _ranked(store, col.companion, question, question.limit, exact=False)
        except NotReady as exc:
            return exc  # raised once the caller's own read has answered: one refused is never named

    texts, near = await _together([keyword(), nearest()])
    if isinstance(near, NotReady):
        if not terms:
            await read(_as_caller(_select(col, None).limit(1)))
        raise near
    if by_meaning:
        by_keyword = list(texts)
        await _by_meaning(col, question, store, read, near, texts)
        far = [key for key in by_keyword if key not in near]
        if far:
            near.update(await _ranked(store, col.companion, question, len(far), keys=far))
    hits = []
    for key, text in texts.items():
        if text is None:
            continue
        kw = keyword_score(text, terms)
        best = near.get(key)
        if by_meaning:
            # A row found by keyword and not embedded yet has no vector to rank it by.
            meaning = 0.0 if best is None else best.similarity
            score = MEANING_WEIGHT * meaning + KEYWORD_WEIGHT * kw
        else:
            score = kw
        hits.append(
            {
                "domain": col.domain,
                "table": col.table,
                "row_key": key,
                "column": col.column,
                "snippet": snippet(text, terms, _quoted(col, text, best)),
                "score": round(score, 4),
                # ``near`` is empty for a column not ranked by meaning.
                "ranked_by": _matched_by(best is not None, kw),
                "_score": score,
                "_text": text,
                "_col": col,
            }
        )
    return hits


def _mentions_read(col: SearchColumn, link: LinkRef, texts: set[str]) -> exp.Select:
    """The link table's rows recorded for ``texts`` of ``col``'s column."""
    columns = [link.raw_value, link.entity, link.hub_key, link.norm_value, link.score]
    where = and_all(
        [
            eq(link.source_table.copy(), lit(col.companion.table_name)),
            eq(link.source_column.copy(), lit(col.companion.column_name)),
            in_values(link.raw_value.copy(), [lit(t) for t in sorted(texts)]),
        ]
    )
    return select([c.copy() for c in columns], link.ref.copy(), where=where)


async def _attach_mentions(hits: list[dict], read: ReadAsCaller) -> None:
    by_col: dict[int, list[dict]] = {}
    for h in hits:
        by_col.setdefault(id(h["_col"]), []).append(h)
    for group in by_col.values():
        col: SearchColumn = group[0]["_col"]
        for h in group:
            h["mentions"] = []
        if col.link is None:
            continue
        link = col.link
        rows = await read(_as_caller(_mentions_read(col, link, {h["_text"] for h in group})))
        found: dict[str, list[dict]] = {}
        for raw, entity, hub_key, name, score in rows:
            found.setdefault(str(raw), []).append(
                {
                    "entity": entity,
                    "key": hub_key,
                    "name": name,
                    "score": None if score is None else round(float(score), 4),
                }
            )
        for h in group:
            h["mentions"] = sorted(
                found.get(h["_text"], []), key=lambda m: (-(m["score"] or 0.0), str(m["key"]))
            )


def _rank(hit: dict) -> tuple:
    """A hit's place in an answer, best first: by its exact score, which the rounded one it is
    shown with would tie."""
    return (-hit["_score"], hit["domain"], hit["table"], hit["column"], hit["row_key"])


def _shown(hits: list[dict]) -> list[dict]:
    """``hits`` without the exact score they were ranked by."""
    return [{name: v for name, v in hit.items() if name != "_score"} for hit in hits]


async def _column_best(
    col: SearchColumn, question: _Question, store: Store, read: ReadAsCaller
) -> list[dict]:
    """The best hits of ``col``, with their mentions: none further down can be in an answer."""
    hits = sorted(await _column_hits(col, question, store, read), key=_rank)[: question.k]
    await _attach_mentions(hits, read)
    for hit in hits:
        del hit["_text"], hit["_col"]
    return hits


def _refused(failure: BaseException) -> bool:
    """Whether a read was refused under the caller's rights: the column is then never named. A
    statement too complex to run is a limit's refusal, not a right's."""
    return isinstance(failure, PermissionError) and not isinstance(failure, ComplexityLimitExceeded)


async def admitted(  # REQ-2282
    columns: Sequence[SearchColumn],
    question: str,
    k: int,
    admit: AdmitRead,
    *,
    corrected: Corrected,
) -> list[SearchColumn]:
    """``columns`` without the sources whose every read the caller is refused, which a search
    answered source by source never names. Each source's columns are asked for in turn until one is
    admitted; those refused on the way are left out. The read asked for is the column's keyword
    read, word for word, so what governing it costs is spent once."""
    terms = asked_terms(question, corrected)

    async def is_refused(col: SearchColumn) -> bool:
        if terms:
            statement = _keyword_read(col, terms, k * CANDIDATES_PER_HIT)
        else:
            statement = _select(col, None).limit(1)
        try:
            await admit(_as_caller(statement))
        except (
            Exception
        ) as exc:  # allow-ble: any other error is the search's to report, which makes the same read
            request_deadline.check()
            if not _refused(exc):
                return False
            log.warning("text search: the caller's read of %s is refused: %s", col.table, exc)
            return True
        return False

    async def refused_of(held: list[int]) -> list[int]:
        out = []
        for at in held:
            if not await is_refused(columns[at]):
                break
            out.append(at)
        return out

    by_source: dict[str | None, list[int]] = {}
    for at, col in enumerate(columns):
        by_source.setdefault(col.source, []).append(at)
    refused = {at for part in await _together(map(refused_of, by_source.values())) for at in part}
    return [col for at, col in enumerate(columns) if at not in refused]


def _found(answer: SourceAnswer, columns: Sequence[SearchColumn], k: int) -> SourceFound:
    """One source's answer: the best hits of its columns searched, and why each other was not."""
    hits = sorted((h for found in answer.answered.values() for h in found), key=_rank)[:k]
    reasons = dict.fromkeys(answer.unfinished, TOO_SLOW)
    for at, failure in answer.failed.items():
        col = columns[at]
        if _refused(failure):
            log.warning("text search: the caller's read of %s is refused: %s", col.table, failure)
            continue
        if isinstance(failure, NotReady):
            reasons[at] = NOT_READY
            log.info("text search: %s.%s was not searched: %s", col.table, col.column, failure)
            continue
        reasons[at] = TOO_SLOW if isinstance(failure, TimeoutError) else FAILED
        log.warning(
            "text search: %s.%s.%s of source %s was not searched",
            col.domain,
            col.table,
            col.column,
            col.source,
            exc_info=failure,
        )
    return SourceFound(
        answer.source,
        hits,
        [
            NotSearched(columns[at].domain, columns[at].table, columns[at].column, reasons[at])
            for at in sorted(reasons)
        ],
        refused=not answer.answered and not reasons,
    )


async def stream(  # REQ-2282
    question: str,
    columns: Sequence[SearchColumn],
    k: int,
    *,
    store: Store,
    model_id: str,
    question_vector: Sequence[float],
    read: ReadAsCaller,
    seconds: float,
    corrected: Corrected,
) -> AsyncGenerator[SourceFound]:
    """The ``k`` best hits for ``question`` of each source of ``columns``, as soon as that source
    has finished; after ``seconds`` the sources not finished, with what they had found and their
    other columns not searched. ``read`` runs a statement as the caller through the governed
    pipeline, on any thread. Closing the generator stops the statements still running. Raises
    :class:`SearchFailed` after the last source when no column was searched, unless all there is
    to say is that columns are not ready yet."""
    terms = asked_terms(question, corrected)
    asked = _Question(terms, question_vector, model_id, k, k * CANDIDATES_PER_HIT)
    pieces = [
        Piece(col.source, functools.partial(_column_best, col, asked, store, read))
        for col in columns
    ]
    searched = False
    failure: BaseException | None = None
    reasons: set[str] = set()
    async with aclosing(as_sources_finish(pieces, seconds)) as answers:
        async for answer in answers:
            found = _found(answer, columns, k)
            searched = searched or bool(answer.answered)
            reasons.update(n.reason for n in found.not_searched if n.reason != NOT_READY)
            failed = (f for f in answer.failed.values() if not isinstance(f, NotReady))
            failure = failure or next(failed, None)
            yield found
    if reasons and not searched:
        raise SearchFailed(
            f"no database answered the search: {'; '.join(sorted(reasons))}"
        ) from failure


async def read_forms(question: str, corrected: Corrected) -> None:  # REQ-2282
    """Find the dictionary forms of ``question``'s words and the names they were corrected to, off
    the loop, for the reads of its search to take as found (:func:`_forms`). Called before the
    search's time limit is taken: a process's first search reads the dictionary, and that read is
    no database's answer."""
    await asyncio.to_thread(_patterns, asked_terms(question, corrected))


def answer_seconds() -> float:
    """How long a search with one final answer may take: the operator's limit
    (``search.text_time_limit``), or less where its request has less time left."""
    from provisa.core import settings_registry

    limit = float(settings_registry.value("search.text_time_limit"))
    left = request_deadline.remaining()
    return limit if left is None else min(limit, left * (1 - ANSWER_SHARE))


async def search(  # REQ-2282
    question: str,
    columns: Sequence[SearchColumn],
    not_searched: Sequence[NotSearched],
    k: int,
    *,
    store: Store,
    model_id: str,
    question_vector: Sequence[float],
    read: ReadAsCaller,
    corrected: Corrected,
    seconds: float | None = None,
) -> dict:
    """The ``k`` best hits for ``question`` over ``columns``, with the columns not searched and
    why: ``not_searched`` and those of :func:`stream`, which had ``seconds`` (None: the whole of
    :func:`answer_seconds`) to finish; and each word ``corrected``, with the name it was searched
    for as well (REQ-2282 KEYWORD SEARCH: the answer says so)."""
    hits: list[dict] = []
    skipped: list[NotSearched] = []
    await read_forms(question, corrected)
    async with aclosing(
        stream(
            question,
            columns,
            k,
            store=store,
            model_id=model_id,
            question_vector=question_vector,
            read=read,
            seconds=answer_seconds() if seconds is None else seconds,
            corrected=corrected,
        )
    ) as sources:
        async for found in sources:
            hits.extend(found.hits)
            skipped.extend(found.not_searched)
    return {
        "hits": _shown(sorted(hits, key=_rank)[:k]),
        # The sources finish in any order; those they did not search are listed in one.
        "not_searched": [
            n.as_dict()
            for n in [
                *not_searched,
                *sorted(skipped, key=lambda n: (n.domain, n.table, n.column)),
            ]
        ],
        "corrected": corrected_list(corrected),
    }


def corrected_list(corrected: Corrected) -> list[dict[str, str]]:  # REQ-2282
    """``corrected`` as the answer says it: each word as typed and a name it was searched for as
    well, in the question's order."""
    return [{"typed": typed, "name": name} for typed, names in corrected.items() for name in names]
