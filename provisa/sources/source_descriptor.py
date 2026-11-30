# Copyright (c) 2026 Kenneth Stott
# Canary: a0c1c123-9259-4a97-bb35-f1a1a696e19c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Supabase ``wrappers`` source types (REQ-1871/1874): each registrable, reached by no
connector, dialect or driver yet (REQ-2251)."""

# Requirements: REQ-2251
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor("airtable", None, stub=True),
    SourceDescriptor("auth0", None, stub=True),
    SourceDescriptor("aws_cognito", None, stub=True),
    SourceDescriptor("dynamodb", None, stub=True),
    SourceDescriptor("firebase", None, stub=True),
    SourceDescriptor("logflare", None, stub=True),
    SourceDescriptor("s3_vectors", None, stub=True),
    SourceDescriptor("calcom", None, stub=True),
    SourceDescriptor("calendly", None, stub=True),
    SourceDescriptor("clerk", None, stub=True),
    SourceDescriptor("cloudflare_d1", None, stub=True),
    SourceDescriptor("gravatar", None, stub=True),
    SourceDescriptor("hubspot", None, stub=True),
    SourceDescriptor("infura", None, stub=True),
    SourceDescriptor("notion", None, stub=True),
    SourceDescriptor("orb", None, stub=True),
    SourceDescriptor("paddle", None, stub=True),
    SourceDescriptor("slack", None, stub=True),
)
