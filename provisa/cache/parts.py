# Copyright (c) 2026 Kenneth Stott
# Canary: f9bf2869-0935-4186-abae-302ca4a8a6d3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""GraphQL answers landed as parts in the response cache's Redis store (REQ-2399).

Every GraphQL answer over HTTP first lands each root list as its own part: a Redis list, one
row's JSON per entry (JSONL), pushed in batches (``RPUSH``) as the rows arrive from the cursor in
root-key order. The answer is the outer document with the keys of its parts in place of the
lists. Once every part is landed the status and the errors are known, and the body is streamed
as the ordinary GraphQL JSON document, each list read back from its part in ranges (``LRANGE``),
so an answer of any size is written with flat memory in the server.

The response cache keeps the outer document (under the answer's key, through the store's own
``set``: its TTL, its table index) and its parts (:meth:`Landing.finish`); a hit streams from them
(:meth:`PartsStore.kept`). Parts the cache does not keep are deleted once the body is sent. A part
still in flight carries :data:`IN_FLIGHT_TTL`, renewed on every write and read, so a server that
stops mid-answer leaves nothing behind.

Parts live in Redis only, with no second backend (amended 2026-12-10); a deployment sizes its
Redis for its answers. Before each batch is pushed the store's own ``maxmemory`` is read: a batch
that would pass it, less the headroom kept for other writes (``cache.room``), is not pushed.
Landing stops there, the body is streamed at once -- the parts
landed so far, the batch in hand, then the rest of the cursor and every later root straight
through -- and nothing of the answer is kept, so one answer never evicts the rest.

An answer the cache will not keep (the request did not opt in, or the operator's settings do not
permit it) holds its lists in the process while they fit in :data:`HELD_ANSWER_BYTES`, the bytes of
one batch: such an answer's status and errors are known before the body starts, and it makes no
round trip to Redis. Past that room it is not landed: the body starts at once with the lists held,
then the batch in hand, then the rest of the cursor and every later root straight through, as past
the store's room above. Its first byte does not wait for its cursor, and an embedded Redis (in
this process) never holds it, so memory stays at one batch whatever the row count; a root that
fails later is named in the answer's errors.

