# Copyright (c) 2026 Kenneth Stott
# Canary: ac2fefab-eafd-430c-9b8a-253dd1c279e9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-11-30) STATISTICAL TYPES: an org setting with a UI surface.

Each standard entity type of the statistical model may be mapped to one entity, and handled one
of four ways:

* ``ignore`` -- no mention is kept (every type with no setting, and the only handling a type with
  no mapped entity may have);
* ``link_only`` -- a mention links only to an existing hub row of the mapped entity, by its values
  or aliases, scored by the model's confidence;
* ``review`` -- also, an unmatched mention is offered to the entity's stewards to add as a hub row,
  with its count and examples;
* ``add`` -- an unmatched mention adds a hub row to the mapped entity, approved by default and
  marked found by the model; its link is scored by the model's confidence. It stays subject to
  exclusions and negative aliases.

Value types (:data:`.matcher.VALUE_TYPES`) are never offered. A tag narrowed to some entities
uses only the types mapped to them: it narrows the types, never widens them.

The setting is the org's ``text_scan`` block (``org_settings``): ``{"types": {<type>: {"entity":
<name>, "handling": <handling>}}, "placement": "server" | "remote", "budget": {<placement>:
<texts per cycle>}}``.
"""

# Requirements: REQ-2282

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from provisa.entities.text.matcher import ENTITY_TYPES, MODEL, VALUE_TYPES, Detected, Mention
from provisa.entities.text.patterns import ENTITY, PatternKey, hub_key, phrase_of

SETTINGS_KEY = "text_scan"
IGNORE = "ignore"
LINK_ONLY = "link_only"
REVIEW = "review"
ADD = "add"
HANDLINGS: tuple[str, ...] = (IGNORE, LINK_ONLY, REVIEW, ADD)

SERVER = "server"
REMOTE = "remote"
PLACEMENTS: tuple[str, ...] = (SERVER, REMOTE)
#: REQ-2282 COST: the model runs on the Provisa server "under a small scan budget that keeps it
#: workable"; this is that budget, in texts the scanner reads afresh per cycle, until the org sets
#: its own per placement.
DEFAULT_BUDGET: dict[str, int] = {SERVER: 200, REMOTE: 5000}


class SettingRefused(ValueError):
    """A ``text_scan`` setting refused, with the API code and parameters that name why."""

    def __init__(self, message: str, code: str, **params: str | int | None) -> None:
        super().__init__(message)
        self.code = code
        self.params = params


@dataclass(frozen=True)
class TypeSetting:
    entity: str | None
    handling: str


@dataclass(frozen=True)
class TextScanSettings:
    types: dict[str, TypeSetting]
    placement: str = SERVER
    budget: int = DEFAULT_BUDGET[SERVER]

    @property
    def fingerprint(self) -> str:
        """Changes when what the model's mentions become changes: part of the model
        fingerprint."""
        listed = sorted((t, s.entity or "", s.handling) for t, s in self.types.items())
        return hashlib.sha256(json.dumps(listed).encode()).hexdigest()

    def used(self, names: frozenset[str] | None) -> dict[str, TypeSetting]:
        """The types a target uses: every type not ignored, narrowed to those mapped to one of
        ``names`` (None: every one)."""
        return {
            t: s
            for t, s in self.types.items()
            if s.handling != IGNORE and (names is None or s.entity in names)
        }


def parse_settings(
    block: Mapping[str, Any] | None, entity_names: Iterable[str]
) -> TextScanSettings:
    """The org's ``text_scan`` block as settings, every part checked: a known, non-value type; a
    known handling; an entity that exists for every handling but ``ignore``; a known placement and
    a positive budget. ``None`` (the org set none): every type ignored, on the server."""
    raw = dict(block or {})
    known = set(entity_names)
    types: dict[str, TypeSetting] = {}
    for label, given in dict(raw.get("types") or {}).items():
        if label in VALUE_TYPES:
            raise SettingRefused(
                f"{label} is a value type, never used", "text_scan.value_type", type=label
            )
        if label not in ENTITY_TYPES:
            raise SettingRefused(
                f"{label!r} is not one of the model's entity types: {', '.join(ENTITY_TYPES)}",
                "text_scan.unknown_type",
                type=label,
            )
        handling = given.get("handling")
        if handling not in HANDLINGS:
            raise SettingRefused(
                f"Handling {handling!r} of {label} is not one of {', '.join(HANDLINGS)}",
                "text_scan.unknown_handling",
                type=label,
                handling=str(handling),
            )
        entity = given.get("entity") or None
        if handling != IGNORE and entity is None:
            raise SettingRefused(
                f"{label} has no mapped entity, so it can only be ignored",
                "text_scan.unmapped_type",
                type=label,
            )
        if entity is not None and entity not in known:
            raise SettingRefused(
                f"{label} is mapped to {entity!r}, which is no entity",
                "text_scan.unknown_entity",
                type=label,
                entity=entity,
            )
        types[label] = TypeSetting(entity, handling)
    placement = raw.get("placement") or SERVER
    if placement not in PLACEMENTS:
        raise SettingRefused(
            f"Placement {placement!r} is not one of {', '.join(PLACEMENTS)}",
            "text_scan.unknown_placement",
            placement=str(placement),
        )
    budgets = {**DEFAULT_BUDGET, **dict(raw.get("budget") or {})}
    budget = budgets[placement]
    if isinstance(budget, bool) or not isinstance(budget, int) or budget < 1:
        raise SettingRefused(
            f"The {placement} scan budget is a whole number of texts per cycle, not {budget!r}",
            "text_scan.bad_budget",
            placement=placement,
        )
    return TextScanSettings(types, placement, budget)


@dataclass(frozen=True)
class Proposal:
    """An unmatched mention of a type handled ``review`` or ``add``: offered to, or added for,
    its mapped entity."""

    entity: str
    surface: str
    confidence: float
    handling: str


@dataclass
class Outcome:
    mentions: list[Mention]
    proposals: list[Proposal]


def handle(
    detected: Iterable[Detected],
    used: Mapping[str, TypeSetting],
    lookup: Callable[[str, str], str | None],
) -> Outcome:
    """What the model's ``detected`` spans become under the ``used`` type settings. ``lookup``
    (entity, phrase) is the hub key the entity's values or aliases give the phrase, or None."""
    out = Outcome([], [])
    for d in detected:
        setting = used.get(d.label)
        if setting is None or d.label in VALUE_TYPES:
            continue
        assert setting.entity is not None  # parse_settings: a used type has a mapped entity
        key = lookup(setting.entity, phrase_of(d.text))
        if key is not None:
            out.mentions.append(
                Mention(PatternKey(ENTITY, key, entity=setting.entity), d.text, d.confidence, MODEL)
            )
        elif setting.handling in (REVIEW, ADD):
            out.proposals.append(Proposal(setting.entity, d.text, d.confidence, setting.handling))
    return out


def added_mentions(
    proposals: Iterable[Proposal],
    normalized: Mapping[tuple[str, str], str | None],
    negatives: Mapping[str, frozenset[str]],
    excluded: Mapping[str, frozenset[str]],
) -> list[Mention]:
    """The links of the ``add`` proposals: each to the hub key of its normalized value (by the
    entity's rules, ``normalized[(entity, surface)]``), scored by the model's confidence. A value
    that normalizes to nothing, a negative alias of the entity, and a hub key excluded whole are
    never linked."""
    out: list[Mention] = []
    for p in proposals:
        if p.handling != ADD:
            continue
        norm = normalized[(p.entity, p.surface)]
        if norm is None or norm in negatives.get(p.entity, frozenset()):
            continue
        key = hub_key(p.entity, norm)
        if key in excluded.get(p.entity, frozenset()):
            continue
        out.append(
            Mention(PatternKey(ENTITY, key, entity=p.entity), p.surface, p.confidence, MODEL)
        )
    return out
