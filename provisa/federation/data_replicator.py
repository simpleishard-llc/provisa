# Copyright (c) 2026 Kenneth Stott
# Canary: bd260450-4eeb-4c52-9234-1cdd47df85cd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The data replicator: how a whole-table copy of a source table is made (REQ-1915).

Every whole-table copy of a source table into an engine's store is produced by this one
component. It is given what the three parties declare they can do:

- the SOURCE: be read by the engine in place, yield Arrow record batches, be read through a
  cursor, or return one document;
- the TARGET store: take a statement-level copy run by the engine, take a stream of batches
  through one held COPY, or take a batch through its bulk write; and swap a finished table in
  atomically;
- the ENGINE: reach this source, and run a statement-level copy;

and it answers with the method for that combination. The answer is a pure function of the
declarations (:func:`choose_method`), so the whole table of combinations is checked without
running a source, a store or an engine, and the same table says how a replica of a given source
on a given engine is built. A combination no method serves is refused, naming what is missing.

The engine performs the copy wherever it can reach the source: the copy is then a statement on
the engine and no row passes through a Provisa process. Otherwise Provisa extracts the source as
a stream of bounded Arrow record batches into the store's own bulk write. Either way the copy
fills a fresh table and swaps it in when complete, so a reader never sees an empty or
half-filled replica and a copy that dies leaves the previous replica intact.

What scales with what: for a streamed copy the rows pass through the node that runs the build,
so more building nodes are more capacity; for an engine statement the node only submits and
follows the statement, and the capacity is the engine's.

Row-level replication does not use this component: a table replicated row by row is filled by
the requests that ask for its rows.
"""

# Requirements: REQ-1915

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    import pyarrow as pa


class SourceRead(str, Enum):
    """A way a source table's rows can be read."""

    ENGINE_REACHABLE = "engine_reachable"  # the engine reads the table in place
    ARROW_STREAM = "arrow_stream"  # the driver yields Arrow record batches
    CURSOR = "cursor"  # the driver yields bounded batches of rows from a cursor
    SINGLE_DOCUMENT = "single_document"  # the source answers with one document, held whole
    # one document, written to a file on this node as it arrives and parsed from it in batches
    SINGLE_DOCUMENT_SPOOLED = "single_document_spooled"


class TargetWrite(str, Enum):
    """A way a store takes a replica's rows."""

    STATEMENT_COPY = "statement_copy"  # the engine writes the table from its own SELECT
    COPY_STREAM = "copy_stream"  # one COPY held open for the build, written batch by batch
    BULK_BATCH = "bulk_batch"  # the store's bulk write, called once per batch


class TargetLoad(str, Enum):
    """How a store's write face takes a streamed build's rows: the one name the admin store
    page and the documentation state for a store."""

    BULK_STREAM = (
        "bulk_stream"  # the store's bulk path: COPY, Arrow ingest, direct path, staged files
    )
    ROW_COPY = "row_copy"  # rows bound as statement parameters; workable within limits, not for very large tables


class EngineRun(str, Enum):
    """A way an engine runs a copy itself."""

    STATEMENT = "statement"  # a statement the building process submits and waits on


class Method(str, Enum):
    """How one replica is built."""

    ENGINE_STATEMENT = "engine_statement"  # the engine copies; no row passes through Provisa
    STREAM_BATCHES = "stream_batches"  # Provisa streams bounded batches into the store
    # The store loads the origin itself (a SingleStore PIPELINE, REQ-990); chosen by the write
    # face (REQ-848 PIPELINE_LAND), not by choose_method.
    STORE_PIPELINE = "store_pipeline"


_STREAMED_READS = frozenset(
    {
        SourceRead.ARROW_STREAM,
        SourceRead.CURSOR,
        SourceRead.SINGLE_DOCUMENT,
        SourceRead.SINGLE_DOCUMENT_SPOOLED,
    }
)
#: Reads the admin page and the documentation mark as not optimal: the source has no cursor
#: and produces its whole answer for every build, in memory or in a file on the node.
NOT_OPTIMAL_READS = frozenset({SourceRead.SINGLE_DOCUMENT, SourceRead.SINGLE_DOCUMENT_SPOOLED})
_STREAMED_WRITES = frozenset({TargetWrite.COPY_STREAM, TargetWrite.BULK_BATCH})


