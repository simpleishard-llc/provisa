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
  (:func:`_ranked`): no vector is read into Provisa;
* by keyword: a governed read of the rows whose text holds the question's words.

The rows either way finds are read as the caller through the governed pipeline, by their keys, so
a row the caller's row rules hide drops out, and the snippet is the text as the caller reads it.

The companion stands in the store and the caller's rules are applied where its table is read, so
neither can filter for the other in one statement. The nearest rows the caller reads are found all
the same (:func:`_by_meaning`): where the nearest rows hold too few of them, a caller who reads few
rows has exactly those ranked, and any other has the next nearest tried until there are enough or
every row was tried. A vector index ranks first and filters after, so its answer may hold fewer
rows than were asked for: only the first ranking may be read from one, and nothing is concluded
from how many rows it gave. The later ones are exact.

The columns are searched at once, up to COLUMNS_AT_ONCE of them. A column the caller reads masked is not ranked by meaning (its vectors are of the real
text); a faked one is searched by keyword over the fake values it reads; one read masked takes no
condition, so it is listed as not searched, as is a table with no key to read rows back by.

The entity mentions of a hit are the rows of its domain's link table recorded for that text, read
as the caller: a caller who cannot read the link table sees none.
"""

# Requirements: REQ-427, REQ-2282

from __future__ import annotations

import asyncio
import heapq
import math
import re
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sqlglot import exp

from provisa.entities.sql_tree import (
    and_all,
    cast,
    eq,
    func,
    gt,
    in_values,
    lit,
    or_all,
    paren,
    select,
)
from provisa.vector.similarity import distance_to
from provisa.vector.text_embedding import Companion, Store, key_values, row_key

#: How a hit's score weighs meaning and keyword where both are searched.
MEANING_WEIGHT = 0.7
KEYWORD_WEIGHT = 0.3
#: Candidates per column, each way, for every hit asked for.
CANDIDATES_PER_HIT = 5
#: Columns searched at a time.
COLUMNS_AT_ONCE = 8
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

#: Runs a statement as the caller through the governed pipeline, which reads it where a client's
#: statement enters (REQ-913: the client statement); the statements built here are trees, written
#: as PostgreSQL text only for that call (:func:`_as_caller`).
ReadAsCaller = Callable[[str], Awaitable[Sequence[Sequence[Any]]]]
ReadState = Literal["plain", "faked"]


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
    the caller reads the text, and the domain's link table where the caller reads it."""

    companion: Companion
    domain: str
    table: str
    column: str
    table_ref: exp.Table
    column_sql: exp.Column
    key_sql: tuple[exp.Column, ...]
    state: ReadState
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
class _Question:
    """What is searched for: its words, its vector and the model that made it, the hits asked
    for, and the candidates each column is searched for, each way."""

    terms: list[str]
    vector: Sequence[float]
    model_id: str
    k: int
    limit: int


def words(question: str) -> list[str]:
    """The question's words a keyword search looks for: lowercased, distinct, in order."""
    out: list[str] = []
    for w in re.findall(r"\w+", question.lower()):
        if len(w) >= MIN_WORD and w not in out:
            out.append(w)
    return out


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def keyword_score(text: str, terms: Sequence[str]) -> float:
    """The share of ``terms`` ``text`` holds."""
    if not terms:
        return 0.0
    low = text.lower()
    return sum(1 for t in terms if t in low) / len(terms)


