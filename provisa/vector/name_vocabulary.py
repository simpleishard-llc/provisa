# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6b1d2e-8a47-4c19-9e0b-5d2c7a41f8e3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 KEYWORD SEARCH: the names a search's words are corrected to, held in memory.

The names are those the text scan links (``_entity_text.load_patterns``): every name an entity's
hub rows hold and every alias of the entity, and every glossary term's own name (a synonym is a
term of its own, seen by its own domains). Each is split into its words (:func:`name_words`: never
an ordinary word, unless it is the whole name), and each word is held with what holds it: an
entity (by its name) or a term (by its id).

They are read once per model build of an org environment (:func:`held`, keyed by the schema
version a build moves) and kept, so a search reads nothing for them. A reader sees an entity's
names where it reads every column that entity's names come from whole (its rule on the hub and
values views withholds no row, ``entities.governance.names_shown``), and a term where it may read the glossary and the term is in its domains
(``glossary.readable_term``): a correction is only ever to a name the reader may see, so it never
reveals one (:class:`ReaderNames`).
"""

# Requirements: REQ-2282

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from provisa.entities.text.patterns import PatternList

#: What holds a name word: an entity's names (by the entity's name) or a term (by its id).
ENTITY = "entity"
TERM = "term"
Owner = tuple[str, str]

#: The columns of an entity's views a reader must read plainly to see its names: the hub's name
#: columns and the values view's value (where the hub rows' other names are, its aliases' among
#: them).
HUB_NAME_COLUMNS = ("norm_name", "display_name")
VALUE_NAME_COLUMNS = ("value",)


def name_words(name: str) -> list[str]:
    """The words of ``name`` a search's word may be corrected to, never an ordinary word: a name of
    one word whole (Acme, Shipment), and of a longer name only the words no dictionary lists
    (microsoft of Microsoft Corporation, not corporation); each as long as a word a keyword search
    looks for (``text_search.MIN_WORD``) and not a common word."""
    from provisa.vector.common_words import COMMON_WORDS
    from provisa.vector.text_search import MIN_WORD, _forms, _tokens

    tokens = _tokens(name.lower())
    kept = [w for w in tokens if len(w) >= MIN_WORD and w not in COMMON_WORDS]
    if len(tokens) == 1:
        return kept
    return [w for w in kept if not _forms(w)[1]]


@dataclass(frozen=True)
class HeldNames:
    """Every name word, by its length, with what holds it; and each term's domains."""

    by_length: Mapping[int, Mapping[str, frozenset[Owner]]]
    term_domains: Mapping[str, frozenset[str]]

    @classmethod
    def of(cls, patterns: "PatternList", term_domains: Mapping[int, Iterable[str]]) -> "HeldNames":
        """The entity names of ``patterns`` and its terms' own names, ``term_domains`` each term's
        domains (``glossary.term_domains``: a term absent has none)."""
        from provisa.entities.text.patterns import ENTITY as ENTITY_PATTERN

        owners: dict[str, set[Owner]] = {}
        for p in patterns.patterns:
            if p.key.kind == ENTITY_PATTERN and p.key.entity is not None:
                for word in name_words(p.phrase):
                    owners.setdefault(word, set()).add((ENTITY, p.key.entity))
        for term_id, name in patterns.term_names.items():
            for word in name_words(name):
                owners.setdefault(word, set()).add((TERM, term_id))
        by_length: dict[int, dict[str, frozenset[Owner]]] = {}
        for word, held in owners.items():
            by_length.setdefault(len(word), {})[word] = frozenset(held)
        return cls(
            by_length,
            {
                term_id: frozenset(str(d) for d in term_domains.get(int(term_id), ()))
                for term_id in patterns.term_names
            },
        )


class ReaderNames:
    """The words of :class:`HeldNames` one reader sees: those held by an entity of ``entities``
    or a term of ``terms`` (``text_search.KnownNames``)."""

    def __init__(self, held: HeldNames, entities: frozenset[str], terms: frozenset[str]) -> None:
        self._held = held
        self._seen = frozenset({(ENTITY, e) for e in entities} | {(TERM, t) for t in terms})

    def _sees(self, owners: frozenset[Owner]) -> bool:
        return not owners.isdisjoint(self._seen)

    def of_length(self, length: int) -> Iterator[str]:
        for word, owners in self._held.by_length.get(length, {}).items():
            if self._sees(owners):
                yield word

    def sees(self, word: str) -> bool:
        owners = self._held.by_length.get(len(word), {}).get(word)
        return owners is not None and self._sees(owners)


def readable_entities(state: Any, role: str) -> frozenset[str]:
    """The entities whose names ``role`` sees: those of whose hub and values views it may see every
    name (``governance.names_shown``: it reads every source of the entity whole, and no other row
    rule may hide a row whose name a correction would tell), their name columns plain. The names
    are held without which view holds each, so both."""
    from provisa.api.catalog_commands import _role_governance
    from provisa.api.mcp.column_state import column_state
    from provisa.entities.governance import names_shown
    from provisa.entities.served import HUB, VALUES, served_ids

    gov = _role_governance(state, role)
    served = served_ids(state.tables)

    def whole(kind: str, entity: str, columns: tuple[str, ...]) -> bool:
        table_id = served.get((kind, entity))
        return (
            table_id is not None
            and names_shown(state, role, gov, table_id, columns)
            and all(column_state(gov, table_id, c) == "plain" for c in columns)
        )

    return frozenset(
        entity
        for kind, entity in served
        if kind == HUB
        and whole(HUB, entity, HUB_NAME_COLUMNS)
        and whole(VALUES, entity, VALUE_NAME_COLUMNS)
    )


def readable_terms(state: Any, role: str, held: HeldNames) -> frozenset[str]:
    """The terms ``role`` may read: none without the glossary read right, else those in its
    domains (``glossary.readable_term``)."""
    from provisa.core.glossary import readable_term
    from provisa.reference_library.retrieve import role_domains
    from provisa.security.rights import Capability, capabilities_for_claims

    if Capability.GLOSSARY_READ.value not in capabilities_for_claims([role], state.roles):
        return frozenset()
    allowed = role_domains(state, role)
    return frozenset(
        t for t, domains in held.term_domains.items() if readable_term(allowed, domains)
    )


#: Each org environment's names, with the model they were read under: the process start
#: (``schema_boot_id``) and its schema version (REQ-1877).
_HELD: dict[tuple[str, str], tuple[tuple[str, int], HeldNames]] = {}
_GUARD = threading.Lock()


def _bound() -> tuple[str, str]:
    from provisa.core.request_context import active_env, require_current_org

    return require_current_org(), active_env()


async def held(state: Any) -> HeldNames:
    """The bound org environment's names, read once for each model in force."""
    from provisa.api._entity_text import load_patterns
    from provisa.core.repositories.glossary import term_domains

    key, version = _bound(), (state.schema_boot_id, state.schema_version)
    with _GUARD:
        found = _HELD.get(key)
    if found is not None and found[0] == version:
        return found[1]
    async with state.model_db.acquire() as conn:
        patterns = await load_patterns(state, conn)
        domains = await term_domains(conn)
    # Off the loop: splitting the names reads the dictionary.
    names = await asyncio.to_thread(HeldNames.of, patterns, domains)
    with _GUARD:
        _HELD[key] = (version, names)
    return names


async def names_for(state: Any, role: str) -> ReaderNames:  # REQ-2282
    """The name words ``role`` sees (:class:`ReaderNames`)."""
    names = await held(state)
    return ReaderNames(names, readable_entities(state, role), readable_terms(state, role, names))
