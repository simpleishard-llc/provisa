# Copyright (c) 2026 Kenneth Stott
# Canary: 71c3e8b2-5d9a-4f06-8e14-b2a9d6c0f3e5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A small eval set of unstructured PDFs, each with its expected outline (REQ-2389, amended
2026-12-19): documents the rules find no structure in -- no bookmarks, no heading numbers that
run in sequence, no lines set clearly apart -- yet whose headings a reader can tell. Each is laid
out line by line (tests/unit/library_structure_double.pdf) the way such PDFs come: headings a
shade larger than the body, smaller but bold, numbered as an excerpt whose numbers skip, a table of contents without page numbers, an index without commas; and one letter
with no headings at all. scripts/eval_pdf_structure.py reads each by the rules and by the org's
model and scores both against the expected outline."""

# Requirements: REQ-2389

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from tests.unit.library_structure_double import Text, pdf

#: A heading's style: its size and font key (library_structure_double.FONTS).
Style = tuple[float, str]

_TOP, _FOOT, _LEADING, _GAP = 740.0, 90.0, 13.0, 24.0
_BODY: Style = (10.0, "R")

_WORDS = (
    "the firm keeps a record of every client it serves and reviews each one against the policy "
    "the board has set for accounts payments settlements audits and the controls that apply to "
    "them so that a reviewer can tell who approved a change when it took effect and why"
).split()


@dataclass(frozen=True)
class Case:
    """One eval document: its name, what makes it unstructured, its PDF and its expected outline
    (each heading with its level, 1 outermost, in reading order)."""

    name: str
    what: str
    data: bytes
    outline: tuple[tuple[int, str], ...]


@dataclass
class _Layout:
    """A document laid out top to bottom, a page at a time."""

    pages: list[list[Text]] = field(default_factory=lambda: [[]])
    y: float = _TOP

    def _room(self, height: float) -> None:
        if self.y - height < _FOOT:
            self.pages.append([])
            self.y = _TOP

    def line(self, text: str, style: Style = _BODY, gap: float = 0.0) -> None:
        self._room(gap + _LEADING)
        self.y -= gap if self.pages[-1] else 0.0
        size, font = style
        self.pages[-1].append(Text(text, self.y, size, font))
        self.y -= _LEADING

    def page(self) -> None:
        self.pages.append([])
        self.y = _TOP


def _paragraph(seed: str, lines: int = 3) -> list[str]:
    """Body lines about ``seed``, each different so no line repeats as a running header would."""
    out: list[str] = []
    for n in range(lines):
        start = (len(seed) * 7 + n * 11) % len(_WORDS)
        words = [_WORDS[(start + k) % len(_WORDS)] for k in range(10)]
        words.insert(3, seed.lower())
        out.append(" ".join(words) + ("." if n == lines - 1 else ""))
    return out


def _document(
    blocks: Sequence[tuple[str, ...]], styles: dict[int, Style]
) -> tuple[bytes, tuple[tuple[int, str], ...]]:
    """A PDF of ``blocks`` -- ("h", level, text), ("p", seed), ("page",), ("raw", text) -- each
    heading set in its level's style, and the outline it should read as."""
    layout = _Layout()
    outline: list[tuple[int, str]] = []
    for block in blocks:
        kind = block[0]
        if kind == "h":
            level, text = int(block[1]), block[2]
            layout.line(text, styles[level], gap=_GAP - _LEADING)
            outline.append((level, text))
        elif kind == "p":
            for row in _paragraph(block[1]):
                layout.line(row)
        elif kind == "raw":
            layout.line(block[1])
        elif kind == "page":
            layout.page()
    return pdf([p for p in layout.pages if p]), tuple(outline)


def _sections(titles: Sequence[str], level: int = 1) -> list[tuple[str, ...]]:
    out: list[tuple[str, ...]] = []
    for title in titles:
        out += [("h", str(level), title), ("p", title), ("p", title + " review")]
    return out


def cases() -> list[Case]:
    """The eval set."""
    found: list[Case] = []

    titles = ["Client records", "Retention", "Reviews", "Archives", "Disposal"]
    data, outline = _document(_sections(titles), {1: (10.6, "R")})
    found.append(Case("shade-larger", "headings 6% larger than the body", data, outline))

    blocks: list[tuple[str, ...]] = []
    for part, subs in (("Accounts", ["Opening", "Closing"]), ("Payments", ["Wires", "Cards"])):
        blocks += [("h", "1", part), ("p", part)]
        blocks += _sections(subs, level=2)
    data, outline = _document(blocks, {1: (10.9, "R"), 2: (10.4, "R")})
    found.append(
        Case("two-shades", "two levels a shade apart, both under 10% larger", data, outline)
    )

    titles = ["Scope", "Definitions", "Obligations", "Remedies"]
    # Bold alone is a visual cue the rules take; set smaller than the body, it heads nothing there.
    data, outline = _document(_sections(titles), {1: (8.5, "B")})
    found.append(Case("small-bold", "headings bold but smaller than the body", data, outline))

    titles = ["4.2 Scope", "4.5 Retention", "7.1 Reviews", "7.4 Disposal"]
    data, outline = _document(_sections(titles), {1: (10.0, "R")})
    found.append(
        Case("excerpt-numbers", "numbered headings whose numbers skip (an excerpt)", data, outline)
    )

    titles = ["Purpose", "Accounts", "Settlements", "Controls"]
    blocks = [("raw", "In this policy"), *(("raw", t) for t in titles), ("page",)]
    blocks += _sections(titles)
    data, outline = _document(blocks, {1: (10.6, "R")})
    found.append(
        Case("bare-contents", "a contents page with no heading and no page numbers", data, outline)
    )

    titles = ["Accounts", "Payments", "Audits"]
    entries = ["accounts 2", "audits 3", "cards 2", "payments 2", "settlement 3", "wires 2"]
    blocks = _sections(titles) + [("page",)] + [("raw", e) for e in entries]
    data, outline = _document(blocks, {1: (10.6, "R")})
    found.append(Case("bare-index", "an index with no heading and no commas", data, outline))

    blocks = [("p", "Dear client"), ("p", "your account"), ("p", "the review"), ("p", "regards")]
    data, outline = _document(blocks, {1: _BODY})
    found.append(Case("letter", "a letter with no headings", data, outline))

    titles = ["Overview", "Eligibility", "Fees", "Termination"]
    blocks = [("h", "1", "Account terms"), ("p", "terms")] + _sections(titles, level=2)
    data, outline = _document(blocks, {1: (10.9, "R"), 2: (10.5, "R")})
    found.append(
        Case("titled", "a title over a level of headings, both a shade larger", data, outline)
    )
    return found
