# Copyright (c) 2026 Kenneth Stott
# Canary: 63ca7d18-98fb-4285-8da1-f88698f383d8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Google Sheets source type (REQ-2251)."""

# Requirements: REQ-2251
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "google_sheets",
        None,
        engine_only=True,
        scanned_in_place=True,
        adapter_fetch=True,
        materialize_only=True,
    ),
)
