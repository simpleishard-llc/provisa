# Copyright (c) 2026 Kenneth Stott
# Canary: c3dcee3b-1e93-4907-a9d1-1bb4af31c38e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The traces source type (REQ-2251, REQ-2494).

Its spans are written by the collector into the source's own Iceberg tables and read there by the
engine: engine only (no direct driver), and live only (pushed, so never replicated).
"""

# Requirements: REQ-2251, REQ-2494
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor("traces", None, engine_only=True, live_only=True),
)
