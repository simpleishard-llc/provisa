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

What is read (:func:`refresh`). Every text is read once, when the column is first embedded, when
its model changes and on a full check. After that a refresh reads only the rows that are new or
changed: those past the greatest change time read, those the table's change events named, and,
where it has neither, the rows whose keys the companion lacks, found by comparing keys. An
edit in such a table is not seen until a full check. A row marked deleted, or whose text was
emptied, loses its embedding here; one deleted at the source loses it in :func:`clean_up`, a job of
its own.

How it is embedded. The texts arrive a page at a time (:class:`Texts`). The hashes of a page's rows
are compared with the ones the store holds for them, and the rows that are new or changed fill
batches no larger than the model's service accepts. Several batches are asked for at a time, and
each is stored as its answer arrives: a refresh that stops has lost nothing it stored, and the
next one, finding those hashes held, goes on from there. In memory are one page, the batches in
flight and, where keys are compared, the keys held.

* A service that asks for a slower rate (``EmbeddingBusy``) is given it: no batch is sent until
  the time it named, then the same texts are.
* A text is sent as its chunks (REQ-427, :mod:`provisa.vector.chunks`), which are what a batch's
  limits count, and is stored with every one of them or not at all. One of more chunks than a
  batch holds is a batch of its own, sent in several requests.
* A batch the service refuses (``EmbeddingRefused``) is halved until the chunks it refuses are
  found; each text with one is recorded with the reason and the rest are embedded. A service that
  refuses any text at all fails the refresh.
* A refresh told to stop (``halted``) asks for no further batch, stores those in flight and ends
  with :class:`RefreshHalted`. It is asked before each batch and between reads, so one that finds
  nothing to embed is asked too; a cleanup is asked between its reads and removals.
* A text whose vector a companion holds already -- another row's, or a library section's in
  another domain -- is not sent: its vector is copied.