def snippet(text: str, terms: Sequence[str]) -> str:
    """Up to SNIPPET_CHARS of ``text``, around the first of ``terms`` it holds."""
    if len(text) <= SNIPPET_CHARS:
        return text
    low = text.lower()
    at = min((low.find(t) for t in terms if t in low), default=0)
    start = max(0, min(at - SNIPPET_CHARS // 4, len(text) - SNIPPET_CHARS))
    piece = text[start : start + SNIPPET_CHARS]
    return ("…" if start > 0 else "") + piece + ("…" if start + SNIPPET_CHARS < len(text) else "")


def _as_caller(statement: exp.Expr) -> str:
    """``statement`` as the text :data:`ReadAsCaller` takes."""
    return statement.sql(dialect="postgres")


def _cast_text(node: exp.Expr) -> exp.Cast:
    return cast(node.copy(), "TEXT")


def _select(col: SearchColumn, where: exp.Expr) -> exp.Select:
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


def _keyword_read(col: SearchColumn, terms: Sequence[str], limit: int) -> exp.Select:
    """The rows whose text holds one of ``terms``: ``... WHERE (LOWER(column) LIKE '%t%' OR ...)
    LIMIT limit``."""
    likes = [
        exp.Like(this=func("lower", col.column_sql.copy()), expression=lit("%" + t + "%"))
        for t in terms
    ]
    statement = _select(col, paren(or_all(likes)))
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
    """``SELECT row_key, <distance to the question> AS distance FROM companion WHERE model = m
    ORDER BY distance LIMIT limit``: the order a vector index serves. ``exact`` writes it so that
    none does, rows equally far in key order; ``keys`` ranks only the rows of those keys. A row
    another model made is not comparable with the question and is left out until it is replaced."""
    distance: exp.Expr = distance_to(exp.column("vector"), question.vector, question.model_id)
    order = [exp.column("distance")]
    if exact:
        distance = exp.Coalesce(this=distance, expressions=[exp.Literal.number(NO_DISTANCE)])
        order.append(exp.column("row_key"))
    where: exp.Expr = eq(exp.column("model"), lit(question.model_id))
    if keys is not None:
        where = and_all([where, in_values(exp.column("row_key"), [lit(k) for k in keys])])
    return (
        exp.select(exp.column("row_key"), exp.alias_(distance, "distance"))
        .from_(store.table(companion.schema_name, companion.name))
        .where(where)
        .order_by(*(exp.Ordered(this=c, desc=False) for c in order))
        .limit(limit)
    )


async def _ranked(  # REQ-2282
    store: Store,
    companion: Companion,
    question: _Question,
    limit: int,
    *,
    exact: bool = True,
    keys: Sequence[str] | None = None,
) -> dict[str, float]:
    """The similarity to the question of the ``limit`` rows of ``companion`` nearest it, nearest
    first, by row key: computed and ranked by the store."""
    rows = await store.read(_ranking(store, companion, question, limit, exact=exact, keys=keys))
    return {str(key): _similarity(distance) for key, distance in rows}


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
    near: dict[str, float],
    texts: dict[str, str | None],
) -> None:
    """Into ``near`` and ``texts``, the similarity and the text of the rows nearest the question
    that the caller reads: the nearest ``question.k`` of them at least, or all there are.
    ``near`` holds the nearest rows of all, and ``texts`` the rows already read."""
    tried: set[str] = set()

    async def enough(ranked: dict[str, float]) -> bool:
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
        ranked: dict[str, float] = {}
        for page in own:
            ranked.update(await _ranked(store, col.companion, question, question.limit, keys=page))
        best = heapq.nsmallest(question.limit, ranked, key=lambda key: (-ranked[key], key))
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


async def _column_hits(
    col: SearchColumn, question: _Question, store: Store, read: ReadAsCaller
) -> list[dict]:
    by_meaning = col.state == "plain"
    terms = question.terms

    async def keyword() -> dict[str, str | None]:
        if not terms:
            return {}
        return _keyed(col, await read(_as_caller(_keyword_read(col, terms, question.limit))))

    async def nearest() -> dict[str, float]:
        if not by_meaning:
            return {}
        return await _ranked(store, col.companion, question, question.limit, exact=False)

    texts, near = await _together([keyword(), nearest()])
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
        if by_meaning:
            # A row found by keyword and not embedded yet has no vector to rank it by.
            score = MEANING_WEIGHT * near.get(key, 0.0) + KEYWORD_WEIGHT * kw
        else:
            score = kw
        hits.append(
            {
                "domain": col.domain,
                "table": col.table,
                "row_key": key,
                "column": col.column,
                "snippet": snippet(text, terms),
                "score": round(score, 4),
                "ranked_by": ["meaning", "keyword"] if by_meaning else ["keyword"],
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
) -> dict:
    """The ``k`` best hits for ``question`` over ``columns``, with the columns not searched and
    why. ``read`` runs a statement as the caller through the governed pipeline."""
    asked = _Question(words(question), question_vector, model_id, k, k * CANDIDATES_PER_HIT)
    at_once = asyncio.Semaphore(COLUMNS_AT_ONCE)

    async def searched(col: SearchColumn) -> list[dict]:
        async with at_once:
            return await _column_hits(col, asked, store, read)

    hits = [h for found in await _together(searched(col) for col in columns) for h in found]
    hits.sort(key=lambda h: (-h["_score"], h["domain"], h["table"], h["column"], h["row_key"]))
    top = hits[:k]
    await _attach_mentions(top, read)
    for h in top:
        del h["_score"], h["_text"], h["_col"]
    return {"hits": top, "not_searched": [n.as_dict() for n in not_searched]}
