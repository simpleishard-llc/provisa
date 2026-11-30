# Copyright (c) 2026 Kenneth Stott
# Canary: 79b70f32-0a57-4aaf-90a0-8881c1a564b7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Apache Pinot source type (REQ-2251)."""

# Requirements: REQ-2251
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "pinot",
        None,
        adapter="provisa.pinot.source",
        materialize_only=True,
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_pinot_keyed_loader",
    ),
)
