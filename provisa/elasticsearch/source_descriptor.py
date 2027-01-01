# Copyright (c) 2026 Kenneth Stott
# Canary: af421cd8-3665-43b7-ba44-f3255159b65a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Elasticsearch source type (REQ-2251), a built-in code source (REQ-2487, REQ-2267). Its
type's own reach lands it (``materialize_only``); an engine with a code host attach for it and no
native in-place connector of its own (DuckDB, PostgreSQL) reads its index tables live through its
pgwire sidecar instead (codesource.attach), and a table of it lands by the code table rules:
floored or replicated, kept for good, or a landing TTL above 0. A native search (a table with a
query template) is read once per statement (REQ-2017), through the source's reader: it is no
table of the code."""

# Requirements: REQ-2251, REQ-2487
from __future__ import annotations

from typing import Any

from provisa.core.source_type_descriptor import SourceDescriptor


def _read_once(table: dict, state: Any) -> bool:
    return bool(table.get("query_template"))


def _serves_as_table(state: Any, source_id: str, table_name: str) -> bool:
    # REQ-2487: only its code's table exports are attached live, as a built-in's (REQ-2267,
    # amended 2026-12-04); a native search (REQ-2017) is read through the source's reader, even
    # one named as an index is.
    from provisa.codesource.attach import builtin_serves_as_table

    searched = any(
        t["source_id"] == source_id and t["table_name"] == table_name and t["query_template"]
        for t in state.tables
    )
    return not searched and builtin_serves_as_table(state, source_id, table_name)


DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "elasticsearch",
        None,
        read_once_per_statement=_read_once,
        adapter="provisa.elasticsearch.source",
        materialize_only=True,
        path_columns="resolved",
        row_fetch_by_keys="provisa.events.source_loader:make_elasticsearch_keyed_loader",
        serves_as_table=_serves_as_table,
    ),
)
