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
sanctioned mechanism for its read performance."""

# Requirements: REQ-2251
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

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
    ),
)
