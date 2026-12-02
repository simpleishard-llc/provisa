# Copyright (c) 2026 Kenneth Stott
# Canary: 730321bd-43e9-4157-9463-698351911489
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-02) BUILT-IN TEXT ENTITIES.

Each type the statistical model detects in prose is a built-in text entity of its own, with no
entity to make first: ``text_person``, ``text_organization``, ``text_place`` (the model's GPE, LOC
and FAC), ``text_product`` and the rest. Its hub rows are the distinct normalized names found,
normalized by the type's standard name rules and merged by the normal build
(``build.Resolution`` over ``build.found_observations``): one hub row per name, keyed as the build
mints it (``patterns.hub_key``), each with links to every mention in its domain's link table.

A built-in entity has no glossary term. Its hub and values tables are numbered from a term id of
its own, above any glossary term's (:data:`TERM_BASE`), so they never collide with a term-based
entity's; its name (``text_<type>``) is reserved, so no term-based entity takes it.
"""

# Requirements: REQ-2282

from __future__ import annotations

from dataclasses import dataclass

from provisa.entities.model import Entity
from provisa.entities.normalize import NAME_RULES

PREFIX = "text_"
#: The term id a built-in entity's hub and values tables are numbered from (``served.hub_table_id``):
#: above any glossary term id, below the values tables' numbering (``served._VALUES_ID_BASE``).
TERM_BASE = 1 << 36

#: REQ-2282: "normalized by the type's standard name normalizer": an organization folds case,
#: punctuation and legal suffixes (``normalize.NAME_RULES``); every other type trims, collapses
#: whitespace and lowercases.
PLAIN_RULES: tuple[str, ...] = ("trim", "collapse_whitespace", "lowercase")

ADD = "add"
REVIEW = "review"
IGNORE = "ignore"


@dataclass(frozen=True)
class BuiltinType:
    """One built-in text entity: its type key, the model's labels it gathers, its handling when
    the org sets none, and its name rules."""

    key: str
    labels: tuple[str, ...]
    default: str
    name_rules: tuple[str, ...]
    index: int

    @property
    def entity(self) -> str:
        return f"{PREFIX}{self.key}"

    @property
    def term_id(self) -> int:
        return TERM_BASE + self.index

    def as_entity(self) -> Entity:
        """The entity as a build reads it: its name rules, nothing else declared."""
        return Entity(name=self.entity, name_rules=self.name_rules)


def _types() -> tuple[BuiltinType, ...]:
    listed = (
        # REQ-2282 (amended 2026-12-02): "By default organization, person, place and product add
        # the names they find and every other type is ignored".
        ("person", ("PERSON",), ADD, PLAIN_RULES),
        ("organization", ("ORG",), ADD, NAME_RULES),
        ("place", ("GPE", "LOC", "FAC"), ADD, PLAIN_RULES),
        ("product", ("PRODUCT",), ADD, PLAIN_RULES),
        ("group", ("NORP",), IGNORE, PLAIN_RULES),
        ("event", ("EVENT",), IGNORE, PLAIN_RULES),
        ("work_of_art", ("WORK_OF_ART",), IGNORE, PLAIN_RULES),
        ("law", ("LAW",), IGNORE, PLAIN_RULES),
        ("language", ("LANGUAGE",), IGNORE, PLAIN_RULES),
    )
    return tuple(
        BuiltinType(key, labels, default, rules, i)
        for i, (key, labels, default, rules) in enumerate(listed)
    )


TYPES: tuple[BuiltinType, ...] = _types()
BY_KEY: dict[str, BuiltinType] = {t.key: t for t in TYPES}
BY_ENTITY: dict[str, BuiltinType] = {t.entity: t for t in TYPES}
BY_LABEL: dict[str, BuiltinType] = {label: t for t in TYPES for label in t.labels}


def is_builtin(name: str) -> bool:
    """Whether ``name`` is a built-in text entity's (reserved: no term-based entity takes it)."""
    return name in BY_ENTITY


def served_rows() -> list[dict]:
    """Every built-in entity as the schema build's candidates read an entity (``name`` and
    ``term_id``): its hub and values tables are served once built."""
    return [{"name": t.entity, "term_id": t.term_id} for t in TYPES]
