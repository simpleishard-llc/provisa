# Copyright (c) 2026 Kenneth Stott
# Canary: 552471cb-702a-47c6-80b8-763afaa3815e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The JDBC source type (REQ-2251). A table its replica does not serve is read at its floor, once
per statement (REQ-2191). Its dialect is each source's own (``settings.SQL_DIALECT``)."""

# Requirements: REQ-2251
from __future__ import annotations

from typing import Any

from provisa.core.source_type_descriptor import SourceDescriptor


def _read_once(table: dict, state: Any) -> bool:
    from provisa.jdbc_source.table import read_at_floor

    return read_at_floor(table, state)


DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "jdbc",
        None,
        read_once_per_statement=_read_once,
        engine_only=True,
        driver="provisa.executor.drivers.jdbc_source:JdbcSourceDriver",
        path_columns="extracted",
    ),
)
