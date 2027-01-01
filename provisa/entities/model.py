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

An entity is a glossary term the Entities domain has made a shared key. Its value sources are its
term's groundings and those of every term that is a kind of it, each with a role (amended
2026-12-01): a name (text, equal normalized names resolve to one hub row at a lower score than an
identifier, weighted by how common the name is (REQ-2372), fuzzy matches are scored candidates),
an identifier (a code of a kind such as an LEI or an email, matched exactly across sources; amended
2026-12-02, the kind is one of the org's known kinds, and an integer column is one only of a
declared numeric code kind). Its attributes (carried for survivorship) are never declared on it
(amended 2026-12-07, ATTRIBUTES FROM THE TERM): an entity whose term is a Class has that Class's
attribute columns, one spanning several Classes their union, and one whose term is a Property or
a Concept none (:func:`provisa.core.class_attributes.class_attribute_columns`). There is no surrogate
role (amended 2026-12-02): each row is located by its table's key, declared or inferred
(REQ-2141), a table with no key is unresolvable, a row with no name or identifier of its own
reaches a hub row only through relationships, and integer key columns are never groundings. An entity needs a text grounding: a name or
identifier whose column is text. Its hub (one row per resolved instance, a stable key) is a
governed table of the Entities domain; each source domain's link table maps that
domain's rows to hub keys with a score.

