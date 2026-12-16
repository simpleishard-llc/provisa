# Copyright (c) 2026 Kenneth Stott
# Canary: a491edce-8f94-4801-be80-e023b711d8b0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The QuickBooks Online source type (REQ-2251)."""

# Requirements: REQ-2251, REQ-2282
from __future__ import annotations

from typing import Any

from provisa.core.registration_tags import SuppliedTags, declared_prose
from provisa.core.source_type_descriptor import SourceDescriptor


def _supplied_tags(table: Any, manifest: Any) -> SuppliedTags:  # no code: manifest is None
    """An entity's prose columns are natural language (REQ-2282)."""
    from provisa.quickbooks.entities import PROSE, entity

    return declared_prose(table, PROSE, entity(table.table_name).name)


DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "quickbooks",
        None,
        api=True,
        adapter_fetch=True,
        materialize_only=True,
        path_columns="resolved",
        supplied_tags=_supplied_tags,
    ),
)
