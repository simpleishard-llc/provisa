# Copyright (c) 2026 Kenneth Stott
# Canary: af421cd8-3665-43b7-ba44-f3255159b65a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Elasticsearch source type (REQ-2251). A native search (a table with a query template) is
read once per statement (REQ-2017)."""

# Requirements: REQ-2251
from __future__ import annotations

from typing import Any

from provisa.core.source_type_descriptor import SourceDescriptor


def _read_once(table: dict, state: Any) -> bool:
    return bool(table.get("query_template"))


DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "elasticsearch",
        None,
        read_once_per_statement=_read_once,
        adapter="provisa.elasticsearch.source",
        materialize_only=True,
        path_columns="resolved",
        row_fetch_by_keys="provisa.events.source_loader:make_elasticsearch_keyed_loader",
    ),
)