@dataclass(frozen=True)
class SourceCaps:
    """What a source declares: the ways its tables can be read."""

    reads: frozenset[SourceRead]


@dataclass(frozen=True)
class TargetCaps:
    """What a store declares: the ways it takes rows, whether a finished build can replace the
    current replica in a single atomic step, and how its write face loads a streamed build."""

    writes: frozenset[TargetWrite]
    atomic_swap: bool
    load: TargetLoad


@dataclass(frozen=True)
class EngineCaps:
    """What an engine declares for one source: whether it reaches it, and how it runs a copy."""

    reaches_source: bool
    runs: frozenset[EngineRun]


class NoReplicationMethod(Exception):
    """No method builds a replica for this combination of source, store and engine."""

    def __init__(self, missing: list[str]) -> None:
        self.missing = missing
        super().__init__("no replication method for this combination: " + "; ".join(missing))


def choose_method(source: SourceCaps, target: TargetCaps, engine: EngineCaps) -> Method:
    """The method that builds a replica from ``source`` into ``target`` on ``engine``.

    Pure: it reads only the three declarations. In order of preference:

    1. :attr:`Method.ENGINE_STATEMENT` when the source is read by the engine in place, the
       engine reaches it and runs statements, and the store takes a statement-level copy.
    2. :attr:`Method.STREAM_BATCHES` when the source can be read as a stream (Arrow batches, a
       cursor, or one document) and the store takes batches.

    Every method ends by swapping the finished table in, so a store that cannot do that
    atomically serves no method. Raises :class:`NoReplicationMethod` naming everything the
    combination lacks."""
    engine_copies = (
        SourceRead.ENGINE_REACHABLE in source.reads
        and engine.reaches_source
        and EngineRun.STATEMENT in engine.runs
        and TargetWrite.STATEMENT_COPY in target.writes
    )
    streams = bool(source.reads & _STREAMED_READS) and bool(target.writes & _STREAMED_WRITES)
    if target.atomic_swap:
        if engine_copies:
            return Method.ENGINE_STATEMENT
        if streams:
            return Method.STREAM_BATCHES

    missing: list[str] = []
    if not target.atomic_swap:
        missing.append("the store cannot swap a finished table in atomically")
    if not engine_copies and not streams:
        if not source.reads & _STREAMED_READS:
            missing.append(
                "the source offers no stream (Arrow batches, a cursor, or a single document)"
            )
        if not target.writes & _STREAMED_WRITES:
            missing.append("the store takes no batches (a held COPY or a bulk write)")
        if not (SourceRead.ENGINE_REACHABLE in source.reads and engine.reaches_source):
            missing.append("the engine does not reach the source")
        elif EngineRun.STATEMENT not in engine.runs:
            missing.append("the engine runs no statement-level copy")
        elif TargetWrite.STATEMENT_COPY not in target.writes:
            missing.append("the store takes no statement-level copy from the engine")
    raise NoReplicationMethod(missing)


# -- the job -----------------------------------------------------------------------------------

#: The most Arrow data a streamed build writes, and holds as row objects, at once: a batch of
#: wide rows is written in slices of this size. Measured: 65,536 rows of a 26-column table held
#: as row objects were about 200 MB; 8 MiB of Arrow data is a few tens of MB as row objects.
BATCH_BYTES = 8 * 1024 * 1024

#: Called by a job as it copies: the rows copied so far.
log = logging.getLogger(__name__)

Progress = Callable[[int], Awaitable[None]]


@dataclass(frozen=True)
class BuildNote:
    """Something a completed build has to say about the copy it made, as a code the UI words
    in its own language and the particulars that go with it (a count, some ids). A build that
    read every row as it expected to has none."""

    code: str
    params: dict


