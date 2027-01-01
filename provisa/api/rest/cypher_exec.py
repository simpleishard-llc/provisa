# Copyright (c) 2026 Kenneth Stott
# Canary: 2e7a4c1f-9b5d-4f8a-8c3e-6d2b4f7a9c1e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Cypher over HTTP: role and label resolution, and a CALL subquery body's execution (Phase AU,
REQ-345–353). A statement is executed by the one pipeline terminal (``_execute_plan``), whose
routing stage holds the API and graphql_remote fetches. Leaf module (no route handlers).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any


from fastapi import Request

if TYPE_CHECKING:
    from provisa.api.rest.cypher_plan import GraphModel  # noqa: F401
    from provisa.gql.label_map import CypherLabelMap  # noqa: F401
    from provisa.api.app import AppState  # noqa: F401
    from provisa.compiler.sql_gen import CompilationContext  # noqa: F401
    from provisa.core.database import Connection  # noqa: F401


from provisa.api.rest.registered_call import (
    _detect_procedure,  # noqa: F401 — re-exported for tests
    _handle_procedure,  # noqa: F401 — re-exported for tests
)

log = logging.getLogger(__name__)


def _resolve_role_id(request: Request, state: AppState) -> str:  # noqa: ARG001
    """The role the caller was authenticated as.

    REQ-486: AuthMiddleware settles the role for every request that reaches a router — from the
    identity's assignments on a secured server, from X-Provisa-Role on an unsecured one — and
    writes it to ``request.state.role``. Reading it is what keeps the graph surfaces under the
    same governance as the rest of the pipeline. Choosing a role out of ``state.roles`` instead
    both escalates (a headerless caller would get whichever role happened to sort first) and
    varies with the seeded system roles, which no caller named."""
    return request.state.role


def _build_label_map(
    ctx: CompilationContext,
    role_id: str,
    state: AppState,
    statement: str = "",
    model: GraphModel | None = None,
) -> CypherLabelMap:
    """Build CypherLabelMap with cross-domain traversal nodes for the given role.

    REQ-1620: domain_access is the acting role's own — for a set of held roles, their meta-role's,
    the union of theirs (security/meta_role.py) — so a graph traversal's visibility and its
    SQL-level V001 check agree.

    REQ-1877: the map is a pure function of the registry, so it is built once per schema
    generation and kept (``cypher_plan.kept_label_map``), not rebuilt per request.

    ``model``: the model as the request took it with ``ctx``; None: it is taken now, for
    ``statement``, the text the client sent. Everything read of the role is read there, so one
    removed by then is refused and one removed later is still answered for.
    """
    from provisa.api.rest.cypher_plan import GraphModel, kept_label_map
    from provisa.gql.label_map import CypherLabelMap

    if model is None:
        model = GraphModel(state, role_id, ctx, statement)
    registry = model.registry
    domain_access = model.role["domain_access"]
    return kept_label_map(
        model,
        domain_access=domain_access,
        cross_domain=True,
        business_view=False,
        build=lambda: CypherLabelMap.from_schema(
            ctx,
            domain_access=domain_access,
            all_tables=registry.get("tables"),
            masked=model.masked(),
        ),
    )


async def _execute_call_body(
    call_body: Any,
    label_map: Any,
    params: dict,
    state: Any,
    ctx: Any,
    role_id: str = "default",
) -> tuple[list[dict], dict]:
    """Full pipeline execution for a single CALL subquery body, which returns no ``id(n)``: the
    caller registers the nodes and relationships of its rows itself."""
    from provisa.gql.translator import cypher_to_sql
    from provisa.graph_analytics import node_numbers
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.compiler.sql_rewrite import make_semantic_sql
    from provisa.compiler.directives import NO_CACHE_HINT
    from provisa.pgwire._pipeline import _govern_and_route_compiled
    from provisa.compiler.params import entry_statement
    from provisa.cypher.params import bind_params

    sql_ast, ordered_params, graph_vars = cypher_to_sql(call_body, label_map, params)
    sql_ast = apply_graph_rewrites(sql_ast, graph_vars, label_map)
    put = await node_numbers.put(  # REQ-394: id(n)
        make_semantic_sql(sql_ast, ctx), state, role_id, label_map, ordered_params, params
    )
    # An unsupplied parameter is refused, never bound as NULL.
    resolved_params = bind_params(list(put.ordered_params), params)

    plan = await _govern_and_route_compiled(
        # REQ-913: the semantic statement as the translator built it, with its values.
        entry_statement(put.tree, resolved_params, cypher=True),
        role_id,
        # A CALL body is one fragment of a composed result, never a cache entry of its own.
        cache_hint=NO_CACHE_HINT,
        sdl_joins=False,
    )
    from provisa.pgwire._pipeline import _execute_plan, require_governed_plan

    require_governed_plan(plan)  # REQ-1176: verify before the terminal executes plan SQL
    # The one terminal: residency, the statement on its route (the API stage's fetches already in
    # it), the audit row (REQ-074/REQ-1386).
    result = await _execute_plan(plan, state)
    from provisa.executor.money_typing import money_rows

    # REQ-2171: a money column is its number, typed by the statement's result shape.
    return await money_rows(result, plan.result_shape), graph_vars
