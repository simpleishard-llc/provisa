# Copyright (c) 2026 Kenneth Stott
# Canary: 7c1f0a52-3e8b-4d27-9a64-b05e2d8c7f31
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A governed SPARQL read given to the encoder as its cursor gives it (REQ-2194): the engine's
Arrow batches, a PostgreSQL source's own result, or another driver's rows, each written before the
next is pulled, so what is held does not grow with the rows.

A read whose terminal has work to do on all its rows -- one the response cache keeps or answers, one
whose lists may be cut, one bound by a role's own time limit -- is run by the pipeline's buffered
terminal (``_execute_plan``), and its result is written the same way, batch by batch.
"""

# Requirements: REQ-2135, REQ-2165, REQ-2194

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from typing import TYPE_CHECKING, Any, TypeVar

from provisa.gql.translator_types import CUT_COLUMN

if TYPE_CHECKING:
    from provisa.core.request_deadline import Deadline

_T = TypeVar("_T")

#: The rows written at a time of a batch the engine gave.
_ROWS = 8192
#: A batch of more rows than this is written off the event loop.
_INLINE_ROWS = 64
#: The bytes of an answer held before it is begun: one that ends within them is answered whole, with
#: its length and any failure's own status; a longer one is streamed.
HELD_BYTES = 384 * 1024


def _has_cursor(plan: Any, state: Any, request: Deadline | None) -> bool:
    """Whether ``plan``'s rows are read from their cursor (``_pipeline.open_plan_rows``): where
    that terminal does all the buffered one does for the same plan. ``request``: the deadline its
    rows are read under to the last."""
    from provisa.compiler.limits import role_max_query_time_ms
    from provisa.federation.model_answers import answers_in_force
    from provisa.pgwire._pipeline import streams_from_terminal
    from provisa.transpiler.router import Route

    if plan.cache_hit is not None or plan.cache_opt_in or plan.materialize is not None:
        return False
    # A list held to the row limit may have been cut: the buffered terminal looks and says so.
    if plan.list_limit is not None or plan.tier_caps is not None or plan.audit is None:
        return False
    if not streams_from_terminal(plan) or plan.temp is not None or plan.kept is not None:
        return False
    answers = answers_in_force(state)
    if not plan.reads_its_source and (answers is None or answers.row_level or plan.pk_bounds):
        return False  # rows fetched by key are the buffered terminal's
    # The deadline a role's own time limit sets is the buffered terminal's, when it is the
    # tighter one, and so is that of a statement of no request.
    role_ms = role_max_query_time_ms(state.roles[plan.role_id])
    if request is None or (role_ms is not None and role_ms / 1000.0 < request.remaining()):
        return False
    if plan.route == Route.ENGINE:
        return True
    if plan.route != Route.DIRECT or plan.writes_tables or state.foreign_regions:
        return False  # a source of another region is asked of before it is read (REQ-1661)
    pools = state.source_pools
    return pools.has(plan.source_id) and pools.supports_stream(plan.source_id)


class Read:
    """A governed read, open: its columns, and its batches, each given to a writer as it comes."""

    def __init__(
        self, plan: Any, state: Any, rows: Any, batches: AsyncIterator[Any], *, live: bool
    ) -> None:
        self.plan = plan
        self._state = state
        self.column_names: list[str] = list(rows.column_names)
        #: How libpq holds the columns (``QueryResult.libpq_columns``), for the compiled adapter.
        self.libpq_columns = rows.libpq_columns
        #: The response-cache entry that answers it, when one does.
        self.cache_entry = None if live else rows.cache_entry
        types = rows.column_types
        self._kinds = [None if t is None else str(t) for t in types] if types else None
        self._batches = batches
        #: Whether what follows its last row is done here, and not by the buffered terminal.
        self._live = live
        self._started = time.perf_counter()

    @property
    def says_at_its_end(self) -> bool:
        """Whether the answer's headers may say something its last row decides: that a limit cut
        the rows (REQ-1949), or the depth limit a walk."""
        return self.plan.row_limit is not None or any(
            name.lower() == CUT_COLUMN for name in self.column_names
        )

    async def given_to(self, take: Callable[[Any], _T]) -> AsyncGenerator[_T, None]:
        """What ``take`` makes of each of the read's batches, as the encoders read one. The read is
        recorded when it ends, however it does."""
        from provisa.executor.plan_stats import record_plan_execution
        from provisa.otel_compat import annotate_request

        count = 0
        try:
            async with contextlib.aclosing(self._batches):  # pyright: ignore[reportArgumentType]
                async for batch in self._batches:
                    count += len(batch)
                    if len(batch) <= _INLINE_ROWS:
                        yield take(self._encoders_form(batch))
                    else:
                        yield await asyncio.to_thread(
                            lambda batch=batch: take(self._encoders_form(batch))
                        )
        except BaseException as exc:
            if self._live:
                await _failed(self.plan, exc, self._state)
            raise
        if self._live:
            annotate_request(db__row_count=count)  # REQ-1910
            elapsed_ms = (time.perf_counter() - self._started) * 1000
            record_plan_execution(self.plan, self._state, rows=count, elapsed_ms=elapsed_ms)

    def _encoders_form(self, batch: Any) -> Any:
        import pyarrow as pa

        from provisa.executor.json_encoders import arrow_batches, row_batches

        if isinstance(batch, pa.RecordBatch):
            return arrow_batches([batch])
        return row_batches([batch], self._kinds)


async def _failed(plan: Any, exc: BaseException, state: Any) -> None:
    """Record ``plan`` as ended by ``exc``, as the buffered terminal does: a failure is the
    statement's outcome, and one cut short is where the log holds that it started (REQ-2410). Once a
    plan: the cursor may have. Raises the refusal ``exc`` is the engine's form of, when it is one
    (REQ-1965)."""
    from provisa.audit.pipeline import failed_status
    from provisa.core.json_refusal import non_finite_refusal
    from provisa.pgwire._pipeline import finalize_audit

    if isinstance(exc, Exception) or plan.audit.start is not None:
        await finalize_audit(plan, failed_status(exc), state)
    refusal = non_finite_refusal(exc)
    if refusal is not None and refusal is not exc:
        raise refusal from exc


async def _sliced(batches: AsyncIterator[Any]) -> AsyncGenerator[Any, None]:
    """``batches``, an Arrow one of more rows than are written at a time in parts (no copy)."""
    import pyarrow as pa

    async with contextlib.aclosing(batches):  # pyright: ignore[reportArgumentType]
        async for batch in batches:
            if not isinstance(batch, pa.RecordBatch):
                yield batch
                continue
            for at in range(0, batch.num_rows, _ROWS):
                yield batch.slice(at, _ROWS)


async def _held(result: Any) -> AsyncGenerator[Any, None]:
    """The batches of a result the buffered terminal gave."""
    from provisa.executor.result import is_arrow

    for batch in result.arrow_batches() if is_arrow(result) else result.batches(_ROWS):
        yield batch


async def open_read(plan: Any, state: Any, request: Deadline | None) -> Read:
    """``plan``'s rows, its statement begun. ``request``: the deadline of the request they are
    answered to, which holds until the last of them is sent, as one inside it does not."""
    from provisa.federation.model_answers import answers_in_force
    from provisa.pgwire._pipeline import _execute_plan, have_resident, open_plan_rows
    from provisa.transpiler.router import Route

    if not _has_cursor(plan, state, request):
        result = await _execute_plan(plan, state)
        return Read(plan, state, result, _sliced(_held(result)), live=False)
    try:
        answers = answers_in_force(state)
        if not plan.reads_its_source and (answers is None or answers.asks_residency(plan)):
            await have_resident(plan, state)
            plan.resident = True
        if plan.route == Route.DIRECT:
            plan.read_live()  # the source itself answers: a live read, whatever is replicated
        rows = await open_plan_rows(plan, state, arrow=True)
    except BaseException as exc:
        await _failed(plan, exc, state)
        raise
    return Read(plan, state, rows, _sliced(rows.batches), live=True)


async def begun(chunks: AsyncGenerator[bytes, None], *, whole: bool = False) -> tuple[bytes, bool]:
    """The first of a document's ``chunks``, up to ``HELD_BYTES`` of them (``whole``: all), and
    whether they are the whole document; the rest is left to be read. One that fails is closed."""
    held: list[bytes] = []
    size = 0
    try:
        async for chunk in chunks:
            held.append(chunk)
            size += len(chunk)
            if size >= HELD_BYTES and not whole:
                return b"".join(held), False
    except BaseException:
        await chunks.aclose()
        raise
    return b"".join(held), True


async def rest_of(head: bytes, chunks: AsyncGenerator[bytes, None]) -> AsyncGenerator[bytes, None]:
    """A document begun (:func:`begun`), to its end. One that fails part way raises through the
    response, so its client sees a broken transfer, never a whole-looking answer."""
    async with contextlib.aclosing(chunks):
        yield head
        async for chunk in chunks:
            if chunk:
                yield chunk
