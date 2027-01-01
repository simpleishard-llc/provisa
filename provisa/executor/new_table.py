# Copyright (c) 2026 Kenneth Stott
# Canary: 2baa92f7-c045-463a-800a-a12c85742302
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A table Provisa creates in a source for the rows of a query (REQ-1926): its columns' types, its
CREATE TABLE and its rows as those columns hold them. How a type is spelled is the source type's
own (``SourceDescriptor.new_table_types``)."""

# Requirements: REQ-1926

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

import sqlglot.expressions as exp

from provisa.compiler.result_shape import RegisteredType, Underived
from provisa.core.ir_types import base_type, is_ir_type, to_ir
from provisa.core.numeric_type import numeric_size_of, numeric_type

Rows = Sequence[Sequence[object]]  # object-ok: a query's values

#: The digits a decimal with no size of its own is given: what every source spelled here holds.
_DIGITS = 38


class ColumnNotCreatable(ValueError):
    """A column of the query has no type the new table could hold it as."""

    def __init__(self, column: str, why: str) -> None:
        super().__init__(
            f"column {column!r} of the new table {why}: CAST it to another type in the SELECT"
        )


@dataclass(frozen=True)
class NewColumn:
    name: str
    ir: str
    spelled: str  # its type in the source's own dialect


def _typed(name: str, derived: str | None, reported: str | None, platform: str | None) -> str:
    """The type of a column of the query: the one the model declares for a registered column
    selected as itself, else the one the terminal that ran the query reported, else the one derived
    of its expression. The size derived for a decimal is an annotation no engine is bound by
    (``result_shape.RegisteredType``), so its values size it."""
    if isinstance(derived, RegisteredType):
        declared, named_by = base_type(derived), None
    elif reported is not None:
        declared, named_by = reported, platform
    elif derived is None or isinstance(derived, Underived):
        raise ColumnNotCreatable(name, f"has no type its source reports ({derived})")
    else:
        declared, named_by = base_type(derived), None
        if to_ir(declared) == "numeric":
            declared = "numeric"
    if not is_ir_type(declared, named_by):
        raise ColumnNotCreatable(name, f"is of type {declared}, which no new table holds")
    ir = to_ir(declared, named_by)
    size = numeric_size_of(declared) if ir == "numeric" else None
    return ir if size is None else numeric_type(*size)


def _decimal(declared: str, values: list[object], unsized: str | None) -> str:  # object-ok: values
    """A decimal column's spelling: no size where the source holds any without one and the column
    declares none, else the declared size, widened to hold every value whole."""
    size = numeric_size_of(declared)
    if size is None and unsized is not None:
        return unsized
    whole, scale = (0, 0) if size is None else (size[0] - size[1], size[1])
    for value in values:
        if isinstance(value, Decimal) and value.is_finite():
            _, digits, exponent = value.as_tuple()
            assert isinstance(exponent, int)  # a finite decimal's
            scale = max(scale, -exponent)
            whole = max(whole, len(digits) + exponent)
        elif isinstance(value, int):
            whole = max(whole, len(str(abs(value))))
    precision = max(whole + scale, _DIGITS if size is None else 1)
    return f"DECIMAL({precision},{scale})"


def new_columns(
    names: Sequence[str],
    derived: Sequence[str] | None,
    reported: Sequence[str] | None,
    rows: Rows,
    *,
    platform: str | None,
    spelled: Mapping[str, str],
) -> list[NewColumn]:
    """The columns of a table holding ``rows``. ``derived``: the query's result shape;
    ``reported``: the types its terminal reported, in the words of ``platform``."""
    repeated = sorted({n for n in names if names.count(n) > 1})
    if repeated:
        raise ValueError(
            f"the query gives two columns named {repeated[0]!r}: name each column once, with AS"
        )
    columns = []
    for at, name in enumerate(names):
        typed = _typed(
            name,
            None if derived is None else derived[at],
            None if reported is None else reported[at],
            platform,
        )
        ir = to_ir(typed)
        if ir == "numeric":
            spelling = _decimal(typed, [row[at] for row in rows], spelled.get("numeric"))
        elif ir in spelled:
            spelling = spelled[ir]
        else:
            raise ColumnNotCreatable(name, f"is of type {ir}, which its source has no column for")
        columns.append(NewColumn(name, ir, spelling))
    return columns


def _located(schema: str, table: str) -> exp.Table:
    return exp.table_(table, db=schema, quoted=True)


def create_tree(
    schema: str, table: str, columns: Sequence[NewColumn], dialect: str
) -> exp.Create:  # REQ-913
    """The CREATE TABLE. It names no IF NOT EXISTS: a table already there fails it."""
    return exp.Create(
        this=exp.Schema(
            this=_located(schema, table),
            expressions=[
                exp.ColumnDef(
                    this=exp.to_identifier(c.name, quoted=True),
                    kind=exp.DataType.build(c.spelled, dialect=dialect),
                    # Said, not left to the source: a MySQL or MariaDB server may read a TIMESTAMP
                    # that says nothing as NOT NULL, and store the time now for a NULL.
                    constraints=[
                        exp.ColumnConstraint(kind=exp.NotNullColumnConstraint(allow_null=True))
                    ],
                )
                for c in columns
            ],
        ),
        kind="TABLE",
    )


def drop_tree(schema: str, table: str) -> exp.Drop:  # REQ-913
    return exp.Drop(tables=[_located(schema, table)], kind="TABLE")


def _held(ir: str, value: object) -> object:  # object-ok: a query's value
    """``value`` as a column of type ``ir`` is given it: a document and a UUID by their text."""
    if value is None:
        return None
    if ir == "json":
        return value if isinstance(value, str) else json.dumps(value)
    return str(value) if ir == "uuid" else value


def held_rows(columns: Sequence[NewColumn], rows: Rows) -> list[list[object]]:  # object-ok: values
    return [[_held(c.ir, v) for c, v in zip(columns, row, strict=True)] for row in rows]
