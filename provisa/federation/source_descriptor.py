# Copyright (c) 2026 Kenneth Stott
# Canary: 7a949f33-1a20-44dd-af83-1ef388570c32
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The source types the federation engine's connectors reach that have no package of their own
(REQ-2251)."""

# Requirements: REQ-2251
from __future__ import annotations

from provisa.core.source_type_descriptor import SourceDescriptor

DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor("firebird", None),
    SourceDescriptor("motherduck", None),
    SourceDescriptor("redshift", "redshift"),
    SourceDescriptor(
        "delta_lake",
        None,
        lake=True,
        time_travel=True,
        engine_only=True,
        scanned_in_place=True,
    ),
    SourceDescriptor(
        "iceberg",
        None,
        lake=True,
        time_travel=True,
        engine_only=True,
        scanned_in_place=True,
    ),
    SourceDescriptor("hive_s3", None, lake=True, engine_only=True),
    SourceDescriptor("sharepoint", "postgres"),
    SourceDescriptor("salesforce", "postgres"),
    SourceDescriptor("servicenow", None),
    SourceDescriptor("jira", None),
    SourceDescriptor("cloudops", None),
    SourceDescriptor("splunk", None),
    SourceDescriptor("airport", None),
)
