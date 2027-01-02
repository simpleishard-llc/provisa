# Copyright (c) 2026 Kenneth Stott
# Canary: 0d6f2b94-83c1-4e57-9a2e-5b7c41f8e6d3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Rows given to a statement as one bound value (REQ-2448, REQ-1679).

A command's rows written into a statement as literals make a tree of one node or more for each
value, which every step that walks, copies, writes or reads the statement pays for. Bound, the
rows are one parameter, the JSON text of a list of rows, each a list of its cells, and the
statement holds only a relation that reads them, whatever their number: the form a Cypher
``UNWIND`` of maps the client gives has (REQ-347), which the same engines compute
(:data:`ENGINES`).

Each column is cast to one type, so rows are given this way only where every value of a column is
one that type holds as its text (:func:`given`); any others are written as literals, as are few.
"""

# Requirements: REQ-1679, REQ-2448

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import sqlglot.expressions as exp

from provisa.compiler.sql_literals import float_text

#: The engine dialects that compute the relation (``transpiler.transpile``, json_items).
ENGINES = frozenset({"duckdb", "postgres", "trino"})
#: At most this many rows are written as literals, as a command composed in SQL's are
#: (``executor.command_localize``).
LITERAL_ROWS = 1000

_ROWS, _ROW = "_given", "_row"
#: Each integer type, and the bits of its magnitude: a cast refuses a value past them, where
#: literals of several sizes are read as the widest.
_INTEGERS = {
    exp.DataType.Type.SMALLINT: 15,
    exp.DataType.Type.INT: 31,
    exp.DataType.Type.BIGINT: 63,
}


def many(rows: Sequence[Any], state: Any) -> bool:
    """Whether ``rows`` are given to ``state``'s engine as one bound value."""
    return len(rows) > LITERAL_ROWS and state.federation_engine.dialect in ENGINES


def _text(value: object) -> str | None:  # object-ok: any value a command answers
    """A string, where an engine's JSON holds it."""
    return value if isinstance(value, str) and "\0" not in value else None


def _integer(bits: int) -> Callable[[object], int | None]:
    def cell(value: object) -> int | None:  # object-ok: any value a command answers
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value if -(2**bits) <= value < 2**bits else None

    return cell


def _float(value: object) -> str | None:  # object-ok: any value a command answers
    # As its text, whose digits no JSON reader rounds; NaN and the infinities have no JSON number.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float_text(float(value)) if isinstance(value, float) or abs(value) < 2**53 else None


def _boolean(value: object) -> bool | None:  # object-ok: any value a command answers
    return value if isinstance(value, bool) else None


def _json(value: object) -> str | None:  # object-ok: any value a command answers
    if isinstance(value, (dict, list)):
        value = json.dumps(value, default=str)
    return _text(value)


def _cell_of(kind: exp.DataType) -> Callable[[object], object] | None:
    """How a value of a column of the type ``kind`` is given; None for a type given no way."""
    if kind.this in _INTEGERS:
        return _integer(_INTEGERS[kind.this])
    if kind.this == exp.DataType.Type.DOUBLE:
        return _float
    if kind.this == exp.DataType.Type.BOOLEAN:
        return _boolean
    if kind.this in (exp.DataType.Type.JSON, exp.DataType.Type.JSONB):
        return _json
    return _text if kind.this in exp.DataType.TEXT_TYPES else None


def value_type(values: Sequence[Any]) -> exp.DataType | None:
    """The type an engine reads literals of ``values`` as, a column's: one of integers, of
    numbers with a float among them, of truth values or of strings; None for any other."""
    kinds = {type(v) for v in values if v is not None}
    if not kinds or kinds == {str}:
        return exp.DataType.build("VARCHAR")
    if kinds == {int}:
        return exp.DataType.build("BIGINT")
    if kinds <= {int, float}:
        return exp.DataType.build("DOUBLE")
    return exp.DataType.build("BOOLEAN") if kinds == {bool} else None