def noted(*notes: "BuildNote | None") -> list[BuildNote]:
    """The notes a read has, of the ones it might have had: each kind of note is None when the
    read gave no cause for it."""
    return [note for note in notes if note is not None]


#: The note of a mail source's build that kept messages without a part it could not read.
UNREADABLE_MESSAGES = "replication.unreadable_messages"
#: How many of their ids the note carries; every id is in the log.
NOTED_IDS = 100


def unreadable_messages_note(unreadable: list[str]) -> BuildNote | None:
    """The build's note for the messages kept without a part that could not be read: how
    many, the first :data:`NOTED_IDS` of their ids, and how many more there are. None when
    every message was read whole."""
    if not unreadable:
        return None
    return BuildNote(
        UNREADABLE_MESSAGES,
        {
            "count": len(unreadable),
            "ids": unreadable[:NOTED_IDS],
            "more": max(len(unreadable) - NOTED_IDS, 0),
        },
    )


#: REQ-926 (amended 2026-12-12): the note of a build whose source answered no rows, without an
#: error, while the copy held some: the copy was kept, and the next build answered no rows too
#: empties it (``replica_state.believes_no_rows``, the one place that is decided).
SOURCE_ANSWERED_NO_ROWS = "replication.source_answered_no_rows"


def kept_on_no_rows(method: str, notes: "tuple[BuildNote, ...]" = ()) -> BuildOutcome:
    """The outcome of a build that kept the copy it had because its source answered no rows: no
    row copied, nothing swapped, and the note that counts the empty answer (REQ-926). What the
    copy was built from stays on the record as it was (``replica_state.record_completed``)."""
    return BuildOutcome(
        rows_copied=0,
        method=method,
        changed=False,
        notes=(*notes, BuildNote(SOURCE_ANSWERED_NO_ROWS, {})),
    )


#: The note of a mail source's build that left out mailboxes its vendor said are not there or
#: may not be read.
MAILBOXES_LEFT_OUT = "replication.mailboxes_left_out"


def mailboxes_left_out_note(accounts: list[str]) -> BuildNote | None:
    """The build's note for the mailboxes left out: how many, the first :data:`NOTED_IDS` of
    their addresses, and how many more there are. None when every mailbox was read."""
    if not accounts:
        return None
    return BuildNote(
        MAILBOXES_LEFT_OUT,
        {
            "count": len(accounts),
            "accounts": accounts[:NOTED_IDS],
            "more": max(len(accounts) - NOTED_IDS, 0),
        },
    )


MAILBOXES_AT_QUOTA = "replication.mailboxes_at_quota"

#: The build completed, but its source could not keep where the read reached (its
#: ``committed`` failed): the copy is whole, and the next check will ask for the read again.
PLACE_NOT_KEPT = "replication.place_not_kept"

#: The build completed, but the indexes its replica is to carry could not be planned (REQ-2015):
#: the replica is read without them until a landing plans them.
INDEXES_NOT_PLANNED = "replication.indexes_not_planned"


def mailboxes_at_quota_note(accounts: list[str]) -> BuildNote | None:
    """The build's note for the mailboxes left out because they are at their storage quota,
    where the provider will not track their changes: how many, the first :data:`NOTED_IDS`
    of their addresses, and how many more. None when there is none."""
    if not accounts:
        return None
    return BuildNote(
        MAILBOXES_AT_QUOTA,
        {
            "count": len(accounts),
            "accounts": accounts[:NOTED_IDS],
            "more": max(len(accounts) - NOTED_IDS, 0),
        },
    )


#: The note of a mail source's pass in which mailboxes began to be read and then failed:
#: what they gave before is written and stays, and the others were read.
MAILBOXES_FAILED = "replication.mailboxes_failed"