A request deadline that passes while such a body streams ends the document, not the connection
(REQ-1905, amended 2026-12-22): the open list is closed, a list root not reached yet is null,
and the answer's errors name the timeout -- the transport and its setting.
"""

# Requirements: REQ-2399, REQ-1905

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import AsyncGenerator, AsyncIterable, AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from provisa.api.engine_error_names import client_text, client_value
from provisa.api.errors import ApiError
from provisa.api.json_response import dumps
from provisa.cache import room
from provisa.cache.store import reading_s
from provisa.core import request_deadline
from provisa.core.cache_ttl import NEVER_EXPIRES

log = logging.getLogger(__name__)

# Rows per RPUSH while a part lands, and per LRANGE while it is read back.
PART_BATCH_ROWS = 1_000
# Bytes past which a batch is pushed before it holds that many rows: wide rows reach the store in
# steps the headroom can take when several processes push at once (``cache.room``).
PART_BATCH_BYTES = 1 << 20
READ_RANGE_ROWS = 1_000
# Bytes of an answer the cache does not keep that are held in the process, not landed: one batch's
# worth, the most any landing holds while it pushes, so memory stays flat (REQ-2399).
HELD_ANSWER_BYTES = PART_BATCH_BYTES
# Seconds a part not (yet) kept by the cache lives past its last write or read.
IN_FLIGHT_TTL = 600

# Beside a kept answer's entry: the set of its parts' keys, dropped with the entry
# (``RedisCacheStore.invalidate_by_table``).
PARTS_SUFFIX = ":parts"

_TEXT = "t"
_PART = "p"
# A list held in the process, not landed: only in an answer the cache does not keep.
_HELD = "h"
# A root field's name, by its place: a hit answers under the names its request reads the roots
# by (REQ-544: two aliases of one read are one answer).
_NAME = "n"


class PartLost(RuntimeError):
    """A part held fewer rows than were landed in it: the store evicted it while it was read."""


class Unanswered(Exception):  # noqa: N818 -- a root's outcome, not a fault of the parts
    """A root whose rows failed before the first of them: ``error`` is what the request is
    answered with. While the answer lands its body has not started, so the request fails as a
    buffered answer would (its status and error); in a body already streaming (past the store's
    room) it is the field's error in the answer's errors."""

    def __init__(self, error: BaseException) -> None:
        super().__init__(str(error))
        self.error = error


@dataclass(frozen=True)
class Keep:
    """Where the response cache keeps a whole answer: its key, how long it lives, and the tables
    whose invalidation drops it."""

    key: str
    ttl: int
    table_ids: frozenset[int] = frozenset()


def answer_keep(roots: Sequence[Keep | None], shape: str) -> Keep | None:
    """The keep of an answer of several root fields: each root's own (its raw-SQL key, TTL and
    tables) and the ``shape`` its bytes are written in (the selection, its aliases, the output
    format). None when any root is not kept by the cache."""
    if not roots or any(r is None for r in roots):
        return None
    kept = [r for r in roots if r is not None]
    digest = hashlib.sha256(repr(([r.key for r in kept], shape)).encode("utf-8")).hexdigest()
    lives = [r.ttl for r in kept if r.ttl != NEVER_EXPIRES]
    return Keep(
        key=f"answer:{digest}",
        ttl=min(lives) if lives else NEVER_EXPIRES,
        table_ids=frozenset().union(*(r.table_ids for r in kept)),
    )


@dataclass(frozen=True)
class ValueRoot:
    """A root field answered by one JSON value written whole: an aggregate's map, a ``_by_pk``
    row, ``null``."""

    name: str
    value: bytes


@dataclass(frozen=True)
class ListRoot:
    """A root field answered by a list: each row's JSON, as the cursor gives the rows."""

    name: str
    rows: AsyncIterable[bytes]


Root = ValueRoot | ListRoot


def _close(errors: list[dict]) -> bytes:
    """The close of the data object, then the errors list when there is one."""
    return b"}" + (b',"errors":' + dumps(errors) if errors else b"") + b"}"


def _name(name: str) -> bytes:
    return dumps(name) + b":"


def _deadline_passed(exc: Exception) -> bool:
    """Whether ``exc`` is the request's own deadline passing: the request's failure, not a
    field's."""
    dl = request_deadline.current()
    return isinstance(exc, TimeoutError) and dl is not None and dl.fired


class _Cut(Exception):  # noqa: N818 -- where a streamed body stopped, not a fault
    """The request's deadline passed while the list of root ``name`` was streamed."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


async def _guarded(
    name: str, rows: AsyncIterable[bytes], errors: list[dict], *, landing: bool
) -> AsyncGenerator[bytes, None]:
    """``rows`` as they come; a cursor that fails part way ends the list there and its error is
    the answer's, naming the field (the GraphQL response carries errors after data). A root that
    fails before its first row (:class:`Unanswered`) fails the request while it lands. The
    request's deadline passing is the request's, never the field's: it goes up."""
    try:
        async for row in rows:
            yield row
    except Unanswered as exc:
        if landing:
            raise
        log.warning("GraphQL root %r failed: %s", name, exc.error)
        errors.append(_root_error(name, exc.error))
    except Exception as exc:  # noqa: BLE001 -- reported in the answer's errors, by field
        if _deadline_passed(exc):
            raise
        log.warning("GraphQL root %r failed part way: %s", name, exc, exc_info=True)
        errors.append(_root_error(name, exc))


def _root_error(name: str, exc: BaseException) -> dict:
    """A streamed root's failure in the answer's errors, naming the field. An :class:`ApiError`
    is written as a refused root field is (``api.data.endpoint._field_error``): its message, and
    its code and params under ``extensions``, told as a client is told them (REQ-2087)."""
    if isinstance(exc, ApiError):
        return {
            "message": client_text(str(exc.detail)),
            "path": [name],
            "extensions": {"code": exc.code, "params": client_value(exc.params)},
        }
    return {"message": str(exc), "path": [name]}


