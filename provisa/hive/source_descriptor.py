# Copyright (c) 2026 Kenneth Stott
# Canary: e7716085-8a08-49c8-bcf7-99961a343c02
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Hive Metastore source type (REQ-2251)."""

# Requirements: REQ-2251
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "hive",
        "hive",
        lake=True,
        engine_only=True,
        scanned_in_place=True,
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:SourceRowLoader.load_keys",
    ),
)