def mailboxes_failed_note(accounts: list[str]) -> BuildNote | None:
    """The pass's note for the mailboxes whose read failed part way: how many, the first
    :data:`NOTED_IDS` of their addresses, and how many more. None when there is none."""
    if not accounts:
        return None
    return BuildNote(
        MAILBOXES_FAILED,
        {
            "count": len(accounts),
            "accounts": accounts[:NOTED_IDS],
            "more": max(len(accounts) - NOTED_IDS, 0),
        },
    )


@dataclass(frozen=True)
class BuildOutcome:
    """What a finished build reports. ``changed`` is False when the copy's content hash equals
    the previous build's: the build table was discarded and the replica left as it was."""

    rows_copied: int
    method: str
    content_hash: str | None = None
    changed: bool = True
    #: What the replica was built from and the columns it has, when the builder tracks them
    #: (``replica_converge.definition_hash``); recorded with the build's completion.
    definition_hash: str | None = None
    built_columns: list | None = None
    #: What the source had to say of the rows it read (BuildNote); empty when nothing.
    notes: tuple[BuildNote, ...] = ()
    #: REQ-855: what the source's probe answered before the build read it, for a source whose
    #: reads are gated on freshness (``replica_probe``); None when it was not asked or gave none.
    source_token: str | None = None
    #: The source's ``committed``, when it has one: what it does once the build's completion
    #: is recorded (keep where its read reached, so the next can ask what changed since). The
    #: runner awaits it then, and never for a build that failed.
    committed: Callable[[], Awaitable[None]] | None = field(default=None, compare=False, repr=False)

    @property
    def no_rows_kept(self) -> bool:
        """Whether the build kept the copy it had because its source answered no rows
        (:func:`kept_on_no_rows`, REQ-926)."""
        return any(note.code == SOURCE_ANSWERED_NO_ROWS for note in self.notes)


class _Source(Protocol):
    """A source may also carry ``notes()``: called once its batches are read to the end, it
    answers every :class:`BuildNote` of the read just made, none when it has nothing to say.

    And ``async committed()``: awaited by the runner once the build that read it is recorded
    as completed -- its copy swapped in, or found the same as the last. A source keeps there
    what its read reached. It is not called for a build that failed, so what it keeps never
    runs ahead of the copy."""

    caps: SourceCaps

    def batches(self, batch_rows: int) -> AsyncIterator["pa.RecordBatch"]: ...


class _Target(Protocol):
    caps: TargetCaps

    async def begin(self) -> None: ...

    async def write(self, batch: "pa.RecordBatch", rows: list[dict]) -> None: ...

    async def swap(self) -> None: ...

    async def abort(self) -> None: ...


class _Engine(Protocol):
    caps: EngineCaps

    async def copy(self, prior_hash: str | None, *, keep_if_empty: bool) -> BuildOutcome:
        """Run the copy as the engine's own statement, swap included. ``prior_hash`` is the
        content hash of the replica's last build; a copy whose own hash equals it is discarded
        and reported unchanged. ``keep_if_empty``: a copy of no rows is discarded too, and
        reported as :func:`kept_on_no_rows` (REQ-926)."""
        ...

    async def after_swap(self) -> None:
        """What the engine must do once a new replica stands in the store."""
        ...


