# Copyright (c) 2026 Kenneth Stott
# Canary: 7d3a9e14-5c2b-4a68-b1f7-0e4c8d6a2b59
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The compiled plan of a GraphQL query, kept so a repeated request does not rebuild it (REQ-1877).

Parsing, validating and compiling one GraphQL query costs several milliseconds of pure Python and
yields the same SQL every time its inputs are the same. A plan is the result of those stages — the
request's directives and its compiled ``CompiledQuery`` list — kept through
``provisa.pgwire.governed_plan``, the one mechanism every surface keeps a plan with (same store,
same key discipline, same invalidation). A request whose plan is cached goes straight to the one
compiled pipeline, which governs it (keeping its own governed form), asks the approval hook, reads
fresh materialized views and Kafka windows, and consults the response cache — all per call.

Beyond what every stage's key carries (generation, role), this stage's inputs are the query text
and its variables, each taken as its shape with its values beside it (``api.generated_plan``): a
query is compiled once for every value its variables and its literals carry, and a value that
decides the plan -- an enum's name, a directive's argument, a Boolean @include reads -- is part of
the key. Beyond the role's governance objects, a plan is anchored to the GraphQL schema object it
was compiled against. The caller's session variables are no input: compiling reads
none, and the pipeline writes into the governed statement those its row filters name
(``governed_plan.for_session``), so every caller of the role shares the plan.

What is never kept here: anything that is not a plain query — mutations, subscriptions,
introspection, command fields and normalized reads take the ordinary path and are not offered
here. A query holding read-command fields (REQ-205) is not kept either, even beside table fields:
a plan holds compiled table fields only, so a kept plan of it would answer without its command
fields."""

# Requirements: REQ-1877, REQ-2403, REQ-2404

from __future__ import annotations

import copy
import functools
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from provisa.api.generated_plan import GraphQLShape, Planned
from provisa.compiler.directives import QueryDirectives
from provisa.pgwire.governed_plan import PlanSlot, planned_now
from provisa.compiler.sql_types import CompiledQuery


@dataclass(frozen=True)
class GraphQLPlan:
    """One query's directives and compiled fields."""

    directives: QueryDirectives
    prepared: tuple[CompiledQuery, ...]

    def prepared_copies(self) -> list[CompiledQuery]:
        """Fresh copies for one request: execution rewrites a compiled field in place. Each
        field's statement tree (``CompiledQuery.built``) is shared, not copied: no stage changes
        it -- a step that changes a statement copies its tree first (``statement_copy``) and
        ``entry_statement`` hands the tree on uncopied for exactly this reuse (REQ-913,
        REQ-1877)."""
        return [_request_copy(compiled) for compiled in self.prepared]


def _request_copy(compiled: CompiledQuery) -> CompiledQuery:
    """A copy of ``compiled`` that shares only what no request can change: its scalars, its frozen
    ``ColumnRef``s and its statement tree (see :meth:`GraphQLPlan.prepared_copies`). Every
    container it holds is the copy's own, the lists inside a bound value included. It runs on
    every request a kept plan answers, so it names the containers rather than walking every value
    as ``copy.deepcopy`` does (REQ-2403); a container field added to ``CompiledQuery`` is added
    here."""
    own = copy.copy(compiled)
    own.params = _own_value(compiled.params)
    own.columns = list(compiled.columns)
    own.sources = set(compiled.sources)
    own.sort_columns = list(compiled.sort_columns)
    own.api_args = _own_value(compiled.api_args)
    own.agg_columns = list(compiled.agg_columns)
    own.filters = list(compiled.filters)
    own.group_by_columns = list(compiled.group_by_columns)
    own.gql_remote_extra_selections = _own_value(compiled.gql_remote_extra_selections)
    return own


def _own_value(value: Any) -> Any:
    """``value`` with its lists and dicts copied at every depth; every other value bound to a
    statement is an immutable scalar."""
    if isinstance(value, list):
        return [_own_value(v) if isinstance(v, (list, dict)) else v for v in value]
    if isinstance(value, dict):
        return {k: _own_value(v) if isinstance(v, (list, dict)) else v for k, v in value.items()}
    return value


class PlanRequest:
    """One request's view of the plan store: look the plan up, or keep the one it builds. Requests
    that miss on one shape at the same time parse and compile it once (REQ-2404).

    ``compile_text`` compiles another text and variables of the request's shape, for its proof."""

    def __init__(
        self,
        state: Any,
        *,
        role_id: str,
        surface: Any,
        schema: Any,
        query: str,
        variables: dict | None,
        exact_decimals: bool,
        eligible: bool,
        compile_text: Callable[[str, dict], tuple[QueryDirectives, list[CompiledQuery]]],
    ) -> None:
        """``surface``: the role's, as the request took it; ``schema``: the one it is served by,
        the surface's or its federated form."""
        self._state = state
        self._role_id = role_id
        self._surface = surface
        self._compile_text = compile_text
        self._shape: GraphQLShape | None = None
        if eligible:
            self._shape = GraphQLShape(
                functools.partial(
                    PlanSlot,
                    state,
                    "graphql",
                    role_id,
                    exact_decimals,
                    held=(surface, schema),
                    statement=query,
                ),
                query,
                variables or {},
            )

    def document(self, schema: Any, query: str, ctx: Any, parse: Callable[..., Any]) -> Any:
        """``query`` parsed and validated against ``schema``: the text-only kept form of a
        GraphQL request (REQ-1897, amended 2026-11-23). Parsing and validating read only the text
        and the schema, never the variables, so the same text with new variables is not parsed or
        validated again -- only compiled with its values (the compiled SQL depends on them). Kept
        for any document under the rules every kept plan follows, anchored to the schema object
        it was validated against. A document that fails is never kept: each request is refused
        anew. ``parse``: ``compiler.parser.parse_query``, as the caller holds it."""
        slot = PlanSlot(
            self._state,
            "graphql_document",
            self._role_id,
            query,
            held=(self._surface, schema),
            statement=query,
        )
        return planned_now(slot, lambda: (parse(schema, query, ctx=ctx), True))

    def cached(self) -> GraphQLPlan | None:
        kept = self._shape.cached() if self._shape is not None else None
        return None if kept is None else GraphQLPlan(kept.beside, kept.compiled)

    def compiled(
        self, directives: QueryDirectives, build: Callable[[], list[CompiledQuery]]
    ) -> list[CompiledQuery]:
        """This request's fields as ``build`` compiles them, kept as its shape's plan. A document
        that compiles to none is not kept."""
        if self._shape is None:
            return build()

        def own() -> Planned:
            return Planned(directives, tuple(_request_copy(compiled) for compiled in build()))

        def another(text: str, variables: dict[str, Any]) -> Planned:
            beside, compiled = self._compile_text(text, variables)
            return Planned(beside, tuple(compiled))

        made = self._shape.planned(own, another)
        return GraphQLPlan(made.beside, made.compiled).prepared_copies()
