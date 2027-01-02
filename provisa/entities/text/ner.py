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

Each type the statistical model detects (:mod:`.builtin`) is handled one of three ways:

* ``add`` -- each name it finds is a hub row of the entity its type's names are rows of
  (:mod:`.type_entities`), approved by default and marked found by the model, its mention linked to
  that row by the model's confidence;
* ``review`` -- each name it finds is offered to the review list; once approved it is a hub row,
  and the next scan links its mentions (it is then one of the pattern list's names);
* ``ignore`` -- no mention is kept.

By default organization, person, place and product add and every other type is ignored. A type
may also be resolved against another entity (organization against company): a mention
matching one of that entity's values or aliases links to that entity's hub row, and the rest stay
text-only rows or go to review as the handling says.

Value types (:data:`.matcher.VALUE_TYPES`) are never offered. A tag narrowed to some entities uses
only the types whose text entity or resolve-against entity it names: it narrows the types, never
widens them.

The setting is the org's ``text_scan`` block (``org_settings``): ``{"types": {<type>: {"handling":
<handling>, "resolve_against": [<entity>, ...]}}, "placement": "server" | "remote", "budget":
{<placement>: <texts per cycle>}, "interval_minutes": <minutes from one cycle's start to the
next's>}``. A type the block leaves out takes its default.
"""

# Requirements: REQ-2282

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from provisa.entities.text.builtin import ADD, BY_KEY, BY_LABEL, IGNORE, REVIEW, TYPES, is_builtin
from provisa.entities.text.matcher import MODEL, VALUE_TYPES, Detected, Mention
from provisa.entities.text.patterns import ENTITY, PatternKey, phrase_of

__all__ = [
    "ADD",
    "DEFAULT_BUDGET",
    "DEFAULT_INTERVAL_MINUTES",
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
    "interval_of",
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
#: REQ-2282: how often a cycle starts until the org sets its own, and the longest it may set (a
#: year).
DEFAULT_INTERVAL_MINUTES = 5
MAX_INTERVAL_MINUTES = 525_600


class SettingRefused(ValueError):
    """A ``text_scan`` setting refused, with the API code and parameters that name why."""

    def __init__(self, message: str, code: str, **params: str | int | None) -> None:
        super().__init__(message)
        self.code = code
        self.params = params


@dataclass(frozen=True)
class TypeSetting:
    """A type's handling, and the table-based entities it also resolves against, in the order they
    are offered to a steward deciding a name that matched none."""

    handling: str
    resolve_against: tuple[str, ...] = ()


def default_types() -> dict[str, TypeSetting]:
    """Every type at its default handling, resolving against no entity."""
    return {t.key: TypeSetting(t.default) for t in TYPES}


@dataclass(frozen=True)
class TextScanSettings:
    #: Every built-in type, by its key.
    types: dict[str, TypeSetting]
    placement: str = SERVER
    budget: int = DEFAULT_BUDGET[SERVER]
    #: When a scan runs, never what it finds: no part of the fingerprint.
    interval_minutes: int = DEFAULT_INTERVAL_MINUTES
    #: The entities resolved against that take a row found in text: neither closed nor keyed.
    open: frozenset[str] = frozenset()
    #: The entity in service whose rows each type's names are, by the type's key (REQ-2282, amended
    #: 2026-12-27); a type none was made for has none.
    own: Mapping[str, str] = field(default_factory=dict)

    @property
    def fingerprint(self) -> str:
        """Changes when what the model's mentions become changes: part of the model
        fingerprint."""
        listed = sorted(
            (t, s.handling, s.resolve_against, sorted(self.open.intersection(s.resolve_against)))
            for t, s in self.types.items()
        )
        return hashlib.sha256(json.dumps([listed, sorted(self.own.items())]).encode()).hexdigest()

    def widened(self, names: frozenset[str] | None) -> frozenset[str] | None:
        """The names a tag narrows its scan to, a type's key among them naming its entity too."""
        if names is None:
            return None
        return names | {name for key, name in self.own.items() if BY_KEY[key].entity in names}

    def handling_of(self, setting: TypeSetting) -> str:
        """REQ-2282 (amended 2026-12-26): how a name of the type that matched nothing is handled:
        as the type is set, but reviewed where it resolves against several entities and one is open,
        as only a steward can say which of them it is one of."""
        return REVIEW if self.ambiguous(setting) else setting.handling

    def ambiguous(self, setting: TypeSetting) -> bool:
        """Whether what a name of the type that matched nothing is has no settled answer."""
        return len(setting.resolve_against) > 1 and bool(
            self.open.intersection(setting.resolve_against)
        )

    def expected(self, setting: TypeSetting) -> str | None:
        """REQ-2282 (amended 2026-12-26): the entity a name of the type that matched nothing is
        expected to be a row of: the only one the type resolves against, while it is open. None:
        its type's own text entity, or no settled answer (:meth:`ambiguous`)."""
        if len(setting.resolve_against) != 1:
            return None
        [entity] = setting.resolve_against
        return entity if entity in self.open else None

    def given_to(self, setting: TypeSetting) -> str | None:
        """The entity an ``add`` type's new name is made a row of with no review; a ``review``
        type's waits with it as its suggestion."""
        return self.expected(setting) if setting.handling == ADD else None

    def used(self, names: frozenset[str] | None) -> dict[str, TypeSetting]:
        """The types a target uses: every type not ignored, narrowed to those whose text entity
        or resolve-against entity is one of ``names`` (None: every one)."""
        return {
            key: s
            for key, s in self.types.items()
            if s.handling != IGNORE
            and (
                names is None
                or BY_KEY[key].entity in names
                or self.own.get(key) in names
                or names.intersection(s.resolve_against)
            )
        }


