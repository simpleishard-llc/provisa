# Copyright (c) 2026 Kenneth Stott
# Canary: 11079bd4-af4e-4024-bcd4-15475e054ca8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The registered sources' copy (REQ-1892): the same keeping as the registered tables'
(``registered_tables_cache.py``, whose class it is), attached under a name of its own so the two
never share rows."""

# Requirements: REQ-1892, REQ-2403

from __future__ import annotations

from typing import Any

from provisa.federation.registered_tables_cache import RegisteredTablesCache

_ATTR = "registered_sources_cache"


def get_cache_for(state: Any) -> RegisteredTablesCache:
    """The registered sources' copy of ``state``, as ``registered_tables_cache.get_cache_for``."""
    cache = getattr(state, _ATTR, None)
    if cache is None:
        cache = RegisteredTablesCache()
        setattr(state, _ATTR, cache)
    return cache
