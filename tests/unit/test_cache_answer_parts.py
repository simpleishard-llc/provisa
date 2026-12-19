# Copyright (c) 2026 Kenneth Stott
# Canary: aa5bdb58-712e-4101-aa11-d0855ccd75bb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""GraphQL answers landed as parts in the response cache's Redis store (REQ-2399, amended
2026-12-10: one mechanism for inline and cached answers; parts in Redis only).

Each root list lands as its own Redis list (JSONL, pushed in batches with RPUSH as rows arrive),
the answer is the outer document with the part keys, and the body streams the ordinary GraphQL
document back from the parts in LRANGE ranges. Parts the cache does not keep are deleted once the
body is sent; a kept answer is served from its parts. An answer whose parts would pass the store's
maxmemory is still streamed whole but nothing of it is kept."""

# Requirements: REQ-2399

from __future__ import annotations

import json
from typing import Any

import fakeredis
import pytest

from provisa.cache.parts import (
    HELD_ANSWER_BYTES,
    IN_FLIGHT_TTL,
    Keep,
    ListRoot,
    PartsStore,
    ValueRoot,
    answer_keep,
)
from provisa.cache.store import RedisCacheStore, reading_s
from provisa.core.cache_ttl import NEVER_EXPIRES
from provisa.core.redis_factory import SharedRedis

TENANT = "acme:m1"


class _Metered(SharedRedis):
    """A Redis server with a maxmemory: ``used_memory`` is the bytes its lists hold, and every
    RPUSH and LRANGE is recorded."""

    def __init__(self, client: Any, maxmemory: int) -> None:
        super().__init__(client)
        self.maxmemory = maxmemory
        self.pushes: list[int] = []
        self.ranges: list[tuple[int, int]] = []
        # Every command sent, by name: a pipeline is one ("pipeline").
        self.sent: list[str] = []

    def __getattr__(self, name: str) -> Any:
        self.sent.append(name)
        return super().__getattr__(name)

    @property
    def embedded(self) -> bool:
        return False

    async def info(self, section: str) -> dict[str, int]:
        assert section == "memory"
        used = 0
        for key in self._client.keys():
            if self._client.type(key) == b"list":
                used += sum(len(v) for v in self._client.lrange(key, 0, -1))
        return {"maxmemory": self.maxmemory, "used_memory": used}

    def pipeline(self, *args: Any, **kwargs: Any) -> Any:
        self.sent.append("pipeline")
        pipe = super().pipeline(*args, **kwargs)
        rpush, lrange = pipe.rpush, pipe.lrange

        def _rpush(key: Any, *values: Any) -> Any:
            self.pushes.append(len(values))
            return rpush(key, *values)

        def _lrange(key: Any, start: int, end: int) -> Any:
            self.ranges.append((start, end))
            return lrange(key, start, end)

        pipe._pipe.rpush = _rpush
        pipe._pipe.lrange = _lrange
        return pipe


def _store(maxmemory: int = 0) -> tuple[RedisCacheStore, _Metered]:
    store = RedisCacheStore(None)
    redis = _Metered(fakeredis.FakeRedis(server=fakeredis.FakeServer()), maxmemory)
    store._redis = redis
    return store, redis


async def _rows(n: int, *, fail_after: int | None = None):
    for i in range(n):
        if fail_after is not None and i == fail_after:
            raise RuntimeError("cursor lost")
        yield json.dumps({"id": i}).encode()


async def _body(landing_or_hit: Any) -> bytes:
    return b"".join([chunk async for chunk in landing_or_hit.body()])


def _parts_keys(redis: _Metered) -> list[bytes]:
    return [k for k in redis.client().keys() if b":answer-part:" in k]


async def test_each_root_list_lands_as_its_own_part_in_batches_and_streams_back():
    store, redis = _store()
    parts = await PartsStore.open(store, TENANT, batch_rows=3, range_rows=2)
    landing = await parts.land(
        [
            ListRoot("orders", _rows(7)),
            ValueRoot("orders_aggregate", b'{"aggregate":{"count":7}}'),
            ListRoot("pets", _rows(2)),
        ]
    )
    assert landing.complete and landing.errors == []
    # Each list is a Redis list holding one row's JSON per entry, pushed 3 rows at a time.
    assert len(landing.keys) == 2
    held = [redis.client().lrange(k, 0, -1) for k in landing.keys]
    assert held == [[json.dumps({"id": i}).encode() for i in range(n)] for n in (7, 2)]
    assert redis.pushes == [3, 3, 1, 2]
    assert all(0 < redis.client().ttl(k) <= IN_FLIGHT_TTL for k in landing.keys)

    body = await _body(landing)
    assert json.loads(body) == {
        "data": {
            "orders": [{"id": i} for i in range(7)],
            "orders_aggregate": {"aggregate": {"count": 7}},
            "pets": [{"id": 0}, {"id": 1}],
        }
    }
    # Read back in ranges of 2, never whole.
    assert redis.ranges == [(0, 1), (2, 3), (4, 5), (6, 6), (0, 1)]


async def test_an_answer_the_cache_does_not_keep_is_held_in_the_process_while_it_fits():
    """An answer that will not be kept and fits in one batch's room never reaches Redis: no
    push, no range read, no delete. Its body is the landed answer's, byte for byte."""
    roots = lambda: [  # noqa: E731
        ListRoot("orders", _rows(3)),
        ValueRoot("n", b"3"),
        ListRoot("pets", _rows(0)),
    ]
    store, redis = _store()
    parts = await PartsStore.open(store, TENANT, batch_rows=1, range_rows=1)
    landed = await parts.land(roots())
    want = await _body(landed)
    await landed.finish(None)
    redis.sent.clear()

    landing = await parts.land(roots(), held_bytes=HELD_ANSWER_BYTES)
    assert landing.complete and landing.held and landing.keys == []
    assert await _body(landing) == want
    assert await landing.finish(None) is False
    assert redis.sent == []
    assert json.loads(want) == {
        "data": {"orders": [{"id": i} for i in range(3)], "n": 3, "pets": []}
    }