@dataclass
class _Overflow:
    """Where landing stopped when the store had no room for the next batch."""

    key: str
    landed: int
    in_hand: list[bytes]
    rest: AsyncGenerator[bytes, None]
    later: list[Root]


async def _list_rest(
    name: str, rows: AsyncIterable[bytes], *, first: bool
) -> AsyncGenerator[bytes, None]:
    """The rest of an open list: ``rows`` as list content, then its close. The request's
    deadline passing while they are read is :class:`_Cut`, naming the root."""
    try:
        async for row in rows:
            yield row if first else b"," + row
            first = False
    except Exception as exc:
        if not _deadline_passed(exc):
            raise
        raise _Cut(name) from exc
    yield b"]"


def _timed_out() -> str:
    """End the request's deadline, which a streamed document has answered, and say what it was:
    stopped inside the thread's shield, as the timeout reply's is (``api.request_timeout``), so
    nothing is raised into the close of the document once it is being written."""
    dl = request_deadline.current()
    if dl is None:
        raise RuntimeError("a streamed answer was cut by a deadline that is not bound")
    shield = request_deadline.shielded()
    with shield.lock:
        shield.settle()
        dl.stop()
    return str(dl.expired_error())


@dataclass
class Landing:
    """One answer, landed: the outer document (text and part references, in order), the keys of
    its parts and the errors found while landing. :meth:`body` streams it; :meth:`finish` keeps
    it or deletes its parts."""

    parts: PartsStore
    segments: list[tuple[Any, ...]] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    keys: list[str] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)
    overflow: _Overflow | None = None
    # The rows the answer's roots wrote, kept with it: a hit's audit row counts them (REQ-074).
    rows: int = 0
    # What each root's rows were read from, in order, kept with it: a hit's audit row names it
    # (``cache.store.CachedResult.reads``).
    reads: list[dict[str, Any]] = field(default_factory=list)
    sent: bool = False

    @property
    def held(self) -> bool:
        """A list of the answer is held in the process, not landed: the cache does not keep it."""
        return any(seg[0] == _HELD for seg in self.segments)

    @property
    def complete(self) -> bool:
        """Every root is landed: the status and the errors are known before the body starts."""
        return self.overflow is None

    def outer(self) -> bytes:
        """The outer document as the cache keeps it: its text and its parts' keys, in order."""
        if not self.complete:
            raise RuntimeError("an answer the store had no room for is not kept")
        if self.held:
            raise RuntimeError("an answer held in the process is not kept")
        segments = [
            [_TEXT, seg[1].decode("utf-8")] if seg[0] == _TEXT else list(seg)
            for seg in self.segments
        ]
        return dumps({"segments": segments, "rows": self.rows, "names": self.names})

    async def body(self) -> AsyncIterator[bytes]:
        """The ordinary GraphQL JSON document, each list streamed in from its part."""
        async for chunk in _segments_body(self.parts, self.segments, self.names, in_flight=True):
            yield chunk
        if self.overflow is not None:
            async for chunk in self._straight_through(self.overflow):
                yield chunk
            yield _close(self.errors)
        self.sent = True

    async def _straight_through(self, o: _Overflow) -> AsyncIterator[bytes]:
        yield b"["
        first = o.landed == 0
        async for chunk in self.parts.read(o.key, o.landed, in_flight=True):
            yield chunk
        for row in o.in_hand:
            yield row if first else b"," + row
            first = False
        later = iter(o.later)
        try:
            async for chunk in _list_rest(self.names[-1], o.rest, first=first):
                yield chunk
            for root in later:
                yield b"," + _name(root.name)
                if isinstance(root, ValueRoot):
                    yield root.value
                    continue
                yield b"["
                rows = _guarded(root.name, root.rows, self.errors, landing=False)
                async for chunk in _list_rest(root.name, rows, first=True):
                    yield chunk
        except _Cut as cut:
            # REQ-1905 (amended 2026-12-22): the deadline ends the document, not the connection.
            # The list it cut is closed; a list root not reached is null (its rows are not read,
            # the deadline being over); the timeout is the answer's error.
            yield b"]"
            for root in later:
                value = root.value if isinstance(root, ValueRoot) else b"null"
                yield b"," + _name(root.name) + value
            self.errors.append({"message": _timed_out(), "path": [cut.name]})

    async def finish(self, keep: Keep | None) -> bool:
        """After the body: keep the answer under ``keep`` when it was sent whole, landed whole
        and found no errors, and the store has room; otherwise delete its parts. Returns whether
        it was kept."""
        if self.overflow is not None:
            await self.overflow.rest.aclose()  # a cursor the body did not drain is closed
        if keep is not None and self.held:
            await self.parts.drop(self.keys)
            raise RuntimeError("an answer landed to be held in the process is not kept")
        if keep is not None and self.sent and self.complete and not self.errors:
            return await self.parts.keep(self, keep)
        await self.parts.drop(self.keys)
        return False


