# Copyright (c) 2026 Kenneth Stott
# Canary: 0b7d1f52-6c3e-4a98-8f41-d27a95e0c613
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The one name of a registered view's build: the id its storage row, its registry entry and its
refresh are kept under. Two schemas may each hold a view of one name, so it names both."""

# Requirements: REQ-133, REQ-1918

from __future__ import annotations

_PREFIX = "view-"


def build_id(view: str) -> str:
    """The id of the build of the view keyed ``view`` (``schema.table``) in the view map."""
    return f"{_PREFIX}{view}"


def view_build_id(schema: str, table: str) -> str:
    """The id of the build of the view registered as ``schema.table``."""
    return build_id(f"{schema}.{table}")


def built_view(mv_id: str) -> str | None:
    """The view (``schema.table``, its key in the view map) the build ``mv_id`` is of; None for
    a materialized view declared on its own, which is no registered table's build."""
    return mv_id[len(_PREFIX) :] if mv_id.startswith(_PREFIX) else None
