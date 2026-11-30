# Copyright (c) 2026 Kenneth Stott
# Canary: f759c534-483c-4f46-bd22-1b481b3a425f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: what an entity is, and the names every part of the feature shares.

An entity is a glossary term the Entities domain has made a shared key: records across sources
that carry the same normalized value of a column tagged ``entity:<name>`` are the same thing. Its
hub (one row per resolved instance, a stable key) is a governed table of the Entities domain; each
source domain's link table maps that domain's values to hub keys with a score.
"""

# Requirements: REQ-2281

from __future__ import annotations

from dataclasses import dataclass, field

from provisa.core.domain_policy import ENTITIES_DOMAIN_ID

__all__ = [
    "DISCLOSURES",
    "ENTITIES_DOMAIN_ID",
    "ENTITY_TAG",
    "SURVIVORSHIP",
    "Entity",
    "EntityRefused",
    "entity_tag_id",
]

#: The system tag that declares a column a source of an entity (``entity:<name>``).
ENTITY_TAG = "entity"

#: REQ-2281 GOVERNANCE: how references in domains a reader cannot read are shown: as a count with
#: no names or values, or not at all.
DISCLOSURES: frozenset[str] = frozenset({"count", "hidden"})

#: REQ-2281: how the hub's canonical value is chosen among the values that resolve to one key: the
#: value from a record of the entity (a table whose tagged column is unique) first, the most
#: complete (longest) value, or the most recent: the value whose rows were dated last, where a
#: source declares the column that dates its rows (amended 2026-11-30); a value from a source that
#: declares none ranks after every dated one.
SURVIVORSHIP: frozenset[str] = frozenset({"preferred_source", "most_complete", "most_recent"})


def entity_tag_id(name: str) -> str:
    return f"{ENTITY_TAG}:{name}"


class EntityRefused(ValueError):
    """An entity change refused, with the API code and parameters that name why."""

    def __init__(self, message: str, code: str, **params: str | int | None) -> None:
        super().__init__(message)
        self.code = code
        self.params = params


@dataclass(frozen=True)
class Entity:
    """An entity as a build reads it: its name, its rules in canonical order, its aliases
    (normalized alias -> normalized canonical value), its negative aliases, its disclosure, its
    survivorship rule and its fuzzy-matching threshold."""

    name: str
    rules: tuple[str, ...] = ()
    aliases: dict[str, str] = field(default_factory=dict)
    negative_aliases: frozenset[str] = frozenset()
    disclosure: str = "count"
    survivorship: str = "preferred_source"
    #: REQ-2281 MATCHING: the similarity at or above which a value is also written as a scored
    #: candidate of another hub entity; None: no fuzzy matching. A candidate never merges.
    fuzzy_threshold: float | None = None
