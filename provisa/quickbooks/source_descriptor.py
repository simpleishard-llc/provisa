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

# Requirements: REQ-2251
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "quickbooks",
        None,
        api=True,
        adapter_fetch=True,
        materialize_only=True,
        path_columns="resolved",
    ),
)
