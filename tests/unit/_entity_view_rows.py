# Copyright (c) 2026 Kenneth Stott
# Canary: 2e9b7c14-6a3f-4d58-b0e2-91c4f7a8d365
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Test helper: an entity view as a schema build's registered table row (``fetch_tables``)."""

# Requirements: REQ-2281

from __future__ import annotations

from typing import Any

from provisa.core.models import DERIVED_SOURCE_ID
from provisa.entities.served import ServedTable, registered_type


def _column(name: str, kind: str, *, key: bool, visible_to: list[str]) -> dict[str, Any]:
    """A served column, in the shape a registered table's column takes (``fetch_tables``)."""
    return {
        "column_name": name,
        "data_type": registered_type(kind),
        "visible_to": list(visible_to),
        "masks": [],
        "alias": None,
        "description": None,
        "path": None,
        "is_primary_key": key,
        "object_fields": [],
        "native_filter_type": None,
        "native_filter_required": None,
        "required_by_steward": False,
        "scope": "domain",
        "gql_selection": None,
        "missing_at_source": False,
        "epoch_unit": None,
        "array_depth": 0,
        "element_type": None,
        "native_type": None,
        "native_platform": None,
        "subtype": None,
        "fake": None,
        "fake_stable": False,
        "fake_stable_version": None,
        "synthetic_rule": None,
        "fake_why": None,
        "embedding": False,
        "embedding_model": None,
    }


def view_row(view: ServedTable, table_id: int, role_ids: list[str]) -> dict[str, Any]:
    """``view`` registered under ``table_id`` as a schema build reads it, each column granted to
    every role of ``role_ids``."""
    return {
        "id": table_id,
        "source_id": DERIVED_SOURCE_ID,
        "domain_id": view.domain_id,
        "schema_name": view.schema_name,
        "table_name": view.table_name,
        "alias": view.alias,
        "description": view.description,
        "unique_constraints": [],
        "l1_cluster": None,
        "l2_cluster": None,
        "l3_cluster": None,
        "enable_aggregates": True,
        "enable_group_by": True,
        "view_sql": "SELECT 1",
        "dq_contract": None,
        "profiler_source_id": None,
        "live": {},
        "push_debounce_quiet": 0.0,
        "push_debounce_max_delay": 5.0,
        "cache_ttl": None,
        "row_materialize": False,
        "role_ttl": {},
        "replicate": None,
        "load_protected": None,
        "region": None,
        "root_fields": {},
        "withdrawn": False,
        "source_withdrawn": False,
        "off_peak_window": None,
        "off_peak_tz": None,
        "file_glob": None,
        "source_file_column": None,
        "delta": None,
        "table_format": None,
        "change_signal": None,
        "watermark_column": None,
        "probe_type": None,
        "freshness_command": None,
        "pagination": None,
        "landing_filter": None,
        "log": None,
        "read_wait": None,
        "freshness_gate": None,
        "query_template": None,
        "business_key": None,
        "valid_time": None,
        "recorded_time": None,
        "mv_refresh_interval": None,
        "mv_allowed_lateness": None,
        "write_grants": [],
        "columns": [
            _column(n, k, key=n == view.primary, visible_to=role_ids) for n, k in view.columns
        ],
    }
