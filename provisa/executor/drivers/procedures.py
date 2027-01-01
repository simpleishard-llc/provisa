# Copyright (c) 2026 Kenneth Stott
# Canary: 297c4fbf-240c-4971-802e-87923dea41e7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A stored procedure's call run on a DB-API cursor (REQ-205, amended 2026-11-19).

The answer is the first result set the procedure returns, else its OUT parameters as one row, else
empty. Every result is read to its end: a statement of the procedure's that fails after its first
result set is told by the driver only as that result is asked for.

A procedure may begin a transaction and end without ending it, by an error or by returning. The
next statement of its connection would then run inside that transaction and never be committed, so
the connection is asked after every call (:class:`Ending`), and the caller is told.
"""

# Requirements: REQ-205

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any

from provisa.core import request_deadline
from provisa.executor.drivers.cursor_stream import fetch_chunked
from provisa.executor.result import QueryResult

if TYPE_CHECKING:
    from provisa.transpiler.bind_style import BindStyle
    from provisa.transpiler.procedure_call import ProcedureCall


class ProcedureNotCommitted(RuntimeError):
    """A procedure that ended inside a transaction, which was rolled back. The source's own error,
    when the call failed, is its cause."""

    def __init__(self, call: ProcedureCall, failure: BaseException | None = None) -> None:
        said = (
            f"procedure {call.procedure.name!r} ended inside a transaction it did not end: it was "
            "rolled back, and its work was not committed"
        )
        if isinstance(failure, Exception):
            from provisa.security.source_errors import told

            # REQ-2087: the source's error as every statement's is told, this being raised before
            # that error leaves the driver.
            said = f"{told(failure, of_a_role=True)} -- {said}"
        super().__init__(said)


class Ending:
    """One call of a procedure on a pooled connection. ``settled`` is set only once the connection
    said it is inside no transaction: one that did not say, or said otherwise, is for its pool to
    close, and its server rolls back what it held."""

    def __init__(self, call: ProcedureCall) -> None:
        self._call = call
        self.settled = False

    @contextlib.contextmanager
    def checked(self, left_open: Callable[[], bool]) -> Iterator[None]:
        """Around the call. ``left_open`` asks the connection whether a transaction is open."""
        try:
            yield
        except Exception as failure:
            if request_deadline.spoiled(failure):
                raise  # its pool closes the connection, and the request is told of its timeout
            try:
                left = left_open()
            except Exception:
                # The connection cannot say, so it is not settled and is closed; the caller is
                # told why the call failed, not that the question did.
                raise failure from None
            if left:
                raise ProcedureNotCommitted(self._call, failure) from failure
            self.settled = True
            raise
        if left_open():
            raise ProcedureNotCommitted(self._call)
        self.settled = True


def _next_result(cursor: Any) -> bool:  # noqa: ANN401 -- a DB-API cursor
    return bool(cursor.nextset())


def _read(cursor: Any) -> QueryResult:  # noqa: ANN401
    names = [d[0] for d in cursor.description]
    return QueryResult(rows=fetch_chunked(cursor), column_names=names)


def first_result(
    cursor: Any,  # noqa: ANN401
    advance: Callable[[Any], bool] | None,
) -> QueryResult | None:
    """The first result set of what ``cursor`` ran, every later one passed over; None when there
    is none. ``advance`` moves the cursor to the next result, None where a statement has one."""
    found = None
    while True:
        if found is None and cursor.description:
            found = _read(cursor)
        if advance is None or not advance(cursor):
            return found


def output_row(call: ProcedureCall, values: list[object]) -> QueryResult:
    """The OUT values a driver gave back, as one row; empty for a procedure with none."""
    if not call.outputs:
        return QueryResult(rows=[], column_names=[])
    return QueryResult(rows=[tuple(values)], column_names=[o.name for o in call.outputs])


def run_on_cursor(
    cursor: Any,  # noqa: ANN401
    call: ProcedureCall,
    style: BindStyle,
    advance: Callable[[Any], bool] | None = _next_result,
) -> QueryResult:
    """``call`` run on ``cursor``, whose driver takes values in ``style``."""
    if call.outputs:
        # DB-API's own call: its answer is the values as the procedure left them.
        left = cursor.callproc(call.name, call.statement(style).values)
        found = first_result(cursor, advance)
        return found or output_row(call, [left[o.index] for o in call.outputs])
    for statement in call.first(style):
        cursor.execute(*statement.args(style))
    cursor.execute(*call.statement(style).args(style))
    found = first_result(cursor, advance)
    last = call.last(style)
    if found is None and last is not None:
        cursor.execute(*last.args(style))
        found = first_result(cursor, advance)
    return found or QueryResult(rows=[], column_names=[])
