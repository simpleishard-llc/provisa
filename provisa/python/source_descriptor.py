# Copyright (c) 2026 Kenneth Stott
# Canary: 2666b305-82c7-45ce-8190-e5d034ad78cf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Python code source type (REQ-2251). A code table is a function run in its
worker, read once per statement unless the engine attaches its built host (REQ-2100)."""

# Requirements: REQ-2251
from __future__ import annotations

from typing import Any

from provisa.core.source_type_descriptor import SourceDescriptor


def _read_once(table: dict, state: Any) -> bool:
    from provisa.codesource.table import read_in_worker

    return read_in_worker(table, state)


def _supplied_tags(table: Any, manifest: Any) -> Any:  # a SuppliedTags or None
    from provisa.codesource.table import supplied_tags

    return supplied_tags(table, manifest)


DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "python",
        "duckdb",
        read_once_per_statement=_read_once,
        # REQ-1375 (amended 2026-12-08): the tags its @table metadata names (tags=a,b,c).
        supplied_tags=_supplied_tags,
        driver="provisa.codesource.direct:CodeDriver",
        adapter_fetch=True,
        materialize_only=True,
        path_columns="resolved",
    ),
)
