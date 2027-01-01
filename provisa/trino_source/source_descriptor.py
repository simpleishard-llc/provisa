# Copyright (c) 2026 Kenneth Stott
# Canary: f5f52623-cd22-40cd-b2d6-dcc9aae00368
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Trino source type (REQ-2251): a remote Trino or Presto coordinator, reached by its direct
driver and read live through its built-in Rust code source (REQ-2486)."""

# Requirements: REQ-2251, REQ-2486
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "trino",
        None,
        driver="provisa.executor.drivers.sqlalchemy_driver:trino_driver",
        path_columns="extracted",
        row_fetch_by_keys="provisa.events.source_loader:make_direct_keyed_loader",
    ),
)
