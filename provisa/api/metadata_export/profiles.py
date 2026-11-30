# Copyright (c) 2026 Kenneth Stott
# Canary: 4f1c8a27-93d6-4e0b-b5a2-7e6d1c09f3b8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A product's profile results, as a catalog that takes table and column profiles is sent them
(REQ-1953).

Publishing a product sends its members' latest profiles as it sends its data-quality results.
Each is the profile a product shows (REQ-2180, A PROFILE SHOWN IS SANITIZED), read as the role the
catalog is published as (REQ-2152): a column that role is not served is left out, and a masked or
PII-tagged one carries its counts and no value. Only the columns the catalog is sent are profiled
in it, so no profile names a column the catalog was not given.
"""

# Requirements: REQ-1953, REQ-2180, REQ-2152

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from provisa.api.metadata_export.model import ColumnProfile, MetadataSnapshot, TableProfile

if TYPE_CHECKING:
    from provisa.api.metadata_export.model import TableAsset
    from provisa.core.offer_profiles import Profile


def _when(value: Any) -> datetime:
    """A run's time as the profile carries it: a datetime, or its ISO text (offer_profiles)."""
    return value if isinstance(value, datetime) else datetime.fromisoformat(value)


def table_profile(table: "TableAsset", profile: "Profile") -> TableProfile:
    """``profile`` (a member's latest, already sanitized for the reading role) as ``table`` is
    published: one column profile per ``columns`` row naming a column ``table`` publishes, by its
    registered name."""
    published = {column.name for column in table.columns}
    run = profile.run
    return TableProfile(
        table=table.ref,
        run_id=run["run_id"],
        run_time=_when(run["run_time"]),
        row_count=run.get("row_count"),
        columns=tuple(
            ColumnProfile(
                name=row["physical_column"],
                row_count=row.get("row_count"),
                null_count=row.get("null_count"),
                null_share=row.get("null_share"),
                distinct_count=row.get("distinct_count"),
                distinct_ratio=row.get("distinct_ratio"),
                min_value=row.get("min_value"),
                max_value=row.get("max_value"),
                mean=row.get("mean"),
                stddev=row.get("stddev"),
                variance=row.get("variance"),
            )
            for row in profile.results.get("columns", [])
            if row["physical_column"] in published
        ),
    )


async def published_profiles(
    snapshot: MetadataSnapshot,
    latest: Callable[["TableAsset"], Awaitable["Profile | None"]],
) -> list[TableProfile]:
    """The latest profile of each product member ``snapshot`` publishes, by ``latest`` (a
    member's latest profile as the catalog's role reads it; None for a member with no profiler
    or no successful run, which sends nothing)."""
    out: list[TableProfile] = []
    for table in snapshot.tables:
        if not table.product_ids:
            continue
        profile = await latest(table)
        if profile is not None:
            out.append(table_profile(table, profile))
    return out
