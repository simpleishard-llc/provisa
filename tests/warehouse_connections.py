# Copyright (c) 2026 Kenneth Stott
# Canary: 07c043dc-7bed-49c1-b751-58bd173d5c57
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Fabric/Synapse or Databricks runtime's pool over a test's own connection."""

from __future__ import annotations

from typing import Any

from provisa.core.sync_pool import BlockingPool


def pool_over(conn: Any) -> BlockingPool[Any]:
    """A pool whose every connection is ``conn``, which the test closes."""
    return BlockingPool(
        lambda: conn, lambda _conn: None, minsize=0, maxsize=1, wait_s=1.0, name="test warehouse"
    )
