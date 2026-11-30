# Copyright (c) 2026 Kenneth Stott
# Canary: d82a3850-1a38-451b-877c-c64dc210a447
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The OData code source type (REQ-2251). Its built-in code reads it (REQ-2192). A code table is a function run in its
worker, read once per statement unless the engine attaches its built host (REQ-2100)."""

# Requirements: REQ-2251
from __future__ import annotations

from typing import Any

from provisa.core.source_type_descriptor import SourceDescriptor


def _read_once(table: dict, state: Any) -> bool:
    from provisa.codesource.table import read_in_worker

    return read_in_worker(table, state)


DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "odata",
        "duckdb",
        read_once_per_statement=_read_once,
        adapter_fetch=True,
        materialize_only=True,
        path_columns="resolved",
    ),
)
