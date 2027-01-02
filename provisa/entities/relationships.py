# Copyright (c) 2026 Kenneth Stott
# Canary: f93a41fa-7101-4f47-9557-105b28c82c8b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: the relationships an entity generates, from each source table to the entity's hub
through its domain's link table as a junction.

The grounding is the approval (amended 2026-12-01): grounding the entity's term to a column, with
its role confirmed, declares its table a source and generates its relationship; removing the
grounding retires it (the next build generates none). Each is an ordinary governed relationship
marked generated.

One per table and entity: a source row resolves to one hub row whichever of its grounded columns
resolved it, so its table relates to the entity once, however many of its columns are grounded.
The relationship joins through the table's most decisive grounded column -- a keyed entity's
authoritative key, then an identifier before a name, then by column name -- and its junction discriminator is that column's
link ``source_ref`` (``<table>.<column>``), so the edge reads only the links drawn from that
column. The link's other columns -- the score and how it matched among them -- are the edge's
properties. None is generated for a table a registered relationship already joins to the hub on
one of its grounded columns.

THE HUB REACHES ITS SOURCES (amended 2026-12-20, cbf6df0994): each generated relationship runs both
ways. Beside each source table's many-to-one to the hub, its reverse (:meth:`GeneratedRelationship.
reverse`) is a one-to-many from the hub to that table through the same link table and the same
``source_ref``, named for the table, so a query from the hub follows a field to every source's rows
for it. A table a registered relationship already joins to the hub generates neither.

THE GOLDEN RECORD IS SERVED (amended 2026-12-25): each source table related to the hub is related
through the same link table to the entity's golden record and to each view a domain adopted its
golden records as, both ways (``served.golden_relationships``).

ACROSS DOMAINS (amended 2026-12-20): the grounded tables of two domains grounding one entity are
related to each other, both ways, through the two domains' link tables joined on ``hub_key``
(:func:`cross_domain`). A relationship has one junction, so the two link tables are read as one:
the pair's key map (``served.pair_table``), a plain view that stores nothing.
"""

# Requirements: REQ-2281

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, replace
from typing import Any, Protocol

from provisa.compiler.naming import entity_relationship_type
from provisa.entities.model import KEY_ROLE


class Tagged(Protocol):
    """A column grounded to an entity's term, as a generated relationship names it."""

    @property
    def table_id(self) -> int: ...
    @property
    def domain_id(self) -> str: ...
    @property
    def table_name(self) -> str: ...
    @property
    def column_name(self) -> str: ...
    @property
    def role(self) -> str: ...


@dataclass(frozen=True)
class GeneratedRelationship:
    """A generated relationship between the build's tables, by their ids."""

    id: str
    source_table_id: int
    source_column: str
    target_table_id: int
    target_column: str
    alias: str | None
    # A direct relationship (a values table to its hub) has no junction: every via_ field None.
    via_table_id: int | None = None
    via_source_column: str | None = None
    via_target_column: str | None = None
    via_type_column: str | None = None
    via_type_value: str | None = None
    cardinality: str = "many-to-one"
    via_label_source: str | None = "fixed"
    generated: bool = True
    # A field pinned for the relationship, as a steward pins a registered one's: served in place of
    # the derived field (``compiler.naming.relationship_field_name``). None derives it.
    graphql_alias: str | None = None
    # Whether a reader of one end is described the other in the catalog, as by any relationship
    # (REQ-1132). Not across domains: one a reader cannot read drops out with nothing said.
    describes_ends: bool = True

    def as_row(
        self, *, target_table_name: str, via_table_name: str | None, naming_rules: list[dict]
    ) -> dict[str, Any]:
        """The relationship in the shape the schema build reads a registered one in
        (``db_queries.fetch_relationships``), with its effective names derived as a stored
        relationship's are (``core.relationship_names``)."""
        from provisa.core.relationship_names import (
            derive_graphql_alias,
            effective_cypher_type,
            target_field_name,
        )
        from provisa.entities.served import ENTITY_SCHEMA

        cypher_type = effective_cypher_type(
            alias=self.alias,
            source_column=self.source_column,
            cardinality=self.cardinality,
            via_label_source=self.via_label_source,
            via_type_value=self.via_type_value,
            via_table_name=via_table_name,
        )
        field = self.graphql_alias or derive_graphql_alias(
            target_field_name(
                target_table_name, None, naming_rules, None, schema_name=ENTITY_SCHEMA
            ),
            self.cardinality,
            via_label_source=self.via_label_source,
            via_type_value=self.via_type_value,
            via_table_name=via_table_name,
            cypher_alias=cypher_type,
        )
        return {
            "id": self.id,
            "source_table_id": self.source_table_id,
            "target_table_id": self.target_table_id,
            "source_column": self.source_column,
            "target_column": self.target_column,
            "cardinality": self.cardinality,
            "materialize": False,
            "refresh_interval": 300,
            "target_function_name": None,
            "function_arg": None,
            "alias": self.alias,
            "graphql_alias": field,
            "disable_cypher": False,
            "hide_target_meta": False,
            "hide_ends_meta": not self.describes_ends,
            "same_entity": False,
            "via_table_id": self.via_table_id,
            "via_source_column": self.via_source_column,
            "via_target_column": self.via_target_column,
            "via_type_column": self.via_type_column,
            "via_type_value": self.via_type_value,
            "via_label_source": self.via_label_source,
            "parameters": None,
            "source_json_key": None,
            "cypher_type": cypher_type,
            "graphql_field": field,
            "target_table_name": target_table_name,
            "via_table_name": via_table_name,
            # The stored type where no alias is pinned, as fetch_relationships serves it.
            "computed_cypher_alias": None if self.alias else cypher_type,
            "generated": self.generated,
        }

    def reverse(self, *, id: str, alias: str, graphql_alias: str) -> GeneratedRelationship:
        """The one-to-many from the hub back to this relationship's source table, through the same
        junction and discriminator, its junction columns swapped: the hub's ``hub_key`` meets the
        link's ``hub_key`` and the link's ``raw_value`` the source column (REQ-2281, amended
        2026-12-20). ``alias`` is its Cypher type, ``graphql_alias`` its field on the hub."""
        return replace(
            self,
            id=id,
            source_table_id=self.target_table_id,
            source_column=self.target_column,
            target_table_id=self.source_table_id,
            target_column=self.source_column,
            via_source_column=self.via_target_column,
            via_target_column=self.via_source_column,
            cardinality="one-to-many",
            alias=alias,
            graphql_alias=graphql_alias,
        )


def cross_domain(
    entity_name: str,
    source: GeneratedRelationship,
    target: GeneratedRelationship,
    *,
    id: str,
    alias: str,
    graphql_alias: str,
    pair_table_id: int,
    forward: bool,
) -> GeneratedRelationship:
    """REQ-2281 (amended 2026-12-20, CROSS-DOMAIN THROUGH OPTIONAL RELATIONSHIPS): the one-to-many
    from ``source``'s grounded table to ``target``'s, each a table's relationship to
    ``entity_name``'s hub, through the key map of their two domains (``pair_table_id``).
    ``forward``: whether ``source``'s domain is the pair's first."""
    first, second = (source, target) if forward else (target, source)
    assert first.via_type_value is not None and second.via_type_value is not None
    ends = ("first_value", "second_value")
    from_value, to_value = ends if forward else ends[::-1]
    return GeneratedRelationship(
        id=id,
        source_table_id=source.source_table_id,
        source_column=source.source_column,
        target_table_id=target.source_table_id,
        target_column=target.source_column,
        via_table_id=pair_table_id,
        via_source_column=from_value,
        via_target_column=to_value,
        via_type_column="pair",
        via_type_value=pair_value(entity_name, first.via_type_value, second.via_type_value),
        cardinality="one-to-many",
        alias=alias,
        graphql_alias=graphql_alias,
        describes_ends=False,
    )


#: What joins the parts of a key map's discriminator (:func:`pair_value`).
PAIR_SEPARATOR = ":"


def pair_value(entity_name: str, first_ref: str, second_ref: str) -> str:
    """The discriminator of a key map's rows (its ``pair`` column, ``served.PAIR_COLUMNS``): the
    entity and the ``source_ref`` of each side's link."""
    return PAIR_SEPARATOR.join((entity_name, first_ref, second_ref))


def table_part(domain_id: str, table_name: str, table_id: int) -> str:
    """What a generated relationship's id names a source table by. Two tables of one domain may be
    registered under one name, told apart by source, schema and alias, so its own id ends it. The UI
    matches it (``relationshipQueries.ts`` ``recordQuery``)."""
    return f"{domain_id}:{table_name}:{table_id}"


def relationship_id(entity_name: str, table: str) -> str:
    """The id of the relationship from the source table ``table`` (:func:`table_part`) to
    ``entity_name``'s hub. The UI matches it (``relationshipQueries.ts`` ``recordQuery``)."""
    return f"entity:{entity_name}:{table}"


def source_relationship_id(entity_name: str, table: str) -> str:
    """The id of the relationship from ``entity_name``'s hub to its source table ``table``
    (:func:`table_part`; :meth:`GeneratedRelationship.reverse`)."""
    return f"entity-source:{entity_name}:{table}"


#: The order a table's grounded columns are chosen in to join it to the hub: the most decisive
#: role first (REQ-2281 amended 2026-12-02: there is no surrogate role). A keyed entity's
#: authoritative key comes first (amended 2026-12-03, cddda6318b): it is the hub row's identity.
JOIN_ROLE_ORDER: tuple[str, ...] = (KEY_ROLE, "identifier", "name")


def joins(registered: dict, a: int, a_col: str, b: int, b_col: str) -> bool:
    """Whether the ``registered`` relationship joins column ``a_col`` of table ``a`` to ``b_col`` of
    ``b``, either way round."""
    ends = (
        registered.get("source_table_id"),
        registered.get("source_column"),
        registered.get("target_table_id"),
        registered.get("target_column"),
    )
    return ends in ((a, a_col, b, b_col), (b, b_col, a, a_col))


def generated_relationships(
    entity_name: str,
    tagged: Iterable[Tagged],
    *,
    hub_table_id: int,
    link_table_id: Callable[[str], int],
    registered: Iterable[dict],
    owned: Collection[tuple[int, str]],
) -> list[GeneratedRelationship]:
    """The relationships ``entity_name``'s grounded columns generate: one per table, through its
    most decisive grounded column (:data:`JOIN_ROLE_ORDER`), except for a table a ``registered``
    relationship already joins to the hub on one of its grounded columns.

    ``owned``: the (table id, column) pairs grounding a Property the entity owns rather than a term
    of its kind-of closure (``groundings.owned_groundings``, REQ-2281 amended 2026-12-04). A table
    relates through a grounding of the closure before an owned one: the closure's grounding is
    every row's (the table's Class), where an owned Property, such as an identifier recorded on
    some rows only, would leave the rows without it unreached from the hub."""
    held = list(registered)
    by_table: dict[int, list[Tagged]] = {}
    for s in tagged:
        by_table.setdefault(s.table_id, []).append(s)
    out: list[GeneratedRelationship] = []
    for table_id in sorted(by_table):
        columns = by_table[table_id]
        if any(
            joins(r, table_id, c.column_name, hub_table_id, "hub_key")
            for r in held
            for c in columns
        ):
            continue
        s = min(
            columns,
            key=lambda c: (
                (c.table_id, c.column_name) in owned,
                JOIN_ROLE_ORDER.index(c.role),
                c.column_name,
            ),
        )
        out.append(
            GeneratedRelationship(
                id=relationship_id(entity_name, table_part(s.domain_id, s.table_name, table_id)),
                source_table_id=s.table_id,
                source_column=s.column_name,
                target_table_id=hub_table_id,
                target_column="hub_key",
                via_table_id=link_table_id(s.domain_id),
                via_source_column="raw_value",
                via_target_column="hub_key",
                via_type_column="source_ref",
                via_type_value=f"{s.table_name}.{s.column_name}",
                alias=entity_relationship_type(entity_name),
            )
        )
    return out
