# Copyright (c) 2026 Kenneth Stott
# Canary: ac2fefab-eafd-430c-9b8a-253dd1c279e9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-02) STATISTICAL TYPES: an org setting with a UI surface.

Each type the statistical model detects is a built-in text entity of its own (:mod:`.builtin`),
handled one of three ways:

* ``add`` -- each name it finds is a hub row of its text entity, approved by default and marked
  found by the model, its mention linked to that row by the model's confidence;
* ``review`` -- each name it finds is offered to the review list; once approved it is a hub row,
  and the next scan links its mentions (it is then one of the pattern list's names);
* ``ignore`` -- no mention is kept.

By default organization, person, place and product add and every other type is ignored. A type
may also be resolved against one table-based entity (organization against company): a mention
matching one of that entity's values or aliases links to that entity's hub row, and the rest stay
text-only rows or go to review as the handling says.

Value types (:data:`.matcher.VALUE_TYPES`) are never offered. A tag narrowed to some entities uses
only the types whose text entity or resolve-against entity it names: it narrows the types, never
widens them.

The setting is the org's ``text_scan`` block (``org_settings``): ``{"types": {<type>: {"handling":
<handling>, "resolve_against": <entity> | null}}, "placement": "server" | "remote", "budget":
{<placement>: <texts per cycle>}}``. A type the block leaves out takes its default.
"""

# Requirements: REQ-2282

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from provisa.entities.text.builtin import ADD, BY_KEY, BY_LABEL, IGNORE, REVIEW, TYPES, is_builtin
from provisa.entities.text.matcher import MODEL, VALUE_TYPES, Detected, Mention
from provisa.entities.text.patterns import ENTITY, PatternKey, phrase_of

__all__ = [
    "ADD",
    "DEFAULT_BUDGET",
    "HANDLINGS",
    "IGNORE",
    "PLACEMENTS",
    "REMOTE",
    "REVIEW",
    "SERVER",
    "SETTINGS_KEY",
    "Outcome",
    "Proposal",
    "SettingRefused",
    "TextScanSettings",
    "TypeSetting",
    "added_mentions",
    "default_types",
    "handle",
    "parse_settings",
]

SETTINGS_KEY = "text_scan"
HANDLINGS: tuple[str, ...] = (ADD, REVIEW, IGNORE)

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
    """A type's handling, and the table-based entity it also resolves against (None: none)."""

    handling: str
    resolve_against: str | None = None


def default_types() -> dict[str, TypeSetting]:
    """Every type at its default handling, resolving against no entity."""
    return {t.key: TypeSetting(t.default) for t in TYPES}


@dataclass(frozen=True)
class TextScanSettings:
    #: Every built-in type, by its key.
    types: dict[str, TypeSetting]
    placement: str = SERVER
    budget: int = DEFAULT_BUDGET[SERVER]

    @property
    def fingerprint(self) -> str:
        """Changes when what the model's mentions become changes: part of the model
        fingerprint."""
        listed = sorted((t, s.handling, s.resolve_against or "") for t, s in self.types.items())
        return hashlib.sha256(json.dumps(listed).encode()).hexdigest()

    def used(self, names: frozenset[str] | None) -> dict[str, TypeSetting]:
        """The types a target uses: every type not ignored, narrowed to those whose text entity
        or resolve-against entity is one of ``names`` (None: every one)."""
        return {
            key: s
            for key, s in self.types.items()
            if s.handling != IGNORE
            and (names is None or BY_KEY[key].entity in names or s.resolve_against in names)
        }


