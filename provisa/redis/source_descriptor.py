# Copyright (c) 2026 Kenneth Stott
# Canary: 8e1fe461-d94e-48da-b1bf-ffbe1d3fa833
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Redis source type (REQ-2251)."""

# Requirements: REQ-2251
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "redis",
        None,
        engine_only=True,
        adapter="provisa.redis.source",
        materialize_only=True,
        row_fetch_by_keys="provisa.events.source_loader:make_redis_keyed_loader",
    ),
)
