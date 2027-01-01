# Copyright (c) 2026 Kenneth Stott
# Canary: f76d7e65-8d08-40f0-9c92-32645bb02a2d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Where a long text is cut before it is embedded (REQ-427).

A text is embedded as chunks of about :data:`CHUNK_TOKENS` tokens, each of whole sentences and
each opening with the last sentences of the one before, up to :data:`OVERLAP_TOKENS`. A chunk is
where it starts and stops in the text, never a copy of it, so it can be cut again from the same
text read by someone else. The chunks cover the whole text, and one text is always cut alike.

A token is counted as four bytes of UTF-8, about what one is in English: how a model counts them
is known to its service alone.
"""

# Requirements: REQ-427

from __future__ import annotations

import re
from typing import NamedTuple

#: About how many tokens a chunk holds, and how many of them it shares with the one before.
CHUNK_TOKENS = 256
OVERLAP_TOKENS = 64
_BYTES_PER_TOKEN = 4
_CHUNK_BYTES = CHUNK_TOKENS * _BYTES_PER_TOKEN
_OVERLAP_BYTES = OVERLAP_TOKENS * _BYTES_PER_TOKEN

#: Where a sentence ends, the space after it included: a mark followed by space, one of a script
#: written without spaces or with a mark of its own, or the end of a paragraph. A full stop before
#: a number is an abbreviation's (Dec. 23, No. 5).
#: A run of marks is tried from its first alone and never given back (``*+``), so the time a
#: text takes grows with its length, however long a run it holds.
_SENTENCE_END = re.compile(
    r"(?:[!?…]|\.(?!\s+\d))(?<![.!?…][.!?…])[.!?…]*+[\"'”’)\]]*+\s+"
    r"|[。！？｡][”’」』）]*\s*|[؟۔।॥]+\s*|\n\s*\n\s*"
)
_WORD = re.compile(r"\S*\s*")


class Span(NamedTuple):
    """A chunk of a text: ``text[start:stop]``."""

    start: int
    stop: int


def _size(text: str) -> int:
    return len(text.encode())


def _sentences(text: str) -> list[Span]:
    """The sentences of ``text``, end to end."""
    found, start = [], 0
    for end in _SENTENCE_END.finditer(text):
        found.append(Span(start, end.end()))
        start = end.end()
    if start < len(text):
        found.append(Span(start, len(text)))
    return found


def _parts(text: str, sentence: Span) -> list[Span]:
    """``sentence``, or where it is longer than a chunk its runs of words, each no longer than an
    overlap; a word longer than that is cut too."""
    if _size(text[sentence.start : sentence.stop]) <= _CHUNK_BYTES:
        return [sentence]
    # A character is four bytes at most.
    longest = _OVERLAP_BYTES // 4
    parts: list[Span] = []
    start, size = sentence.start, 0
    for word in _WORD.finditer(text, sentence.start, sentence.stop):
        for at in range(word.start(), word.end(), longest):
            stop = min(at + longest, word.end())
            more = _size(text[at:stop])
            if size and size + more > _OVERLAP_BYTES:
                parts.append(Span(start, at))
                start, size = at, 0
            size += more
    parts.append(Span(start, sentence.stop))
    return parts


def chunks(text: str) -> list[Span]:  # REQ-427
    """Where ``text`` is cut, in order; a text no longer than a chunk is one, whole."""
    if _size(text) <= _CHUNK_BYTES:
        return [Span(0, len(text))]
    parts = [part for sentence in _sentences(text) for part in _parts(text, sentence)]
    sizes = [_size(text[p.start : p.stop]) for p in parts]
    found: list[Span] = []
    first, held = 0, 0  # the first part of the chunk being filled, and its size
    for at, size in enumerate(sizes):
        if held + size > _CHUNK_BYTES:
            found.append(Span(parts[first].start, parts[at - 1].stop))
            # The next opens with the last parts of this one, as many as an overlap and the part
            # it is opened for leave room for.
            first, held = at, 0
            room = min(_OVERLAP_BYTES, _CHUNK_BYTES - size)
            while held + sizes[first - 1] <= room:
                first -= 1
                held += sizes[first]
        held += size
    found.append(Span(parts[first].start, parts[-1].stop))
    return found
