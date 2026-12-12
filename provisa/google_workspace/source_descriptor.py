# Copyright (c) 2026 Kenneth Stott
# Canary: 73af6180-1655-4892-b2f0-6dfae26b0339
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Google Workspace source type (REQ-2251)."""

# Requirements: REQ-2251, REQ-1923
from __future__ import annotations

from provisa.core.canonical_mail import supplied_tags
from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "google_workspace",
        "postgres",
        adapter_fetch=True,
        materialize_only=True,
        api_written=True,
        supplied_tags=supplied_tags,
    ),
)
