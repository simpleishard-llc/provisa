# Copyright (c) 2026 Kenneth Stott
# Canary: 29f2da21-4827-4a40-ab19-e1e913fe5d0d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Qdrant source type (REQ-2251). A search (a table with a query template) is read once per
statement (REQ-1983)."""

# Requirements: REQ-2251
from __future__ import annotations

from typing import Any

from provisa.core.source_type_descriptor import SourceDescriptor


def _read_once(table: dict, state: Any) -> bool:
    return bool(table.get("query_template"))


DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "qdrant",
        "qdrant",
        live_only=True,
        read_once_per_statement=_read_once,
        driver="provisa.qdrant.direct:QdrantDriver",
        path_columns="resolved",
        write_returns_no_rows=True,
        write_refused_forms=frozenset({"delete_using", "merge", "truncate", "update_from"}),
    ),
)