def given(
    rows: Sequence[Mapping[str, Any]], names: Sequence[str], types: Sequence[exp.DataType]
) -> str | None:
    """The value ``rows`` are bound as, their columns ``names`` of ``types``; None where a value
    is not one its column's type holds as its text, whose rows are written as literals."""
    columns: list[list[object]] = []
    for name, kind in zip(names, types, strict=True):
        cell = _cell_of(kind)
        if cell is None:
            return None
        values = [row.get(name) for row in rows]
        cells = [None if v is None else cell(v) for v in values]
        if any(c is None and v is not None for c, v in zip(cells, values, strict=True)):
            return None
        columns.append(cells)
    return _written([list(row) for row in zip(*columns, strict=True)])


def _written(cells: list[list[Any]]) -> str:
    return json.dumps(cells, ensure_ascii=False, separators=(",", ":"))


def _parsed(value: exp.Expression) -> exp.Anonymous:
    return exp.Anonymous(this="JSON_PARSE", expressions=[value])


def _column(name: str, kind: exp.DataType, at: int) -> exp.Expr:
    """The cell at ``at`` of each row, cast to ``kind``, as the column ``name``."""
    path = exp.JSONPath(expressions=[exp.JSONPathRoot(), exp.JSONPathSubscript(this=at)])
    cell: exp.Expression = exp.JSONExtractScalar(
        this=exp.column(_ROW, table=_ROWS), expression=path, only_json_types=True
    )
    if kind.this in (exp.DataType.Type.JSON, exp.DataType.Type.JSONB):
        cell = _parsed(cell)
        if kind.this == exp.DataType.Type.JSONB:  # which PostgreSQL has an equality and order for
            cell = exp.Cast(this=cell, to=kind.copy())
    elif kind.this not in exp.DataType.TEXT_TYPES:
        cell = exp.Cast(this=cell, to=kind.copy())
    return exp.alias_(cell, name, quoted=True)


def relation(names: Sequence[str], types: Sequence[exp.DataType], number: int) -> exp.Select:
    """The rows bound to ``$number`` (:func:`given`), as a query of their columns."""
    value = exp.Parameter(this=exp.Literal.number(number))
    rows = exp.Unnest(
        expressions=[exp.Anonymous(this="json_items", expressions=[_parsed(value)])],
        alias=exp.TableAlias(this=exp.to_identifier(_ROWS), columns=[exp.to_identifier(_ROW)]),
    )
    columns = [_column(n, t, at) for at, (n, t) in enumerate(zip(names, types, strict=True))]
    return exp.select(*columns).from_(rows)


@dataclass
class Bound:
    """The values a statement binds, by position, while its commands' rows are put in it."""

    #: The names of its parameters, in the order of their numbers.
    order: list[str]
    params: Mapping[str, Any]
    #: The rows given to it, by the names their parameters have: none a client can write.
    rows: dict[str, str] = field(default_factory=dict)

    def values(self) -> list[Any]:
        return [self.rows[n] if n in self.rows else self.params.get(n) for n in self.order]

    def add(self, text: str) -> int:
        """``text`` (:func:`given`) bound to a parameter of its own; the parameter's number."""
        name = f"rows given {len(self.rows) + 1}"
        self.rows[name] = text
        self.order.append(name)
        return len(self.order)


def number_of(source: exp.Expr) -> int | None:
    """The number of the parameter whose rows ``source`` reads; None of any relation but one of
    given rows."""
    query = source.this if isinstance(source, exp.Subquery) else None
    first = query.args.get("from_") if isinstance(query, exp.Select) else None
    rows = first.this if first is not None else None
    if not isinstance(rows, exp.Unnest) or rows.alias != _ROWS:
        return None
    number = rows.find(exp.Parameter)
    return int(number.name) if number is not None else None


def cells(text: str, at: int) -> list[Any]:
    """The column at ``at`` of the rows bound as ``text``."""
    return [row[at] for row in json.loads(text)]


def add_json(source: exp.Subquery, bound: Bound, name: str, values: Sequence[str | None]) -> None:
    """``values``, one for each of the given rows ``source`` reads, as their JSON column ``name``."""
    number = number_of(source)
    assert number is not None, "a column is added to given rows"
    held = bound.order[number - 1]
    rows = json.loads(bound.rows[held])
    for row, value in zip(rows, values, strict=True):
        row.append(value)
    bound.rows[held] = _written(rows)
    query = source.this
    added = _column(name, exp.DataType.build("JSON"), len(query.expressions))
    query.append("expressions", added)
    source.args["alias"].append("columns", exp.to_identifier(name, quoted=True))
