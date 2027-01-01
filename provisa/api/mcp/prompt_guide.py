# Copyright (c) 2026 Kenneth Stott
# Canary: 5d90e2b7-c814-4a3f-8e6b-19f7a4c02d58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Polly's guidance cut to what the person may do (REQ-2246).

The guidance is one text, written in sections: ``CUT`` starts a section, and ``about(names)``
starts one that is kept only where at least one of ``names`` is available. A section names the
tools and admin actions it is about in its own words, and those words are what decide it: a
section naming one that is not available is left out. A list of them (``a, b and c``; ``a/b``) is
the exception: it keeps those available, and only a list left with none takes its section with it.
So the text the model reads never names a tool it was not given, whoever edits the text.
"""

# Requirements: REQ-2246

from __future__ import annotations

import re
from collections.abc import Iterable

CUT = "\x1e"
_NEEDS_END = "\x1f"
_SEPARATOR = r"(?:, and |, or |, | and | or |/)"


#: The admin action that names what table registration alone may do. ``registerTable`` does not: it
#: creates views too, which other rights author and request (REQ-1327).
TABLE_EDITOR = "deleteTable"


def about(*names: str) -> str:
    """The start of a section about ``names`` that does not itself name them all."""
    return f"{CUT}{'|'.join(names)}{_NEEDS_END}"


def _parts(text: str) -> list[tuple[frozenset[str], str]]:
    parts = []
    for part in text.split(CUT):
        needs, marked, body = part.partition(_NEEDS_END)
        parts.append((frozenset(needs.split("|")), body) if marked else (frozenset(), part))
    return parts


def whole(text: str) -> str:
    """The guidance with nothing left out: what a person who may do everything is guided by."""
    return "".join(body for _, body in _parts(text))


class Guide:
    """A guidance text, and every name (tool or admin action) that decides its sections."""

    def __init__(self, text: str, names: Iterable[str]) -> None:
        self.names = frozenset(names)
        self._sections = _parts(text)
        unknown = sorted(n for needs, _ in self._sections for n in needs if n not in self.names)
        if unknown:
            raise RuntimeError(f"guidance is about names that do not exist: {unknown}")
        # The longest first, so a name is never read as one it starts with.
        one = "|".join(re.escape(n) for n in sorted(self.names, key=lambda n: (-len(n), n)))
        self._name = re.compile(rf"\b(?:{one})\b")
        self._list = re.compile(rf"\b(?:{one})\b(?:{_SEPARATOR}(?:{one})\b)+")

    def named(self, text: str) -> set[str]:
        return set(self._name.findall(text))

    def within(self, available: frozenset[str]) -> str:
        """The text for a person to whom ``available`` is open."""
        kept = []
        for needs, body in self._sections:
            if needs and not needs & available:
                continue
            shortened = self._list.sub(lambda m: self._shortened(m.group(), available), body)
            if self.named(shortened) <= available:
                kept.append(shortened)
        return "".join(kept)

    def _shortened(self, listed: str, available: frozenset[str]) -> str:
        """The list without the names that are not open; whole when none is, so that its section
        is left out as one naming what is not open."""
        names = self._name.findall(listed)
        kept = [n for n in names if n in available]
        if not kept or len(kept) == len(names):
            return listed
        separators = self._name.split(listed)[1:-1]
        joins = [*separators[: len(kept) - 2], separators[-1]] if len(kept) > 1 else []
        return "".join(n + j for n, j in zip(kept, [*joins, ""]))
