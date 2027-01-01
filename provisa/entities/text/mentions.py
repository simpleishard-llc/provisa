# Copyright (c) 2026 Kenneth Stott
# Canary: fdfb7df6-1bd4-4a48-8af2-7a7db0455158
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282: row-level mentions, stored in the source domain's link table (REQ-2281).

A mention is a link-table row in the table's columns (``build.LINK_COLUMNS``):

* ``entity`` -- what kind of mention it is: ``text:entity:<name>`` (keyed by the entity's hub
  key), ``text:term`` (keyed by the term's id) or ``text:schema`` (keyed by a table id or a
  ``<table id>.<column>``). The ``text:`` prefix keeps a mention apart from the entity's value
  links, which a hub refresh rebuilds by the entity's own name and never touches these;
* ``hub_key`` -- the key above;
* ``source_ref``, ``source_table``, ``source_column`` -- the text column, as a value link names
  its column, so the link table's governance derived from its inputs (``entities.governance``)
  governs a mention by the text it was found in;
* ``raw_value`` -- the text the mention is in: a row rule on the text's table admits the mention
  only where it admits that text, and a mask on the text's column masks it;
* ``norm_value`` -- the words that matched, lowercased; ``score`` -- the mention's score;
* ``role``, ``match`` and ``rung`` -- :data:`MENTION`, so no resolution reads it as an observation; the
  generated relationships that join it are MENTIONS and its reverse (REQ-2281 rule 13, amended
  2026-12-26: ``served.mention_relationships``), by its ``source_ref`` and its text;
  ``key_space``, ``row_key`` and ``rung_key_space`` are NULL: a mention is of a text, not of a
  resolved source row, so no resolution rung (REQ-2281 amended 2026-12-04) resolved it.

An item's mentions are replaced whole when it is scanned again.

