# Copyright (c) 2026 Kenneth Stott
# Canary: b18e5115-51ab-4237-ba92-16bbc1d5f390
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The AskAmerica source type (REQ-2251)."""

# Requirements: REQ-2251
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        "govdata",
        None,
        materialize_only=True,
        pgwire_replica=True,
        row_fetch_by_keys="provisa.federation.pgwire_replica:make_pgwire_keyed_loader",
        row_materialize_refused="a govdata source is read live on every request and is never replicated",
    ),
)
