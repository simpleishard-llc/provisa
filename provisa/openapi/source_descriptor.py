# Copyright (c) 2026 Kenneth Stott
# Canary: 513674de-82fc-4d48-baa0-95eb8b690eaf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The OpenAPI source type (REQ-2251), a built-in code source (REQ-2267). Its type's own reach
lands it (``materialize_only``); every engine with a code host attach for it reads it live through
its pgwire sidecar instead (codesource.attach, federation.codehost_connectors), and a table of it
lands by the code table rules: floored or replicated, kept for good, or a landing TTL above 0."""

# Requirements: REQ-2251, REQ-2267
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "openapi",
        None,
        api=True,
        rate_budgeted=True,
        api_caller=True,
        adapter_fetch=True,
        materialize_only=True,
        path_columns="resolved",
        row_materialize_refused="an API source is filtered by its own parameters, not replicated row by row",
        takes_arguments=True,
    ),
)
