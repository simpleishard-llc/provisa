# Copyright (c) 2026 Kenneth Stott
# Canary: 135c4537-d567-4f83-bc04-c1f8d6d7a06c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Cassandra source type (REQ-2251)."""

# Requirements: REQ-2251
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "cassandra",
        None,
        engine_only=True,
        adapter="provisa.cassandra.source",
        materialize_only=True,
        row_fetch_by_keys="provisa.events.source_loader:make_cassandra_keyed_loader",
    ),
)
