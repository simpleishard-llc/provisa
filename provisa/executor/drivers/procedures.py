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
"""

# Requirements: REQ-205

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from provisa.executor.drivers.cursor_stream import fetch_chunked
from provisa.executor.result import QueryResult

if TYPE_CHECKING:
    from provisa.transpiler.bind_style import BindStyle
    from provisa.transpiler.procedure_call import ProcedureCall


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
