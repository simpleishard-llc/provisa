# Copyright (c) 2026 Kenneth Stott
# Canary: a891d81e-d01e-4f40-8ef6-11a05a5e23e4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A library document cut into passages (REQ-2185).

A passage is whole paragraphs of one section, up to :data:`TARGET` characters, so it never runs
across a heading or a page and cites one place. A paragraph longer than :data:`LIMIT` is cut at
its sentences, and a sentence longer than that at its words (REQ-2389, from chonk's chunking); a
passage that opens inside a paragraph is marked as continuing the one before, and a paragraph's last
piece shorter than :data:`TAIL` joins the piece before it.

A passage knows where it sits: its section's heading path, its parent -- the first passage of the
nearest section above its own that holds text -- and, by its ordinal, the passages before and after
it.
"""

# Requirements: REQ-2185, REQ-2389

from __future__ import annotations

import re
from dataclasses import dataclass

from provisa.reference_library.extract import Document

#: About how long a passage is, in characters: whole paragraphs are gathered up to it.
TARGET = 1000
#: The longest piece a paragraph is cut into; with its tail, a passage is at most
#: ``LIMIT + 1 + TAIL`` characters.
LIMIT = 1500
#: A cut paragraph's last piece shorter than this joins the piece before it.
TAIL = 200


@dataclass(frozen=True)
class Passage:
    ordinal: int
    section: str | None
    page: int | None
    text: str
    #: The headings its section sits under, outermost first, the section's own last.
    path: tuple[str, ...] = ()
    #: The ordinal of the first passage of the section above its own; None at the top.
    parent: int | None = None
    #: Whether it opens inside the paragraph the passage before it ends in.
    continues: bool = False


_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def _word_pieces(sentence: str) -> list[str]:
    """``sentence`` as pieces of at most :data:`LIMIT` characters, cut between its words; a word
    longer than that is cut at :data:`LIMIT` characters."""
    pieces: list[str] = []
    current = ""
    for word in sentence.split():
        for part in (word[i : i + LIMIT] for i in range(0, len(word), LIMIT)):
            if current and len(current) + 1 + len(part) > LIMIT:
                pieces.append(current)
                current = part
            else:
                current = f"{current} {part}" if current else part
    if current:
        pieces.append(current)
    return pieces


def _pieces(paragraph: str) -> list[str]:
    """``paragraph`` as pieces of at most :data:`LIMIT` characters, cut at its sentences, a last
    piece shorter than :data:`TAIL` joined to the one before it."""
    if len(paragraph) <= LIMIT:
        return [paragraph]
    pieces: list[str] = []
    for sentence in _SENTENCE_END.split(paragraph):
        for part in _word_pieces(sentence) if len(sentence) > LIMIT else [sentence]:
            if pieces and len(pieces[-1]) + 1 + len(part) <= LIMIT:
                pieces[-1] = f"{pieces[-1]} {part}"
            else:
                pieces.append(part)
    if len(pieces) > 1 and len(pieces[-1]) < TAIL:
        tail = pieces.pop()
        pieces[-1] = f"{pieces[-1]} {tail}"
    return pieces


def _parent(first: dict[tuple[str, ...], int], path: tuple[str, ...]) -> int | None:
    """The first passage of the nearest section above ``path`` holding text, from ``first``, the
    first passage of each section's path."""
    for depth in range(len(path) - 1, 0, -1):
        if path[:depth] in first:
            return first[path[:depth]]
    return None


def cut(document: Document) -> list[Passage]:
    """The document's passages, in order."""
    passages: list[Passage] = []
    first: dict[tuple[str, ...], int] = {}
    for section in document.sections:
        parent = _parent(first, section.path)
        if section.paragraphs and section.path:
            first.setdefault(section.path, len(passages))

        def keep(text: str, continues: bool) -> None:
            passages.append(
                Passage(
                    ordinal=len(passages),
                    section=section.heading,
                    page=section.page,
                    text=text,
                    path=section.path,
                    parent=parent,
                    continues=continues,
                )
            )

        current = ""
        opened_inside = False
        for paragraph in section.paragraphs:
            for number, piece in enumerate(_pieces(paragraph)):
                inside = number > 0
                between = " " if inside else "\n\n"
                if current and len(current) + len(between) + len(piece) <= TARGET:
                    current = f"{current}{between}{piece}"
                    continue
                if current:
                    keep(current, opened_inside)
                current, opened_inside = piece, inside
        if current:
            keep(current, opened_inside)
    return passages