class ReplicaJob:
    """The build of one replica by the method its parties allow. Run it once."""

    def __init__(
        self,
        method: Method,
        source: _Source,
        target: _Target,
        engine: _Engine,
        *,
        batch_rows: int,
        batch_bytes: int = BATCH_BYTES,
        prior_hash: str | None,
        still_wanted: Callable[[], Awaitable[None]] | None = None,
        check: Any = None,
        keep_if_empty: bool = False,
    ) -> None:
        if check is not None and method is Method.ENGINE_STATEMENT:
            raise ValueError("a table with a preflight check is streamed, not copied by its engine")
        self.method = method
        self._source = source
        self._target = target
        self._engine = engine
        self._batch_rows = batch_rows
        self._batch_bytes = batch_bytes
        self._prior_hash = prior_hash
        self._still_wanted = still_wanted
        # REQ-1165: the table's check, run over the rows this build streams (replica_preflight).
        self._check = check
        # REQ-926: the source's empty answer is not believed this time
        # (``replica_state.believes_no_rows``): a read of no rows keeps the copy.
        self._keep_if_empty = keep_if_empty

    async def run(self, progress: Progress) -> BuildOutcome:
        if self.method is Method.ENGINE_STATEMENT:
            outcome = await self._engine.copy(self._prior_hash, keep_if_empty=self._keep_if_empty)
            if outcome.changed:
                await self._engine.after_swap()
            return outcome
        return await self._stream(progress)

    async def _stream(self, progress: Progress) -> BuildOutcome:
        """Stream the source into the build table a bounded batch at a time, then swap it in.
        Only one batch is held at any moment, and a batch is bounded in rows AND in bytes: a
        batch of wide rows is written in slices, so what the build holds as row objects does
        not grow with the row width; the content hash is accumulated as the batches
        pass, and a copy whose hash equals the previous build's is discarded unswapped."""
        from provisa.events.content_hash import RowSetHash

        digest = RowSetHash()
        copied = 0
        swapped = False
        check = self._check
        try:
            # Inside the try: a target that fails while opening is aborted like any other.
            await self._target.begin()
            if check is not None:
                check.start()
            async for read in self._source.batches(self._batch_rows):
                for batch in _within_bytes(read, self._batch_bytes):
                    rows = batch.to_pylist()
                    digest.update(rows)
                    if check is not None:
                        await check.feed(rows)
                    await self._target.write(batch, rows)
                    copied += len(rows)
                    await progress(copied)
            content_hash = digest.hexdigest()
            # What the source says of this read holds whether or not the copy is swapped in.
            said = getattr(self._source, "notes", None)
            notes = tuple(said()) if said is not None else ()
            committed = getattr(self._source, "committed", None)
            if content_hash == self._prior_hash:
                return BuildOutcome(
                    rows_copied=copied,
                    method=self.method.value,
                    content_hash=content_hash,
                    changed=False,
                    notes=notes,
                    committed=committed,
                )
            if copied == 0 and self._keep_if_empty:
                # The build table is removed (the finally below) and the copy stands. Where the
                # read reached is not kept: the next build reads again.
                return kept_on_no_rows(self.method.value, notes)
            if check is not None:
                # REQ-1165: the check's verdict on the whole table; ABORT and QUARANTINE raise,
                # so the build table is removed (the finally below) and the replica is unchanged.
                await check.end()
                check = None
            if self._still_wanted is not None:
                # Raises when the model stopped declaring the table while it was copied: the
                # build table is removed (the finally below) and nothing is swapped.
                await self._still_wanted()
            await self._target.swap()
            swapped = True
        finally:
            if check is not None:
                check.abandon()  # no swap, or no verdict asked for: the hook is fed no more
            if not swapped:
                await self._target.abort()
        await self._engine.after_swap()
        return BuildOutcome(
            rows_copied=copied,
            method=self.method.value,
            content_hash=content_hash,
            notes=notes,
            committed=committed,
        )


class GroupReadFailed(Exception):
    """The one read of a group build failed. ``cause`` is why; ``settled`` holds, by the key
    its builder gave it, each table that already had an answer of its own before the read
    began (no longer declared, say), which is the truer reason for that table."""

    def __init__(self, cause: Exception, settled: dict) -> None:
        super().__init__(str(cause) or type(cause).__name__)
        self.cause = cause
        self.settled = settled


class _GroupSource(Protocol):
    """One read that gives the rows of several tables: ``batches`` yields each batch with the
    name of the table it belongs to. It may carry ``notes()`` as a single table's source does."""

    caps: SourceCaps

    def batches(self, batch_rows: int) -> AsyncIterator[tuple[str, "pa.RecordBatch"]]: ...


@dataclass
class GroupPart:
    """One table's part in a group build: where its copy is written, the engine's part for
    it, its last build's content hash, and the check that the model still declares it."""

    target: _Target
    engine: _Engine
    prior_hash: str | None = None
    still_wanted: Callable[[], Awaitable[None]] | None = None
    #: REQ-1165: the table's check over the rows the read gives it (replica_preflight).
    check: Any = None
    #: REQ-926: the read giving this table no rows keeps its copy (``ReplicaJob``).
    keep_if_empty: bool = False


