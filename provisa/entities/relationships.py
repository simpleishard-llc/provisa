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

The tag is the approval: tagging a column ``entity:<name>`` declares its table a source and
generates its relationship; taking the tag off retires it (the next build generates none). Each is
an ordinary governed relationship marked generated. The junction's discriminator is the link's
``source_ref`` (``<table>.<column>``), so the edge reads only the links drawn from its own column,
and the link's other columns -- the score among them -- are the edge's properties. None is
generated where a registered relationship already joins the same tables on the same columns.
"""

# Requirements: REQ-2281

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from provisa.compiler.naming import entity_relationship_type
from provisa.entities.build import SourceColumn


@dataclass(frozen=True)
class GeneratedRelationship:
    """A generated relationship, in the shape a relationship's configuration takes."""

    id: str
    source_table_id: str
    source_column: str
    target_table_id: str
    target_column: str
    via_table: str
    via_source_column: str
    via_target_column: str
    via_type_column: str
    via_type_value: str
    alias: str
    cardinality: str = "many-to-one"
    via_label_source: str = "fixed"
    generated: bool = True

    def as_config(self) -> dict:
        return {
            "id": self.id,
            "source_table_id": self.source_table_id,
            "source_column": self.source_column,
            "target_table_id": self.target_table_id,
            "target_column": self.target_column,
            "cardinality": self.cardinality,
            "via_table": self.via_table,
            "via_source_column": self.via_source_column,
            "via_target_column": self.via_target_column,
            "via_type_column": self.via_type_column,
            "via_type_value": self.via_type_value,
            "via_label_source": self.via_label_source,
            "alias": self.alias,
            "generated": self.generated,
        }


def relationship_id(entity_name: str, table_name: str, column_name: str) -> str:
    return f"entity:{entity_name}:{table_name}.{column_name}"


def _joins(registered: dict, a: str, a_col: str, b: str, b_col: str) -> bool:
    ends = (
        registered.get("source_table_id"),
        registered.get("source_column"),
        registered.get("target_table_id"),
        registered.get("target_column"),
    )
    return ends in ((a, a_col, b, b_col), (b, b_col, a, a_col))


def generated_relationships(
    entity_name: str,
    sources: Iterable[SourceColumn],
    *,
    hub_table: str,
    link_table: Callable[[str], str],
    registered: Iterable[dict],
) -> list[GeneratedRelationship]:
    """The relationships ``entity_name``'s sources generate, one per tagged column, except where a
    ``registered`` relationship already joins that table and the hub on the same columns."""
    held = list(registered)
    out: list[GeneratedRelationship] = []
    for s in sources:
        if any(_joins(r, s.table_name, s.column_name, hub_table, "hub_key") for r in held):
            continue
        out.append(
            GeneratedRelationship(
                id=relationship_id(entity_name, s.table_name, s.column_name),
                source_table_id=s.table_name,
                source_column=s.column_name,
                target_table_id=hub_table,
                target_column="hub_key",
                via_table=link_table(s.domain_id),
                via_source_column="raw_value",
                via_target_column="hub_key",
                via_type_column="source_ref",
                via_type_value=f"{s.table_name}.{s.column_name}",
                alias=entity_relationship_type(entity_name),
            )
        )
    return out
