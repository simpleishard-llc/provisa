# Copyright (c) 2026 Kenneth Stott
# Canary: 1039b74d-2097-4507-ae6f-ee4a1d4a9aef
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 PATTERNS: the custom pattern list, rebuilt each scan cycle. Three kinds, each keyed
to what a mention of it links to:

* ENTITY -- every name an in-service hub row holds (its canonical and display value and each name
  observation in its values table, normalized by the entity's name rules) and every confirmed
  alias of the entity, keyed to the hub row holding that name; an alias of a name no hub row holds
  is keyed by the key held for the hub row that name would be (:func:`unheld_names`, REQ-2394). A
  negative alias is never a pattern (REQ-2282, amended 2026-12-01).
* TERM -- every glossary term's name and its synonyms' names (``SYNONYM_OF`` edges, either way),
  keyed to the term's id.
* SCHEMA -- every registered table's and column's name and served alias, split at snake and camel
  case into words, lowercased, in singular and plural form, keyed to the table (its id) or the
  column (``<table id>.<column>``). A column name that is one word after that normalization
  matches only where its table's name appears in the same sentence (:attr:`PatternKey.one_word`).

A phrase is its lowercased words joined by single spaces; matching is on token boundaries
(:mod:`.matcher`), so a phrase never matches inside a longer word.
"""

# Requirements: REQ-2282

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

ENTITY = "entity"
TERM = "term"
TABLE = "table"
COLUMN = "column"
KINDS: tuple[str, ...] = (ENTITY, TERM, TABLE, COLUMN)

#: How sure a phrase match is: the name or value as written, or a singular/plural form of it.
EXACT_SCORE = 1.0
INFLECTED_SCORE = 0.9
#: A one-word column name, matched because its table's name is in the same sentence.
CO_OCCURRENCE_SCORE = 0.8


@dataclass(frozen=True)
class PatternKey:
    """What a mention links to: its kind, its key (hub key, term id, table id or
    ``<table id>.<column>``), the entity it is a value of (an ENTITY key's), the table a COLUMN
    key's column is in, and whether a COLUMN key's name is one word."""

    kind: str
    key: str
    entity: str | None = None
    table_id: int | None = None
    one_word: bool = False


@dataclass(frozen=True)
class Pattern:
    phrase: str
    key: PatternKey
    score: float = EXACT_SCORE
    #: Whether its entity holds the name only because a scan added it, so it is still a guess
    #: (REQ-2282, A KNOWN ENTITY WINS OVER A GUESS).
    guess: bool = False


@dataclass(frozen=True)
class Identifier:
    """An identifier a hub row holds: its kind (its grounding's key space), its value and the hub
    row's key. Looked for by :mod:`.identifiers`, not as a phrase."""

    kind: str
    value: str
    key: PatternKey


_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_NON_WORD = re.compile(r"[^0-9A-Za-z]+")
_SPACE = re.compile(r"\s+")


def phrase_of(text: str) -> str:
    """``text`` as a phrase: lowercased, its whitespace collapsed to single spaces."""
    return _SPACE.sub(" ", text.strip()).lower()


def split_name(name: str) -> list[str]:
    """A table or column name as lowercased words: split at snake case, camel case and every
    other non-alphanumeric character (``customerEmail``, ``customer_email`` -> customer email)."""
    words: list[str] = []
    for part in _NON_WORD.split(name):
        if part:
            words.extend(w.lower() for w in _CAMEL.split(part) if w)
    return words


def _plural(word: str) -> str:
    if re.search(r"[^aeiou]y$", word):
        return word[:-1] + "ies"
    if re.search(r"(s|x|z|ch|sh)$", word):
        return word + "es"
    return word + "s"


def _singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 3:
        return word[:-3] + "y"
    if re.search(r"(s|x|z|ch|sh)es$", word):
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss") and len(word) > 1:
        return word[:-1]
    return word


def forms(words: list[str]) -> dict[str, float]:
    """The phrases of a name's ``words``: as written, and with its last word singular and
    plural, each with its score (a form other than the one written scores less)."""
    if not words:
        return {}
    written = " ".join(words)
    out = {written: EXACT_SCORE}
    head, last = words[:-1], words[-1]
    for variant in (_singular(last), _plural(_singular(last))):
        phrase = " ".join([*head, variant])
        out.setdefault(phrase, INFLECTED_SCORE)
    return out


def name_identity(entity_name: str, normalized: str) -> str:
    """The identity of the hub row whose least node is the name ``normalized``, what its key is
    held against (REQ-2394; ``build.identity_expr`` over ``build.node_expr('name', None, ...)``):
    md5 of the entity's name, a bar and the name node ``n||<value>``. Never a key itself."""
    node = f"n||{normalized}"
    return hashlib.md5(f"{entity_name}|{node}".encode(), usedforsecurity=False).hexdigest()


@dataclass(frozen=True)
class EntityValues:
    """An entity as the pattern list reads it: its in-service hub rows (hub key, canonical value,
    display value), every name those rows hold (hub key, normalized name: the name observations of
    its values table), its aliases (normalized alias -> normalized canonical value), its negative
    aliases and the hub key held for each name an alias stands for that no row holds
    (:func:`unheld_names`)."""

    name: str
    rows: tuple[tuple[str, str, str], ...] = ()
    names: tuple[tuple[str, str], ...] = ()
    aliases: dict[str, str] = field(default_factory=dict)
    negative_aliases: frozenset[str] = frozenset()
    unheld: dict[str, str] = field(default_factory=dict)
    #: The normalized names it holds only because a scan added them.
    guessed: frozenset[str] = frozenset()
    #: The identifiers its in-service hub rows hold: hub key, kind, value.
    identifiers: tuple[tuple[str, str, str], ...] = ()


@dataclass(frozen=True)
class GlossaryTerm:
    id: int
    name: str
    synonyms: tuple[str, ...] = ()


@dataclass(frozen=True)
class SchemaTable:
    """A registered table: its id, name and alias, and its columns (name, alias)."""

    table_id: int
    name: str
    alias: str | None = None
    columns: tuple[tuple[str, str | None], ...] = ()


#: REQ-2394: how a hub key was written before keys were random. No identity holds one: a hub row a
#: build of before then wrote has one until its entity is built again.
FORMER_KEY = "^[0-9a-f]{32}$"


def _former(key: str) -> bool:
    return re.match(FORMER_KEY, key) is not None


def unheld_names(
    rows: Iterable[tuple[str, str, str]],
    names: Iterable[tuple[str, str]],
    aliases: dict[str, str],
) -> list[str]:
    """The names ``aliases`` stand for that no hub row of the entity (:class:`EntityValues`'s
    ``rows`` and ``names``) holds under a key of its identity (:data:`FORMER_KEY`)."""
    held = {canonical for key, canonical, _ in rows if not _former(key)}
    held |= {name for key, name in names if not _former(key)}
    return sorted(set(aliases.values()) - held)


def entity_patterns(entity: EntityValues) -> list[Pattern]:
    """The patterns of ``entity``'s names and aliases. A hub row under a key no identity holds
    (:data:`FORMER_KEY`) is none: its names are patterns once its entity is built again."""
    negatives = {phrase_of(n) for n in entity.negative_aliases}
    out: list[Pattern] = []
    # The hub rows holding each normalized name: an alias stands for every row its name is a name of.
    keys: dict[str, set[str]] = {}
    for key, canonical, display in entity.rows:
        if _former(key):
            continue
        keys.setdefault(canonical, set()).add(key)
        guess = canonical in entity.guessed
        for value in (canonical, display):
            out.append(
                Pattern(phrase_of(value), PatternKey(ENTITY, key, entity=entity.name), guess=guess)
            )
    for key, name in entity.names:
        if _former(key):
            continue
        keys.setdefault(name, set()).add(key)
        out.append(
            Pattern(
                phrase_of(name),
                PatternKey(ENTITY, key, entity=entity.name),
                guess=name in entity.guessed,
            )
        )
    for alias, canonical in entity.aliases.items():
        for key in sorted(keys[canonical] if canonical in keys else {entity.unheld[canonical]}):
            out.append(Pattern(phrase_of(alias), PatternKey(ENTITY, key, entity=entity.name)))
    return [p for p in out if p.phrase and p.phrase not in negatives]


def entity_identifiers(entity: EntityValues) -> list[Identifier]:
    """The identifiers of ``entity``'s hub rows, none of a row under a key no identity holds."""
    return [
        Identifier(kind, value, PatternKey(ENTITY, key, entity=entity.name))
        for key, kind, value in sorted(entity.identifiers)
        if not _former(key)
    ]


def term_patterns(term: GlossaryTerm) -> list[Pattern]:
    key = PatternKey(TERM, str(term.id))
    return [Pattern(phrase_of(n), key) for n in (term.name, *term.synonyms) if phrase_of(n)]


def schema_patterns(table: SchemaTable) -> list[Pattern]:
    out: list[Pattern] = []
    table_key = PatternKey(TABLE, str(table.table_id))
    for name in (table.name, table.alias):
        if name:
            out.extend(Pattern(p, table_key, s) for p, s in forms(split_name(name)).items())
    for column, alias in table.columns:
        words = split_name(column)
        key = PatternKey(
            COLUMN, f"{table.table_id}.{column}", table_id=table.table_id, one_word=len(words) == 1
        )
        out.extend(Pattern(p, key, s) for p, s in forms(words).items())
        if alias:
            alias_words = split_name(alias)
            alias_key = PatternKey(
                COLUMN,
                key.key,
                table_id=table.table_id,
                one_word=len(alias_words) == 1,
            )
            out.extend(Pattern(p, alias_key, s) for p, s in forms(alias_words).items())
    return out


@dataclass(frozen=True)
class PatternList:
    """One cycle's patterns, and the names each entity and term goes by (what a narrowed tag
    names)."""

    patterns: tuple[Pattern, ...]
    entity_names: frozenset[str] = frozenset()
    term_names: dict[str, str] = field(default_factory=dict)  # term id -> name
    identifiers: tuple[Identifier, ...] = ()

    @property
    def fingerprint(self) -> str:
        """Changes when any pattern does: part of every item's scan fingerprint."""
        listed = sorted(
            (p.phrase, p.key.kind, p.key.key, p.key.entity or "", p.key.one_word, p.score, p.guess)
            for p in self.patterns
        )
        held = [(i.kind, i.value, i.key.key, i.key.entity) for i in self.identifiers]
        return hashlib.sha256(repr([*listed, *held]).encode()).hexdigest()

    def table_phrases(self, table_id: int) -> frozenset[str]:
        """The phrases a table goes by: what a one-word column name of it needs in its sentence."""
        key = str(table_id)
        return frozenset(
            p.phrase for p in self.patterns if p.key.kind == TABLE and p.key.key == key
        )

    def narrowed(self, names: frozenset[str] | None) -> "PatternList":
        """The patterns a tag narrowed to ``names`` searches: those of the entities and terms
        named, and no schema pattern; every pattern for the bare tag."""
        if names is None:
            return self
        kept = tuple(
            p
            for p in self.patterns
            if (p.key.kind == ENTITY and p.key.entity in names)
            or (p.key.kind == TERM and self.term_names.get(p.key.key) in names)
        )
        identifiers = tuple(i for i in self.identifiers if i.key.entity in names)
        return PatternList(kept, self.entity_names, self.term_names, identifiers)


def build(
    entities: Iterable[EntityValues],
    terms: Iterable[GlossaryTerm],
    tables: Iterable[SchemaTable],
) -> PatternList:
    listed_entities = list(entities)
    listed_terms = list(terms)
    patterns: list[Pattern] = []
    for e in listed_entities:
        patterns.extend(entity_patterns(e))
    for t in listed_terms:
        patterns.extend(term_patterns(t))
    for table in tables:
        patterns.extend(schema_patterns(table))
    # One pattern per phrase and key: a known name's before a guess, then the highest-scoring form.
    best: dict[tuple[str, PatternKey], Pattern] = {}
    for p in patterns:
        held = best.get((p.phrase, p.key))
        if held is None or (not p.guess, p.score) > (not held.guess, held.score):
            best[(p.phrase, p.key)] = p
    return PatternList(
        tuple(best[k] for k in sorted(best, key=lambda k: (k[0], k[1].kind, k[1].key))),
        frozenset(e.name for e in listed_entities),
        {str(t.id): t.name for t in listed_terms},
        tuple(i for e in listed_entities for i in entity_identifiers(e)),
    )
