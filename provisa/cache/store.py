# Copyright (c) 2026 Kenneth Stott
# Canary: 47406462-b4e7-441c-9401-6d1bb00ea5ff
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Cache store implementations (REQ-077).

RedisCacheStore: production Redis-backed store.
NoopCacheStore: used when Redis is not configured (caching disabled).
"""

# Requirements: REQ-173, REQ-230, REQ-231, REQ-302, REQ-303

from __future__ import annotations

import logging
import math
import time
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from redis.exceptions import RedisError

from provisa.cache import room
from provisa.core.cache_ttl import NEVER_EXPIRES
from provisa.core import settings_registry
from provisa.otel_compat import get_tracer as _get_tracer
from provisa.otel_compat import stage as _stage

log = logging.getLogger(__name__)
_tracer = _get_tracer(__name__)

# The suffix of an entry's encoded-response hash (REQ-1867, ENCODED RESPONSES).
_ENCODED = ":enc"
# The suffix of the set of a kept GraphQL answer's part keys (REQ-2399, ``cache.parts``).
_PARTS = ":parts"
# The marker of a GraphQL answer part's own key (REQ-2399, ``cache.parts``).
_PART_KEY = ":answer-part:"


def reading_s() -> int:
    """Seconds a kept GraphQL answer's parts outlive the entry that named them (REQ-2399): the most
    a request may take. One that found the entry a moment before it went (its time was up, its
    table changed, or another answer took its place) reads the answer it began to send whole; no
    later request finds it."""
    from provisa.core.limits import request_timeout_for

    return math.ceil(request_timeout_for("graphql"))


#: What each of an entry's reads says (``audit.provenance.read_from``): an entry whose reads lack
#: one was written before its record said it, and is a MISS (REQ-1920).
_READ_PARTS = frozenset({"region", "sources", "replicas", "views", "in_memory"})


def _said_whole(reads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``reads``, each saying every part a record of it names; a KeyError for one that does not."""
    for read in reads:
        missing = _READ_PARTS - read.keys()
        if missing:
            raise KeyError(f"a kept read without {sorted(missing)}")
    return reads


@dataclass(frozen=True)
class CachedResult:  # REQ-544
    """A cached query result with metadata."""

    data: bytes
    cached_at: float  # unix timestamp
    ttl: int  # seconds
    # For each statement the entry answers (a GraphQL answer's root fields in order; one for every
    # other entry), what its rows were read from -- the region whose data it was, its sources, the
    # replicas and the stored views with when each one's build completed, the tables and views
    # read from their rows held in memory with when those were read -- as it was when the entry
    # was stored (``audit.provenance.read_from``, REQ-1920). Empty for an entry that is no
    # statement's answer.
    reads: Sequence[dict[str, Any]] = ()
    # The key and tenant it was read under (``cache.middleware.check_cache`` sets them on every
    # hit): what its encoded responses are kept beside (REQ-1867, ENCODED RESPONSES).
    key: str | None = None
    tenant_id: str | None = None

    @property
    def age_seconds(self) -> int:
        return int(time.time() - self.cached_at)


class CacheStore(ABC):  # REQ-544
    """Abstract cache store interface."""

    # False only for the store that never keeps anything (caching disabled): callers decide
    # cacheability up front and never wrap, buffer or encode a result for it (REQ-1897).
    stores_results: bool = True

    @abstractmethod
    async def get(self, key: str, tenant_id: str | None = None) -> CachedResult | None:
        """Get a cached result by key. Returns None on miss."""

    @abstractmethod
    async def set(
        self,
        key: str,
        data: bytes,
        ttl: int,
        tenant_id: str | None = None,
        table_ids: set[int] | None = None,
        reads: Sequence[dict[str, Any]] = (),
    ) -> bool:
        """Store a result with TTL in seconds. Returns whether it was kept: a store with no room
        for it keeps nothing (REQ-2399). ``reads``: :attr:`CachedResult.reads`."""

    @abstractmethod
    async def get_encoded(self, key: str, field: str, tenant_id: str | None = None) -> bytes | None:
        """The encoded response kept as ``field`` beside the entry at ``key``, or None
        (REQ-1867, ENCODED RESPONSES)."""

    @abstractmethod
    async def set_encoded(self, entry: CachedResult, field: str, data: bytes) -> bool:
        """Keep ``data`` as the encoded response ``field`` beside ``entry`` (a hit, which names its
        key and tenant), only while that same entry is still held, and for no longer than it
        lives. Returns whether it was kept. Writing an entry again, or dropping it, drops every
        encoded response beside it (REQ-1867, ENCODED RESPONSES)."""

    @abstractmethod
    async def invalidate_by_pattern(self, pattern: str, tenant_id: str | None = None) -> int:
        """Invalidate cache entries matching a key pattern. Returns count deleted."""

    @abstractmethod
    async def invalidate_by_table(self, table_id: int, tenant_id: str | None = None) -> int:
        """Invalidate cache entries for queries touching a table. Returns count deleted."""

    @abstractmethod
    async def close(self) -> None:
        """Close the store connection."""

    async def purge_place(self, place: str) -> int:
        """Remove every entry kept for ``place`` — one org's one environment
        (``cache.tenancy.cache_place``) — under every model it has held. Returns the count."""
        return await self.invalidate_by_pattern(f"{place}:m*")

    async def table_entry_counts(self, place: str) -> dict[int, int]:  # pyright: ignore[reportUnusedParameter]
        """Cached-entry count per table_id for ``place`` — one org's one environment
        (``cache.tenancy.cache_place``) — summed over the models it has held.

        Returns ``{}`` for stores with no per-table index (e.g. the noop store).
        """
        return {}


