# Copyright (c) 2026 Kenneth Stott
# Canary: d27ca6ed-05b5-4480-9c70-06ecd0791bd0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Kafka source type (REQ-2251)."""

# Requirements: REQ-2251
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "kafka",
        None,
        change_feed=True,
        columns_from_registration=True,
        engine_only=True,
        no_fault_tolerant_retry=True,
        adapter="provisa.kafka.source",
        materialize_only=True,
        row_fetch_by_keys="provisa.events.source_loader:make_kafka_keyed_loader",
        live_strategies=frozenset({"kafka"}),
    ),
)