Each entity mention is also kept in the domain's mentions table (:data:`MENTION_COLUMNS`), a store
table never served, with what a MENTIONS edge carries (REQ-2281 rule 13): its span, its spelling
as written and its score, keyed by its text (:func:`mention_key`). One mention per text and hub
row, the best scored, as the link table holds them.
"""

# Requirements: REQ-2281, REQ-2282

from __future__ import annotations

import hashlib
from collections.abc import Collection, Iterable
from dataclasses import dataclass

from sqlglot import exp

from provisa.entities.build import LINK_COLUMNS, link_table_statements
from provisa.entities.graph import MENTIONS
from provisa.entities.sql_tree import (
    and_all,
    cast,
    col,
    create_table,
    delete,
    eq,
    in_list,
    in_query,
    insert_values,
    like,
    lit,
    not_,
    null_of,
    or_all,
    paren,
)
from provisa.entities.text.matcher import Mention
from provisa.entities.text.patterns import COLUMN, ENTITY, TABLE, TERM, PatternKey, phrase_of
from provisa.entities.text.scope import ScanTarget

TEXT_PREFIX = "text:"
#: A mention's ``role`` and ``match`` in the link table.
MENTION = "mention"
#: Where a link row's score is (``LINK_COLUMNS``).
_SCORE = [name for name, _ in LINK_COLUMNS].index("score")
TERM_MENTION = f"{TEXT_PREFIX}term"
SCHEMA_MENTION = f"{TEXT_PREFIX}schema"
ENTITY_MENTION = f"{TEXT_PREFIX}entity:"
#: REQ-2281 rule 13: the columns of a domain's mentions table.
MENTION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("source_ref", "TEXT"),
    ("text_key", "TEXT"),
    ("entity", "TEXT"),
    ("hub_key", "TEXT"),
    ("score", "DOUBLE PRECISION"),
    ("span", "TEXT"),
    ("spelling", "TEXT"),
)
_INSERT_BATCH = 200


def mention_kind(key: PatternKey) -> str:
    """The ``entity`` column of a mention of ``key``."""
    if key.kind == ENTITY:
        return f"{TEXT_PREFIX}entity:{key.entity}"
    if key.kind == TERM:
        return TERM_MENTION
    assert key.kind in (TABLE, COLUMN)
    return SCHEMA_MENTION


@dataclass(frozen=True)
class TextRow:
    """One text of a target: the text, its content key (its section's ``content_sha256``, else
    the sha256 of the text) and, for a section, its id."""

    text: str
    content_key: str
    section_id: str | None = None


def link_rows(
    target: ScanTarget, found: Iterable[tuple[TextRow, list[Mention]]], *, now: str
) -> list[tuple]:
    """The link-table rows of ``target``'s mentions, one per text and key, in
    ``LINK_COLUMNS`` order."""
    seen: dict[tuple[str, str, str], tuple] = {}
    for row, mentions in found:
        for m in mentions:
            kind = mention_kind(m.key)
            key = (row.text, kind, m.key.key)
            held = seen.get(key)
            if held is not None and held[_SCORE] >= m.score:
                continue
            seen[key] = (
                kind,
                m.key.key,
                target.source_ref,
                target.table_name,
                target.column_name,
                row.text,
                phrase_of(m.surface),
                MENTION,
                None,
                None,
                float(m.score),
                MENTION,
                MENTION,
                None,
                now,
            )
    return [seen[k] for k in sorted(seen)]


def mention_key(text: str) -> str:
    """The key a text's mentions are kept by: what ``md5`` of the text gives on the engine
    (``graph.mention_statements`` joins a document's text to them by it)."""
    return hashlib.md5(text.encode(), usedforsecurity=False).hexdigest()


def mention_rows(
    target: ScanTarget,
    found: Iterable[tuple[TextRow, list[Mention]]],
    kept: Iterable[tuple],
) -> list[tuple]:
    """The mentions table's rows of ``target``, in :data:`MENTION_COLUMNS` order: each entity
    mention whose link row is ``kept`` (:func:`link_rows`, less the excluded ones)."""
    linked = {(r[0], r[1], r[5]) for r in kept if r[0].startswith(ENTITY_MENTION)}
    seen: dict[tuple[str, str], tuple] = {}
    for row, mentions in found:
        for m in mentions:
            if (mention_kind(m.key), m.key.key, row.text) not in linked:
                continue
            key = (mention_key(row.text), m.key.key)
            held = seen.get(key)
            if held is not None and held[4] >= m.score:
                continue
            start, end = m.span
            seen[key] = (
                target.source_ref,
                *(key[0], m.key.entity, key[1]),
                float(m.score),
                f"{start}-{end}",
                m.surface,
            )
    return [seen[k] for k in sorted(seen)]


def mention_store_statements(
    table: exp.Table, target: ScanTarget, rows: list[tuple]
) -> list[exp.Expr]:
    """Replace ``target``'s rows of mentions table ``table`` with ``rows``."""
    out: list[exp.Expr] = [
        create_table(table.copy(), MENTION_COLUMNS),
        delete(table.copy(), eq(col("source_ref"), lit(target.source_ref))),
    ]
    for i in range(0, len(rows), _INSERT_BATCH):
        values = [[_value(v) for v in r] for r in rows[i : i + _INSERT_BATCH]]
        out.append(insert_values(table.copy(), MENTION_COLUMNS, values))
    return out


def _value(v: str | float | None) -> exp.Expr:
    if v is None:
        return null_of("TEXT")
    if isinstance(v, float):
        return cast(exp.Literal.number(repr(v)), "DOUBLE PRECISION")
    assert isinstance(v, str)
    return lit(v)


def store_statements(
    link_table: exp.Table, target: ScanTarget, rows: list[tuple]
) -> list[exp.Expr]:
    """Replace ``target``'s mentions in link table ``link_table`` with ``rows``, as PostgreSQL
    trees lowered to the store's dialect where they run (REQ-913). The table is created when it
    does not stand, and a standing one gains the columns it lacks (``link_table_statements``)."""
    out: list[exp.Expr] = [
        *link_table_statements(link_table),
        delete(
            link_table.copy(),
            and_all(
                [
                    eq(col("source_ref"), lit(target.source_ref)),
                    like(col("entity"), TEXT_PREFIX + "%"),
                ]
            ),
        ),
    ]
    last = len(LINK_COLUMNS) - 1
    for i in range(0, len(rows), _INSERT_BATCH):
        values = [
            [cast(lit(v), "TIMESTAMP") if j == last else _value(v) for j, v in enumerate(r)]
            for r in rows[i : i + _INSERT_BATCH]
        ]
        out.append(insert_values(link_table.copy(), LINK_COLUMNS, values))
    return out


#: Matches a hub or row key as one was written before keys were random (``patterns.FORMER_KEY``: 32
#: characters; a key now has a UUID's 36).
_FORMER = "_" * 32


def former_removed(link_table: exp.Table) -> exp.Delete:
    """REQ-2394: the entity mentions of ``link_table`` under a key no identity holds removed. A
    term's or a table's mention is keyed by its id."""
    held = and_all([like(col("entity"), ENTITY_MENTION + "%"), like(col("hub_key"), _FORMER)])
    return delete(link_table.copy(), held)


def former_links_removed(link_table: exp.Table, feeding: Collection[str]) -> exp.Delete:
    """REQ-2394: the value links of ``link_table`` under a key no identity holds removed, but those
    of the entities ``feeding`` its domain, which the build of each replaces. An unmatched link has
    no hub key: it goes by its row key."""
    held = [
        like(col("entity"), TEXT_PREFIX + "%", negate=True),
        paren(or_all([like(col(name), _FORMER) for name in ("hub_key", "row_key")])),
    ]
    if feeding:
        held.append(not_(in_list(col("entity"), sorted(feeding))))
    return delete(link_table.copy(), and_all(held))


def former_mentions_removed(table: exp.Table) -> exp.Delete:
    """REQ-2394: the rows of mentions table ``table`` under a key no identity holds removed."""
    return delete(table.copy(), like(col("hub_key"), _FORMER))


def former_edges_removed(edge_table: exp.Table) -> exp.Delete:
    """REQ-2394: the MENTIONS edges of ``edge_table`` to a key no identity holds removed."""
    held = and_all([eq(col("type"), lit(MENTIONS)), like(col("to_key"), _FORMER)])
    return delete(edge_table.copy(), held)


def replaced_removed(
    entity: str, replaced: exp.Query, *, link_table: exp.Table, mentions_table: exp.Table | None
) -> list[exp.Expr]:
    """REQ-2394: the mentions of ``entity`` under one of the hub keys ``replaced`` by others
    removed from ``link_table`` and ``mentions_table`` (None: it does not stand)."""
    named = in_query(col("hub_key"), replaced)
    out: list[exp.Expr] = [
        delete(
            link_table.copy(),
            and_all([eq(col("entity"), lit(ENTITY_MENTION + entity)), named]),
        )
    ]
    if mentions_table is not None:
        of_entity = eq(col("entity"), lit(entity))
        out.append(delete(mentions_table.copy(), and_all([of_entity, named.copy()])))
    return out


def without_excluded(
    rows: list[tuple], domain_id: str, excluded: Iterable[tuple[str, str, str, str, str, str]]
) -> list[tuple]:
    """``rows`` without the mentions an active link exclusion names: (entity, domain, table,
    column, raw value) and its hub key, as a value link's exclusion names them (REQ-2281)."""
    withheld = set(excluded)
    out = []
    for r in rows:
        kind, key, _ref, table, column, raw = r[:6]
        if kind.startswith(f"{TEXT_PREFIX}entity:"):
            entity = kind[len(f"{TEXT_PREFIX}entity:") :]
            if (entity, domain_id, table, column, raw, key) in withheld:
                continue
        out.append(r)
    return out
