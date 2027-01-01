# Copyright (c) 2026 Kenneth Stott
# Canary: 49bae349-fad3-4412-996f-841de01af35f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""One number for everything a plan is decided under, moved after each change (REQ-2404).

A read kept for a compiled adapter (provisa/api/http_graphql.py) is answered without Python, so
nothing compares what it was decided under when it is served. Whatever decides a governed plan
calls :func:`moved` once its change is in force: an org runtime's attributes, the registry of
runtimes, the deployment's and the orgs' settings, the materialized views and the debug-trace
windows. The number is one for the process, as ``schema_version`` is: a change drops the kept
reads of every org here, and each is kept again by its next request.

What is known of one source's tables (``core.source_indexes``) decides the reads run on that source
and no other, and changes on a schedule, so it moves a number of its own (:func:`sources_moved`):
only the kept reads of the sources named end.

Rows held hot of a table that answer every read (REQ-236) decide the reads of that table alone, and
a busy server loads, reloads and drops them all the time: their change moves a turn of the table's
own (:func:`tables_moved`), and only the kept reads that read one of the tables named end. So does
a change of the indexes built on a table's copy in the engine's store (``core.source_indexes``). No kept
read holds hot rows (a statement given them is not kept); one of the table is decided as read
without them, so it is decided again. One held for the engine's reads alone decides no kept read.

``moved``, ``sources_moved`` and ``tables_moved`` return only once the watcher has been told, so no
request that begins after a change is answered as before it."""

# Requirements: REQ-2404, REQ-2403

from __future__ import annotations

import itertools
import threading
from collections.abc import Callable, Collection, Mapping
from types import MappingProxyType

_NUMBERS = itertools.count(1)
_current = 0
_watcher: Callable[[], None] | None = None
_sources_current = 0
_sources_watcher: Callable[[str, Collection[str]], None] | None = None
_tables_current = 0
#: Each table's turn: the number of the last change of its rows held for every read. Replaced
#: whole on each change, so a turns taken before one stays as it was.
_table_turns: Mapping[int, int] = MappingProxyType({})
_tables_lock = threading.Lock()
_tables_watcher: Callable[[Collection[int]], None] | None = None


def current() -> int:
    """The number in force. Taken before what it stands for is read."""
    return _current


def moved() -> None:
    """A change a kept read may rest on is in force. Any thread; never waits for one."""
    global _current
    _current = next(_NUMBERS)
    if _watcher is not None:
        _watcher()


def sources_current() -> int:
    """The number of the last change of what is known of a source. Taken before that is read."""
    return _sources_current


def sources_moved(org_id: str, source_ids: Collection[str]) -> None:
    """What is known of ``source_ids``, as the production environment of ``org_id`` reads them, has
    changed and is in force. Any thread; never waits for one."""
    global _sources_current
    _sources_current = next(_NUMBERS)
    if _sources_watcher is not None:
        _sources_watcher(org_id, source_ids)


def tables_current() -> int:
    """The number of the last change of any table's rows held for every read. Taken before anything
    they decide is read."""
    return _tables_current


def table_turns() -> Mapping[int, int]:
    """Each table's turn as it stands (a table never changed has none): taken before what it
    decides is read, it is not changed by a later change."""
    return _table_turns


def tables_moved(table_ids: Collection[int]) -> None:
    """The rows held for every read of ``table_ids`` (REQ-236) have changed and are in force: the
    kept reads of those tables end, and no other. Any thread; never waits for one."""
    global _tables_current, _table_turns
    with _tables_lock:
        number = next(_NUMBERS)
        _table_turns = MappingProxyType({**_table_turns, **dict.fromkeys(table_ids, number)})
        _tables_current = number
    if _tables_watcher is not None:
        _tables_watcher(table_ids)


def watch(
    told: Callable[[], None] | None,
    told_of_sources: Callable[[str, Collection[str]], None] | None = None,
    told_of_tables: Callable[[Collection[int]], None] | None = None,
) -> None:
    """Call ``told`` after every change from now on, ``told_of_sources`` after each of one org's
    sources and ``told_of_tables`` after each of tables' rows held for every read; None: nothing is
    kept here any more."""
    global _watcher, _sources_watcher, _tables_watcher
    _watcher = told
    _sources_watcher = told_of_sources
    _tables_watcher = told_of_tables
