# Copyright (c) 2026 Kenneth Stott
# Canary: 8b3d6f21-4c97-4e05-a1b8-2f6e9d0c7a53
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What is wrong with a Cypher read Polly would put on the Graph page, before it gets there.

The statement is parsed, translated against the role's own label map and checked as the role, by
the steps the Cypher endpoint runs before it executes anything -- nothing is executed. In the
user's graph session (REQ-2176) the map is the session's overlay of it, as the endpoint's is: a
label the session holds is matched as the Cypher page matches it. An invalid
statement never reaches the page: the chat answers the navigate with the real error, and Polly
corrects the statement from it.
"""

# Requirements: REQ-1795, REQ-1848, REQ-2176, REQ-2376

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class GraphRead:
    """A Cypher read checked for the Graph page: why it cannot go there (None when it can), and
    each result column the page draws, by name: ``node``, ``edge`` or ``path``."""

    problem: str | None
    columns: dict[str, str]


def _unreturned_relationships(ast: Any, columns: dict[str, str]) -> str | None:
    """A read that matches a path but returns only its nodes: the Graph page draws no edge
    between them, so it can neither connect nor group them."""
    from provisa.gql.ir import PathFunction

    hops = [
        t or "untyped"
        for m in ast.match_clauses
        for r in (m.pattern.pattern if isinstance(m.pattern, PathFunction) else m.pattern).rels
        for t in (r.types or [None])
    ]
    kinds = set(columns.values())
    if not hops or "node" not in kinds or kinds & {"edge", "path"}:
        return None
    return (
        f"it matches relationship(s) {', '.join(sorted(set(hops)))} but returns only nodes "
        f"({', '.join(n for n, k in columns.items() if k == 'node')}), so the Graph page draws no "
        "edges and cannot connect or group them. Bind each relationship on the path, e.g. "
        "-[r:TYPE]->, and return it alongside the nodes (or bind the path, p = (...), and "
        "return p)"
    )


async def check_graph_read(state: Any, role_id: str, query: str) -> GraphRead:
    """``query`` checked for the Graph page as ``role_id``, in the graph session bound now (the
    user's, REQ-2176) when one is."""
    from provisa.api.rest.cypher_drawing import graph_columns
    from provisa.api.rest.cypher_exec import _build_label_map
    from provisa.api.role_surface import role_surface
    from provisa.compiler.sql_rewrite import make_semantic_sql
    from provisa.compiler import temp_tables
    from provisa.compiler.params import GUARD_OPTED_OUT
    from provisa.compiler.sql_validator import validate_sql
    from provisa.ephemeral import seam
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.cypher.named_references import wildcard_problem
    from provisa.cypher.parser import CypherParseError, parse_cypher
    from provisa.gql.mistakes import UnservedHopRefused
    from provisa.gql.translator import cypher_to_sql
    from provisa.gql.translator_types import (
        CypherCrossSourceError,
        CypherTranslateError,
        UnregisteredRelationshipType,
    )
    from provisa.pgwire._pipeline import relationship_guard_bypassed
    from provisa.pgwire.governed_plan import role_governance
    from provisa.security.rights import effective_domain_access_role

    surface = role_surface(state, role_id)
    if surface is None:
        return GraphRead(f"the schema of role {role_id!r} is not loaded", {})
    model_map = _build_label_map(surface.context, role_id, state, query)
    # REQ-2176: the session's overlay of the role's map, as the Cypher endpoint compiles over it.
    temp = temp_tables.current()
    label_map = seam.label_map(model_map, temp)
    try:
        # The role's label map: an unbound name that is a bound variable's property is offered.
        ast = parse_cypher(query, label_map)
    except (CypherParseError, CypherTranslateError) as exc:
        # A parse refusal, or the user's mistake the parse finds (REQ-778, a CypherMistake).
        return GraphRead(str(exc), {})
    # REQ-2376: a query Polly writes names every label and relationship type it reaches.
    named = wildcard_problem(ast)
    if named is not None:
        return GraphRead(named, {})
    try:
        sql_ast, _params, graph_vars = cypher_to_sql(ast, label_map, {})
        sql_ast = apply_graph_rewrites(sql_ast, graph_vars, label_map)
        sql_ast = seam.expand(sql_ast, label_map, model_map, temp)
    except (
        CypherTranslateError,
        CypherCrossSourceError,
        UnregisteredRelationshipType,
        UnservedHopRefused,
    ) as exc:
        return GraphRead(str(exc), {})
    columns = graph_columns(graph_vars)
    role = effective_domain_access_role(role_id, state.roles)
    semantic = make_semantic_sql(sql_ast, surface.context)
    violations = validate_sql(
        semantic,
        surface.context,
        role_governance(state, surface, role_id),
        role,
        getattr(state, "tables", []),
        bypass_relationship_guard=relationship_guard_bypassed(
            role, state, statement_opts_out=GUARD_OPTED_OUT in semantic.meta
        ),
        bypass_uncovered_relationships=True,
    )
    if violations:
        return GraphRead("; ".join(f"[{v.code}] {v.message}" for v in violations), columns)
    return GraphRead(_unreturned_relationships(ast, columns), columns)


def graph_query(call: dict) -> str | None:
    """The Cypher statement a navigate call puts on the Graph page, if it puts one there."""
    if call["name"] != "navigate":
        return None
    route = str(call["input"].get("route") or "")
    state = call["input"].get("state")
    if not route.startswith("/graph") or not isinstance(state, dict):
        return None
    query = state.get("query")
    return query if isinstance(query, str) and query.strip() else None
