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

# Requirements: REQ-2251
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor("soda", None, adapter_fetch=True, materialize_only=True),
    SourceDescriptor("great_expectations", None, adapter_fetch=True, materialize_only=True),
)
