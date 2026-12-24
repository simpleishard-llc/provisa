# Copyright (c) 2026 Kenneth Stott
# Canary: b83d5a10-4e7f-4d62-9c1b-6f20e7a8c345
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2399: every cache write asks one check for room, which keeps a headroom below maxmemory for
the writes a request cannot do without; a write with no room is skipped and counted, never an error.
The same against a real Redis: tests/integration/test_redis_cache_headroom_e2e.py."""

# Requirements: REQ-2399

from __future__ import annotations

from typing import Any

import fakeredis
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ExecAbortError, OutOfMemoryError

from provisa.apq.cache import RedisAPQCache
from provisa.cache import hot_tables, room
from provisa.cache.hot_tables import HotTableManager
from provisa.cache.middleware import check_cache
from provisa.cache.parts import PART_BATCH_BYTES, Keep, ListRoot, PartsStore
from provisa.cache.store import RedisCacheStore
from provisa.core import settings_registry
from provisa.core.redis_factory import SharedRedis
from tests.hot_rows import ProcessMarks


class _Server(SharedRedis):
    """A Redis server with a maxmemory and a ``used_memory`` the test sets."""

    def __init__(self, maxmemory: int = 1000, used: int = 0, **options: Any) -> None:
        super().__init__(fakeredis.FakeRedis(server=fakeredis.FakeServer(), **options))
        self.maxmemory = maxmemory
        self.used = used

    @property
    def embedded(self) -> bool:
        return False

    async def info(self, section: str) -> dict[str, int]:
        assert section == "memory"
        return {"maxmemory": self.maxmemory, "used_memory": self.used}


def _store(server: _Server) -> RedisCacheStore:
    store = RedisCacheStore(None)
    store._redis = server
    return store


async def _rows(*rows: bytes):
    for row in rows:
        yield row


async def test_room_stops_a_headroom_short_of_maxmemory(monkeypatch):
    server = _Server(maxmemory=1000, used=300)
    assert await room.room(server) == 600  # 10% kept free
    monkeypatch.setenv("PROVISA_REDIS_HEADROOM_PERCENT", "50")
    assert settings_registry.resolve("cache.redis_headroom_percent").value == 50
    assert await room.room(server) == 200
    server.used = 900
    assert await room.room(server) == -400


async def test_a_redis_with_no_maxmemory_and_the_embedded_one_have_no_line():
    assert await room.room(_Server(maxmemory=0, used=10**12)) is None
    embedded = SharedRedis(fakeredis.FakeRedis(server=fakeredis.FakeServer()))
    assert await room.room(embedded) is None
    async with room.claim(embedded, 10**12) as fits:
        assert fits


async def test_a_claim_fits_up_to_the_line_and_is_counted_past_it():
    server = _Server(maxmemory=1000, used=300)
    async with room.claim(server, 300) as fits:  # 600 as it arrives: the command and its value
        assert fits
    assert await room.skipped(server) == 0
    async with room.claim(server, 301) as fits:
        assert not fits
    assert await room.skipped(server) == 1


async def test_writes_in_flight_count_as_used():
    server = _Server(maxmemory=1000, used=300)
    async with room.claim(server, 200) as first:
        assert first
        async with room.claim(server, 200) as second:  # 800 together, 600 left
            assert not second
    async with room.claim(server, 200) as after:  # the first is done
        assert after


@pytest.mark.parametrize(
    "refusal",
    [
        OutOfMemoryError("command not allowed when used memory > 'maxmemory'."),
        ExecAbortError("Transaction discarded because of: OOM command not allowed"),
    ],
)
async def test_a_write_redis_refuses_for_memory_is_skipped_and_counted(refusal):
    server = _Server()
    async with room.claim(server, 1) as fits:
        assert fits
        raise refusal
    assert await room.skipped(server) == 1


async def test_any_other_error_goes_up_and_releases_the_claim():
    server = _Server(maxmemory=1000)
    with pytest.raises(RedisConnectionError):
        async with room.claim(server, 450):
            raise RedisConnectionError("gone")
    with pytest.raises(ExecAbortError):
        async with room.claim(server, 450):
            raise ExecAbortError("Transaction discarded because of previous errors.")
    async with room.claim(server, 450) as fits:
        assert fits
    assert await room.skipped(server) == 0


async def test_a_skip_that_cannot_be_counted_is_still_only_a_skip(monkeypatch, caplog):
    server = _Server(used=1000)

    async def refused(key: str) -> int:
        raise OutOfMemoryError("command not allowed")

    monkeypatch.setattr(server, "incr", refused, raising=False)
    assert await _store(server).set("k", b"v", 60) is False
    assert "not counted" in caplog.text


async def test_an_entry_and_its_encoded_response_are_kept_only_with_room():
    server = _Server()
    store = _store(server)
    assert await store.set("k", b"v", 60) is True
    hit = await check_cache(store, "k")
    assert hit is not None
    server.used = 900
    assert await store.set("late", b"v", 60) is False
    assert await store.get("late") is None
    assert await store.set_encoded(hit, "json", b"[]") is False
    assert await store.get_encoded("k", "json") is None
    assert await room.skipped(server) == 2
    server.used = 0
    assert await store.set_encoded(hit, "json", b"[]") is True


async def test_an_answer_whose_entry_has_no_room_leaves_no_parts():
    server = _Server(maxmemory=10_000)
    parts = await PartsStore.open(_store(server), None)
    landing = await parts.land([ListRoot("orders", _rows(b'{"id":1}'))])
    assert landing.complete
    assert [c async for c in landing.body()]
    server.used = 8_700  # room for the list of the parts' keys, not for the outer document
    assert await landing.finish(Keep(key="answer:k", ttl=60)) is False
    assert await parts.kept("answer:k") is None
    assert server.client().keys("provisa:cache:*") == []


async def test_an_answer_with_no_room_at_all_leaves_the_one_it_would_replace():
    server = _Server(maxmemory=10_000)
    parts = await PartsStore.open(_store(server), None)
    keep = Keep(key="answer:k", ttl=60)
    first = await parts.land([ListRoot("orders", _rows(b'{"id":1}'))])
    body = [c async for c in first.body()]
    assert await first.finish(keep) is True
    second = await parts.land([ListRoot("orders", _rows(b'{"id":2}'))])
    assert [c async for c in second.body()]
    server.used = 9_000
    assert await second.finish(keep) is False
    kept = await parts.kept("answer:k")
    assert kept is not None
    assert b"".join([c async for c in kept.body()]) == b"".join(body)
    assert [k for k in server.client().keys() if b":answer-part:" in k] == [first.keys[0].encode()]


async def test_wide_rows_are_pushed_before_the_batch_is_full_of_rows():
    server = _Server(maxmemory=0)
    parts = await PartsStore.open(_store(server), None)
    wide = b'"' + b"x" * (PART_BATCH_BYTES // 2) + b'"'
    pushed: list[int] = []
    push = parts._push

    async def recorded(key: str, batch: list[bytes]) -> bool:
        pushed.append(len(batch))
        return await push(key, batch)

    parts._push = recorded
    landing = await parts.land([ListRoot("docs", _rows(*[wide] * 5))])
    assert pushed == [2, 2, 1]
    body = b"".join([c async for c in landing.body()])
    assert body == b'{"data":{"docs":[' + b",".join([wide] * 5) + b"]}}"


async def test_hot_rows_with_no_room_are_hot_in_the_process_alone(monkeypatch):
    monkeypatch.setattr(hot_tables, "_scope_parts", lambda: ("acme", 1))
    manager = HotTableManager(None, auto_threshold=100, max_rows=100, marks=ProcessMarks())
    server = _Server(maxmemory=10_000, decode_responses=True)
    manager._redis = server
    old, new = [{"id": 1}], [{"id": 2}]
    await manager._store_rows(7, "regions", old, "id", "pg", "public", {}, await manager.reading(7))
    assert len(server.client().keys(hot_tables.HOT_PREFIX + "*")) == 1
    server.used = 9_000
    await manager._store_rows(7, "regions", new, "id", "pg", "public", {}, await manager.reading(7))
    # The blob of the rows they replace is gone, so nothing reads the old ones.
    assert server.client().keys(hot_tables.HOT_PREFIX + "*") == []
    assert manager.is_hot(7)
    assert await manager.get_rows(7) == new
    assert await room.skipped(server) == 1


async def test_a_persisted_query_with_no_room_is_not_registered():
    server = _Server(decode_responses=True)
    apq = RedisAPQCache(None, ttl=60)
    apq._redis = server
    await apq.set("h1", "{ a }")
    server.used = 900
    await apq.set("h2", "{ b }")
    assert await apq.get("h1") == "{ a }"
    assert await apq.get("h2") is None
    assert await room.skipped(server) == 1
