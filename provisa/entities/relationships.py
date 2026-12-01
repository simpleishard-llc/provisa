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
grounding retires it (the next build generates none). Each is
an ordinary governed relationship marked generated. The junction's discriminator is the link's
``source_ref`` (``<table>.<column>``), so the edge reads only the links drawn from its own column,
and the link's other columns -- the score among them -- are the edge's properties. None is
generated where a registered relationship already joins the same tables on the same columns.
"""

# Requirements: REQ-2281

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Protocol

from provisa.compiler.naming import entity_relationship_type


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


@dataclass(frozen=True)
class GeneratedRelationship:
    """A generated relationship between the build's tables, by their ids."""

    id: str
    source_table_id: int
    source_column: str
    target_table_id: int
    target_column: str
    via_table_id: int
    via_source_column: str
    via_target_column: str
    via_type_column: str
    via_type_value: str
    alias: str
    cardinality: str = "many-to-one"
    via_label_source: str = "fixed"
    generated: bool = True

    def as_row(
        self, *, target_table_name: str, via_table_name: str, naming_rules: list[dict]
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
        field = derive_graphql_alias(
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
            "same_entity": False,
            "via_table_id": self.via_table_id,
            "via_source_column": self.via_source_column,
            "via_target_column": self.via_target_column,
            "via_type_column": self.via_type_column,
            "via_type_value": self.via_type_value,
            "via_label_source": self.via_label_source,
            "parameters": None,
            "cypher_type": cypher_type,
            "graphql_field": field,
            "target_table_name": target_table_name,
            "via_table_name": via_table_name,
            # The alias is pinned: the stored type is served, none derived (fetch_relationships).
            "computed_cypher_alias": None,
            "generated": self.generated,
        }


def relationship_id(entity_name: str, table_name: str, column_name: str) -> str:
    return f"entity:{entity_name}:{table_name}.{column_name}"


def _joins(registered: dict, a: int, a_col: str, b: int, b_col: str) -> bool:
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
) -> list[GeneratedRelationship]:
    """The relationships ``entity_name``'s grounded columns generate, one per column, except where a
    ``registered`` relationship already joins that table and the hub on the same columns."""
    held = list(registered)
    out: list[GeneratedRelationship] = []
    for s in tagged:
        if any(_joins(r, s.table_id, s.column_name, hub_table_id, "hub_key") for r in held):
            continue
        out.append(
            GeneratedRelationship(
                id=relationship_id(entity_name, s.table_name, s.column_name),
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