"""

# Requirements: REQ-427, REQ-428, REQ-2282

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Protocol

from provisa.federation.key_compare import (
    Key,
    KeyReader,
    ListedKeys,
    SourceAnsweredNoRows,
    added_keys,
    remove_gone,
)
from provisa.vector import text_embedding as companions
from provisa.vector.chunks import Span, chunks
from provisa.vector.providers import (
    BatchLimits,
    EmbeddingBusy,
    EmbeddingRefused,
    batches,
    token_bound,
)
from provisa.vector.scheduled_refresh import RefreshMode, plan_refresh
from provisa.vector.text_embedding import Chunk, Companion, Embedded, Following, KeyedText, Store

Embed = Callable[[list[str]], Awaitable[list[list[float]]]]
Pages = AsyncIterator[list[KeyedText]]

#: The rows a batch holds at most: rows of one text share its vector, so a column of few distinct
#: texts would never fill a batch.
_ROWS_PER_BATCH = 5_000
#: The text a service that refused its first batch is asked for: one it refuses is no embedding
#: model's service.
_PROBE = "text"
#: Rows asked for by key in one statement.
_NAMED_ROWS = 1_000


class RefreshHalted(Exception):
    """A refresh or a cleanup stopped because it was told to; what it had done stays."""


#: Asked whether the work may go on; raises :class:`RefreshHalted` where it may not.
GoOn = Callable[[], Awaitable[None]]


@dataclass(frozen=True)
class RowRef:
    """One row by its key alone: its row key, the key columns' values to ask for it by, and, where
    the table stores one, the fingerprint of its text."""

    row_key: str
    values: Key
    text_hash: str | None = None


@dataclass(frozen=True)
class ChangedRows:
    """A page of the rows changed since a time: those with a text, the keys of those with none or
    marked deleted, and the greatest change time of the page."""

    texts: list[KeyedText]
    gone: list[str]
    read_to: str


class Texts(Protocol):
    """A column's texts as its table is read. A row with no text, or marked deleted, is none."""

    #: How its edits are followed (``text_embedding.BY_TIME`` and the rest), and the column its
    #: change time is in, or was before it was retyped.
    edits: str
    change_time: str | None
    #: Whether :meth:`newest` can order them.
    newest_first: bool
    #: The table and column, as an error names them.
    what: str
    #: The key's columns with their types, and one row key's values as the source's keys compare.
    key_columns: list[tuple[str, str]]

    def key_of(self, row_key: str) -> Key: ...
    def ref_of(self, key: Key) -> RowRef:
        """The row of one of the source's keys (:meth:`source_keys`)."""
        ...

    async def count(self) -> int: ...
    def pages(self) -> Pages: ...
    def newest(self) -> Pages: ...
    async def latest(self) -> str | None:
        """The greatest change time of the table now; None where no row has one."""
        ...

    def since(self, read_to: str | None) -> AsyncIterator[ChangedRows]:
        """The rows past change time ``read_to`` (None: every row that has one), oldest first."""
        ...

    def keys(self) -> AsyncIterator[list[RowRef]]:
        """Every row by its key alone, in pages, with the fingerprint of its text if it has one."""
        ...

    async def named(self, rows: Sequence[RowRef]) -> list[KeyedText]: ...
    def ref(self, row_key: str) -> RowRef: ...
    async def source_keys(self, go_on: GoOn) -> KeyReader:
        """The table's side of a key comparison; ``go_on`` is asked between its pages."""
        ...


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
    those whose text the service refused, those removed because the row is marked deleted or its
    text was emptied, and the texts left as they were."""

    mode: RefreshMode
    embedded: int = 0
    added: int = 0
    refused: int = 0
    removed: int = 0
    kept: int = 0
    reason: str = ""


@dataclass(frozen=True)
class _Cut:
    """A text, its hash and where it is cut (REQ-427)."""

    text: str
    text_hash: str
    spans: list[Span]

    @property
    def chunks(self) -> list[str]:
        return [self.text[s.start : s.stop] for s in self.spans]


@dataclass
class _Batch:
    """Rows to embed: each distinct text as it is cut, and the rows of them. ``chunks`` and
    ``tokens`` are how many its texts hold. Two texts of one hash are two: a library section's
    leaves its whitespace out, and where a chunk is does not."""

    texts: dict[str, _Cut] = field(default_factory=dict)
    rows: list[KeyedText] = field(default_factory=list)
    held: list[str] = field(default_factory=list)  # of the rows, those with a vector to replace
    held_refused: list[str] = field(default_factory=list)  # and those recorded as refused
    chunks: int = 0
    tokens: int = 0

    def takes(self, row: KeyedText, cut: _Cut, limits: BatchLimits) -> bool:
        if not self.rows:
            return True
        if len(self.rows) >= _ROWS_PER_BATCH:
            return False
        if row.text in self.texts:
            return True
        return self.chunks + len(cut.spans) <= limits.texts and (
            limits.tokens is None or self.tokens + _tokens(cut) <= limits.tokens
        )

    def add(self, row: KeyedText, cut: _Cut, *, held: bool, held_refused: bool) -> None:
        if row.text not in self.texts:
            self.texts[row.text] = cut
            self.chunks += len(cut.spans)
            self.tokens += _tokens(cut)
        self.rows.append(row)
        if held:
            self.held.append(row.row_key)
        if held_refused:
            self.held_refused.append(row.row_key)


def _tokens(cut: _Cut) -> int:
    return sum(token_bound(chunk) for chunk in cut.chunks)


async def _wait(seconds: float) -> None:
    await asyncio.sleep(seconds)


class _Service:
    """The model's service, asked for one batch at a time by each of several batches."""

    def __init__(self, asking: Asking) -> None:
        self._asking = asking
        self._resume_at = 0.0
        self._answered = False

    async def vectors(self, texts: list[str]) -> tuple[dict[str, list[float]], dict[str, str]]:
        """The vector of each of ``texts``, each given once, and why each one refused was, by the
        text; asked for in requests no larger than the service accepts."""
        vectors: dict[str, list[float]] = {}
        refused: dict[str, str] = {}
        for request in batches(texts, self._asking.limits):
            more, less = await self._answered_of(request)
            vectors |= more
            refused |= less
        return vectors, refused

    async def _answered_of(self, texts: list[str]) -> tuple[dict[str, list[float]], dict[str, str]]:
        try:
            made = await self._send(texts)
        except EmbeddingRefused as refusal:
            if not self._answered:
                try:
                    await self._send([_PROBE])
                except EmbeddingRefused:
                    raise refusal from None
            if len(texts) == 1:
                return {}, {texts[0]: str(refusal)}
            middle = len(texts) // 2
            vectors: dict[str, list[float]] = {}
            refused: dict[str, str] = {}
            for half in (texts[:middle], texts[middle:]):
                more, less = await self._answered_of(half)
                vectors |= more
                refused |= less
            return vectors, refused
        return dict(zip(texts, made, strict=True)), {}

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
        #: The keys of the batch being filled and of those in flight.
        self._unstored: set[str] = set()
        self.embedded = 0
        self.added = 0
        self.refused = 0
        self.removed = 0

    async def go_on(self) -> None:
        """Raise what ended the refresh, or :class:`RefreshHalted` where it is told to stop."""
        if self._failure is None and self._halted is not None and await self._halted():
            self._failure = RefreshHalted()
        if self._failure is not None:
            # What is in flight was paid for: it is stored before the refresh fails.
            if self._running:
                await asyncio.wait(self._running)
            raise self._failure

    async def page(self, rows: list[KeyedText]) -> int:
        """Embed what is new or changed of ``rows``; how many of them are new."""
        await self.go_on()
        current = {r.row_key: r for r in rows}
        if not current:
            return 0
        keys = list(current)
        if not self._unstored.isdisjoint(keys):
            await self.settle()  # a row read twice is stored once before it is compared again
        held = await companions.embedded_hashes(self._store, self._companion, keys)
        refused = await companions.refused_hashes(self._store, self._companion, keys)
        new = 0
        for key, row in current.items():
            if row.text_hash in (held.get(key), refused.get(key)):
                continue
            new += key not in held and key not in refused
            cut = self._filling.texts.get(row.text)
            if cut is None:
                cut = _Cut(row.text, row.text_hash, chunks(row.text))
            if not self._filling.takes(row, cut, self._asking.limits):
                await self._dispatch()
            self._filling.add(row, cut, held=key in held, held_refused=key in refused)
            self._unstored.add(key)
        return new

    async def drop(self, keys: list[str]) -> None:
        """Remove the rows ``keys``: each is marked deleted, gone, or has no text any more."""
        if not self._unstored.isdisjoint(keys):
            await self.settle()
        for i in range(0, len(keys), _NAMED_ROWS):
            await self.go_on()
            part = keys[i : i + _NAMED_ROWS]
            held = list(await companions.embedded_hashes(self._store, self._companion, part))
            refused = list(await companions.refused_hashes(self._store, self._companion, part))
            await companions.remove(self._store, self._companion, held=held, held_refused=refused)
            self.removed += len(held) + len(refused)

    async def named(self, texts: Texts, rows: Sequence[RowRef]) -> None:
        """Read ``rows`` by key: embed the new and changed, and drop those that are no text."""
        for i in range(0, len(rows), _NAMED_ROWS):
            part = rows[i : i + _NAMED_ROWS]
            found = await texts.named(part)
            there = {r.row_key for r in found}
            await self.page(found)
            await self.drop([r.row_key for r in part if r.row_key not in there])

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
        await self.go_on()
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
        made: dict[str, list[Chunk]] = {}
        unmade = dict(batch.texts)
        for holder in self._holders:
            if not unmade:
                break
            found = await companions.vectors_by_hash(
                self._store,
                holder,
                self._asking.model_id,
                list(dict.fromkeys(cut.text_hash for cut in unmade.values())),
            )
            for text, cut in list(unmade.items()):
                held = found.get(cut.text_hash, {})
                if all(s in held for s in cut.spans):
                    made[text] = [Chunk(s.start, s.stop, held[s]) for s in cut.spans]
                    del unmade[text]
        refused: dict[str, str] = {}
        if unmade:
            sent = list(dict.fromkeys(c for cut in unmade.values() for c in cut.chunks))
            vectors, unsent = await self._service.vectors(sent)
            for text, cut in unmade.items():
                reason = next((unsent[c] for c in cut.chunks if c in unsent), None)
                if reason is not None:
                    refused[text] = reason
                    continue
                made[text] = [
                    Chunk(s.start, s.stop, vectors[c])
                    for s, c in zip(cut.spans, cut.chunks, strict=True)
                ]
        answer = Embedded(
            made=[
                (r.row_key, r.text_hash, made[r.text]) for r in batch.rows if r.text not in refused
            ],
            refused=[
                (r.row_key, r.text_hash, refused[r.text]) for r in batch.rows if r.text in refused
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
        self._unstored.difference_update(r.row_key for r in batch.rows)
        self.embedded += len(answer.made)
        replaced = {*batch.held, *batch.held_refused}
        self.added += sum(1 for key, _, _ in answer.made if key not in replaced)
        self.refused += len(answer.refused)


async def _read_whole(texts: Texts, under_way: _Refresh, missing: int) -> int:
    """Read every text; how many there were. ``missing``: how many the companion lacks."""
    if texts.newest_first and missing > 0:
        # The rows not embedded yet, from the newest. Every row is read below, so this stops once
        # as many are found as the companion lacks.
        async for page in texts.newest():
            missing -= await under_way.page(page)
            if missing <= 0:
                break
        await under_way.settle()
    read = 0
    async for page in texts.pages():
        read += len(page)
        await under_way.page(page)
    return read


class _Asked:
    """One side of a key comparison, ``go_on`` asked before each of its reads."""

    def __init__(self, reader: KeyReader, go_on: GoOn) -> None:
        self._reader = reader
        self._go_on = go_on

    async def count(self) -> int:
        await self._go_on()
        return await self._reader.count()

    async def bounds(self, every: int) -> list[Key]:
        await self._go_on()
        return await self._reader.bounds(every)

    async def range_counts(self, bounds: Sequence[Key]) -> dict[int, int]:
        await self._go_on()
        return await self._reader.range_counts(bounds)

    async def keys(self, bounds: Sequence[Key], ranges: Sequence[int]) -> set[Key]:
        await self._go_on()
        return await self._reader.keys(bounds, ranges)

    async def holds(self, keys: Sequence[Key]) -> set[Key]:
        await self._go_on()
        return await self._reader.holds(keys)


class _HeldKeys:
    """The rows a companion holds, embedded or refused, as one side of a key comparison."""

    def __init__(self, store: Store, companion: Companion, texts: Texts, go_on: GoOn) -> None:
        #: Each listed key's row key.
        self.row_key_of: dict[Key, str] = {}

        async def counted() -> int:
            return await companions.row_count(store, companion)

        async def listed() -> list[Key]:
            async for page in companions.row_keys(store, companion):
                await go_on()
                self.row_key_of.update((texts.key_of(k), k) for k in page)
            return list(self.row_key_of)

        self.reader = _Asked(ListedKeys(texts.key_columns, counted, listed), go_on)


async def _read_missing(
    store: Store, companion: Companion, texts: Texts, under_way: _Refresh, count: int
) -> None:
    """Read the rows whose key the companion lacks, found by comparing the keys
    (:func:`provisa.federation.key_compare.added_keys`)."""
    held = _HeldKeys(store, companion, texts, under_way.go_on)
    source = _Asked(await texts.source_keys(under_way.go_on), under_way.go_on)
    async for keys in added_keys(source, held.reader, there=count):
        await under_way.named(texts, [texts.ref_of(k) for k in keys])


async def _read_by_fingerprint(
    store: Store, companion: Companion, texts: Texts, under_way: _Refresh
) -> None:
    """Read the rows the companion lacks or holds under another fingerprint."""
    async for rows in texts.keys():
        keys = [r.row_key for r in rows]
        hashes: dict[str, str] = {}
        refused: dict[str, str] = {}
        for i in range(0, len(keys), _NAMED_ROWS):
            await under_way.go_on()
            part = keys[i : i + _NAMED_ROWS]
            hashes |= await companions.embedded_hashes(store, companion, part)
            refused |= await companions.refused_hashes(store, companion, part)
        await under_way.named(
            texts,
            [r for r in rows if r.text_hash not in (hashes.get(r.row_key), refused.get(r.row_key))],
        )


async def refresh(  # REQ-427, REQ-428, REQ-2282
    store: Store,
    companion: Companion,
    texts: Texts,
    asking: Asking,
    *,
    now: Callable[[], str],
    shared: Sequence[Companion] = (),
    full: bool = False,
    halted: Callable[[], Awaitable[bool]] | None = None,
) -> RefreshOutcome:
    """Bring ``companion`` up to ``texts``: read and embed the rows that are new or changed since
    the last refresh, or every row where none ended yet, where another model made the rows held,
    where edits are followed in another way than before, and on a ``full`` check. ``shared`` are
    the companions that may hold the same texts' vectors. ``halted`` is asked before each batch
    and between reads: once it answers True the refresh ends with :class:`RefreshHalted`."""
    model_id = asking.model_id
    others = await companions.models_of(store, companion) - {model_id}
    plan = plan_refresh(
        [], model_id, asking.dimensions, old_model_id=min(others) if others else None
    )
    name = (companion.domain_id, companion.table_name, companion.column_name)
    before = (await companions.following(store)).get(name)
    if plan.mode == RefreshMode.FULL:
        # Forgotten first: a rebuild that stops is gone on with, every text still to be read.
        await companions.forget_following(store, companion)
        await companions.drop_other_models(store, companion, model_id)
    newly_followed = (
        before is not None
        and texts.edits not in companions.UNFOLLOWED
        and (before.edits, before.change_time) != (texts.edits, texts.change_time)
    )
    whole = full or before is None or plan.mode == RefreshMode.FULL or newly_followed
    started_at = now()
    noted = await companions.changed_keys(store, companion)
    by_time = texts.edits == companions.BY_TIME
    # Taken before a text is read: what changes while they are is past it.
    read_to = None if before is None else before.read_to
    if whole:
        read_to = await texts.latest() if by_time else None
    count = await texts.count()
    await companions.record_progress(
        store, companion, count, model_id, started_at=started_at, finished_at=None
    )
    under_way = _Refresh(store, companion, asking, now=now, shared=shared, halted=halted)

    async def missing() -> int:
        return count - sum(await companions.counts(store, companion, model_id))

    try:
        if whole:
            count = await _read_whole(texts, under_way, await missing())
        elif by_time:
            async for page in texts.since(read_to):
                await under_way.page(page.texts)
                await under_way.drop(page.gone)
                read_to = page.read_to
        if noted:
            keys = dict.fromkeys(k for batch in noted.values() for k in batch)
            await under_way.named(texts, [texts.ref(k) for k in keys])
        await under_way.settle()
        by_key = texts.edits not in (companions.BY_TIME, companions.BY_EVENTS)
        if not whole and texts.edits == companions.BY_FINGERPRINT:
            await _read_by_fingerprint(store, companion, texts, under_way)
            await under_way.settle()
        elif not whole and (by_key or await missing() > 0):
            # A row added with a change time already passed, or that no event named, shows as a
            # text more than the companion holds.
            await _read_missing(store, companion, texts, under_way, count)
            await under_way.settle()
    finally:
        await under_way.stop()
    followed = Following(
        edits=texts.edits, change_time=texts.change_time, read_to=read_to, checked_at=started_at
    )
    if before is not None:
        followed = replace(
            followed,
            checked_at=started_at if whole else before.checked_at,
            cleaned_at=before.cleaned_at,
            cleaned=before.cleaned,
            not_cleaned=before.not_cleaned,
        )
    if followed != before:
        await companions.record_following(store, companion, followed)
    await companions.clear_changed(store, companion, list(noted))
    await companions.record_progress(
        store, companion, count, model_id, started_at=started_at, finished_at=now()
    )
    return RefreshOutcome(
        mode=plan.mode,
        embedded=under_way.embedded,
        added=under_way.added,
        refused=under_way.refused,
        removed=under_way.removed,
        kept=max(0, count - under_way.embedded - under_way.refused),
        reason=plan.reason,
    )


class SourceHasNoTexts(RuntimeError):
    """A table answers no text at all where its column has embeddings: an outage is never read as
    every row deleted, so they are kept (REQ-2282)."""

    def __init__(self, what: str, held: int) -> None:
        super().__init__(
            f"{what}: the table answers no text and {held} are embedded: none was removed"
        )


async def clean_up(  # REQ-2282
    store: Store,
    companion: Companion,
    texts: Texts,
    *,
    now: Callable[[], str],
    halted: Callable[[], Awaitable[bool]] | None = None,
) -> int:
    """Remove from ``companion`` the rows its table no longer has, by comparing every key, no text
    read (:mod:`provisa.federation.key_compare`); how many. A key the companion lacks is noted for
    the next refresh. A table that cannot be read, or answers no
    text at all, removes nothing: that is recorded and raised. A column whose texts were never
    all read has nothing to clean yet. ``halted`` is asked between reads and removals: once it
    answers True the cleanup ends with :class:`RefreshHalted`, to be done again."""
    name = (companion.domain_id, companion.table_name, companion.column_name)
    before = (await companions.following(store)).get(name)
    if before is None:
        return 0

    async def go_on() -> None:
        if halted is not None and await halted():
            raise RefreshHalted

    held = _HeldKeys(store, companion, texts, go_on)

    async def remove(gone: list[Key]) -> None:
        keys = [held.row_key_of[k] for k in gone]
        for i in range(0, len(keys), _NAMED_ROWS):
            await go_on()
            part = keys[i : i + _NAMED_ROWS]
            await companions.remove(store, companion, held=part, held_refused=part)

    async def add(new: list[Key]) -> None:
        # The next refresh reads them: a row added beside a deleted one leaves the counts a
        # refresh compares as they were.
        keys = [texts.ref_of(k).row_key for k in new]
        batch = new_batch()
        for i in range(0, len(keys), _NAMED_ROWS):
            await go_on()
            await companions.note_changed(store, companion, keys[i : i + _NAMED_ROWS], noted=batch)

    try:
        source = _Asked(await texts.source_keys(go_on), go_on)
        removed = await remove_gone(source, held.reader, remove, what=texts.what, add=add)
        await companions.remove_unfinished(store, companion)
    except SourceAnsweredNoRows:
        said = SourceHasNoTexts(texts.what, await held.reader.count())
        await companions.record_following(store, companion, replace(before, not_cleaned=str(said)))
        raise said from None
    except RefreshHalted:
        raise
    except Exception as exc:
        said_of = f"{texts.what}: none was removed: {str(exc) or type(exc).__name__}"
        await companions.record_following(store, companion, replace(before, not_cleaned=said_of))
        raise
    await companions.record_following(
        store, companion, replace(before, cleaned_at=now(), cleaned=removed, not_cleaned=None)
    )
    return removed


def new_batch() -> str:
    """A name for one batch of keys noted by change events."""
    return uuid.uuid4().hex
