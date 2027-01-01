# Copyright (c) 2026 Kenneth Stott
# Canary: 5d8c1f72-93ab-4e60-b7f4-1c0e6a2d9b38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The relationships the schema build adds in memory, as the admin lists them (REQ-2281: generated
relationships are declared relationships like any other, shown on the ERD and the Relationships
page as generated).

They are derived by the function the build derives them with
(``_entity_tables.entity_relationships``) over the tables the build serves, and stored nowhere. Each
is a row of the shape a stored relationship is listed from, marked ``generated``, so the listing's
own steps -- the junction's properties, what is withdrawn, the caller's read rights -- apply to it
as to a stored one.

The links the compiler adds from a table's registration to the ops tables that record it
(``compiler.context._register_ops_synthetic_joins``) are listed the same way with the system's own
relationships (:func:`ops_links`).
"""

# Requirements: REQ-2281, REQ-1958, REQ-1631

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from provisa.api.admin.catalog_scope import CatalogScope
    from provisa.core.database import Connection


async def generated_relationships(conn: "Connection") -> list[dict[str, Any]]:  # REQ-2281
    """Every relationship the entities generate between the tables the build serves: each entity's
    values table to its hub, each source table to the hub and back through its domain's link
    table, hub to hub through each domain's edge table, and two domains' source tables to each
    other through their key map."""
    from provisa.api._entity_tables import entity_relationships
    from provisa.api.admin.db_queries import fetch_relationships
    from provisa.api.app import state
    from provisa.core.repositories import table as table_repo
    from provisa.entities.served import served_ids

    tables = state.tables
    if not served_ids(tables):
        return []  # each generated relationship joins a registered entity view
    generated, _entities, _declared, _declarations = await entity_relationships(
        conn, await fetch_relationships(conn), await table_repo.naming_rules(conn), tables
    )
    by_id = {int(t["id"]): t for t in tables}
    # A source table outside the build (withdrawn, or left out by the schema filter) is joined by
    # nothing the build serves.
    return [
        _listed(rel, by_id)
        for rel in generated
        if rel["source_table_id"] in by_id and rel["target_table_id"] in by_id
    ]


def _listed(rel: dict[str, Any], tables: Mapping[int, Mapping[str, Any]]) -> dict[str, Any]:
    """``rel`` (``GeneratedRelationship.as_row``) with what a stored row carries beside it. It has
    no kind (REQ-2371): no steward confirms or reviews what the build makes."""
    source = tables[rel["source_table_id"]]
    return {
        **rel,
        "source_table_name": _name(source),
        "source_domain_id": source["domain_id"],
        "target_table_name": _name(tables[rel["target_table_id"]]),
        "relation_kind": None,
        "relation_kind_confirmed": True,
        "needs_review": False,
        "parameters": {},
    }


def _name(table: Mapping[str, Any]) -> str:
    """A table as the listing names it: by its registered name, an entity view by the model name it
    is served under (its registered name is a stored one no client sees)."""
    from provisa.entities.served import view_of

    view = view_of(table)
    return table["table_name"] if view is None else view.alias


def ops_links(scope: "CatalogScope") -> list[dict[str, Any]]:  # REQ-1631
    """The links from ``meta.registered_tables`` to each ops table that records its tables by
    domain and name, as the acting role's compiled model holds them. The process's own calls act as
    no role, and a role with no data surface has no model: neither holds a link."""
    from provisa.api.app import state
    from provisa.security.rights import OPS_DOMAIN_ID

    context = None if scope.role is None else state.contexts.get(scope.role)
    if context is None:
        return []
    by_id = {int(t["id"]): t for t in state.tables}
    source_ids = {t.type_name: t.table_id for t in context.tables.values()}
    return [
        _listed(
            {
                "id": f"meta:ops:{join.target.table_id}",
                "source_table_id": source_ids[type_name],
                "target_table_id": join.target.table_id,
                # The pair each side of the join is matched on (context._domain_table).
                "source_column": "domain_id,table_name",
                "target_column": "domain_id,table_name",
                "cardinality": join.cardinality,
                "alias": join.cypher_alias,
                "graphql_field": field,
                "cypher_type": join.cypher_alias,
                "same_entity": False,
                "via_table_id": None,
                "generated": True,
            },
            by_id,
        )
        for (type_name, field), join in context.joins.items()
        if not join.registered and join.target.domain_id == OPS_DOMAIN_ID
    ]
