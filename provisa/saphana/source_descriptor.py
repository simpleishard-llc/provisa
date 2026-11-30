# Copyright (c) 2026 Kenneth Stott
# Canary: 2bf6dbc0-ebb6-42ba-8519-fd834f63da35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The SAP HANA source type (REQ-2251)."""

# Requirements: REQ-2251
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "saphana",
        None,
        sqlalchemy_driver="hana+hdbcli",
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
    ),
)
