# Copyright (c) 2026 Kenneth Stott
# Canary: f9671cf9-0ee4-465d-b0e6-b2986d8d2534
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Rows made hot in a unit test, under a write mark that stands (REQ-231)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterable
from typing import Any

from provisa.cache import hot_tables
from provisa.cache.hot_tables import HotTableEntry, HotTableManager
from provisa.cache.write_marks import WriteMarks


class ProcessMarks(WriteMarks):
    """The write marks of tables only this process writes."""

    def __init__(self) -> None:
        self.marks: dict[tuple[str, int], str] = {}

    async def standing(self, place: str, table_ids: Iterable[int]) -> dict[int, str]:
        return {i: self.marks[(place, i)] for i in table_ids if (place, i) in self.marks}

    async def before_reading(self, place: str, table_id: int) -> str:
        return self.marks.setdefault((place, table_id), uuid.uuid4().hex)

    async def written(self, place: str, table_id: int) -> None:
        self.marks.pop((place, table_id), None)


def hold(manager: HotTableManager, entry: HotTableEntry) -> None:
    """Make ``entry`` hot in ``manager`` (one made with :class:`ProcessMarks`), as rows read
    since the table's last write."""
    assert isinstance(manager._marks, ProcessMarks)
    place, stamp = hot_tables._scope_parts()
    mark = manager._marks.marks.setdefault((place, entry.table_id), uuid.uuid4().hex)
    manager.hold(entry, hot_tables._Reading(stamp, mark))


def reloads(monkeypatch: Any) -> list:
    """The loads the hot tier starts in the background from now on, to wait for with
    :func:`settled`."""
    started: list = []
    real = hot_tables.spawn_background

    def spawn(coro: Any, *, name: str) -> Any:
        started.append(real(coro, name=name))
        return started[-1]

    monkeypatch.setattr(hot_tables, "spawn_background", spawn)
    return started


async def settled(started: list) -> None:
    while started:
        await asyncio.wrap_future(started.pop(0))
