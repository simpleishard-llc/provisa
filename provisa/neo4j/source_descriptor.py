# Copyright (c) 2026 Kenneth Stott
# Canary: 9bd08785-049f-44d5-acd4-ff07f871e9b3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Neo4j source type (REQ-2251).

It is ``engine_only`` although a Neo4jDriver factory is registered (executor/drivers/registry.py):
direct Cypher execution would need a general method to resolve arbitrary SQL join patterns back
into correct Cypher, which the reverse compiler (provisa.nl.runner.best_effort_cypher_for_sql)
does not have (REQ-1864, reverted 2026-09-26). So the router never hands a neo4j source
un-translated SQL text (GitHub issue #119); row-level materialization (REQ-1865) is the
sanctioned mechanism for its read performance.

Its own reach lands it (``materialize_only``): a refreshed copy, read by the API caller. A source
that asks to be read live (``reach: scan``, REQ-2491 (4)) on an engine with a code host attach for
it is read through its built-in code source's pgwire sidecar instead, each table its code serves
(provisa/neo4j/code_source.py), and lands by the code table rules: floored or replicated, kept for
good, or a landing TTL above 0."""

# Requirements: REQ-2251, REQ-2491
from __future__ import annotations

from typing import Any

from provisa.core.source_type_descriptor import SourceDescriptor


def _serves_as_table(state: Any, source_id: str, table_name: str) -> bool:
    # REQ-2491: only its code's table exports are attached live, as a built-in's (REQ-2267,
    # amended 2026-12-04): a source read as a copy has no code named to the engine.
    from provisa.codesource.attach import builtin_serves_as_table

    return builtin_serves_as_table(state, source_id, table_name)


DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "neo4j",
        None,
        api=True,
        engine_only=True,
        driver="provisa.executor.drivers.neo4j:Neo4jDriver",
        adapter_fetch=True,
        materialize_only=True,
        row_fetch_by_keys="provisa.events.source_loader:make_neo4j_keyed_loader",
        query_template_required=True,
        serves_as_table=_serves_as_table,
    ),
)
