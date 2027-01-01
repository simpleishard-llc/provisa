# Copyright (c) 2026 Kenneth Stott
# Canary: 2ceee35c-a6a2-4f84-97e9-2debffa100ef
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Prometheus source type (REQ-2251). Its own reach lands it (``materialize_only``); an
engine with a code host attach for it and no Prometheus connector of its own (DuckDB, PostgreSQL)
reads its tables live through its built-in code source's pgwire sidecar instead (REQ-2491), and a
table of it lands by the code table rules: floored or replicated, kept for good, or a landing TTL
above 0."""

# Requirements: REQ-2251, REQ-2491
from __future__ import annotations

from typing import Any

from provisa.core.source_type_descriptor import SourceDescriptor


def _serves_as_table(state: Any, source_id: str, table_name: str) -> bool:
    # REQ-2491: only its code's table exports, each holding every registered column, are
    # attached live, as a built-in's (REQ-2267, amended 2026-12-04). A metric or a label the
    # server gained after the source's save is read through the source's reader, as before.
    from provisa.codesource.attach import builtin_serves_as_table

    return builtin_serves_as_table(state, source_id, table_name)


DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "prometheus",
        None,
        engine_only=True,
        adapter="provisa.prometheus.source",
        adapter_fetch=True,
        materialize_only=True,
        serves_as_table=_serves_as_table,
    ),
)
