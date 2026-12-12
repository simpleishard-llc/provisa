# Copyright (c) 2026 Kenneth Stott
# Canary: 5039bf5c-4948-451e-9068-91ef2038a7d9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The process's copy of the registry: the registered tables (REQ-1882) and sources (REQ-1892) as
``provisa/federation/registry_view.py`` last read them, one copy of each per org runtime.

Every governed query reads both. A copy is kept under the generation it was read at
(``registry_view.registry_generation``) and answered only for that generation. It has no expiry
(REQ-2403): a change of the registry moves the generation, at once in the process that made it and
at the build the change causes in every other (``provisa/core/registry_generation.py``), so a
request never reads the registry again because time has passed.

The copy belongs to the ``state`` it was read for (the bound org's runtime on the application's
``AppState``), never to the module, so one org's or environment's rows are never another's.
"""

# Requirements: REQ-1882, REQ-1892, REQ-2403

from __future__ import annotations

from typing import Any


class RegisteredTablesCache:
    """The rows last read, and the generation they were read at."""

    def __init__(self) -> None:
        self._held: tuple[tuple[Any, ...], list[Any]] | None = None

    def get(self, generation: tuple[Any, ...]) -> list[Any] | None:
        held = self._held  # read once: another request thread may replace it
        return held[1] if held is not None and held[0] == generation else None

    def put(self, generation: tuple[Any, ...], rows: list[Any]) -> None:
        self._held = (generation, rows)


_ATTR = "registered_tables_cache"


def get_cache_for(state: Any) -> RegisteredTablesCache:
    """The registered tables' copy of ``state``: its runtime's, on the application's state; one
    attached on first use, on a state that has no runtimes."""
    cache = getattr(state, _ATTR, None)
    if cache is None:
        cache = RegisteredTablesCache()
        setattr(state, _ATTR, cache)
    return cache
