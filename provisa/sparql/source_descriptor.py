# Copyright (c) 2026 Kenneth Stott
# Canary: 39d1f0b9-cd5b-4230-adbc-a7e77e8a15e1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The SPARQL source type (REQ-2251). Its own reach lands it (``materialize_only``): a refreshed
copy, read by the API caller. A source that asks to be read live (``reach: scan``, REQ-2491 (4)) on
an engine with a code host attach for it is read through its built-in code source's pgwire
sidecar instead, each table its code serves, and lands by the code table rules: floored or
replicated, kept for good, or a landing TTL above 0."""

# Requirements: REQ-2251, REQ-2491
from __future__ import annotations

from typing import Any

from provisa.core.source_type_descriptor import SourceDescriptor


def _serves_as_table(state: Any, source_id: str, table_name: str) -> bool:
    # REQ-2491: only its code's table exports, each holding every registered column, are attached
    # live, as a built-in's (REQ-2267, amended 2026-12-04): an inferred table of its reasoner is
    # no table of the code, and a source read as a copy has no code named to the engine.
    from provisa.codesource.attach import builtin_serves_as_table

    return builtin_serves_as_table(state, source_id, table_name)


DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "sparql",
        None,
        api=True,
        api_caller=True,
        adapter_fetch=True,
        materialize_only=True,
        query_template_required=True,
        serves_as_table=_serves_as_table,
    ),
)
