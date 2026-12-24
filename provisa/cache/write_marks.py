# Copyright (c) 2026 Kenneth Stott
# Canary: 2caf8b08-90d0-4142-8dd1-7cae125f8cc6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The mark every worker finds a write to a table by (REQ-231).

Each worker holds its own hot rows, and a write through Provisa runs on one of them. The write
changes the table's mark, in the store the workers share, before it is answered. Hot rows carry
the mark that stood before they were read, and a worker answers a statement from them only while
that mark still stands: so the next read on every worker sees the write, and none waits for another.

The shared store is the deployment's Redis when it has one (:class:`RedisMarks`), else the control
plane (:class:`ControlPlaneMarks`): the embedded Redis is one process's own. A platform of several
regions keeps the marks in the control plane too: each region has its own Redis, and a write made
in one is to be seen in the others.

A mark does not name the model it was made under: the worker that writes and the one that reads may
hold different ones for a moment.
"""

# Requirements: REQ-231, REQ-230, REQ-829

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from provisa.cache import room

if TYPE_CHECKING:
    from provisa.core.database import Database

MARK_PREFIX = "provisa:hot-mark:"


class WriteMarks(ABC):
    """The marks of the tables of each place (``tenancy.cache_place``: an org's environment)."""

    @abstractmethod
    async def standing(self, place: str, table_ids: Iterable[int]) -> dict[int, str]:
        """The mark of each of ``table_ids`` that has one."""

    @abstractmethod
    async def before_reading(self, place: str, table_id: int) -> str | None:
        """The mark rows of ``table_id`` are held under, taken BEFORE they are read. None: the
        store has no room for one (REQ-2399), and the rows are not to be held."""

    @abstractmethod
    async def written(self, place: str, table_id: int) -> None:
        """``table_id`` was written: no mark taken before now stands. A failure raises."""

    async def close(self) -> None:
        return None


class RedisMarks(WriteMarks):
    """The marks in Redis. A reader makes a table's mark and a write deletes it: Redis takes a
    deletion with no memory left, and a mark it evicts is one that no longer stands."""

    def __init__(self, redis_url: str | None) -> None:
        self._url = redis_url
        self._client: Any = None

    def _redis(self) -> Any:
        if self._client is None:
            from provisa.core.redis_factory import make_redis  # REQ-829

            self._client = make_redis(self._url, decode_responses=True)
        return self._client

    @staticmethod
    def key(place: str, table_id: int) -> str:
        return f"{MARK_PREFIX}{place}:t{table_id}"

    async def standing(self, place: str, table_ids: Iterable[int]) -> dict[int, str]:
        ids = list(table_ids)
        marks = await self._redis().mget([self.key(place, i) for i in ids])
        return {i: mark for i, mark in zip(ids, marks, strict=True) if mark is not None}

    async def before_reading(self, place: str, table_id: int) -> str | None:
        key, redis = self.key(place, table_id), self._redis()
        standing = await redis.get(key)
        if standing is not None:
            return standing
        mark = uuid.uuid4().hex
        made = None
        async with room.claim(redis, len(key) + len(mark)) as fits:
            if fits:
                made = await redis.set(key, mark, nx=True)
        # Another reader made one meanwhile: its mark is the table's. Deleted again since, neither
        # stands, and rows held under it are not answered from.
        return mark if made else await redis.get(key)

    async def written(self, place: str, table_id: int) -> None:
        await self._redis().delete(self.key(place, table_id))

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


class ControlPlaneMarks(WriteMarks):
    """The marks in the control plane the acting environment's model is read from, for a deployment
    with no Redis all its workers share. A table never written has the mark :data:`UNWRITTEN`."""

    UNWRITTEN = ""

    def __init__(self, db: Callable[[], Database]) -> None:
        self._db = db

    async def standing(self, place: str, table_ids: Iterable[int]) -> dict[int, str]:  # pyright: ignore[reportUnusedParameter]  # the database is the place's own
        from sqlalchemy import select

        from provisa.core.schema_org import table_write_marks as marks

        ids = list(table_ids)
        async with self._db().acquire() as conn:
            found = await conn.execute_core(
                select(marks.c.table_id, marks.c.mark).where(marks.c.table_id.in_(ids))
            )
            written = {int(row.table_id): row.mark for row in found}
        return {i: written.get(i, self.UNWRITTEN) for i in ids}

    async def before_reading(self, place: str, table_id: int) -> str | None:
        return (await self.standing(place, (table_id,)))[table_id]

    async def written(self, place: str, table_id: int) -> None:  # pyright: ignore[reportUnusedParameter]  # the database is the place's own
        from provisa.core.schema_org import table_write_marks as marks

        async with self._db().acquire() as conn:
            await conn.upsert(
                marks,
                {"table_id": table_id, "mark": uuid.uuid4().hex},
                index_elements=["table_id"],
            )


def shared_marks() -> WriteMarks:
    """The marks every worker of this deployment shares, in every region."""
    from provisa.core.process_region import platform_regions
    from provisa.core.redis_location import redis_url

    url = redis_url()
    if url is not None and len(platform_regions()) < 2:
        return RedisMarks(url)

    def model_db() -> Database:
        from provisa.api.app import state

        assert state.model_db is not None  # a request acts in an environment, which has its model
        return state.model_db

    return ControlPlaneMarks(model_db)
