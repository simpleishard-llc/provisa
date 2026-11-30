# Copyright (c) 2026 Kenneth Stott
# Canary: 39d1f0b9-cd5b-4230-adbc-a7e77e8a15e1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The SPARQL source type (REQ-2251)."""

# Requirements: REQ-2251
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "sparql",
        None,
        api=True,
        api_caller=True,
        adapter_fetch=True,
        materialize_only=True,
        query_template_required=True,
    ),
)
