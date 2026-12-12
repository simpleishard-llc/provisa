# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0c7f4e-2b96-4a1d-9e38-c1f7a6b82d04
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""One refresh of a ``natural_language`` column's companion, at any size (REQ-427, REQ-2282).

The column's texts arrive a page at a time (:class:`Texts`). The hashes of a page's rows are
compared with the ones the store holds for them, and the rows that are new or changed fill
batches no larger than the model's service accepts. Several batches are asked for at a time, and
each is stored as its answer arrives: a refresh that stops has lost nothing it stored, and the
next one, finding those hashes held, goes on from there. In memory are one page, the batches in
flight and eight bytes for each row read.

* A service that asks for a slower rate (``EmbeddingBusy``) is given it: no batch is sent until
  the time it named, then the same texts are.
* A batch the service refuses (``EmbeddingRefused``) is halved until the texts it refuses are
  found; each is recorded with the reason and the rest are embedded. A service that refuses any
  text at all fails the refresh.
* A refresh told to stop (``halted``) asks for no further batch, stores those in flight and ends
  with :class:`RefreshHalted`.
* A text whose vector a companion holds already -- another row's, or a library section's in
  another domain -- is not sent: its vector is copied.
"""

# Requirements: REQ-427, REQ-428, REQ-2282

from __future__ import annotations

import asyncio
import hashlib
from array import array
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field

from provisa.vector import text_embedding as companions
from provisa.vector.providers import (
    BatchLimits,
    EmbeddingBusy,
    EmbeddingRefused,
    token_bound,
)
from provisa.vector.scheduled_refresh import RefreshMode, plan_refresh
from provisa.vector.text_embedding import Companion, Embedded, KeyedText, Store

Embed = Callable[[list[str]], Awaitable[list[list[float]]]]
Pages = AsyncIterator[list[KeyedText]]

#: The rows a batch holds at most: rows of one text share its vector, so a column of few distinct
#: texts would never fill a batch.
_ROWS_PER_BATCH = 5_000
#: The text a service that refused its first batch is asked for: one it refuses is no embedding
#: model's service.
_PROBE = "text"


class RefreshHalted(Exception):
    """A refresh stopped because it was told to; what it had stored stays."""


@dataclass(frozen=True)
class Texts:
    """A column's texts: how many there are, every one of them in pages, and, where the table has
    a recorded time, the same in pages from the newest."""

    count: Callable[[], Awaitable[int]]
    pages: Callable[[], Pages]
    newest: Callable[[], Pages] | None = None


@dataclass(frozen=True)
class Asking:
    """How a model is asked: its id and dimensions, the call that embeds one batch, what a batch
    may hold and how many run at a time."""

    model_id: str
    dimensions: int
    embed: Embed
    limits: BatchLimits
    at_once: int


@dataclass
class RefreshOutcome:
    """What one refresh of a companion did: the rows embedded (``added`` of them new to it),
    those whose text the service refused, those removed, and those left as they were."""

    mode: RefreshMode
    embedded: int = 0
    added: int = 0
    refused: int = 0
    removed: int = 0
    kept: int = 0
    reason: str = ""


@dataclass
class _Batch:
    """Rows to embed: each distinct text by its hash, and the rows of it."""

    texts: dict[str, str] = field(default_factory=dict)
    rows: list[KeyedText] = field(default_factory=list)
    held: list[str] = field(default_factory=list)  # of the rows, those with a vector to replace
    held_refused: list[str] = field(default_factory=list)  # and those recorded as refused
    tokens: int = 0

    def takes(self, row: KeyedText, limits: BatchLimits) -> bool:
        if not self.rows:
            return True
        if len(self.rows) >= _ROWS_PER_BATCH:
            return False
        if row.text_hash in self.texts:
            return True
        return len(self.texts) < limits.texts and (
            limits.tokens is None or self.tokens + token_bound(row.text) <= limits.tokens
        )

    def add(self, row: KeyedText, *, held: bool, held_refused: bool) -> None:
        if row.text_hash not in self.texts:
            self.texts[row.text_hash] = row.text
            self.tokens += token_bound(row.text)
        self.rows.append(row)
        if held:
            self.held.append(row.row_key)
        if held_refused:
            self.held_refused.append(row.row_key)


async def _wait(seconds: float) -> None:
    await asyncio.sleep(seconds)


class _Service:
    """The model's service, asked for one batch at a time by each of several batches."""

    def __init__(self, asking: Asking) -> None:
        self._asking = asking
        self._resume_at = 0.0
        self._answered = False

    async def vectors(self, texts: dict[str, str]) -> tuple[dict[str, list[float]], dict[str, str]]:
        """The vector of each of ``texts`` (by hash), and why each one refused was."""
        hashes = list(texts)
        try:
            made = await self._send([texts[h] for h in hashes])
        except EmbeddingRefused as refusal:
            if not self._answered:
                try:
                    await self._send([_PROBE])
                except EmbeddingRefused:
                    raise refusal from None
            if len(hashes) == 1:
                return {}, {hashes[0]: str(refusal)}
            middle = len(hashes) // 2
            vectors: dict[str, list[float]] = {}
            refused: dict[str, str] = {}
            for half in (hashes[:middle], hashes[middle:]):
                more, less = await self.vectors({h: texts[h] for h in half})
                vectors |= more
                refused |= less
            return vectors, refused
        return dict(zip(hashes, made, strict=True)), {}

    async def _send(self, texts: list[str]) -> list[list[float]]:
        """The vectors of ``texts``, asked for again for as long as the service says to wait."""
        loop = asyncio.get_running_loop()
        while True:
            while (left := self._resume_at - loop.time()) > 0:
                await _wait(left)
            try:
                made = await self._asking.embed(texts)
            except EmbeddingBusy as busy:
                self._resume_at = max(self._resume_at, loop.time() + busy.retry_after)
                continue
            self._answered = True
            return self._checked(texts, made)

    def _checked(self, texts: list[str], made: list[list[float]]) -> list[list[float]]:
        model_id, dimensions = self._asking.model_id, self._asking.dimensions
        if len(made) != len(texts):
            raise ValueError(f"model {model_id!r} gave {len(made)} vectors for {len(texts)} texts")
        for vector in made:
            if len(vector) != dimensions:
                raise ValueError(
                    f"model {model_id!r} gave a vector of {len(vector)} dimensions; it is "
                    f"registered with {dimensions}"
                )
        return made


