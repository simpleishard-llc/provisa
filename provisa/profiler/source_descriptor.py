# Copyright (c) 2026 Kenneth Stott
# Canary: 694a4412-76f7-4afe-a29f-95cdae5ef8e2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Data Profiler source type (REQ-2251)."""

# Requirements: REQ-2251, REQ-1934, REQ-1375
from __future__ import annotations

from typing import Any

from provisa.core.ontology_exclusion import EXCLUDING_TAG
from provisa.core.registration_tags import SuppliedTags, on_table_and_columns
from provisa.core.source_type_descriptor import SourceDescriptor


def _supplied_tags(table: Any, manifest: Any) -> SuppliedTags:  # no code: manifest is None
    """REQ-1375 (amended 2026-12-08, SOURCE-SUPPLIED TAGS): a profile result table holds measures
    of another table's columns (REQ-1934), no business record, so it and each of its columns is
    technical."""
    return on_table_and_columns(table, EXCLUDING_TAG)


DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "data_profiler",
        None,
        adapter_fetch=True,
        materialize_only=True,
        supplied_tags=_supplied_tags,
    ),
)