async def test_a_list_past_the_room_in_the_process_streams_and_so_does_every_later_one():
    """The room is the answer's, not each list's. An answer the cache will not keep is not landed
    past it: the list that passes it, and every list after it, is sent as its cursor is read
    (REQ-2399), so the body starts before that cursor is exhausted and Redis is sent nothing."""
    store, redis = _store()
    parts = await PartsStore.open(store, TENANT, batch_rows=2, range_rows=2)
    row = len(json.dumps({"id": 0}).encode())
    read = {"b": 0}

    async def _counted(n: int):
        async for r in _rows(n):
            read["b"] += 1
            yield r

    landing = await parts.land(
        [ListRoot("a", _rows(2)), ListRoot("b", _counted(300)), ListRoot("c", _rows(1))],
        held_bytes=2 * row + 1,
    )
    assert not landing.complete and landing.held and landing.keys == []
    assert read["b"] == 1  # the row that passed the room: the rest is read as the body is sent
    body = landing.body()
    first = await anext(body)
    assert read["b"] < 300
    rest = b"".join([chunk async for chunk in body])
    assert json.loads(first + rest) == {
        "data": {
            "a": [{"id": 0}, {"id": 1}],
            "b": [{"id": i} for i in range(300)],
            "c": [{"id": 0}],
        }
    }
    assert await landing.finish(None) is False
    assert redis.sent == []


async def test_an_answer_held_in_the_process_is_never_kept():
    store, redis = _store()
    parts = await PartsStore.open(store, TENANT)
    landing = await parts.land([ListRoot("a", _rows(1)), ListRoot("b", _rows(5))], held_bytes=12)
    await _body(landing)
    with pytest.raises(RuntimeError, match="not kept"):
        await landing.finish(Keep(key="answer:k", ttl=60))
    assert _parts_keys(redis) == []
    assert await parts.kept("answer:k") is None


