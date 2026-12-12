# Copyright (c) 2026 Kenneth Stott
# Canary: d5a172f7-9e7b-42d6-beb1-c0f0b97bf10e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Microsoft 365 source type (REQ-2251)."""

# Requirements: REQ-2251, REQ-1923
from __future__ import annotations

from provisa.core.canonical_mail import supplied_tags
from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "microsoft_365",
        "postgres",
        adapter_fetch=True,
        materialize_only=True,
        api_written=True,
        supplied_tags=supplied_tags,
    ),
)