async def _segments_body(
    parts: PartsStore,
    segments: Sequence[Sequence[Any]],
    names: Sequence[str],
    *,
    in_flight: bool,
) -> AsyncIterator[bytes]:
    for seg in segments:
        if seg[0] == _TEXT:
            yield seg[1]
            continue
        if seg[0] == _NAME:
            yield _name(names[int(seg[1])])
            continue
        if seg[0] == _HELD:
            yield b"[" + b",".join(seg[1]) + b"]"
            continue
        yield b"["
        async for chunk in parts.read(seg[1], seg[2], in_flight=in_flight):
            yield chunk
        yield b"]"


@dataclass(frozen=True)
class KeptAnswer:
    """A response-cache hit: the outer document the cache kept, streamed from its parts.
    ``cached`` is the store's record of the entry (its age, REQ-536)."""

    parts: PartsStore
    segments: list[list[Any]]
    cached: Any
    rows: int
    names: list[str]

    def named(self, names: Sequence[str]) -> KeptAnswer:
        """This answer under the root names ``names`` (the request's aliases), in order."""
        if len(names) != len(self.names):
            raise ValueError(f"the kept answer has {len(self.names)} roots, not {len(names)}")
        return KeptAnswer(self.parts, self.segments, self.cached, self.rows, list(names))

    async def body(self) -> AsyncIterator[bytes]:
        async for chunk in _segments_body(self.parts, self.segments, self.names, in_flight=False):
            yield chunk