class _Refresh:
    """The refresh of one companion under way: the batch being filled and those in flight."""

    def __init__(
        self,
        store: Store,
        companion: Companion,
        asking: Asking,
        *,
        now: Callable[[], str],
        shared: Sequence[Companion],
        halted: Callable[[], Awaitable[bool]] | None,
    ) -> None:
        self._store = store
        self._companion = companion
        self._asking = asking
        self._now = now
        self._halted = halted
        self._holders = (companion, *shared)
        self._service = _Service(asking)
        self._filling = _Batch()
        self._slots = asyncio.Semaphore(asking.at_once)
        self._running: set[asyncio.Task[None]] = set()
        self._writing = asyncio.Lock()
        self._failure: Exception | None = None
        self.embedded = 0
        self.added = 0
        self.refused = 0

    async def page(self, rows: list[KeyedText]) -> int:
        """Embed what is new or changed of ``rows``; how many of them are new."""
        current = {r.row_key: r for r in rows}
        if not current:
            return 0
        keys = list(current)
        held = await companions.embedded_hashes(self._store, self._companion, keys)
        refused = await companions.refused_hashes(self._store, self._companion, keys)
        new = 0
        for key, row in current.items():
            if row.text_hash in (held.get(key), refused.get(key)):
                continue
            new += key not in held and key not in refused
            if not self._filling.takes(row, self._asking.limits):
                await self._dispatch()
            self._filling.add(row, held=key in held, held_refused=key in refused)
        return new

    async def settle(self) -> None:
        """Embed the batch being filled and wait for every one in flight to be stored."""
        if self._filling.rows:
            await self._dispatch()
        if self._running:
            await asyncio.wait(self._running)
        if self._failure is not None:
            raise self._failure

    async def stop(self) -> None:
        """Give up the batches in flight."""
        for task in self._running:
            task.cancel()
        await asyncio.gather(*self._running, return_exceptions=True)

    async def _dispatch(self) -> None:
        batch, self._filling = self._filling, _Batch()
        await self._slots.acquire()
        if self._failure is None and self._halted is not None and await self._halted():
            self._failure = RefreshHalted()
        if self._failure is not None:
            # What is in flight was paid for: it is stored before the refresh fails.
            if self._running:
                await asyncio.wait(self._running)
            raise self._failure
        task = asyncio.create_task(self._embed(batch))
        self._running.add(task)
        task.add_done_callback(self._running.discard)

    async def _embed(self, batch: _Batch) -> None:
        try:
            await self._store_batch(batch)
        except Exception as exc:
            self._failure = self._failure or exc  # raised by the next dispatch, or by settle
        finally:
            self._slots.release()

    async def _store_batch(self, batch: _Batch) -> None:
        vectors: dict[str, list[float]] = {}
        unmade = dict(batch.texts)
        for holder in self._holders:
            if not unmade:
                break
            found = await companions.vectors_by_hash(
                self._store, holder, self._asking.model_id, list(unmade)
            )
            vectors |= found
            unmade = {h: t for h, t in unmade.items() if h not in found}
        refused: dict[str, str] = {}
        if unmade:
            made, refused = await self._service.vectors(unmade)
            vectors |= made
        answer = Embedded(
            made=[
                (r.row_key, r.text_hash, vectors[r.text_hash])
                for r in batch.rows
                if r.text_hash not in refused
            ],
            refused=[
                (r.row_key, r.text_hash, refused[r.text_hash])
                for r in batch.rows
                if r.text_hash in refused
            ],
        )
        async with self._writing:
            await companions.write(
                self._store,
                self._companion,
                self._asking.model_id,
                answer,
                held=batch.held,
                held_refused=batch.held_refused,
                now=self._now(),
            )
        self.embedded += len(answer.made)
        replaced = {*batch.held, *batch.held_refused}
        self.added += sum(1 for key, _, _ in answer.made if key not in replaced)
        self.refused += len(answer.refused)


