# Copyright (c) 2026 Kenneth Stott
# Canary: 7307b84b-9061-4be1-9551-23f39f3da4e7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The file source types (REQ-2251)."""

# Requirements: REQ-2251
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "sqlite",
        "sqlite",
        sqlalchemy_driver="sqlite",
        direct_by_declared_types=True,
        adapter="provisa.file_source.source",
        adapter_fetch=True,
        materialize_only=True,
        path_columns="extracted",
    ),
    SourceDescriptor("csv", None, adapter="provisa.file_source.source", path_columns="extracted"),
    SourceDescriptor(
        "parquet", None, adapter="provisa.file_source.source", path_columns="extracted"
    ),
    SourceDescriptor(
        "files",
        None,
        pgwire_replica=True,
        row_fetch_by_keys="provisa.federation.pgwire_replica:make_pgwire_keyed_loader",
    ),
)