class PartsStore:
    """GraphQL answer parts in one tenant's place of the response cache's Redis store."""

    def __init__(
        self,
        store: Any,
        tenant_id: str | None,
        redis: Any,
        *,
        batch_rows: int = PART_BATCH_ROWS,
        range_rows: int = READ_RANGE_ROWS,
    ) -> None:
        self._store = store
        self._tenant = tenant_id
        self._redis = redis
        self._batch_rows = batch_rows
        self._range_rows = range_rows

    @classmethod
    async def open(cls, store: Any, tenant_id: str | None, **sizes: int) -> PartsStore:
        """The parts of ``store`` (a ``RedisCacheStore``) under ``tenant_id``'s prefix."""
        return cls(store, tenant_id, await store.client(), **sizes)

    # -- landing ---------------------------------------------------------------------------------

    async def land(self, roots: Sequence[Root], *, held_bytes: int = 0) -> Landing:
        """Land every root of one answer: each list into its own part as its rows arrive. A root
        that fails before its first row (:class:`Unanswered`) fails the landing: the parts landed
        so far are deleted and the error goes up.

        ``held_bytes`` is the room in the process for an answer the cache will not keep
        (:data:`HELD_ANSWER_BYTES`; 0 for one it may keep): lists that fit in it, together, are
        held there and never reach Redis; the list that passes it, and every later one, is sent
        straight through as the body is read, never landed."""
        landing = Landing(self)
        try:
            return await self._land(landing, roots, held_bytes)
        except BaseException:
            await self.drop(landing.keys)
            raise

    async def _land(self, landing: Landing, roots: Sequence[Root], room_left: int) -> Landing:
        answer = uuid.uuid4().hex
        unkept = room_left > 0  # an answer the cache will not keep: held, then sent straight
        text = bytearray(b'{"data":{')
        for i, root in enumerate(roots):
            landing.names.append(root.name)
            text += b"," if i else b""
            landing.segments.append((_TEXT, bytes(text)))
            landing.segments.append((_NAME, i))
            text = bytearray()
            if isinstance(root, ValueRoot):
                text += root.value
                continue
            landing.segments.append((_TEXT, bytes(text)))
            text = bytearray()
            key = self._store.entry_key(f"answer-part:{answer}:{i}", self._tenant)
            landing.keys.append(key)
            rows = _guarded(root.name, root.rows, landing.errors, landing=True)
            landed = 0
            batch: list[bytes] = []
            held = 0
            stopped = False
            holding = unkept  # the list may yet be held in the process, not landed
            async for row in rows:
                batch.append(row)
                held += len(row)
                if holding:
                    if held <= room_left:
                        continue
                    # Past the room in the process, an answer the cache will not keep is not
                    # landed: its body starts now and the rest is sent as the cursor is read, so
                    # the first byte does not wait for the cursor and memory stays at one batch
                    # (REQ-2399; an embedded Redis holds what it is sent in this process).
                    landing.keys.remove(key)
                    landing.overflow = _Overflow(key, 0, batch, rows, list(roots[i + 1 :]))
                    return landing
                if len(batch) < self._batch_rows and held < PART_BATCH_BYTES:
                    continue
                if not await self._push(key, batch):
                    stopped = True
                    break
                landed += len(batch)
                batch = []
                held = 0
            if holding:
                landing.keys.remove(key)  # nothing of it reached Redis
                landing.segments.append((_HELD, batch))
                room_left -= held
                continue
            if not stopped and batch and not await self._push(key, batch):
                stopped = True
            if stopped:
                landing.overflow = _Overflow(key, landed, batch, rows, list(roots[i + 1 :]))
                return landing
            landed += len(batch)
            landing.segments.append((_PART, key, landed))
        # Every root is landed: the errors are known, and close the document.
        landing.segments.append((_TEXT, bytes(text) + _close(landing.errors)))
        return landing

    async def _push(self, key: str, batch: list[bytes]) -> bool:
        """Push ``batch`` onto the part at ``key``, unless the store has no room for it."""
        pushed = False
        async with room.claim(self._redis, sum(len(row) for row in batch)) as fits:
            if fits:
                pipe = self._redis.pipeline()
                pipe.rpush(key, *batch)
                pipe.expire(key, IN_FLIGHT_TTL)
                await pipe.execute()
                pushed = True
        return pushed

    # -- reading ---------------------------------------------------------------------------------

    async def read(self, key: str, count: int, *, in_flight: bool) -> AsyncIterator[bytes]:
        """The ``count`` rows of the part at ``key`` as list content (rows joined by commas),
        read in ranges. A part in flight has its expiry renewed with each range."""
        at = 0
        while at < count:
            end = min(at + self._range_rows, count) - 1
            pipe = self._redis.pipeline()
            pipe.lrange(key, at, end)
            if in_flight:
                pipe.expire(key, IN_FLIGHT_TTL)
            rows = (await pipe.execute())[0]
            if len(rows) != end - at + 1:
                raise PartLost(f"part {key!r} holds fewer rows than were landed in it")
            yield (b"," if at else b"") + b",".join(rows)
            at = end + 1

    # -- keeping ---------------------------------------------------------------------------------

    async def keep(self, landing: Landing, keep: Keep) -> bool:
        """Keep ``landing`` as the response cache's entry at ``keep.key``: its parts live as long
        as the entry and as long again as a request that found it may read them (``reading_s``),
        and are listed beside it; the parts of the entry it replaces live on only for the requests
        that found that one. Returns whether it was kept: an answer the store has no room to list or enter is
        not, and its parts are deleted."""
        index = self._store.entry_key(keep.key, self._tenant) + PARTS_SUFFIX
        held = {
            k.decode() if isinstance(k, bytes) else k for k in await self._redis.smembers(index)
        }
        pipe = self._redis.pipeline()
        stale = held.difference(landing.keys)
        for key in stale:
            pipe.expire(key, reading_s())
        pipe.delete(index)
        if landing.keys:
            pipe.sadd(index, *landing.keys)
            for key in [*landing.keys, index]:
                if keep.ttl == NEVER_EXPIRES:
                    pipe.persist(key)  # REQ-2031: lives until a table it reads changes
                else:
                    pipe.expire(key, keep.ttl + reading_s())
        listed = False
        async with room.claim(self._redis, sum(len(key) for key in landing.keys)) as fits:
            if fits:
                await pipe.execute()
                listed = True
        if not listed:
            await self.drop(landing.keys)
            return False
        entered = await self._store.set(
            keep.key,
            landing.outer(),
            keep.ttl,
            tenant_id=self._tenant,
            table_ids=set(keep.table_ids),
            reads=landing.reads,
        )
        if not entered:
            # Parts no entry names would never be read, nor invalidated.
            await self.drop([*landing.keys, index])
        return entered

    async def drop(self, keys: Sequence[str]) -> None:
        """Delete parts the cache does not keep."""
        if keys:
            await self._redis.delete(*keys)

    async def kept(self, key: str) -> KeptAnswer | None:
        """The answer the cache keeps at ``key``, or None on a MISS. An entry one of whose parts
        the store no longer holds whole is not the answer, and is a MISS."""
        from provisa.cache.middleware import check_cache

        cached = await check_cache(self._store, key, self._tenant)
        if cached is None:
            return None
        outer = json.loads(cached.data)
        segments = outer["segments"]
        for seg in segments:
            if seg[0] == _TEXT:
                seg[1] = seg[1].encode("utf-8")
        parts = [(seg[1], seg[2]) for seg in segments if seg[0] == _PART]
        if parts:
            pipe = self._redis.pipeline()
            for part_key, _ in parts:
                pipe.llen(part_key)
            lengths = await pipe.execute()
            if any(n != count for n, (_, count) in zip(lengths, parts, strict=True)):
                return None
        return KeptAnswer(self, segments, cached, outer["rows"], outer["names"])


