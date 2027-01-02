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
    the audit writer stops is over there (:meth:`AuditWriter.close`), with what was sent by then."""

    __slots__ = ("__weakref__", "_bytes", "_held", "_lock", "_over", "_writer", "streamed")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held: "list[tuple[AuditRecord, Event | None]]" = []
        self._writer: "AuditWriter | None" = None  # the one whose records are held
        self._bytes = 0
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
        """``n_bytes`` more of the answer are the caller's."""
        self._bytes += n_bytes

    def unsent(self, n_bytes: int) -> None:
        """The caller left with as many as ``n_bytes`` of those counted still on their way to it."""
        self._bytes = max(self._bytes - n_bytes, 0)

    def made(self) -> None:
        """The answer is made whole and still to be sent: no later record is part of it."""
        with self._lock:
            self._over = True

    def done(self) -> None:
        """The answer is over, sent whole or not: hand over what it held. Again does nothing."""
        with self._lock:
            held, self._held, self._over = self._held, [], True
        self._hand_over(held, self._bytes)

    def part(self) -> None:
        """What was sent so far answered what is held; the answer goes on (a subscription's)."""
        with self._lock:
            held, self._held = self._held, []
            n_bytes, self._bytes = self._bytes, 0
        self._hand_over(held, n_bytes)

    def _hand_over(self, held: "list[tuple[AuditRecord, Event | None]]", n_bytes: int) -> None:
        if held:
            assert self._writer is not None  # set by the hold of each
            self._writer.released(self)
            _hand_over(held, n_bytes, self._writer)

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
        self.done()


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