async def test_parts_not_kept_are_gone_once_the_body_is_sent():
    store, redis = _store()
    parts = await PartsStore.open(store, TENANT)
    landing = await parts.land([ListRoot("orders", _rows(5))])
    await _body(landing)
    assert await landing.finish(None) is False
    assert _parts_keys(redis) == []


async def test_a_kept_answer_is_served_from_its_parts():
    store, redis = _store()
    parts = await PartsStore.open(store, TENANT, batch_rows=2, range_rows=2)
    keep = Keep(key="answer:k1", ttl=120, table_ids=frozenset({7}))
    landing = await parts.land([ListRoot("orders", _rows(5)), ValueRoot("n", b"5")])
    miss = await _body(landing)
    assert await landing.finish(keep) is True
    # The parts, listed beside the entry, outlive it by the time a request that found it has.
    for key in landing.keys:
        assert 120 < redis.client().ttl(key) <= 120 + reading_s()
    assert await parts.kept("answer:other") is None

    hit = await parts.kept("answer:k1")
    assert hit is not None
    assert await _body(hit) == miss
    assert hit.cached.key == "answer:k1"


async def test_a_never_expiring_answer_keeps_its_parts_without_expiry():
    store, redis = _store()
    parts = await PartsStore.open(store, TENANT)
    landing = await parts.land([ListRoot("orders", _rows(2))])
    await _body(landing)
    await landing.finish(Keep(key="answer:k", ttl=NEVER_EXPIRES))
    assert [redis.client().ttl(k) for k in landing.keys] == [-1]


async def test_keeping_again_lets_go_the_parts_of_the_answer_it_replaces():
    store, redis = _store()
    parts = await PartsStore.open(store, TENANT)
    keep = Keep(key="answer:k", ttl=60)
    first = await parts.land([ListRoot("orders", _rows(3))])
    await _body(first)
    await first.finish(keep)
    second = await parts.land([ListRoot("orders", _rows(4))])
    await _body(second)
    await second.finish(keep)
    assert [0 < redis.client().ttl(k) <= reading_s() for k in first.keys] == [True]
    assert [redis.client().ttl(k) > reading_s() for k in second.keys] == [True]
    hit = await parts.kept("answer:k")
    assert hit is not None
    assert len(json.loads(await _body(hit))["data"]["orders"]) == 4


async def test_a_table_invalidation_drops_the_answer_and_its_parts():
    store, redis = _store()
    parts = await PartsStore.open(store, TENANT)
    landing = await parts.land([ListRoot("orders", _rows(3))])
    await _body(landing)
    await landing.finish(Keep(key="answer:k", ttl=60, table_ids=frozenset({7})))
    assert await store.invalidate_by_table(7, tenant_id=TENANT) == 1
    assert await parts.kept("answer:k") is None
    assert [0 < redis.client().ttl(k) <= reading_s() for k in landing.keys] == [True]
    assert redis.client().keys(b"*:parts") == []


@pytest.mark.parametrize(
    "gone", ["its time is up", "its table changed", "it was purged", "it was kept again"]
)
async def test_an_answer_found_is_read_whole_though_its_entry_goes_meanwhile(gone):
    """Sixteen clients of one cached answer whose entry expired: those that had found it lost its
    parts part way, after the head was sent (the timing run of 2026-12-13)."""
    store, redis = _store()
    parts = await PartsStore.open(store, TENANT, batch_rows=1, range_rows=1)
    keep = Keep(key="answer:k", ttl=300, table_ids=frozenset({7}))
    landing = await parts.land([ListRoot("orders", _rows(3))])
    whole = await _body(landing)
    assert await landing.finish(keep) is True

    hit = await parts.kept("answer:k")
    assert hit is not None
    body = hit.body()
    read = await anext(body)
    if gone == "its time is up":
        # As Redis has every key once the entry's seconds are over.
        client = redis.client()
        for key in client.keys():
            left = client.ttl(key) - keep.ttl
            client.expire(key, left) if left > 0 else client.delete(key)
    elif gone == "its table changed":
        assert await store.invalidate_by_table(7, tenant_id=TENANT) == 1
    elif gone == "it was purged":
        assert await store.purge_place("acme") == 1
    else:
        again = await parts.land([ListRoot("orders", _rows(3))])
        await _body(again)
        assert await again.finish(keep) is True
    if gone != "it was kept again":
        assert await parts.kept("answer:k") is None
    async for chunk in body:
        read += chunk
    assert read == whole


