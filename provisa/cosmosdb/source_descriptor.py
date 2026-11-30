# Copyright (c) 2026 Kenneth Stott
# Canary: 37a97cbd-2bed-48f3-9088-6c00040748cf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Azure Cosmos DB source type (REQ-2251). A table with a query or parameters is read once
per statement (REQ-1982)."""

# Requirements: REQ-2251
from __future__ import annotations

from typing import Any

from provisa.core.source_type_descriptor import SourceDescriptor


def _read_once(table: dict, state: Any) -> bool:
    from provisa.cosmosdb.table import has_parameters

    return bool(table.get("query_template")) or has_parameters(table)


DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "cosmosdb",
        None,
        read_once_per_statement=_read_once,
        engine_only=True,
        adapter_fetch=True,
        materialize_only=True,
        path_columns="resolved",
        row_fetch_by_keys="provisa.cosmosdb.loader:make_cosmosdb_keyed_loader",
    ),
)
