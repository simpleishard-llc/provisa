# Copyright (c) 2026 Kenneth Stott
# Canary: fc7a4213-28dc-442b-b418-854fe4647639
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""This process's registry generation: moved by every write of a registered source, table or column
(REQ-2403).

What a process keeps of the registry (``federation/registry_view.py``) has no expiry, so no request
pays to read it again; it is kept under this generation, which moves

* when a transaction that wrote a table of :data:`TABLES` commits on a control-plane
  :class:`~provisa.core.database.Connection`, the one place every repository and raw statement
  passes through -- so a writer cannot forget it, and the process that made the change reads it
  back at once. A write of nothing but columns the registry does not carry (:data:`NOT_CARRIED`)
  is none of it: no build follows such a write, so the next request would pay to read again what
  is as it was;
* when a schema build begins, after it has read the stored stamp. The database advances that stamp,
  by trigger, in the same transaction as any write to these tables, whoever made it
  (``core/config_stamp.py``), and every other worker's watcher builds on it (REQ-1914): a change
  made elsewhere reaches this process here.

It is not the schema generation (``state.schema_version``), which every kept plan is keyed on and
which moves when a build publishes: a plan compiled between a write and the build it causes would
be thrown away by that build.
"""

# Requirements: REQ-2403, REQ-1914

from __future__ import annotations

import threading

#: The control-plane tables ``registered_sources`` and ``registered_tables`` are read from
#: (``api_sources``: each source's ``api_place``, REQ-1895; ``source_losses``: the columns missing
#: at a remote source, REQ-1387).
TABLES: frozenset[str] = frozenset(
    {"sources", "api_sources", "registered_tables", "table_columns", "source_losses"}
)

#: The columns of those tables that are no part of what is kept: the type a source gives a column
#: (REQ-2320), which a detached check first records beside a worker's first requests.
NOT_CARRIED: dict[str, frozenset[str]] = {"table_columns": frozenset({"listed_type", "listed_by"})}

_lock = threading.Lock()
_generation = 0


def current() -> int:
    return _generation


def carries(table: str, updated: frozenset[str] | None) -> bool:
    """Whether a write of ``table`` changes what is kept of the registry. ``updated``: the columns
    an update sets; None for any other write, and for an update that does not say."""
    if table not in TABLES:
        return False
    return updated is None or not updated <= NOT_CARRIED.get(table, frozenset())


def advance() -> None:
    """What was read of the registry before now is not read again."""
    global _generation
    with _lock:
        _generation += 1