async def test_a_purge_counts_the_answer_not_its_parts():
    store, _ = _store()
    parts = await PartsStore.open(store, TENANT)
    landing = await parts.land([ListRoot("a", _rows(2)), ListRoot("b", _rows(2))])
    await _body(landing)
    await landing.finish(Keep(key="answer:k", ttl=60))
    assert await store.purge_place("acme") == 1


async def test_past_maxmemory_the_answer_streams_whole_and_nothing_is_kept():
    # Room for one batch of two rows: landing stops at the batch that has none.
    store, redis = _store(maxmemory=40)
    parts = await PartsStore.open(store, TENANT, batch_rows=2, range_rows=2)
    landing = await parts.land(
        [ListRoot("orders", _rows(9)), ValueRoot("n", b"9"), ListRoot("pets", _rows(3))]
    )
    assert not landing.complete
    # Nothing past the first part was landed.
    assert sum(redis.pushes) < 9
    body = await _body(landing)
    assert json.loads(body) == {
        "data": {
            "orders": [{"id": i} for i in range(9)],
            "n": 9,
            "pets": [{"id": i} for i in range(3)],
        }
    }
    assert await landing.finish(Keep(key="answer:k", ttl=60)) is False
    assert _parts_keys(redis) == []
    assert await parts.kept("answer:k") is None


async def test_a_cursor_that_fails_part_way_ends_its_list_and_names_the_field():
    store, redis = _store()
    parts = await PartsStore.open(store, TENANT, batch_rows=2)
    landing = await parts.land(
        [ListRoot("orders", _rows(5, fail_after=3)), ListRoot("pets", _rows(1))]
    )
    assert landing.complete
    assert json.loads(await _body(landing)) == {
        "data": {"orders": [{"id": 0}, {"id": 1}, {"id": 2}], "pets": [{"id": 0}]},
        "errors": [{"message": "cursor lost", "path": ["orders"]}],
    }
    # An answer with errors is not kept as the statement's answer.
    assert await landing.finish(Keep(key="answer:k", ttl=60)) is False
    assert _parts_keys(redis) == []


async def test_an_entry_whose_part_was_evicted_is_a_miss():
    store, redis = _store()
    parts = await PartsStore.open(store, TENANT)
    landing = await parts.land([ListRoot("orders", _rows(3))])
    await _body(landing)
    await landing.finish(Keep(key="answer:k", ttl=60))
    redis.client().rpop(landing.keys[0])
    assert await parts.kept("answer:k") is None


async def test_an_unsent_body_is_not_kept():
    store, redis = _store()
    parts = await PartsStore.open(store, TENANT)
    landing = await parts.land([ListRoot("orders", _rows(3))])
    assert await landing.finish(Keep(key="answer:k", ttl=60)) is False
    assert _parts_keys(redis) == []


def test_an_answer_of_several_roots_is_kept_only_when_every_root_is():
    a = Keep(key="ka", ttl=60, table_ids=frozenset({1}))
    b = Keep(key="kb", ttl=NEVER_EXPIRES, table_ids=frozenset({2}))
    both = answer_keep([a, b], "shape")
    assert both is not None
    assert both.ttl == 60 and both.table_ids == {1, 2}
    assert both.key.startswith("answer:")
    assert answer_keep([a, b], "other shape").key != both.key
    assert answer_keep([a, None], "shape") is None
    assert answer_keep([b], "s").ttl == NEVER_EXPIRES


@pytest.mark.parametrize("n", [0, 1])
async def test_short_lists_write_valid_json(n):
    store, _ = _store()
    parts = await PartsStore.open(store, TENANT)
    landing = await parts.land([ListRoot("orders", _rows(n))])
    assert json.loads(await _body(landing)) == {"data": {"orders": [{"id": 0}][:n]}}