#: A group build's progress: the table, and the rows copied into it so far.
GroupProgress = Callable[[str, int], Awaitable[None]]


class ReplicaGroupJob:
    """The build of several replicas from ONE read of their source. Run it once.

    A source such as a mailbox gives several tables from the same rows read; reading it once
    per table costs the read several times over. Every table's copy is streamed as its
    batches arrive, a batch at a time as a single build holds them.

    WHAT A FAILURE LEAVES. Nothing is swapped until the read has ended: a read that fails
    aborts every table's build table and every previous copy stays as it was. Once the read
    has ended each table is complete and hashed, and from there the tables are independent,
    as they are when built alone: one whose content is unchanged is discarded unswapped, one
    the model stopped declaring is aborted, and one whose swap fails is reported as failed
    while the others, already whole, are swapped. The swaps are one after another, not one
    atomic change across the tables.
    """

    def __init__(
        self,
        source: _GroupSource,
        parts: dict[str, GroupPart],
        *,
        batch_rows: int,
        batch_bytes: int = BATCH_BYTES,
    ) -> None:
        if not parts:
            raise ValueError("a group build needs at least one table")
        self._source = source
        self._parts = parts
        self._batch_rows = batch_rows
        self._batch_bytes = batch_bytes
        # Every table is streamed: the read is the source's own, which no engine can make.
        self.methods: dict[str, Method] = {}
        for table, part in parts.items():
            method = choose_method(source.caps, part.target.caps, part.engine.caps)
            if method is Method.ENGINE_STATEMENT:
                raise NoReplicationMethod(
                    [f"a group build streams its tables; {table} would be copied by its engine"]
                )
            self.methods[table] = method

    async def run(self, progress: GroupProgress) -> dict[str, "BuildOutcome | BaseException"]:
        """What the build did for each table: its outcome, or why its copy was not swapped in.
        Raises when the read itself fails, having swapped nothing."""
        from provisa.events.content_hash import RowSetHash

        digests = {table: RowSetHash() for table in self._parts}
        copied = dict.fromkeys(self._parts, 0)
        open_targets: list[str] = []
        try:
            for table, part in self._parts.items():
                await part.target.begin()
                open_targets.append(table)
                if part.check is not None:
                    part.check.start()
            async for table, read in self._source.batches(self._batch_rows):
                part = self._parts.get(table)
                if part is None:
                    continue  # a table of the read this job was not given to build
                for batch in _within_bytes(read, self._batch_bytes):
                    rows = batch.to_pylist()
                    digests[table].update(rows)
                    if part.check is not None:
                        await part.check.feed(rows)
                    await part.target.write(batch, rows)
                    copied[table] += len(rows)
                    await progress(table, copied[table])
            said = getattr(self._source, "notes", None)
            notes = tuple(said()) if said is not None else ()
        except BaseException:
            # The read failed: no table is swapped, and every previous copy stays. Every build
            # table is removed, whatever one of the removals does: the read's own failure is
            # what the build reports.
            for table in open_targets:
                if self._parts[table].check is not None:
                    self._parts[table].check.abandon()
                try:
                    await self._parts[table].target.abort()
                except Exception:  # allow-ble: a build table that could not be removed must not hide why the read failed, nor leave the others standing
                    log.exception("could not remove the build table of %s", table)
            raise
        results: dict[str, BuildOutcome | BaseException] = {}
        for table, part in self._parts.items():
            results[table] = await self._finish(
                table, part, digests[table].hexdigest(), copied[table], notes
            )
        # The source's ``committed`` rides on every table's outcome; the runner awaits it once,
        # and only when every table of the read was recorded as completed.
        committed = getattr(self._source, "committed", None)
        if any(isinstance(o, BuildOutcome) and o.no_rows_kept for o in results.values()):
            # REQ-926: a table kept its copy, so where the read reached is not kept for any:
            # the next read gives every table's rows again, not the changes since this one.
            committed = None
        if committed is not None:
            results = {
                table: outcome
                if isinstance(outcome, BaseException)
                else replace(outcome, committed=committed)
                for table, outcome in results.items()
            }
        return results

    async def _finish(
        self,
        table: str,
        part: GroupPart,
        content_hash: str,
        copied: int,
        notes: tuple[BuildNote, ...],
    ) -> "BuildOutcome | BaseException":
        """Swap one complete, hashed table in, or say why not. Its build table is removed
        whenever it is not swapped."""
        method = self.methods[table].value
        swapped = False
        check = part.check
        try:
            if content_hash == part.prior_hash:
                return BuildOutcome(
                    rows_copied=copied,
                    method=method,
                    content_hash=content_hash,
                    changed=False,
                    notes=notes,
                )
            if copied == 0 and part.keep_if_empty:
                return kept_on_no_rows(method, notes)
            if check is not None:
                # REQ-1165: this table's verdict; ABORT and QUARANTINE are its outcome, unswapped.
                await check.end()
                check = None
            if part.still_wanted is not None:
                await part.still_wanted()
            await part.target.swap()
            swapped = True
            await part.engine.after_swap()
        except Exception as exc:  # allow-ble: one table's failure is its own outcome; the other tables of the read, already whole, are still swapped
            return exc
        finally:
            if check is not None:
                check.abandon()
            if not swapped:
                await part.target.abort()
        return BuildOutcome(
            rows_copied=copied, method=method, content_hash=content_hash, notes=notes
        )


