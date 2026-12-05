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
* ``role``, ``match`` and ``rung`` -- :data:`MENTION`, so no resolution reads it as an observation and no
  generated relationship joins it (REQ-2281 relates a table through its groundings' roles alone);
  ``key_space``, ``row_key`` and ``rung_key_space`` are NULL: a mention is of a text, not of a
  resolved source row, so no resolution rung (REQ-2281 amended 2026-12-04) resolved it.

An item's mentions are replaced whole when it is scanned again.
"""

# Requirements: REQ-2281, REQ-2282

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from provisa.entities.build import LINK_COLUMNS, link_table_statements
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


def _lit(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _value(v: str | float | None) -> str:
    if v is None:
        return "CAST(NULL AS TEXT)"
    if isinstance(v, float):
        return f"CAST({v!r} AS DOUBLE PRECISION)"
    assert isinstance(v, str)
    return _lit(v)


def store_statements(link_ref: str, target: ScanTarget, rows: list[tuple]) -> list[str]:
    """Replace ``target``'s mentions in link table ``link_ref`` with ``rows`` (PostgreSQL form,
    lowered to the store's dialect where it runs). The table is created when it does not stand."""
    cols = ", ".join(name for name, _ in LINK_COLUMNS)
    out = [
        *link_table_statements(link_ref),
        f"DELETE FROM {link_ref} WHERE source_ref = {_lit(target.source_ref)} "
        f"AND entity LIKE {_lit(TEXT_PREFIX + '%')}",
    ]
    for i in range(0, len(rows), _INSERT_BATCH):
        values = ", ".join(
            "("
            + ", ".join(
                f"CAST({_lit(v)} AS TIMESTAMP)" if j == len(LINK_COLUMNS) - 1 else _value(v)
                for j, v in enumerate(r)
            )
            + ")"
            for r in rows[i : i + _INSERT_BATCH]
        )
        out.append(f"INSERT INTO {link_ref} ({cols}) VALUES {values}")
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
