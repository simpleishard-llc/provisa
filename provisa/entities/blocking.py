# Copyright (c) 2026 Kenneth Stott
# Canary: f496f183-39c6-4443-ad01-1ed7a4577f49
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2374: blocking keys, so fuzzy matching compares rows only within blocks.

A blocking key is an expression over a row's normalized value of one role. Two rows share a
block when one of the entity's keys gives both the same value, and a fuzzy candidate pair (a row
and another hub row) is found by an equi-join on that value, never by comparing every row with
every hub row. A block holding more rows than the entity's block size limit is never compared:
it is reported, with its key, its value and its size. Exact matches need no blocking.

Keys, written as an entity declares them:

* ``prefix:<n>``: a name's first n characters;
* ``phonetic``: a name's Soundex-style key: its first letter, then up to three digits coding its
  consonants by sound (h and w dropped, a run of one code once, vowels dropped);
* ``first_token`` and ``last_token``: a name's first and last word;
* ``identifier_prefix:<kind>:<n>``: the first n characters of an identifier of ``kind``.

An entity that declares no keys uses its roles' defaults (:data:`ROLE_DEFAULTS`).
"""

# Requirements: REQ-2374

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from sqlglot import exp

from provisa.entities.model import EntityRefused
from provisa.entities.sql_tree import concat, func, lit, num

#: REQ-2374: the keys an entity that declares none blocks by, by the role of its groundings. A
#: name blocks by its phonetic key and its first word; an identifier matches exactly, and exact
#: matches need no blocking.
ROLE_DEFAULTS: dict[str, tuple[str, ...]] = {
    "name": ("phonetic", "first_token"),
    "identifier": (),
    "attribute": (),
    # REQ-2281 (amended 2026-12-03): an alias is matched as the name it maps to, so it blocks
    # nothing of its own.
    "alias": (),
    # REQ-2281 (amended 2026-12-03): an authoritative key is never compared, so it blocks nothing.
    "key": (),
    # REQ-2281 (amended 2026-12-07): a locator source's rows join by their relationship alone.
    "locator": (),
}

_NAME_KEYS: frozenset[str] = frozenset({"phonetic", "first_token", "last_token"})

# Soundex's consonant classes: each letter of the first string codes as the digit under it.
_SOUND_LETTERS = "bfpvcgjkqsxzdtlmnr"
_SOUND_CODES = "111122222222334556"


@dataclass(frozen=True)
class BlockingKey:
    """One parsed blocking key: as declared, the role whose values it reads, the identifier kind
    it reads (an ``identifier_prefix`` key's), and its prefix length (a prefix key's)."""

    spec: str
    role: str
    kind: str | None = None
    length: int | None = None

    def expr(self, value: exp.Expr) -> exp.Expr:
        """The key's value for normalized value ``value``, in PostgreSQL form."""
        if self.length is not None:
            return func("substr", value, num(1), num(self.length))
        if self.spec == "first_token":
            return func("split_part", value, lit(" "), num(1))
        if self.spec == "last_token":
            return func("regexp_replace", value, lit("^.* "), lit(""), lit("g"))
        return phonetic_expr(value)


def phonetic_expr(value: exp.Expr) -> exp.Expr:
    """REQ-2374: ``value``'s Soundex-style key: its first letter, then up to three digits.

    Written with ``translate`` and two ``regexp_replace`` calls, never a deep nest of
    ``regexp_replace`` or ``replace``: the transpiler rewrites each of those for the serving
    engine by copying its argument, so a nest of them grows the statement exponentially. A run of
    one code is collapsed by one pattern whose groups name each code."""

    def letters() -> exp.Expr:
        return func("regexp_replace", func("lower", value.copy()), lit("[^a-z]"), lit(""), lit("g"))

    dropped = func("translate", func("substr", letters(), num(2)), lit("hw"), lit(""))
    coded = func("translate", dropped, lit(_SOUND_LETTERS), lit(_SOUND_CODES))
    codes = sorted(set(_SOUND_CODES))
    runs = "|".join(f"({c}){c}+" for c in codes)
    groups = "".join(f"\\{i}" for i in range(1, len(codes) + 1))
    collapsed = func("regexp_replace", coded, lit(runs), lit(groups), lit("g"))
    vowelless = func("translate", collapsed, lit("aeiouy"), lit(""))
    return concat(
        [func("substr", letters(), num(1), num(1)), func("substr", vowelless, num(1), num(3))]
    )


def _refused(spec: str) -> EntityRefused:
    return EntityRefused(
        f"Unknown blocking key {spec!r}: it is prefix:<n>, phonetic, first_token, last_token or "
        "identifier_prefix:<kind>:<n>",
        "entity.bad_blocking_key",
        key=spec,
    )


def _length(spec: str, text: str) -> int:
    if not text.isdigit() or int(text) < 1:
        raise _refused(spec)
    return int(text)


def parse_key(spec: str) -> BlockingKey:
    """``spec`` parsed; an unknown key is refused by name."""
    if spec in _NAME_KEYS:
        return BlockingKey(spec, "name")
    head, _, tail = spec.partition(":")
    if head == "prefix" and tail:
        return BlockingKey(spec, "name", length=_length(spec, tail))
    if head == "identifier_prefix":
        kind, _, n = tail.rpartition(":")
        if kind:
            return BlockingKey(spec, "identifier", kind=kind, length=_length(spec, n))
    raise _refused(spec)


def validate_keys(specs: Iterable[str]) -> tuple[str, ...]:
    """An entity's declared keys, each known, once each, in the order declared. An empty list is
    refused: an entity blocking by nothing would compare no pair; it declares none (null) to block
    by its roles' defaults."""
    listed = list(dict.fromkeys(specs))
    if not listed:
        raise EntityRefused(
            "An entity's blocking keys name at least one key; declare none to use its roles' "
            "defaults",
            "entity.no_blocking_keys",
        )
    for spec in listed:
        parse_key(spec)
    return tuple(listed)


def effective_keys(declared: tuple[str, ...] | None, roles: Iterable[str]) -> list[BlockingKey]:
    """The keys an entity blocks by: its declared ones, else its roles' defaults."""
    if declared is not None:
        return [parse_key(s) for s in declared]
    specs = dict.fromkeys(s for role in sorted(set(roles)) for s in ROLE_DEFAULTS[role])
    return [parse_key(s) for s in specs]
