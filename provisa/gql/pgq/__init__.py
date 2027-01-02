# Copyright (c) 2026 Kenneth Stott
# Canary: 28a86dea-6ade-4a4a-a2e2-9c132781df56
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SQL/PGQ's front end (REQ-2515): a ``GRAPH_TABLE`` of a statement read into the graph IR and
written out, by the back end every graph language shares, as the joins it stands for.

- ``names``: what the names a pattern writes stand for, each spelled as SQL spells it.
- ``matching``: each way the pattern's elements stand for tables and relationships of the graph.
- ``declared``: a declared graph as a label map of its own, whose names these are.
- ``declaring``: ``CREATE PROPERTY GRAPH`` held to its author's model and made whole.
- ``written_out``: the IR of each, lowered, and the derived table put where the GRAPH_TABLE stood.
"""

# Requirements: REQ-2515

from provisa.gql.pgq.declared import for_author, for_reader
from provisa.gql.pgq.names import NotInGraph
from provisa.gql.pgq.written_out import mentions, plain_definition, refuse_left, rewrite

__all__ = [
    "NotInGraph",
    "for_author",
    "for_reader",
    "mentions",
    "plain_definition",
    "refuse_left",
    "rewrite",
]
