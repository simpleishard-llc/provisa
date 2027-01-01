# Copyright (c) 2027 Kenneth Stott
# Canary: c1c5bc4a-06e0-429e-b503-8ded99183fc6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SQL / Cypher, approved relationships only (REQ-603), for a role the relationship guard never
stops: one that holds ignore_relationships joins anything without saying so, and the choice the
person made is still of approved relationships alone. Every other role's query is held to them by
the pipeline it runs on."""

# Requirements: REQ-603

from __future__ import annotations

from typing import Any


def refuse_unapproved_joins(target: str, query: str, role: str, app_state: Any) -> None:
    """Refuse the SQL or Cypher ``query`` (GovernanceRefused, V002) where it joins tables outside
    the approved relationships and the pipeline would let the role."""
    from provisa.api.role_surface import role_surface
    from provisa.compiler.sql_validator import GovernanceRefused, validate_sql
    from provisa.pgwire._pipeline import relationship_guard_bypassed
    from provisa.pgwire.governed_plan import role_governance
    from provisa.security.rights import effective_domain_access_role

    if target not in ("sql", "cypher"):
        return  # its joins are the GraphQL schema's
    held = effective_domain_access_role(role, app_state.roles)
    if not relationship_guard_bypassed(held, app_state, statement_opts_out=False):
        return
    surface = role_surface(app_state, role)
    if surface is None:
        return  # no schema for the role: the run refuses the query by name
    statement = (
        _of_sql(query, surface.context)
        if target == "sql"
        else _of_cypher(query, surface.context, held)
    )
    refused = [
        v
        for v in validate_sql(
            statement,
            surface.context,
            role_governance(app_state, surface, role),
            held,
            app_state.tables,
            bypass_relationship_guard=False,
            bypass_uncovered_relationships=True,
        )
        if v.code == "V002"
    ]
    if refused:
        raise GovernanceRefused(refused)


def _of_sql(query: str, ctx: Any) -> Any:
    import sqlglot

    from provisa.compiler.sql_rewrite import lowered_to_physical

    # REQ-913: client-statement -- the model's SQL, read where it is judged before it is run.
    return lowered_to_physical(sqlglot.parse_one(query, read="postgres"), ctx)


def _of_cypher(query: str, ctx: Any, role: Any) -> Any:
    from provisa.compiler.sql_rewrite import make_semantic_sql
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.gql.label_map import CypherLabelMap
    from provisa.gql.translator import cypher_to_sql

    label_map = CypherLabelMap.from_schema(ctx, domain_access=role["domain_access"])
    tree, _, graph_vars = cypher_to_sql(parse_cypher(query, label_map), label_map, {})
    return make_semantic_sql(apply_graph_rewrites(tree, graph_vars, label_map), ctx)
