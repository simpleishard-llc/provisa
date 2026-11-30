# Copyright (c) 2026 Kenneth Stott
# Canary: fee514b1-95eb-4fa4-a4b3-702d5915d93a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The API source kinds that are no other package's type (REQ-2251): a GraphQL and a gRPC API
read through the API caller (``models.ApiSourceType``, REQ-295)."""

# Requirements: REQ-2251
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor("graphql_api", None, api=True, api_caller=True),
    SourceDescriptor("grpc_api", None, api=True, api_caller=True),
)
