# Copyright (c) 2026 Kenneth Stott
# Canary: 7c1e5a83-9d24-4b6f-a0c7-e43f8b2d9615
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Power BI source type (REQ-2251, REQ-2495), a built-in code source (REQ-2267). Its tables are
read from the APIs at each refresh and landed (PULL)."""

# Requirements: REQ-2251, REQ-2267, REQ-2495
from __future__ import annotations

from typing import Any

from provisa.core.source_type_descriptor import SourceDescriptor


def _serves_as_table(state: Any, source_id: str, table_name: str) -> bool:
    from provisa.codesource.attach import builtin_serves_as_table

    return builtin_serves_as_table(state, source_id, table_name)


def _supplied_tags(table: Any, manifest: Any) -> Any:  # a Table; a SuppliedTags
    """REQ-2282: the prose columns of the Power BI table being registered: its descriptions."""
    from provisa.core.registration_tags import PROSE_TAG, on_columns
    from provisa.powerbi.scan import PROSE

    return on_columns(table, PROSE_TAG, PROSE.get(table.table_name, ()))


def _read_once(table: dict, state: Any) -> bool:
    from provisa.codesource.table import read_in_worker

    return read_in_worker(table, state)


DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "powerbi",
        "duckdb",
        read_once_per_statement=_read_once,
        adapter_fetch=True,
        materialize_only=True,
        path_columns="resolved",
        serves_as_table=_serves_as_table,
        supplied_tags=_supplied_tags,
        bi_models="provisa.powerbi.discovery:models",
    ),
)