def _digest(row_key: str) -> int:
    return int.from_bytes(hashlib.blake2b(row_key.encode(), digest_size=8).digest())


async def _remove_gone(store: Store, companion: Companion, model_id: str, seen: array[int]) -> int:
    """Remove the rows whose key is not of ``seen`` (:func:`_digest` of each key read); how many.
    The keys are read back only where the companion holds more rows than were read."""
    read = set(seen)
    if sum(await companions.counts(store, companion, model_id)) <= len(read):
        return 0
    made, refused = await companions.row_keys(store, companion)
    gone = [k for k in made if _digest(k) not in read]
    gone_refused = [k for k in refused if _digest(k) not in read]
    await companions.remove(store, companion, held=gone, held_refused=gone_refused)
    return len(gone) + len(gone_refused)


async def refresh(  # REQ-427, REQ-428, REQ-2282
    store: Store,
    companion: Companion,
    texts: Texts,
    asking: Asking,
    *,
    now: Callable[[], str],
    shared: Sequence[Companion] = (),
    halted: Callable[[], Awaitable[bool]] | None = None,
) -> RefreshOutcome:
    """Bring ``companion`` up to ``texts``: embed the rows whose text hash changed or that are
    new, remove the rows gone, and rebuild every row another model made. ``shared`` are the
    companions that may hold the same texts' vectors. ``halted`` is asked before each batch: once
    it answers True the refresh ends with :class:`RefreshHalted`."""
    model_id = asking.model_id
    others = await companions.models_of(store, companion) - {model_id}
    plan = plan_refresh(
        [], model_id, asking.dimensions, old_model_id=min(others) if others else None
    )
    if plan.mode == RefreshMode.FULL:
        await companions.drop_other_models(store, companion, model_id)
    started_at = now()
    count = await texts.count()
    await companions.record_progress(
        store, companion, count, model_id, started_at=started_at, finished_at=None
    )
    under_way = _Refresh(store, companion, asking, now=now, shared=shared, halted=halted)
    seen = array("Q")
    try:
        missing = count - sum(await companions.counts(store, companion, model_id))
        if texts.newest is not None and missing > 0:
            # The rows not embedded yet, from the newest. Every row is read below, so this stops
            # once as many are found as the companion lacks.
            async for page in texts.newest():
                missing -= await under_way.page(page)
                if missing <= 0:
                    break
            await under_way.settle()
        async for page in texts.pages():
            seen.extend(_digest(r.row_key) for r in page)
            await under_way.page(page)
        await under_way.settle()
    finally:
        await under_way.stop()
    removed = await _remove_gone(store, companion, model_id, seen)
    await companions.record_progress(
        store, companion, len(seen), model_id, started_at=started_at, finished_at=now()
    )
    return RefreshOutcome(
        mode=plan.mode,
        embedded=under_way.embedded,
        added=under_way.added,
        refused=under_way.refused,
        removed=removed,
        kept=len(seen) - under_way.embedded - under_way.refused,
        reason=plan.reason,
    )