KEYED (amended 2026-12-03, amendment cddda6318b). That is a resolved entity. A keyed entity is
recognized only by the primary key of its authoritative source (an inquiry, an order, a ticket,
which has no name): its key column is grounded with the role ``key`` (the authoritative key, the one
integer key column that is a grounding), its table is the entity's one canonical source, and each of
its rows is one hub row, with no matching step. It needs no name or identifier grounding. Another
source's row joins a hub row only through an identity relationship to the authoritative table or a
name or identifier equal to an authoritative row's; the key is never compared with another source's.
"""

# Requirements: REQ-2281, REQ-2374, REQ-2375

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from provisa.core.domain_policy import ENTITIES_DOMAIN_ID
from provisa.entities.failures import OwnWords
from provisa.entities.normalize import IDENTIFIER_KIND_RULES, NAME_RULES

__all__ = [
    "ATTRIBUTE_ROLE",
    "LOCATOR_ROLE",
    "SUGGESTED_ROLE",
    "DEFAULT_BLOCK_SIZE_LIMIT",
    "DEFAULT_HUB_SIZE_LIMIT",
    "HELD_DECISIONS",
    "DISCLOSURES",
    "ENTITIES_DOMAIN_ID",
    "KEY_ROLE",
    "KINDS",
    "LISTED_ROLE",
    "MATCHED_ROLES",
    "RETIRED_ROLE",
    "ROLES",
    "SOURCE_ROLE",
    "SUPERSEDED_ROLES",
    "SURVIVORSHIP",
    "WITHDRAWN_ROLE",
    "Entity",
    "EntityRefused",
]

#: REQ-2281 GOVERNANCE: how references in domains a reader cannot read are shown: as a count with
#: no names or values, or not at all.
DISCLOSURES: frozenset[str] = frozenset({"count", "hidden"})

#: REQ-2281 (amended 2026-12-01): how a hub row's display name is chosen where no canonical source
#: links to it, and an attribute's value: the most complete (longest) value, or the most recent --
#: the value whose rows were dated last, where a source declares the column that dates its rows; a
#: value from a source that declares none ranks after every dated one.
SURVIVORSHIP: frozenset[str] = frozenset({"most_complete", "most_recent"})

#: REQ-2281 (amended 2026-12-01): the role of each grounding of an entity's term. Amended
#: 2026-12-03 (ALIASES FROM A COLUMN): an alias column holds aliases of the name in the same row.
#: Amended 2026-12-03 (AN ENTITY MAY BE KEYED BY ITS AUTHORITATIVE SOURCE): the authoritative key
#: is the key of a keyed entity's authoritative source, one entity record per row. Amended
#: 2026-12-07 (ATTRIBUTES FROM THE TERM): no grounding is an attribute; an entity's attributes
#: come from its term (:data:`ATTRIBUTE_ROLE`).
ROLES: tuple[str, ...] = ("name", "identifier", "alias", "key")
#: REQ-2281 (amended 2026-12-07, ATTRIBUTES FROM THE TERM): the role of an entity's attribute, an
#: attribute column of a Class its term spans (:func:`provisa.entities.groundings.entity_attributes`),
#: as a source row, an observation and a values-table row carry it. It is never a grounding's role:
#: a grounding stored with it before the amendment is read as unconfirmed and feeds nothing, and
#: confirming it is refused by name.
ATTRIBUTE_ROLE = "attribute"
#: REQ-2281 (amended 2026-12-03, amendment cddda6318b): the role of the authoritative key, shown as
#: "authoritative key": its table is the keyed entity's authoritative source and its value the
#: entity's identity. It is compared with nothing from another source.
KEY_ROLE = "key"
#: REQ-2281 (amended 2026-12-28, THE GOLDEN RECORD NAMES ITS SOURCES): the role of a values-table
#: row naming a table with a row matched to the hub row. It is never a grounding's role.
SOURCE_ROLE = "source"
#: REQ-2281 (amended 2026-12-03): an entity is resolved (matched across sources on its name and
#: identifier groundings) or keyed (recognized only by its authoritative source's key).
KINDS: tuple[str, ...] = ("resolved", "keyed")
#: REQ-2281 (amended 2026-12-02, supersedes the surrogate grounding role): the retired role. A
#: grounding stored with it before the amendment is read as unconfirmed and feeds nothing
#: (:func:`provisa.entities.groundings.term_groundings`); confirming it is refused by name.
RETIRED_ROLE = "surrogate"
#: The roles a grounding stored before an amendment may hold that no grounding takes now: the
#: surrogate (amended 2026-12-02) and the attribute (amended 2026-12-07). V1 rewrites no stored row.
SUPERSEDED_ROLES: frozenset[str] = frozenset({RETIRED_ROLE, ATTRIBUTE_ROLE})

#: REQ-2281 (amended 2026-12-08, NOT A SOURCE IS KEPT): the stored role of a grounding a person set
#: Not a source. It is no grounding role a person confirms: the column is never an attribute of the
#: entity and never feeds its build (even on a table of its Class) until a role is confirmed again,
#: which replaces it (:func:`provisa.entities.groundings.remove_role`), or Attribute is chosen, which
#: removes it (amended 2026-12-27, :func:`provisa.entities.groundings.keep_as_attribute`).
WITHDRAWN_ROLE = "withdrawn"

#: REQ-2281 (amended 2026-12-02): the observation role of a row locator -- a value of a column
#: through which an identity relationship joins its rows to another source's. No grounding role:
#: it joins rows and is never an entity value, a link or a hub row's value. A source of this role
#: (amended 2026-12-07, ATTRIBUTES FROM THE TERM) is a table an identity relationship joins to the
#: entity's sources by a foreign identifier of its Class, such as billing's customer_id reached
#: through IS_CUSTOMER: its rows are located by that relationship alone.
LOCATOR_ROLE = "locator"
#: REQ-2281 (amended 2026-12-01): the observation role of a value of a column an identity
#: relationship no steward has confirmed joins to another source's. It merges nothing: the rows it
#: joins are scored candidates of each other (``build.Resolution``).
SUGGESTED_ROLE = "suggested_locator"
#: REQ-2281 (amended 2026-12-08, ALIAS LISTS FROM A PAIR OF COLUMNS): the observation role of a row
#: of an alias list -- its alias, normalized, with the canonical name it is another name for and
#: its score. No grounding role: a list row is never an entity record, a node, a link or a source
#: of names, identifiers or attributes; it only maps an alias to its canonical name.
LISTED_ROLE = "listed"
#: The roles whose values are the entity's own: a term becomes an entity only with a grounding in
#: one of them whose column is text (amended 2026-12-02).
MATCHED_ROLES: frozenset[str] = frozenset({"name", "identifier"})


#: REQ-2374: the most rows a block may hold and still be compared, where an entity states no limit
#: of its own; a block past its entity's limit is reported, never compared whole.
DEFAULT_BLOCK_SIZE_LIMIT = 1000

#: REQ-2375: the most rows a hub row may gather and still merge, where an entity states no limit of
#: its own; one past its entity's limit is held for a steward.
DEFAULT_HUB_SIZE_LIMIT = 1000
#: REQ-2375: what a steward decides of a held hub row: it merges, or its rows are kept apart.
HELD_DECISIONS: tuple[str, ...] = ("release", "apart")


class EntityRefused(OwnWords, ValueError):
    """An entity change refused, with the API code and parameters that name why."""

    def __init__(self, message: str, code: str, **params: str | int | None) -> None:
        super().__init__(message)
        self.code = code
        self.params = params


class AliasesRefused(EntityRefused):
    """An entity refused for its stewards' aliases. It names the entity and no alias, so what
    records or logs it holds none (REQ-2281, amended 2026-12-14); ``told`` is the refusal naming
    them, answered only to a role shown the entity's aliases
    (``api._entity_admission.refusal_told``)."""

    def __init__(self, entity: str, told: EntityRefused) -> None:
        super().__init__(
            f"Entity {entity!r} has aliases its build refuses; a steward shown its aliases is told "
            "which",
            told.code,
            entity=entity,
        )
        self.told = told


@dataclass(frozen=True)
class Entity:
    """An entity as a build reads it: its name, its normalization rules per role and identifier
    kind, its aliases (normalized name -> normalized name it matches as), its negative aliases,
    its disclosure, its survivorship rule, its fuzzy-matching threshold, its name frequency
    threshold, its canonical sources
    (``<table>.<column>`` in precedence), whether it is closed, its blocking keys and block
    size limit, and its hub size limit."""

    name: str
    #: REQ-2281 (amended 2026-12-01): the name role's rules; the requirement states them
    #: (normalize.NAME_RULES), and an entity may declare its own.
    name_rules: tuple[str, ...] = NAME_RULES
    #: The rules the entity declares per identifier kind.
    identifier_rules: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)
    negative_aliases: frozenset[str] = frozenset()
    disclosure: str = "count"
    survivorship: str = "most_complete"
    #: REQ-2281 MATCHING: the similarity at or above which a name is also written as a scored
    #: candidate of another hub row; None: no fuzzy matching. A candidate never merges.
    fuzzy_threshold: float | None = None
    #: REQ-2372: the frequency (share of the entity's name rows) above which an exact name
    #: agreement is a scored candidate instead of a merge; None: every equal name merges, scored by
    #: its frequency (:mod:`provisa.entities.weights`).
    name_frequency_threshold: float | None = None
    canonical: tuple[str, ...] = ()
    closed: bool = False
    #: REQ-2374: the keys fuzzy matching blocks by (:mod:`provisa.entities.blocking`); None: the
    #: defaults of the roles of the entity's groundings.
    blocking_keys: tuple[str, ...] | None = None
    #: REQ-2374: the most rows a block may hold and still be compared.
    block_size_limit: int = DEFAULT_BLOCK_SIZE_LIMIT
    #: REQ-2375: the most rows a hub row may gather and still merge.
    hub_size_limit: int = DEFAULT_HUB_SIZE_LIMIT
    #: REQ-2281 (amended 2026-12-03): resolved or keyed (:data:`KINDS`). A keyed entity's hub rows
    #: are its authoritative source's rows, one per key, with no matching step.
    kind: str = "resolved"

    @property
    def keyed(self) -> bool:
        return self.kind == "keyed"

    @property
    def mints_from_canonical(self) -> bool:
        """Whether only the canonical sources' rows mint hub rows: a closed entity, and a keyed
        one, whose authoritative source is its one canonical source."""
        return self.closed or self.keyed

    def identifier_kind_rules(self, kind: str) -> tuple[str, ...] | None:
        """The rules identifiers of ``kind`` are normalized by: the entity's, else the ones the
        requirement states for the kind; None when neither names the kind."""
        if kind in self.identifier_rules:
            return tuple(self.identifier_rules[kind])
        return IDENTIFIER_KIND_RULES.get(kind)

    def rules_for(self, role: str, key_space: str | None) -> tuple[str, ...]:
        """The rules a value of ``role`` (an identifier of kind ``key_space``) is normalized by.
        An attribute is not compared, so it takes none. An identifier kind without rules is
        refused by name."""
        if role in ("name", "alias"):
            # REQ-2281 (amended 2026-12-03): column aliases are normalized with the name rules.
            return self.name_rules
        if role == KEY_ROLE:
            # An authoritative key is compared as its text alone, never with another source's.
            return ()
        if role == "identifier":
            assert key_space is not None
            rules = self.identifier_kind_rules(key_space)
            if rules is None:
                raise EntityRefused(
                    f"Entity {self.name!r} declares no normalization rules for identifiers of "
                    f"kind {key_space!r}",
                    "entity.identifier_kind_without_rules",
                    entity=self.name,
                    kind=key_space,
                )
            return rules
        return ()
