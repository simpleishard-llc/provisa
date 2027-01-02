# Copyright (c) 2026 Kenneth Stott
# Canary: c83a6e14-90d5-4b7f-8e21-6fa4d07b59c2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The bytes of an answer, on the audit records of the statements it answers (REQ-1174).

A statement's record is finished when its rows are read; how many bytes its caller was sent is known
when the protocol has written them. An :class:`Answer` joins the two: the protocol opens one for
what it is about to answer, every record made meanwhile of a statement served is held by it
(:meth:`AuditWriter.enqueue`), and when the answer has been written each is handed to the audit
writer with its bytes. The record is still the one row of its statement: nothing is counted or kept
anywhere else, so the rows every server writes add up to one number.

A refusal or a failure is never held. Neither is a record made once the answer is over (work a
request left running), or under no answer at all (work for no caller): those rows have no bytes.

An answer of several statements shares its bytes among them by the rows each returned. A GraphQL
request's own record is the one of its answer, whatever records its fields have: it has all the
bytes and they have none, so a request counts once.
"""

# Requirements: REQ-1174

from __future__ import annotations

import threading
from collections.abc import AsyncGenerator, Callable, Iterable, Iterator, Sequence
from contextlib import aclosing, contextmanager
from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from provisa._encoders.audit import Event  # pyright: ignore[reportMissingModuleSource]
    from provisa.audit.writer import AuditRecord, AuditWriter

_FAILED = 400

_T = TypeVar("_T")


class Answer:
    """What one caller is being sent, and the records of the statements it answers. Any thread may
    hold a record; the protocol's own writer, one thread at a time, counts the bytes. One dropped
    before it was over (a stream its client never read) is over then, and one still being sent as
    the audit writer stops is over there (:meth:`AuditWriter.close`), with what was sent by then.

    A writer that hands its bytes on to be sent (HTTP's) is told later what the caller's socket
    took (:meth:`told`, :meth:`reached`): each part waits for its last byte, or for the caller's
    leaving."""

    __slots__ = (
        "__weakref__",
        "_from",
        "_ask",
        "_given",
        "_gone",
        "_held",
        "_lock",
        "_over",
        "_parts",
        "_reached",
        "_writer",
        "streamed",
    )

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held: "list[tuple[AuditRecord, Event | None]]" = []
        self._writer: "AuditWriter | None" = None  # the one whose records are held
        self._given = 0  # bytes written
        self._reached: int | None = None  # how many of them the caller has; None: every one
        self._ask: Callable[[], None] | None = None  # has the writer look how many that is
        self._gone = False  # the caller is: it gets no more
        self._from = 0  # where the part being written begins
        # Parts written and not yet the caller's: their records, and where each begins and ends.
        self._parts: "list[tuple[list[tuple[AuditRecord, Event | None]], int, int]]" = []
        self._over = False
        # Its parts are sent after the call that answers has returned (:meth:`streaming`).
        self.streamed = False

    def hold(self, record: "AuditRecord", event: "Event | None", writer: "AuditWriter") -> bool:
        """Keep ``record`` for ``writer`` until the answer is sent. False: it has no bytes to wait
        for."""
        status = record.status_code if event is None else event.status_code
        if record.kind != "query" or status >= _FAILED:
            return False
        with self._lock:
            if self._over:
                return False
            self._held.append((record, event))
            self._writer = writer
        return True

    def sent(self, n_bytes: int) -> None:
        """``n_bytes`` more of the answer are written."""
        self._given += n_bytes

    def told(self, ask: "Callable[[], None]") -> None:
        """What is written is the caller's only once :meth:`reached` says so. ``ask``, from any
        thread, has that said of a part that ended with nothing more to write."""
        self._reached = 0
        self._ask = ask

    def reached(self, n_bytes: int) -> None:
        """The caller has the answer's first ``n_bytes``."""
        with self._lock:
            self._reached = n_bytes
            parts = self._whole_parts()
        self._hand_over(parts)

    def left(self) -> None:
        """The caller gets no more than it has: what waited for that waits no longer."""
        with self._lock:
            self._gone = True
            parts = self._whole_parts()
        self._hand_over(parts)

    @property
    def waits(self) -> bool:
        """Whether a record waits for the caller to have its bytes."""
        return bool(self._held or self._parts)

    def made(self) -> None:
        """The answer is made whole and still to be sent: no later record is part of it."""
        with self._lock:
            self._over = True

    def part(self) -> None:
        """What was written so far answered what is held; the answer goes on (a subscription's)."""
        with self._lock:
            self._end_part()
            parts = self._whole_parts()
            ask = self._ask if self._parts else None
        self._hand_over(parts)
        if ask is not None:
            ask()

    def done(self) -> None:
        """The answer is written, whole or not: its records go as the caller has it. Again does
        nothing."""
        with self._lock:
            self._over = True
            self._ask = None  # its protocol looks from here on; it holds this answer
            self._end_part()
            parts = self._whole_parts()
        self._hand_over(parts)

    def end(self) -> None:
        """Nothing more reaches the caller, or is waited for: hand over every record, with what was
        sent by now."""
        with self._lock:
            self._over = True
            self._end_part()
            parts, self._parts = self._parts, []
        self._hand_over(parts)

    def _end_part(self) -> None:
        if self._held:
            self._parts.append((self._held, self._from, self._given))
            self._held = []
        self._from = self._given

    def _whole_parts(self) -> "list[tuple[list[tuple[AuditRecord, Event | None]], int, int]]":
        """The parts the caller has all it will get of, which are then no longer this answer's."""
        if self._reached is None or self._gone:
            whole, self._parts = self._parts, []
            return whole
        at = 0
        while at < len(self._parts) and self._parts[at][2] <= self._reached:
            at += 1
        whole, self._parts = self._parts[:at], self._parts[at:]
        return whole

    def _hand_over(
        self, parts: "list[tuple[list[tuple[AuditRecord, Event | None]], int, int]]"
    ) -> None:
        if not parts:
            return
        assert self._writer is not None  # set by the hold of each
        if not self.waits:
            self._writer.released(self)
        failed: list[Exception] = []
        for held, begins, ends in parts:
            reached = ends if self._reached is None else min(self._reached, ends)
            try:
                _hand_over(held, max(reached - begins, 0), self._writer)
            except Exception as exc:  # allow-ble: raised below, once the others are handed over
                failed.append(exc)
        if failed:
            raise failed[0]

    def streaming(self, parts: Iterable[_T], size: "Callable[[_T], int]") -> Iterator[_T]:
        """``parts``, each of ``size`` bytes, sent as they are pulled; the answer is over with the
        last, or as they are dropped."""
        self.streamed = True

        def _sent() -> Iterator[_T]:
            for part in parts:
                self.sent(size(part))
                yield part
            self.done()

        return _sent()

    def __del__(self) -> None:
        self.end()


def _hand_over(
    held: "list[tuple[AuditRecord, Event | None]]", n_bytes: int, writer: "AuditWriter"
) -> None:
    from dataclasses import replace

    # A GraphQL request's record is made by the request alone: a statement's is in SQL.
    requests = [at for at, (record, _) in enumerate(held) if record.language == "graphql"]
    owners = requests or range(len(held))
    shares = dict(zip(owners, shared(n_bytes, [_rows(*held[at]) for at in owners]), strict=True))
    failed: list[Exception] = []
    for at, (record, event) in enumerate(held):
        share = shares.get(at)
        if share is not None and event is None:
            record = replace(record, bytes_sent=share)
        elif share is not None and event is not None:
            event = event.answered(share)
        try:
            writer.hand_over(record, event)
        except Exception as exc:  # allow-ble: raised below, once the others have been handed over
            failed.append(exc)
    if failed:
        raise failed[0]


def _rows(record: "AuditRecord", event: "Event | None") -> int:
    # NULL where the terminal does not know them (a CTAS): it weighs nothing beside one that does.
    return (record.row_count if event is None else event.row_count) or 0


def shared(n_bytes: int, rows: Sequence[int]) -> list[int]:
    """``n_bytes`` among statements that returned ``rows``, in proportion; evenly when none returned
    any. The shares add up to ``n_bytes``."""
    weights = rows if any(rows) else [1] * len(rows)
    total, before, given, shares = sum(weights), 0, 0, []
    for weight in weights:
        before += weight
        upto = n_bytes * before // total
        shares.append(upto - given)
        given = upto
    return shares


@contextmanager
def answering(answer: Answer) -> Iterator[Answer]:
    """Statements recorded in the block are part of ``answer``, which is over as it ends, or with
    the last of the parts it returned to be streamed."""
    from provisa.audit.context import answer_scope

    with answer_scope(answer):
        try:
            yield answer
        except BaseException:
            answer.done()
            raise
    if not answer.streamed:
        answer.done()


async def by_frame(frames: AsyncGenerator[_T, None]) -> AsyncGenerator[_T, None]:
    """A subscription's ``frames``, each the answer to what was read for it. The subscription has no
    end to wait for, so its records are handed over as each frame has been sent."""
    from provisa.audit.context import current_answer

    answer = current_answer()
    async with aclosing(frames) as each:
        async for frame in each:
            yield frame
            if answer is not None:
                answer.part()