# The places parts land in when the response cache is off, one per Redis URL (None: the
# embedded store), each built once for the process.
_UNCACHED_PLACES: dict[str | None, Any] = {}


def kept_store(state: Any) -> Any:
    """The response cache's own Redis store, or with caching off (``NoopCacheStore``) one on the
    Redis the app builds (``make_redis`` on the deployment's ``redis_url``, the embedded store
    without one)."""
    from provisa.cache.store import NoopCacheStore, RedisCacheStore

    store = state.response_cache_store
    if isinstance(store, NoopCacheStore):
        url = state.redis_url
        place = _UNCACHED_PLACES.get(url)
        if place is None:
            place = _UNCACHED_PLACES[url] = RedisCacheStore(url)
        store = place
    return store


async def answer_parts(state: Any, tenant_id: str | None, **sizes: int) -> PartsStore:
    """Where a GraphQL answer over HTTP lands its parts (:func:`kept_store`); with caching off
    nothing is kept there. The embedded store has no maxmemory: its parts are bounded by the
    process's memory alone (the desktop is single-tenant)."""
    return await PartsStore.open(kept_store(state), tenant_id, **sizes)


__all__ = [
    "answer_parts",
    "kept_store",
    "Unanswered",
    "HELD_ANSWER_BYTES",
    "IN_FLIGHT_TTL",
    "PARTS_SUFFIX",
    "PART_BATCH_BYTES",
    "PART_BATCH_ROWS",
    "READ_RANGE_ROWS",
    "Keep",
    "KeptAnswer",
    "Landing",
    "ListRoot",
    "PartLost",
    "PartsStore",
    "ValueRoot",
    "answer_keep",
]
