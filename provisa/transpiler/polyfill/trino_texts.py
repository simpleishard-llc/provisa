# Copyright (c) 2026 Kenneth Stott
# Canary: 6c3e8a52-1f94-4d7b-a2c0-b58e9d14f7a3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Text functions Trino answered otherwise at an edge (REQ-2236; the function support measure,
run 44670380355, REQ-2171).

position(text, text) called by its name is textpos(string, substring): position(B IN A) is
PostgreSQL's grammar for position(A, B). The call by name reached Trino as its POSITION(a, b),
which reads the first as the substring (position('', 'abc') answered 1, PostgreSQL 0).

replace(string, '', to): PostgreSQL leaves the string as it is where the text to replace is empty;
Trino's replace puts the replacement between every character.

split_part(string, delimiter, field): PostgreSQL answers an empty text for a field past either end,
counts a negative field from the end, refuses field 0 (22023) and reads the whole string as the one
field of an empty delimiter. Trino's split_part is NULL past the end and an error for the others, so
the field is taken of its split."""

# Requirements: REQ-2236, REQ-2171

from __future__ import annotations

import sqlglot.expressions as exp

from provisa.transpiler.pg_forms_types import fails
from provisa.transpiler.polyfill import trino
from provisa.transpiler.polyfill.grid import Feature, Limitation, Rule, Side
from provisa.transpiler.polyfill.notation import Rewrite

FAMILY = "texts on Trino"
#: The types of position's other overloads (byteapos, bitposition), which this row does not read.
_NOT_TEXT = frozenset({"bytea", "bit", "bit varying"})


def position_called(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """position(string, substring) called by its name: Trino's strpos of the two in that order."""
    if not isinstance(node, exp.Anonymous) or node.name.lower() != "position":
        return None
    if len(node.expressions) != 2:  # noqa: PLR2004 -- textpos takes two
        return None
    string, substring = node.expressions
    if any(trino.said(arg) in _NOT_TEXT for arg in node.expressions):
        return None  # bytea's and bit's position: strpos takes neither
    return trino.written("strpos($a, $b)", "position($a, $b)", {"a": string, "b": substring})


def replaced(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """replace(string, from, to): the string as it is where ``from`` is empty; strict."""
    call = trino.called(node)
    if call is None or "replace" not in call[0] or len(call[1]) != 3:  # noqa: PLR2004
        return None
    string, old, new = call[1]
    if _text(old) not in (None, "") and _text(new) is not None:
        # A text to replace that is not empty and a replacement that is not NULL: Trino's replace,
        # strict as PostgreSQL's, answers as it does.
        return trino.written(
            "replace($a, $b, $c)", "replace($a, $b, $c)", {"a": string, "b": old, "c": new}
        )
    form = "CASE WHEN $c IS NULL THEN NULL WHEN $b = '' THEN $a ELSE replace($a, $b, $c) END"
    return trino.written(form, "replace($a, $b, $c)", {"a": string, "b": old, "c": new})


#: split_part's field of the text's split, which has one of a delimiter that is not empty.
_PART = "COALESCE(ELEMENT_AT(SPLIT($a, $b), $n), '')"
#: The field where no literal says both the delimiter and the field (varlena.c's split_part): strict
#: before it reads the field, and field 0 refused before the texts are read.
# REQ-913: template text forms of constant pieces, authored once
_ANY_PART = (
    "CASE WHEN $a IS NULL OR $b IS NULL OR $n IS NULL THEN CAST(NULL AS VARCHAR) "
    f"WHEN $n = 0 THEN {fails('22023', 'field position must not be zero', 'VARCHAR')} "
    "WHEN $b = '' THEN CASE WHEN $n IN (1, -1) THEN $a ELSE '' END "
    f"ELSE {_PART} END"
)
# REQ-913: template text forms of constant pieces, authored once
_SAID_PART = f"CASE WHEN $a IS NULL THEN CAST(NULL AS VARCHAR) ELSE {_PART} END"
#: The furthest field, from either end, that :func:`_padded_part` writes the empty texts of.
_PADDED_TO = 10


def parted(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """split_part(string, delimiter, field): the field of the string's split, '' past either end.
    A negative field counts from the end, field 0 is PostgreSQL's 22023, and it is strict."""
    call = trino.called(node)
    if call is None or "split_part" not in call[0] or len(call[1]) != 3:  # noqa: PLR2004
        return None
    string, delimiter, field = call[1]
    said = _integer(field)
    if not _text(delimiter) or not said:
        form = _ANY_PART
    elif abs(said) <= _PADDED_TO:
        form = _padded_part(said)
    else:
        form = _SAID_PART
    return trino.written(form, "split_part($a, $b, $n)", {"a": string, "b": delimiter, "n": field})


def _padded_part(field: int) -> str:
    """The field a literal says of a delimiter a literal says: the split holds one field at least,
    and the empty texts beside it are the fields past its end. The string is named once, so no
    lambda binds it, and a NULL string has no split."""
    split = "SPLIT($a, $b)"
    if abs(field) > 1:
        # REQ-913: template text forms of constant pieces, authored once
        empty = f"ARRAY[{', '.join(["''"] * (abs(field) - 1))}]"
        # REQ-913: template text forms of constant pieces, authored once
        split = f"CONCAT({split}, {empty})" if field > 0 else f"CONCAT({empty}, {split})"
    # REQ-913: template text forms of constant pieces, authored once
    return f"ELEMENT_AT({split}, $n)"


def _integer(node: exp.Expr) -> int | None:
    """The integer a literal says, signed or not (through a cast or parentheses); None for
    anything else."""
    sign = 1
    while isinstance(node, (exp.Paren, exp.Cast, exp.Neg)):
        sign = -sign if isinstance(node, exp.Neg) else sign
        node = node.this
    return sign * int(node.this) if isinstance(node, exp.Literal) and node.is_int else None


def _text(node: exp.Expr) -> str | None:
    """The text a string literal says (through a cast or parentheses); None for anything else."""
    while isinstance(node, (exp.Paren, exp.Cast)):
        node = node.this
    return node.this if isinstance(node, exp.Literal) and node.is_string else None


FEATURES: tuple[Feature, ...] = tuple(
    Feature(
        name,
        FAMILY,
        summary,
        read=Side(
            rules=(
                Rule(
                    None,
                    trino.on_trino(Rewrite(form, mentions=mentions, first=True, argued=True)),
                ),
            ),
            limitations=dict.fromkeys(trino.TRINO, (Limitation(stated),)),
        ),
    )
    for name, summary, form, mentions, stated in (
        (
            "position(text, text) on trino",
            "The place of a substring in a string, called by its name.",
            position_called,
            r"\bposition\b",
            "Called by its name, position(string, substring) is Trino's strpos of the two in "
            "that order, as PostgreSQL's textpos reads them.",
        ),
        (
            "replace(text, text, text) on trino",
            "A string with each occurrence of a text replaced.",
            replaced,
            r"\breplace\b",
            "An empty text to replace leaves the string as it is, as PostgreSQL's replace does.",
        ),
        (
            "split_part(text, text, integer) on trino",
            "A field of a text split at a delimiter.",
            parted,
            r"\bsplit_part\b",
            "A field past either end is an empty text, a negative field counts from the end, and "
            "field 0 is PostgreSQL's 22023, as PostgreSQL's split_part answers.",
        ),
    )
)

#: The family's place in the grid (polyfill.GRID): read before any row reads it as a value.
ORDER = 16
