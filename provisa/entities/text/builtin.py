# Copyright (c) 2026 Kenneth Stott
# Canary: 730321bd-43e9-4157-9463-698351911489
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282: the types of name the statistical model detects in prose.

The names found of a type are recorded under its key (``text_person``, ``text_organization``,
``text_place`` for the model's GPE, LOC and FAC, ``text_product`` and the rest), normalized by the
type's standard name rules. The key is no entity (amended 2026-12-27, A TEXT ENTITY IS A TERM): the
first name added to a type creates a glossary term for it and makes that an entity
(:mod:`.type_entities`), and the type's names are its rows. The keys are reserved, so no term's
entity is named one.
"""

# Requirements: REQ-2282

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from provisa.entities.normalize import NAME_RULES

PREFIX = "text_"

#: REQ-2282: "normalized by the type's standard name normalizer": an organization folds case,
#: punctuation and legal suffixes (``normalize.NAME_RULES``); every other type trims, collapses
#: whitespace and lowercases.
PLAIN_RULES: tuple[str, ...] = ("trim", "collapse_whitespace", "lowercase")

ADD = "add"
REVIEW = "review"
IGNORE = "ignore"


@dataclass(frozen=True)
class BuiltinType:
    """One type: its key, the model's labels it gathers, its handling when the org sets none, its
    name rules, and the standard definition of the term created for it."""

    key: str
    labels: tuple[str, ...]
    default: str
    name_rules: tuple[str, ...]
    definition: str

    @property
    def entity(self) -> str:
        """The key its found names are recorded under."""
        return f"{PREFIX}{self.key}"

    @property
    def term_name(self) -> str:
        """The type's plain name, which the term created for it takes (REQ-1844: lowercase)."""
        return self.key.replace("_", " ")

    @property
    def separate_name(self) -> str:
        """The name of a term created for it beside another that holds its plain name."""
        return f"{self.term_name} (from text)"


def _types() -> tuple[BuiltinType, ...]:
    listed = (
        # REQ-2282 (amended 2026-12-02): "By default organization, person, place and product add
        # the names they find and every other type is ignored".
        ("person", ("PERSON",), ADD, PLAIN_RULES, "A named individual."),
        (
            "organization",
            ("ORG",),
            ADD,
            NAME_RULES,
            "A named company, agency, institution or other body of people.",
        ),
        (
            "place",
            ("GPE", "LOC", "FAC"),
            ADD,
            PLAIN_RULES,
            "A named location: a country, city, region, natural feature, building or other site.",
        ),
        ("product", ("PRODUCT",), ADD, PLAIN_RULES, "A named good or service."),
        (
            "group",
            ("NORP",),
            IGNORE,
            PLAIN_RULES,
            "A named nationality, religious group or political group.",
        ),
        ("event", ("EVENT",), IGNORE, PLAIN_RULES, "A named occurrence."),
        (
            "work_of_art",
            ("WORK_OF_ART",),
            IGNORE,
            PLAIN_RULES,
            "A titled book, song, film or other creative work.",
        ),
        ("law", ("LAW",), IGNORE, PLAIN_RULES, "A named law, treaty or other legal document."),
        ("language", ("LANGUAGE",), IGNORE, PLAIN_RULES, "A named language."),
    )
    return tuple(BuiltinType(*row) for row in listed)


TYPES: tuple[BuiltinType, ...] = _types()
BY_KEY: dict[str, BuiltinType] = {t.key: t for t in TYPES}
BY_ENTITY: dict[str, BuiltinType] = {t.entity: t for t in TYPES}
BY_LABEL: dict[str, BuiltinType] = {label: t for t in TYPES for label in t.labels}


def definition_generated(entity: Mapping[str, Any] | None) -> bool:
    """Whether the definition of ``entity``'s term is the standard one its type gave it, not edited
    since; False for a term no type made."""
    if entity is None or not entity["text_term"]:
        return False
    return entity["definition"] == BY_KEY[entity["text_type"]].definition


def is_builtin(name: str) -> bool:
    """Whether ``name`` is a type's key (reserved: no term's entity takes it)."""
    return name in BY_ENTITY
