# Copyright (c) 2026 Kenneth Stott
# Canary: 9c2ee82e-8bb1-463b-b7aa-aaab19d5d012
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 COST: the rotating scanner.

It works through the scan targets in order at a set budget (texts read afresh per cycle, set per
placement) and starts over. Each cycle rebuilds the pattern list. An item is rescanned only when
its scan fingerprint changed: its content (the content keys of its texts), the pattern list, or
the model (spaCy, the model, and the org's type settings), or the names its tag narrows to.

Work on a text is keyed by its content: a section's ``content_sha256``, any other text's sha256,
with the pattern list, the model and the narrowing. It is done once and its result reused for every
copy of the same content: a section related to several domains is scanned once and its mentions
written to each domain's link table, which costs only the writes.

An item the budget stops part-way is resumed by the next cycle: the texts already scanned are not
scanned again. Progress shows as one status line (:func:`status_line`); any item can be scanned on
demand, outside the budget (:func:`scan_item` with no budget).
"""

# Requirements: REQ-2282

from __future__ import annotations

import asyncio
import hashlib
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from provisa.entities.text.matcher import Mention, dedupe
from provisa.entities.text.mentions import TextRow
from provisa.entities.text.ner import SERVER, Proposal
from provisa.entities.text.scope import ScanTarget

#: How many texts' results the content cache keeps (oldest dropped first).
CACHE_LIMIT = 50_000
_PLACEMENT_WORDS = {SERVER: "on the Provisa server", "remote": "on the paired remote worker"}


@dataclass(frozen=True)
class Scanned:
    """One text's result: its mentions, and what the model proposes for entities."""

    mentions: tuple[Mention, ...] = ()
    proposals: tuple[Proposal, ...] = ()


class TextSource(Protocol):
    """Where the scanner reads a target's texts and writes what it found."""

    async def read(self, target: ScanTarget) -> list[TextRow]: ...

    async def settle(self, target: ScanTarget, proposals: list[Proposal]) -> list[Mention]:
        """Record the proposals found in ``target`` (``found.record_proposals``); the links of
        those added."""
        ...

    async def write(
        self, target: ScanTarget, found: list[tuple[TextRow, list[Mention]]]
    ) -> None: ...


@dataclass(frozen=True)
class ScanContext:
    """One cycle's pattern list and model, by fingerprint, and the analysis of one text under a
    narrowing (``names``; None: every pattern and type)."""

    patterns_fp: str
    model_fp: str
    analyze: Callable[[str, "frozenset[str] | None"], Scanned]


@dataclass
class TextBook:
    """One org environment's scan record."""

    done: dict[str, str] = field(default_factory=dict)  # item -> fingerprint of its last write
    scanned_at: dict[str, str] = field(default_factory=dict)
    pending: dict[str, int] = field(default_factory=dict)  # item -> texts left when stopped
    errors: dict[str, str] = field(default_factory=dict)
    cache: "OrderedDict[str, tuple[Mention, ...]]" = field(default_factory=OrderedDict)
    cursor: int = 0
    cycle: int = 0
    analyzed: int = 0  # texts analyzed afresh, ever

    def recall(self, key: str) -> tuple[Mention, ...] | None:
        held = self.cache.get(key)
        if held is not None:
            self.cache.move_to_end(key)
        return held

    def remember(self, key: str, mentions: tuple[Mention, ...]) -> None:
        self.cache[key] = mentions
        self.cache.move_to_end(key)
        while len(self.cache) > CACHE_LIMIT:
            self.cache.popitem(last=False)


def _sha(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


def content_key(text: str) -> str:
    """The content key of a text that carries none of its own."""
    return hashlib.sha256(text.encode()).hexdigest()


def text_key(row: TextRow, ctx: ScanContext, target: ScanTarget) -> str:
    """The key a text's result is kept by: its content, the patterns, the model, the narrowing."""
    return _sha(row.content_key, ctx.patterns_fp, ctx.model_fp, target.narrowing_key)


def fingerprint(rows: list[TextRow], ctx: ScanContext, target: ScanTarget) -> str:
    """An item's scan fingerprint: its content, the pattern list, the model and its narrowing."""
    content = _sha(*sorted(f"{r.section_id or ''}:{r.content_key}" for r in rows))
    return _sha(content, ctx.patterns_fp, ctx.model_fp, target.narrowing_key)


@dataclass(frozen=True)
class ItemResult:
    complete: bool
    analyzed: int
    written: bool


async def scan_item(
    target: ScanTarget,
    source: TextSource,
    ctx: ScanContext,
    book: TextBook,
    *,
    budget: int | None,
    now: str,
) -> ItemResult:
    """Scan ``target`` unless its fingerprint is unchanged, analyzing at most ``budget`` texts
    afresh (None: no limit, as on demand). Incomplete when the budget ran out first."""
    rows = await source.read(target)
    item_print = fingerprint(rows, ctx, target)
    if book.done.get(target.item_id) == item_print:
        book.pending.pop(target.item_id, None)
        return ItemResult(True, 0, False)
    found: list[tuple[TextRow, list[Mention]]] = []
    analyzed = 0
    for i, row in enumerate(rows):
        key = text_key(row, ctx, target)
        held = book.recall(key)
        if held is None:
            if budget is not None and analyzed >= budget:
                book.pending[target.item_id] = len(rows) - i
                return ItemResult(False, analyzed, False)
            scanned = await asyncio.to_thread(ctx.analyze, row.text, target.names)
            added = await source.settle(target, list(scanned.proposals))
            held = tuple(dedupe([*scanned.mentions, *added]))
            book.remember(key, held)
            analyzed += 1
            book.analyzed += 1
        found.append((row, list(held)))
    await source.write(target, found)
    book.done[target.item_id] = item_print
    book.scanned_at[target.item_id] = now
    book.pending.pop(target.item_id, None)
    book.errors.pop(target.item_id, None)
    return ItemResult(True, analyzed, True)


class TextScanFailed(RuntimeError):
    """Items of a cycle that failed, by item: the cycle went on to the others."""

    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__(
            "text scan failed for " + "; ".join(f"{k}: {v}" for k, v in sorted(errors.items()))
        )
        self.errors = errors


async def run_cycle(
    targets: list[ScanTarget],
    source: TextSource,
    ctx: ScanContext,
    book: TextBook,
    *,
    budget: int,
    now: str,
) -> None:
    """One cycle: from where the last stopped, scan each target in turn until ``budget`` texts
    were analyzed afresh; past the last target it starts over. An item that fails is recorded and
    the cycle goes on; the failures are raised together at its end."""
    for gone in set(book.done) - {t.item_id for t in targets}:
        book.done.pop(gone, None)
        book.scanned_at.pop(gone, None)
        book.pending.pop(gone, None)
        book.errors.pop(gone, None)
    if not targets:
        book.cursor = 0
        return
    left = budget
    failed: dict[str, str] = {}
    start = book.cursor % len(targets)
    for step in range(len(targets)):
        at = (start + step) % len(targets)
        target = targets[at]
        try:
            result = await scan_item(target, source, ctx, book, budget=left, now=now)
        except Exception as exc:  # recorded per item and raised at the cycle's end
            book.errors[target.item_id] = str(exc)
            failed[target.item_id] = str(exc)
            result = ItemResult(True, 0, False)
        left -= result.analyzed
        if not result.complete:
            book.cursor = at
            break
        book.cursor = (at + 1) % len(targets)
        if book.cursor == 0:
            book.cycle += 1
        if left <= 0:
            break
    if failed:
        raise TextScanFailed(failed)


def status_line(book: TextBook, targets: list[ScanTarget], *, placement: str, budget: int) -> str:
    """The scanner's progress as one line."""
    if not targets:
        return "Text scan: nothing is tagged natural_language"
    current = sum(1 for t in targets if t.item_id in book.done and t.item_id not in book.pending)
    nxt = targets[book.cursor % len(targets)]
    parts = [
        f"Text scan: {current} of {len(targets)} items current",
        f"pass {book.cycle + 1}",
        f"next {nxt.domain_id}.{nxt.table_name}.{nxt.column_name}"
        + (f" ({book.pending[nxt.item_id]} texts left)" if nxt.item_id in book.pending else ""),
        f"budget {budget} texts per cycle {_PLACEMENT_WORDS[placement]}",
    ]
    if book.errors:
        parts.append(f"{len(book.errors)} failed")
    return "; ".join(parts)