def _within_bytes(batch: "pa.RecordBatch", max_bytes: int) -> Iterator["pa.RecordBatch"]:
    """``batch`` whole when it is within ``max_bytes`` of Arrow data, else in equal slices that
    each are (by the batch's average row size). A slice is never empty: one row wider than the
    bound is written alone."""
    size = batch.nbytes
    if size <= max_bytes or batch.num_rows <= 1:
        yield batch
        return
    rows = max(1, batch.num_rows * max_bytes // size)
    for start in range(0, batch.num_rows, rows):
        yield batch.slice(start, rows)


def data_replicator(
    source: Any,
    target: Any,
    engine: Any,
    *,
    batch_rows: int,
    batch_bytes: int = BATCH_BYTES,
    prior_hash: str | None = None,
    still_wanted: Callable[[], Awaitable[None]] | None = None,
    check: Any = None,
    keep_if_empty: bool = False,
) -> ReplicaJob:
    """The job that builds one replica from ``source`` into ``target`` on ``engine``.

    Each party carries its declared capabilities (``caps``) and the operations the methods use:
    the source its ``batches``, the target its ``begin / write / swap / abort``, the engine its
    ``copy`` and ``after_swap``. The method is :func:`choose_method` of the three declarations;
    a combination no method serves raises :class:`NoReplicationMethod`. ``prior_hash`` is the
    content hash of the replica's last build, when it has one. ``still_wanted`` is awaited
    just before a streamed build swaps and raises when the table is no longer declared.
    ``check`` is the table's preflight (``replica_preflight.RowCheck``): a table with one is
    streamed, never copied by the engine's own statement, which swaps with no moment to check.
    ``keep_if_empty``: a source that answers no rows leaves the copy as it was, and the build says
    so (:func:`kept_on_no_rows`, REQ-926)."""
    method = choose_method(source.caps, target.caps, engine.caps)
    if check is not None and method is Method.ENGINE_STATEMENT:
        method = choose_method(source.caps, target.caps, replace(engine.caps, runs=frozenset()))
    return ReplicaJob(
        method,
        source,
        target,
        engine,
        batch_rows=batch_rows,
        batch_bytes=batch_bytes,
        prior_hash=prior_hash,
        still_wanted=still_wanted,
        check=check,
        keep_if_empty=keep_if_empty,
    )