def without_entity(block: Mapping[str, Any], entity: str) -> dict[str, Any]:
    """The org's ``text_scan`` block with no type resolving against ``entity``."""

    def left(listed: "str | list[str] | None") -> list[str]:
        # REQ-2282 (amended 2026-12-26): a setting saved when a type took one entity names it alone.
        names = [listed] if isinstance(listed, str) else listed or []
        return [name for name in names if name != entity]

    types = {
        key: {**given, "resolve_against": left(given.get("resolve_against"))}
        for key, given in (block.get("types") or {}).items()
    }
    return {**block, "types": types}


def interval_of(block: Mapping[str, Any] | None) -> int:
    """The minutes between cycles the org's ``text_scan`` block sets, checked; the default where it
    sets none."""
    minutes = (block or {}).get("interval_minutes", DEFAULT_INTERVAL_MINUTES)
    if (
        isinstance(minutes, bool)
        or not isinstance(minutes, int)
        or not 1 <= minutes <= MAX_INTERVAL_MINUTES
    ):
        raise SettingRefused(
            f"The scan interval is a whole number of minutes from 1 to {MAX_INTERVAL_MINUTES}, "
            f"not {minutes!r}",
            "text_scan.bad_interval",
            most=MAX_INTERVAL_MINUTES,
        )
    return minutes


def parse_settings(
    block: Mapping[str, Any] | None, entity_names: Iterable[str]
) -> TextScanSettings:
    """The org's ``text_scan`` block as settings, every part checked: a known type (a value type
    never); a known handling; a resolve-against entity that is a table-based entity; a known
    placement, a positive budget and an interval. A type the block leaves out takes its default; ``None`` (the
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
        listed = given.get("resolve_against") or []
        # REQ-2282 (amended 2026-12-26): a setting saved when a type took one entity names it alone.
        against = tuple(dict.fromkeys([listed] if isinstance(listed, str) else listed))
        for entity in against:
            if entity not in known or is_builtin(entity):
                raise SettingRefused(
                    f"{key} resolves against {entity!r}, which is no table-based entity",
                    "text_scan.unknown_entity",
                    type=key,
                    entity=entity,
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
    return TextScanSettings(types, placement, budget, interval_of(raw))


@dataclass(frozen=True)
class Proposal:
    """A name the model found, under its type's entity key (``text_person``) and handling (``add``
    or ``review``), its span in the text, and the entity it is made a row of instead of its
    type's (:meth:`TextScanSettings.given_to`)."""

    entity: str
    surface: str
    confidence: float
    handling: str
    span: tuple[int, int]
    given: str | None = None


@dataclass
class Outcome:
    mentions: list[Mention]
    proposals: list[Proposal]


def handle(
    detected: Iterable[Detected],
    used: Mapping[str, TypeSetting],
    lookup: Callable[[str, str], str | None],
    handling_of: Callable[[TypeSetting], str] = lambda setting: setting.handling,
    given_to: Callable[[TypeSetting], str | None] = lambda setting: None,
) -> Outcome:
    """What the model's ``detected`` spans become under the ``used`` type settings. ``lookup``
    (entity, phrase) is the hub key a table-based entity's values or aliases give the phrase, or
    None. A span of a type links to the row it matches of every entity the type resolves against
    (one name may be a vet's and a customer's); one matching none is a name of the type's text
    entity, handled as ``handling_of`` and given to the entity ``given_to`` says
    (:class:`TextScanSettings`)."""
    out = Outcome([], [])
    for d in detected:
        if d.label in VALUE_TYPES:
            continue
        builtin = BY_LABEL.get(d.label)
        setting = None if builtin is None else used.get(builtin.key)
        if builtin is None or setting is None:
            continue
        matched = [
            Mention(PatternKey(ENTITY, key, entity=entity), d.text, d.confidence, d.span, MODEL)
            for entity in setting.resolve_against
            if (key := lookup(entity, phrase_of(d.text))) is not None
        ]
        if matched:
            out.mentions.extend(matched)
            continue
        out.proposals.append(
            Proposal(
                builtin.entity,
                d.text,
                d.confidence,
                handling_of(setting),
                d.span,
                given_to(setting),
            )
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