class NoopCacheStore(CacheStore):
    """No-op store when caching is disabled. Always misses."""

    stores_results = False

    async def get(self, key: str, tenant_id: str | None = None) -> CachedResult | None:  # pyright: ignore[reportUnusedParameter]
        return None

    async def set(  # pyright: ignore[reportUnusedParameter]
        self,
        key: str,
        data: bytes,
        ttl: int,
        tenant_id: str | None = None,
        table_ids: set[int] | None = None,
        reads: Sequence[dict[str, Any]] = (),
    ) -> bool:
        return False

    async def get_encoded(self, key: str, field: str, tenant_id: str | None = None) -> bytes | None:  # pyright: ignore[reportUnusedParameter]
        return None

    async def set_encoded(self, entry: CachedResult, field: str, data: bytes) -> bool:  # pyright: ignore[reportUnusedParameter]
        return False

    async def invalidate_by_pattern(self, pattern: str, tenant_id: str | None = None) -> int:  # pyright: ignore[reportUnusedParameter]
        return 0

    async def invalidate_by_table(self, table_id: int, tenant_id: str | None = None) -> int:  # pyright: ignore[reportUnusedParameter]
        return 0

    async def close(self) -> None:
        pass


class RedisCacheStore(CacheStore):  # REQ-230, REQ-231
    """Redis-backed cache store.

    Key format: provisa:cache:<sha256_key>
    Multi-tenant key format: provisa:cache:<tenant_id>:<sha256_key>
    Table index: provisa:table:<table_id> → set of cache keys
    Each cached entry stores: data (bytes), cached_at (float), ttl (int), reads (list).
    Encoded responses (REQ-1867): a hash at <entry key>:enc, one field per surface and shape,
    expiring with the entry and deleted wherever the entry is written or deleted.

    TLS: pass a ``rediss://`` URL — redis.asyncio handles TLS automatically.
    Set ``PROVISA_REQUIRE_REDIS_TLS=true`` to reject non-TLS URLs at startup.
    """

    PREFIX = "provisa:cache:"
    TABLE_PREFIX = "provisa:table:"

    def __init__(self, redis_url: str | None = None):  # REQ-829
        if redis_url and settings_registry.value("redis.require_tls"):  # REQ-1913
            if not redis_url.startswith("rediss://"):
                raise RuntimeError(
                    "PROVISA_REQUIRE_REDIS_TLS is set but REDIS_URL does not use rediss://"
                )
        self._redis_url = redis_url
        self._redis = None

    def _prefixed_key(self, key: str, tenant_id: str | None) -> str:
        if tenant_id is not None:
            return self.PREFIX + tenant_id + ":" + key
        return self.PREFIX + key

    def _prefixed_table_key(self, table_id: int, tenant_id: str | None) -> str:
        if tenant_id is not None:
            return self.TABLE_PREFIX + tenant_id + ":" + str(table_id)
        return self.TABLE_PREFIX + str(table_id)

    def entry_key(self, key: str, tenant_id: str | None) -> str:
        """The Redis key of ``key`` in ``tenant_id``'s prefix: where an entry, or a GraphQL
        answer part (REQ-2399, ``cache.parts``), is held."""
        return self._prefixed_key(key, tenant_id)

    @property
    def url(self) -> str | None:
        """The Redis it is kept in; None when that is embedded in this process (REQ-829)."""
        return self._redis_url

    async def client(self) -> Any:
        """The connected Redis client GraphQL answer parts are written to and read from
        (REQ-2399, ``cache.parts``): the response cache's own store, no second backend."""
        await self._connect()
        assert self._redis is not None
        return self._redis

    async def _connect(self):
        if self._redis is None:
            from provisa.core.redis_factory import make_redis  # REQ-829

            self._redis = make_redis(self._redis_url, decode_responses=False)

    async def get(self, key: str, tenant_id: str | None = None) -> CachedResult | None:  # REQ-544
        with _stage(_tracer, "cache.get", name="cache") as span:
            span.set_attribute("cache.key", key)
            try:
                await self._connect()
                assert self._redis is not None
                rkey = self._prefixed_key(key, tenant_id)
                # One command, read atomically: the entry and its meta (a MULTI/EXEC pipeline was
                # four commands and twice the client's work per hit).
                data, meta = await self._redis.mget(rkey, rkey + ":meta")
                if data is None or meta is None:
                    span.set_attribute("cache.hit", False)
                    return None
                import json

                meta_dict = json.loads(meta)
                span.set_attribute("cache.hit", True)
                return CachedResult(
                    data=data,
                    cached_at=meta_dict["cached_at"],
                    ttl=meta_dict["ttl"],
                    reads=_said_whole(meta_dict["reads"]),
                )
            except (RedisError, OSError, ValueError, KeyError):
                # ValueError/KeyError cover corrupt cached meta (bad JSON / missing field);
                # RedisError/OSError cover client, connection, and socket failures.
                log.warning("Redis get failed, treating as cache miss", exc_info=True)
                span.set_attribute("cache.hit", False)
                return None

    async def set(  # REQ-544
        self,
        key: str,
        data: bytes,
        ttl: int,
        tenant_id: str | None = None,
        table_ids: set[int] | None = None,
        reads: Sequence[dict[str, Any]] = (),
    ) -> bool:
        with _stage(_tracer, "cache.set") as span:
            span.set_attribute("cache.key", key)
            span.set_attribute("cache.ttl", ttl)
            span.set_attribute("cache.size_bytes", len(data))
            kept = False
            try:
                await self._connect()
                assert self._redis is not None
                import json

                rkey = self._prefixed_key(key, tenant_id)
                meta = json.dumps({"cached_at": time.time(), "ttl": ttl, "reads": reads}).encode()
                pipe = self._redis.pipeline()
                # REQ-2031: -1 never expires; the entry goes when a table it reads changes.
                ex = None if ttl == NEVER_EXPIRES else ttl
                pipe.set(rkey, data, ex=ex)
                pipe.set(rkey + ":meta", meta, ex=ex)
                # REQ-1867: encoded responses are of the entry they were kept beside, never of
                # the one written over it.
                pipe.delete(rkey + _ENCODED)
                if table_ids:
                    for tid in table_ids:
                        tkey = self._prefixed_table_key(tid, tenant_id)
                        pipe.sadd(tkey, key)
                        if ex is None:
                            pipe.persist(tkey)
                        else:
                            pipe.expire(tkey, ex + 60)  # slightly longer than cache TTL
                async with room.claim(self._redis, len(data) + len(meta)) as fits:
                    if fits:
                        await pipe.execute()
                        kept = True
            except (RedisError, OSError):
                log.warning("Redis set failed, query result not cached", exc_info=True)
            span.set_attribute("cache.kept", kept)
            return kept

    async def get_encoded(  # REQ-1867
        self, key: str, field: str, tenant_id: str | None = None
    ) -> bytes | None:
        with _stage(_tracer, "cache.get_encoded", name="cache") as span:
            try:
                await self._connect()
                assert self._redis is not None
                data = await self._redis.hget(self._prefixed_key(key, tenant_id) + _ENCODED, field)
            except (RedisError, OSError):
                log.warning("Redis get_encoded failed, treating as cache miss", exc_info=True)
                data = None
            span.set_attribute("cache.hit", data is not None)
            return data

    async def set_encoded(self, entry: CachedResult, field: str, data: bytes) -> bool:  # REQ-1867
        if entry.key is None:
            raise ValueError("set_encoded: the entry names no key (it was not read as a hit)")
        import json

        from provisa.core.redis_factory import watch_error

        rkey = self._prefixed_key(entry.key, entry.tenant_id)
        kept = False
        try:
            await self._connect()
            assert self._redis is not None
            async with room.claim(self._redis, len(data)) as fits:
                if not fits:
                    return False
                # A WATCH/MULTI transaction on the shared sync client, as every Redis command here
                # runs (redis_factory.SharedRedis).
                with self._redis.client().pipeline() as pipe:
                    # Kept only beside the entry it was encoded from: an entry dropped or written
                    # again since it was read (its meta gone or changed) keeps nothing.
                    pipe.watch(rkey + ":meta")
                    meta = pipe.get(rkey + ":meta")
                    if meta is None or json.loads(meta)["cached_at"] != entry.cached_at:
                        pipe.unwatch()
                        return False
                    pipe.multi()
                    pipe.hset(rkey + _ENCODED, field, data)
                    if entry.ttl == NEVER_EXPIRES:
                        pipe.persist(rkey + _ENCODED)
                    else:
                        pipe.pexpireat(rkey + _ENCODED, int((entry.cached_at + entry.ttl) * 1000))
                    pipe.execute()
                    kept = True
            return kept
        except watch_error():
            return False  # the entry changed while this was written: nothing kept
        except (RedisError, OSError, ValueError, KeyError):
            log.warning("Redis set_encoded failed, encoded response not cached", exc_info=True)
            return False

    async def invalidate_by_pattern(
        self, pattern: str, tenant_id: str | None = None
    ) -> int:  # REQ-544
        try:
            await self._connect()
            assert self._redis is not None
            prefix = self._prefixed_key("", tenant_id)
            keys = []
            async for key in self._redis.scan_iter(match=prefix + pattern):
                keys.append(key)
            if keys:
                return await self._redis.delete(*keys)
            return 0
        except (RedisError, OSError):
            log.warning("Redis invalidate_by_pattern failed", exc_info=True)
            return 0

    async def purge_place(self, place: str) -> int:  # REQ-595
        """Remove every entry of one org's one environment, under every model it has held, and
        its per-table index. A Redis failure RAISES: the caller asked for the entries to be
        gone, and reporting "0 removed" would say they were."""
        await self._connect()
        assert self._redis is not None
        scoped = f"{place}:m*"
        entries = [k async for k in self._redis.scan_iter(match=self.PREFIX + scoped)]
        index = [k async for k in self._redis.scan_iter(match=self.TABLE_PREFIX + scoped)]
        # REQ-2399: a GraphQL answer's parts and their list are of its entry, not entries. With it
        # gone no request finds the parts, and they go once none can still be reading them.
        parts = [k for k in entries if _PART_KEY.encode() in k]
        gone = [*set(entries).difference(parts), *index]
        pipe = self._redis.pipeline()
        if gone:
            pipe.delete(*gone)
        for part in parts:
            pipe.expire(part, reading_s())
        await pipe.execute()
        return sum(
            1
            for k in set(entries).difference(parts)
            if not k.endswith((b":meta", _ENCODED.encode(), _PARTS.encode()))
        )

    async def invalidate_by_table(
        self, table_id: int, tenant_id: str | None = None
    ) -> int:  # REQ-173, REQ-231
        """Drop every entry indexed under ``table_id``. A Redis failure RAISES: a swallowed
        invalidation leaves entries the write just made stale, served until their TTL runs out."""
        await self._connect()
        assert self._redis is not None
        tkey = self._prefixed_table_key(table_id, tenant_id)
        cache_keys = await self._redis.smembers(tkey)
        if not cache_keys:
            return 0
        prefix = self._prefixed_key("", tenant_id)
        entries = [prefix + (ck.decode() if isinstance(ck, bytes) else ck) for ck in cache_keys]
        # REQ-2399: a kept GraphQL answer lists its parts beside its entry. With it gone no request
        # finds them, and they go once none can still be reading them.
        listed = self._redis.pipeline()
        for entry in entries:
            listed.smembers(entry + _PARTS)
        parts = [part for members in await listed.execute() for part in members]
        pipe = self._redis.pipeline()
        for entry in entries:
            pipe.delete(entry)
            pipe.delete(entry + ":meta")
            pipe.delete(entry + _ENCODED)  # REQ-1867: dropped with their entry
            pipe.delete(entry + _PARTS)
        for part in parts:
            pipe.expire(part, reading_s())
        pipe.delete(tkey)
        await pipe.execute()
        return len(cache_keys)

    async def table_entry_counts(self, place: str) -> dict[int, int]:  # REQ-231, REQ-595
        try:
            await self._connect()
            assert self._redis is not None
            index_keys: list[bytes] = []
            # Only this org's and environment's index: another org's counts are not this
            # caller's to see.
            async for k in self._redis.scan_iter(match=f"{self.TABLE_PREFIX}{place}:m*"):
                index_keys.append(k)
            if not index_keys:
                return {}
            pipe = self._redis.pipeline()
            for k in index_keys:
                pipe.scard(k)
            cards = await pipe.execute()
            counts: dict[int, int] = {}
            for k, card in zip(index_keys, cards):
                ks = k.decode() if isinstance(k, bytes) else k
                # Key form: provisa:table:[<tenant>:]<table_id> — trailing segment is the id.
                tail = ks.rsplit(":", 1)[-1]
                if not tail.isdigit():
                    continue
                tid = int(tail)
                counts[tid] = counts.get(tid, 0) + int(card)
            return counts
        except (RedisError, OSError):
            log.warning("Redis table_entry_counts failed", exc_info=True)
            return {}

    async def close(self) -> None:
        if self._redis:
            await self._redis.aclose()
            self._redis = None
