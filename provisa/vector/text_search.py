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
  (:mod:`provisa.vector.text_embedding`), nearest row keys first;
* by keyword: a governed read of the rows whose text holds the question's words.

The rows either way finds are then read as the caller through the governed pipeline, by their
keys, so a row the caller's row rules hide drops out, and the snippet is the text as the caller
reads it. A column the caller reads masked is not ranked by meaning (its vectors are of the real
text); a faked one is searched by keyword over the fake values it reads; one read masked takes no
condition, so it is listed as not searched, as is a table with no key to read rows back by.

The entity mentions of a hit are the rows of its domain's link table recorded for that text, read
as the caller: a caller who cannot read the link table sees none.
"""

# Requirements: REQ-427, REQ-2282

from __future__ import annotations

import math
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from provisa.vector.text_embedding import Companion, Store, key_values, lit, row_key, vectors

#: How a hit's score weighs meaning and keyword where both are searched.
MEANING_WEIGHT = 0.7
KEYWORD_WEIGHT = 0.3
#: Candidates per column, each way, for every hit asked for.
CANDIDATES_PER_HIT = 5
#: The characters a snippet holds.
SNIPPET_CHARS = 240
#: The shortest word a keyword search looks for.
MIN_WORD = 3

ReadAsCaller = Callable[[str], Awaitable[Sequence[Sequence[Any]]]]
ReadState = Literal["plain", "faked"]


@dataclass(frozen=True)
class LinkRef:
    """A domain's link table as the caller reads it: its reference and the caller's names of the
    columns a mention is read from."""

    ref: str
    source_table: str
    source_column: str
    raw_value: str
    entity: str
    hub_key: str
    norm_value: str
    score: str


@dataclass(frozen=True)
class SearchColumn:
    """One ``natural_language`` column the caller reads: its companion, the names it is shown by
    (domain, table, column), the caller's SQL for the table, the column and its key columns, how
    the caller reads the text, and the domain's link table where the caller reads it."""

    companion: Companion
    domain: str
    table: str
    column: str
    table_ref: str
    column_sql: str
    key_sql: tuple[str, ...]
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


def _select(col: SearchColumn) -> str:
    return f"SELECT {', '.join(col.key_sql)}, {col.column_sql} FROM {col.table_ref}"


def _keys_condition(col: SearchColumn, keys: Sequence[str]) -> str:
    width = len(col.key_sql)
    if width == 1:
        listed = ", ".join(lit(k) for k in keys)
        return f"CAST({col.key_sql[0]} AS TEXT) IN ({listed})"
    rows = []
    for key in keys:
        parts = [
            f"CAST({name} AS TEXT) = {lit(value)}"
            for name, value in zip(col.key_sql, key_values(key, width))
        ]
        rows.append("(" + " AND ".join(parts) + ")")
    return " OR ".join(rows)


def _keyed(col: SearchColumn, rows: Sequence[Sequence[Any]]) -> dict[str, str]:
    width = len(col.key_sql)
    out: dict[str, str] = {}
    for r in rows:
        text = r[width]
        if text is None:
            continue
        out[row_key(list(r[:width]))] = str(text)
    return out


async def _column_hits(
    col: SearchColumn,
    terms: Sequence[str],
    question_vector: Sequence[float],
    model_id: str,
    store: Store,
    read: ReadAsCaller,
    limit: int,
) -> list[dict]:
    by_meaning = col.state == "plain"
    near: dict[str, float] = {}
    if by_meaning:
        held = await vectors(store, col.companion, model_id)
        near = {k: cosine(question_vector, v) for k, v in held.items()}
    texts: dict[str, str] = {}
    if terms:
        like = " OR ".join(f"LOWER({col.column_sql}) LIKE {lit('%' + t + '%')}" for t in terms)
        texts.update(_keyed(col, await read(f"{_select(col)} WHERE ({like}) LIMIT {limit}")))
    nearest = sorted(near, key=lambda k: -near[k])[:limit]
    wanted = [k for k in nearest if k not in texts]
    if wanted:
        # Read as the caller: a row its row rules hide is not returned, so it drops out.
        texts.update(
            _keyed(col, await read(f"{_select(col)} WHERE {_keys_condition(col, wanted)}"))
        )
    hits = []
    for key, text in texts.items():
        kw = keyword_score(text, terms)
        if by_meaning:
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
                "_text": text,
                "_col": col,
            }
        )
    return hits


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
        listed = ", ".join(lit(t) for t in sorted({h["_text"] for h in group}))
        rows = await read(
            f"SELECT {link.raw_value}, {link.entity}, {link.hub_key}, {link.norm_value}, "
            f"{link.score} FROM {link.ref} "
            f"WHERE {link.source_table} = {lit(col.companion.table_name)} "
            f"AND {link.source_column} = {lit(col.companion.column_name)} "
            f"AND {link.raw_value} IN ({listed})"
        )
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
    terms = words(question)
    limit = max(k * CANDIDATES_PER_HIT, k)
    hits: list[dict] = []
    for col in columns:
        hits.extend(await _column_hits(col, terms, question_vector, model_id, store, read, limit))
    hits.sort(key=lambda h: (-h["score"], h["domain"], h["table"], h["column"], h["row_key"]))
    top = hits[:k]
    await _attach_mentions(top, read)
    for h in top:
        del h["_text"], h["_col"]
    return {"hits": top, "not_searched": [n.as_dict() for n in not_searched]}
