# Copyright (c) 2026 Kenneth Stott
# Canary: 3e8b1c47-9d2a-4f6e-b05c-7a1d94e2c8f3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""lower() and upper() on ClickHouse, folding every script as PostgreSQL's do (REQ-2236, amended
2026-12-05, CASE FOLDING ON CLICKHOUSE).

ClickHouse's lower() and upper() fold ASCII alone. A ClickHouse server's lowerUTF8() and
upperUTF8() fold every letter. The embedded ClickHouse (chDB, built without ICU) has neither, so
there a fold is translateUTF8 over a stated mapping: each letter of :data:`BOUND` whose other case
is one character, ASCII included. A letter outside the bound is left as written; the grid states
that as the Limitation of lower and upper on ClickHouse (provisa.transpiler.polyfill.texts).
"""

# Requirements: REQ-2236

from __future__ import annotations

import sqlglot.expressions as exp

#: The engine kinds (provisa.core.engine_kinds) of the two ClickHouse products.
EMBEDDED = "clickhouse"
SERVER = "clickhouse-server"

#: The blocks the embedded fold maps, by name and first and last code point.
BOUND: tuple[tuple[str, int, int], ...] = (
    ("Basic Latin", 0x0041, 0x007A),
    ("Latin-1 Supplement", 0x00C0, 0x00FF),
    ("Latin Extended-A", 0x0100, 0x017F),
    ("Greek and Coptic", 0x0370, 0x03FF),
    ("Cyrillic", 0x0400, 0x04FF),
)

#: The bound as the grid's Limitation names it.
BOUND_TEXT = ", ".join(f"{name} (U+{first:04X}-U+{last:04X})" for name, first, last in BOUND)


def _mapping(case: str) -> tuple[str, str]:
    """Each letter of :data:`BOUND` whose ``case`` ("lower" or "upper") is another single
    character, and that character, as two strings of equal length."""
    letters = [chr(c) for _, first, last in BOUND for c in range(first, last + 1)]
    pairs = [(ch, getattr(ch, case)()) for ch in letters]
    kept = [(ch, to) for ch, to in pairs if len(to) == 1 and to != ch]
    return "".join(ch for ch, _ in kept), "".join(to for _, to in kept)


#: translateUTF8's from and to strings of the embedded lower() and upper().
LOWER_FROM, LOWER_TO = _mapping("lower")
UPPER_FROM, UPPER_TO = _mapping("upper")
assert len(LOWER_FROM) == len(LOWER_TO) and len(UPPER_FROM) == len(UPPER_TO)

_MAPPINGS: dict[type[exp.Expr], tuple[str, str]] = {
    exp.Lower: (LOWER_FROM, LOWER_TO),
    exp.Upper: (UPPER_FROM, UPPER_TO),
}
_SERVER_NAMES: dict[type[exp.Expr], str] = {exp.Lower: "lowerUTF8", exp.Upper: "upperUTF8"}


def _embedded(engine_kind: str | None) -> bool:
    if engine_kind == SERVER:
        return False
    # REQ-2236 (amended 2026-12-05): a statement whose ClickHouse product is not named (None: a
    # caller that names no engine) is written in the bounded fold, the one form both products run
    # (translateUTF8 is on the server too); lowerUTF8 there would fail on chDB.
    if engine_kind in (EMBEDDED, None):
        return True
    raise ValueError(f"engine kind {engine_kind!r} is no ClickHouse product")


def folded(tree: exp.Expr, engine_kind: str | None) -> exp.Expr:
    """``tree`` with each lower() and upper() written as ``engine_kind``'s ClickHouse folds every
    letter: lowerUTF8/upperUTF8 on a server, translateUTF8 over the stated mapping on chDB."""
    if tree.find(exp.Lower, exp.Upper) is None:
        return tree
    embedded = _embedded(engine_kind)

    def fold(node: exp.Expr) -> exp.Expr:
        kind = type(node)
        argument = node.this
        if not embedded:
            return exp.Anonymous(this=_SERVER_NAMES[kind], expressions=[argument])
        source, target = _MAPPINGS[kind]
        return exp.Anonymous(
            this="translateUTF8",
            expressions=[argument, exp.Literal.string(source), exp.Literal.string(target)],
        )

    # Innermost first (a depth-first walk reversed), so a fold within a fold is written too.
    for node in reversed(list(tree.find_all(exp.Lower, exp.Upper, bfs=False))):
        written = fold(node)
        if node is tree:
            return written
        node.replace(written)
    return tree
