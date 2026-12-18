# Copyright (c) 2026 Kenneth Stott
# Canary: a0f6f5f3-ae8a-4563-adca-1fcdc7795aef
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The rows of one bulk load (``COPY ... FROM STDIN``, REQ-586) as a driver writes them: many rows
to a statement, held to what one statement of the source takes."""

# Requirements: REQ-586, REQ-913

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

import sqlglot.expressions as exp

if TYPE_CHECKING:
    from provisa.transpiler.bind_style import BindStyle, BoundStatement
    from provisa.transpiler.transpile import Lowered

Row = Sequence[object]  # object-ok: a row's values, as the client's COPY data gave them


class RowsMayRemain(RuntimeError):  # REQ-586
    """A load that failed on a source that cannot roll it back. The source's own error is its
    cause; ``remains`` is what the client is told beside it."""

    def __init__(self, load: RowLoad, failure: BaseException) -> None:
        self.remains = (
            f"the load of {load.table!r} failed and its source cannot roll back: rows written "
            "before the failure may remain"
        )
        super().__init__(f"{failure} -- {self.remains}")


@dataclass(frozen=True)
class BatchLimits:
    """What one INSERT of a load holds at most: its rows, its values (a source bounds how many a
    statement binds) and the characters of its values (a source bounds a statement's length). One
    row is always a statement, whatever its size."""

    rows: int = 1000
    values: int = 5000
    characters: int = 1_000_000


#: What a value adds to a statement beside its own characters: its quotes and its comma.
_VALUE_OVERHEAD = 4


class RowLoad:
    """``rows`` to write into ``schema.table``, each holding one value per column of ``columns``."""

    def __init__(
        self,
        schema: str,
        table: str,
        columns: Sequence[str],
        rows: Sequence[Row],
        *,
        lower: Callable[[exp.Expr], Lowered],
        style: BindStyle,
    ) -> None:
        self.schema = schema
        self.table = table
        self.columns = list(columns)
        self.rows = rows
        self._lower = lower
        self._style = style
        # An INSERT is lowered once for its count of rows: every full batch is one statement.
        self._lowered: dict[tuple[int, bool], Lowered] = {}

    def batches(self, limits: BatchLimits) -> Iterator[Sequence[Row]]:
        """The rows in order, cut where the next one would pass a limit."""
        most = max(1, min(limits.rows, limits.values // len(self.columns)))
        start = characters = 0
        for at, row in enumerate(self.rows):
            size = sum(_VALUE_OVERHEAD + (0 if v is None else len(str(v))) for v in row)
            if at > start and (at - start == most or characters + size > limits.characters):
                yield self.rows[start:at]
                start, characters = at, 0
            characters += size
        if start < len(self.rows):
            yield self.rows[start:]

    def statements(
        self, limits: BatchLimits, *, style: BindStyle | None = None, selects: bool = False
    ) -> Iterator[BoundStatement]:
        """An INSERT per batch, its values bound in ``style`` (the driver's own when not given).
        ``selects``: its rows are written as ``SELECT ... UNION ALL SELECT ...``."""
        for batch in self.batches(limits):
            values = [value for row in batch for value in row]
            yield self._insert(len(batch), selects).bound(style or self._style, values)

    def one_row(self) -> BoundStatement:
        """The INSERT of one row, for a client that sends many rows' values with one statement
        (a DB-API ``executemany``); its values are the first row's."""
        return self._insert(1, False).bound(self._style, self.rows[0])

    def _insert(self, count: int, selects: bool) -> Lowered:
        key = (count, selects)
        if key not in self._lowered:
            self._lowered[key] = self._lower(self._tree(count, selects))
        return self._lowered[key]

    def _tree(self, count: int, selects: bool) -> exp.Insert:
        width = len(self.columns)
        # Positional placeholders in the form every direct driver takes ($1 ... $n).
        rows = [
            [exp.Parameter(this=exp.Literal.number(at * width + n + 1)) for n in range(width)]
            for at in range(count)
        ]
        given: exp.Expr
        if selects:
            given = exp.select(*rows[0])
            for row in rows[1:]:
                given = exp.Union(this=given, expression=exp.select(*row), distinct=False)
        else:
            given = exp.Values(expressions=[exp.Tuple(expressions=row) for row in rows])
        return exp.insert(
            given,
            exp.table_(self.table, db=self.schema, quoted=True),
            columns=[exp.to_identifier(c, quoted=True) for c in self.columns],
        )
