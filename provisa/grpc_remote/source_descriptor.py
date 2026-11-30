# Copyright (c) 2026 Kenneth Stott
# Canary: b2535bf3-b35a-458a-9cd8-70f11b1898dc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The remote gRPC source type (REQ-2251)."""

# Requirements: REQ-2251
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "grpc_remote",
        None,
        api=True,
        rate_budgeted=True,
        owns_relationships=True,
        api_caller=True,
        adapter_fetch=True,
        materialize_only=True,
        path_columns="resolved",
        row_materialize_refused="an API source is filtered by its own parameters, not replicated row by row",
    ),
)
