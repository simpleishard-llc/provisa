# Copyright (c) 2026 Kenneth Stott
# Canary: c19806e4-20e6-4800-b16c-0fac229abbbd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The remote GraphQL source type (REQ-2251)."""

# Requirements: REQ-2251
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "graphql_remote",
        None,
        api=True,
        rate_budgeted=True,
        owns_relationships=True,
        forwards_nested_selection=True,
        columns_from_registration=True,
        api_caller=True,
        adapter_fetch=True,
        materialize_only=True,
        path_columns="resolved",
        row_fetch_by_keys="provisa.events.source_loader:make_graphql_remote_keyed_loader",
        row_fetch_by_keys_per_table=True,
        takes_arguments=True,
    ),
)
