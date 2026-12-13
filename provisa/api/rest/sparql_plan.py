# Copyright (c) 2026 Kenneth Stott
# Canary: e41a7c95-5b2d-4c68-9f07-3a8d6e1b0c52
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A role's SPARQL vocabulary and a SPARQL query's compile, kept so a repeated request does not
build them again (REQ-2403), as ``cypher_plan`` keeps Cypher's.

The vocabulary is a pure function of the role's label map, its context, the base IRI and the live
terms' groundings. It is kept with the label map it is built from, so it has that map's lifetime
and its rule: one org's, one role's, one model version's, never one built during a rebuild
(``cypher_plan.kept_label_map``). It answers only under the glossary version it was built under
(``glossary_version``), which is read from the control plane on every request: a term approved or
retired anywhere is in the next request's vocabulary.

A compiled query is a plan of the one store every surface keeps a plan in
(``pgwire.governed_plan``), anchored to the vocabulary it was read against, and it is looked for
before the query is parsed, lowered or validated. What it holds once a request was admitted
(``CompiledSparql.admitted``) is the statement the pipeline is handed.

What is never kept: a query read over a graph session's own objects, a query calling a command
(each of its runs binds the command as the caller), and a refusal."""

# Requirements: REQ-2403, REQ-1877, REQ-2135

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from provisa._encoders import plans
from provisa.pgwire.governed_plan import DecisionSlot, PlanSlot, planned

if TYPE_CHECKING:
    from provisa.gql.label_map import CypherLabelMap
    from provisa.sparql_query.compiler import CompiledSparql
    from provisa.sparql_query.session_graph import SessionRead
    from provisa.sparql_query.vocabulary import Vocabulary

_STAGE = "sparql"

#: The settings a translation reads: the parts a UNION may have and the depth a path may reach.
_SETTINGS = ("graph.union_limit", "graph.depth_limit")


async def kept_vocabulary(
    label_map: "CypherLabelMap",
    ctx: Any,
    role_id: str,
    base: str,
    version: tuple[int | str | None, ...],
    build: Callable[[], Awaitable["Vocabulary"]],
) -> "Vocabulary":
    """``role_id``'s vocabulary over ``label_map`` and ``ctx`` under ``base`` and the glossary
    ``version``, built by ``build`` only when none is kept, once however many requests miss on
    it at the same time. Every request it answers shares it: callers read it, never change it."""
    slot = DecisionSlot(label_map.memo, plans.Key(_STAGE, role_id), (ctx,), (base, *version))

    async def built() -> tuple["Vocabulary", bool]:
        return await build(), True

    return await planned(slot, built)


async def kept_query(
    state: Any,
    role_id: str,
    query: str,
    read: "SessionRead",
    build: Callable[[], tuple["CompiledSparql", bool]],
) -> "CompiledSparql":
    """``query`` compiled for ``role_id`` over ``read``, by ``build`` only when none is kept.
    ``build`` answers it and whether another request may use it."""
    from provisa.core import settings_registry
    from provisa.security.selected_domains import wildcard_selection

    if read.graph is not read.model:  # over the graph session's own objects (read_over)
        return build()[0]
    # REQ-2376: a query is lowered for the domain filter's selection its wildcards reach.
    selection = wildcard_selection()
    slot = PlanSlot(
        state,
        _STAGE,
        role_id,
        query,
        None if selection is None else sorted(selection),
        [settings_registry.value(name) for name in _SETTINGS],
        # The vocabulary is one label map's, one base IRI's and one glossary version's.
        extra_anchors=(read.vocab,),
        statement=query,
    )

    async def built() -> tuple["CompiledSparql", bool]:
        return build()

    return await planned(slot, built)
