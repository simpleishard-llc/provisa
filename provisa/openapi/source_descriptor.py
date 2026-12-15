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

# Requirements: REQ-1865, REQ-2100, REQ-2251, REQ-2267
from __future__ import annotations

from typing import Any

from provisa.core.source_type_descriptor import SourceDescriptor


def _serves_as_table(state: Any, source_id: str, table_name: str) -> bool:
    # REQ-2267 (amended 2026-12-04, A QUERY IS NOT ATTACHED): only its code's table exports are
    # attached live; a query it generates is read through its endpoint path.
    from provisa.codesource.attach import builtin_serves_as_table

    return builtin_serves_as_table(state, source_id, table_name)


def _brand_tags(table: Any, source: Any) -> Any:  # a SuppliedTags
    """The prose columns of a branded source's table are natural language (REQ-2282); a source of
    no brand declares none, its tables being its operator's own."""
    from provisa.core.registration_tags import SuppliedTags, declared_prose
    from provisa.openapi.brands import brand_of

    brand = brand_of(source.path, source.federation_hints)
    if brand is None:
        return SuppliedTags()
    return declared_prose(table, brand.prose, brand.row_type(table.table_name))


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
        # REQ-2100, REQ-1865: a table's rows are fetched by a list of its key where its spec has
        # an operation for it (openapi.by_keys, kept per table at registration); each table's own.
        row_fetch_by_keys="provisa.events.source_loader:make_openapi_keyed_loader",
        row_fetch_by_keys_per_table=True,
        takes_arguments=True,
        serves_as_table=_serves_as_table,
        brand_tags=_brand_tags,
    ),
)
