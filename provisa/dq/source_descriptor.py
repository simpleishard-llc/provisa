# Copyright (c) 2026 Kenneth Stott
# Canary: 28fb709f-7510-47bd-95da-d0432809edb6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The data quality source types (REQ-2251)."""

# Requirements: REQ-2251, REQ-1443, REQ-1375
from __future__ import annotations

from typing import Any

from provisa.core.ontology_exclusion import EXCLUDING_TAG
from provisa.core.registration_tags import SuppliedTags, on_table_and_columns
from provisa.core.source_type_descriptor import SourceDescriptor


def _supplied_tags(table: Any, manifest: Any) -> SuppliedTags:  # no code: manifest is None
    """REQ-1375 (amended 2026-12-08, SOURCE-SUPPLIED TAGS): a checker table holds check outcomes,
    a scan log and no business record (REQ-1443), so it and each of its columns is technical."""
    return on_table_and_columns(table, EXCLUDING_TAG)


DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "soda", None, adapter_fetch=True, materialize_only=True, supplied_tags=_supplied_tags
    ),
    SourceDescriptor(
        "great_expectations",
        None,
        adapter_fetch=True,
        materialize_only=True,
        supplied_tags=_supplied_tags,
    ),
)