def parse_settings(
    block: Mapping[str, Any] | None, entity_names: Iterable[str]
) -> TextScanSettings:
    """The org's ``text_scan`` block as settings, every part checked: a known type (a value type
    never); a known handling; a resolve-against entity that is a table-based entity; a known
    placement and a positive budget. A type the block leaves out takes its default; ``None`` (the
    org set none): every type at its default, on the server."""
    raw = dict(block or {})
    known = set(entity_names)
    types = default_types()
    for key, given in dict(raw.get("types") or {}).items():
        if str(key).upper() in VALUE_TYPES:
            raise SettingRefused(
                f"{key} is a value type, never used", "text_scan.value_type", type=key
            )
        if key not in BY_KEY:
            raise SettingRefused(
                f"{key!r} is not one of the model's entity types: {', '.join(BY_KEY)}",
                "text_scan.unknown_type",
                type=key,
            )
        handling = given.get("handling")
        if handling not in HANDLINGS:
            raise SettingRefused(
                f"Handling {handling!r} of {key} is not one of {', '.join(HANDLINGS)}",
                "text_scan.unknown_handling",
                type=key,
                handling=str(handling),
            )
        against = given.get("resolve_against") or None
        if against is not None and (against not in known or is_builtin(against)):
            raise SettingRefused(
                f"{key} resolves against {against!r}, which is no table-based entity",
                "text_scan.unknown_entity",
                type=key,
                entity=against,
            )
        types[key] = TypeSetting(handling, against)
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
    """A name the model found for a text entity, under its type's handling (``add`` or
    ``review``), and its span in the text."""

    entity: str
    surface: str
    confidence: float
    handling: str
    span: tuple[int, int]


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
    (entity, phrase) is the hub key a table-based entity's values or aliases give the phrase, or
    None. A span of a type resolved against an entity whose row it matches links to that row; any
    other is a name of the type's text entity."""
    out = Outcome([], [])
    for d in detected:
        if d.label in VALUE_TYPES:
            continue
        builtin = BY_LABEL.get(d.label)
        setting = None if builtin is None else used.get(builtin.key)
        if builtin is None or setting is None:
            continue
        if setting.resolve_against is not None:
            key = lookup(setting.resolve_against, phrase_of(d.text))
            if key is not None:
                out.mentions.append(
                    Mention(
                        PatternKey(ENTITY, key, entity=setting.resolve_against),
                        d.text,
                        d.confidence,
                        d.span,
                        MODEL,
                    )
                )
                continue
        out.proposals.append(
            Proposal(builtin.entity, d.text, d.confidence, setting.handling, d.span)
        )
    return out


def added_names(
    proposals: Iterable[Proposal],
    normalized: Mapping[tuple[str, str], str | None],
    rejected: frozenset[tuple[str, str]] = frozenset(),
) -> dict[str, set[str]]:
    """The normalized names :func:`added_mentions` links to, by entity: each needs its hub row's
    key (REQ-2394)."""
    out: dict[str, set[str]] = {}
    for p in proposals:
        norm = normalized[(p.entity, p.surface)] if p.handling == ADD else None
        if norm is not None and (p.entity, norm) not in rejected:
            out.setdefault(p.entity, set()).add(norm)
    return out


def added_mentions(
    proposals: Iterable[Proposal],
    normalized: Mapping[tuple[str, str], str | None],
    keys: Mapping[tuple[str, str], str],
    rejected: frozenset[tuple[str, str]] = frozenset(),
) -> list[Mention]:
    """The links of the ``add`` proposals: each to the hub row of its normalized name (by the
    type's name rules, ``normalized[(entity, surface)]``; its key ``keys[(entity, normalized)]``,
    :func:`added_names`), scored by the model's confidence. A
    name that normalizes to nothing, and one a steward rejected (``rejected``: (entity,
    normalized)), is never linked."""
    out: list[Mention] = []
    for p in proposals:
        if p.handling != ADD:
            continue
        norm = normalized[(p.entity, p.surface)]
        if norm is None or (p.entity, norm) in rejected:
            continue
        out.append(
            Mention(
                PatternKey(ENTITY, keys[(p.entity, norm)], entity=p.entity),
                p.surface,
                p.confidence,
                p.span,
                MODEL,
            )
        )
    return out
