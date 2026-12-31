# Copyright (c) 2026 Kenneth Stott
# Canary: 72a5832d-c23d-4b06-a3d4-65f706443cb4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A ClickHouse answer's columns of a type ClickHouse's Arrow has no form of, read as the value
PostgreSQL holds (REQ-1867, REQ-2171).

ClickHouse writes a ``Time64`` to Arrow as its raw bytes (``output_format_arrow_unsupported_types_
as_binary``), or from 26.11 as an Arrow time of the type's own unit, and an interval of a minute or longer as a bare count of its unit (3 days is 3). The
Arrow carries no type of ClickHouse's, so the answer's own types are read of the statement
(``DESCRIBE``) where a column could be one: an ``int64``, a ``binary`` or a time. A Time64 is a time to the
microsecond, floored to it as PostgreSQL holds one; an interval its months, days and microseconds,
each unit in the field PostgreSQL's ``interval 'N unit'`` holds it in. Every other column is as the
engine gave it."""

# Requirements: REQ-1867, REQ-2171

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Sequence
from typing import TYPE_CHECKING

import sqlglot.expressions as exp

if TYPE_CHECKING:
    import pyarrow as pa

    from provisa.transpiler.bind_style import BoundStatement

#: An interval unit of ClickHouse's that Arrow writes as its count: the field of PostgreSQL's
#: (months, days, microseconds) it fills, and how many of that field one of it is.
_UNITS: dict[str, tuple[int, int]] = {
    "IntervalMinute": (2, 60_000_000),
    "IntervalHour": (2, 3_600_000_000),
    "IntervalDay": (1, 1),
    "IntervalWeek": (1, 7),
    "IntervalMonth": (0, 1),
    "IntervalQuarter": (0, 3),
    "IntervalYear": (0, 12),
}
_TIME64 = re.compile(r"Time64\((\d+)\)")
_NULLABLE = re.compile(r"Nullable\((.*)\)")
#: A microsecond past the last of a day: PostgreSQL's time holds none from it.
_DAY_MICROS = 86_400_000_000

Retype = Callable[["pa.Array"], "pa.Array"]


def may_need(schema: pa.Schema) -> bool:
    """Whether a column of ``schema``, as ClickHouse wrote it, could be of a type it has no Arrow
    form of."""
    import pyarrow as pa

    return any(
        pa.types.is_int64(f.type) or pa.types.is_binary(f.type) or _other_time(f.type)
        for f in schema
    )


def _other_time(held: pa.DataType) -> bool:
    """Whether ``held`` is an Arrow time of another unit than PostgreSQL's microsecond."""
    import pyarrow as pa

    return pa.types.is_time(held) and held != pa.time64("us")


def asks_types(statement: BoundStatement) -> bool:
    """Whether ``statement`` is a query, whose answer's types ``DESCRIBE`` reads. Any other
    statement's answer (a DDL's, a SHOW's, a SYSTEM's) is the engine's own, of no such type."""
    return isinstance(statement.lowered, exp.Query)


def described(statement: BoundStatement) -> BoundStatement:
    """The statement that reads the types of the answer of ``statement``, a query: ``DESCRIBE``
    around its tree, its values bound as before."""
    return statement.wrapped(lambda tree: exp.Describe(this=exp.Subquery(this=tree)))


def _held(name: str) -> str:
    nullable = _NULLABLE.fullmatch(name)
    return nullable.group(1) if nullable else name


def retypes(schema: pa.Schema, types: Sequence[str]) -> dict[int, tuple[pa.DataType, Retype]]:
    """For each column of ``schema`` (its ClickHouse type in ``types``, in order) that is retyped:
    its Arrow type and how a column of it is read."""
    import pyarrow as pa

    if len(types) != len(schema):
        raise RuntimeError(
            f"ClickHouse described {len(types)} columns of an answer of {len(schema)}"
        )
    plan: dict[int, tuple[pa.DataType, Retype]] = {}
    for i, (field, name) in enumerate(zip(schema, types)):
        held = _held(name)
        time64 = _TIME64.fullmatch(held)
        if time64 is not None and pa.types.is_binary(field.type):
            plan[i] = (pa.time64("us"), _time64(int(time64.group(1)), field.name))
        elif _other_time(field.type):
            plan[i] = (pa.time64("us"), _to_micros)
        elif held in _UNITS and pa.types.is_int64(field.type):
            plan[i] = (pa.month_day_nano_interval(), _interval(*_UNITS[held]))
    return plan


def _time64(scale: int, name: str) -> Retype:
    def read(column: pa.Array) -> pa.Array:
        import numpy as np
        import pyarrow as pa

        valid = np.asarray(column.is_valid().to_numpy(zero_copy_only=False), dtype=bool)
        n = len(column)
        ticks = np.zeros(n, dtype="<i8")
        if n:
            # Each value is its ticks, a little-endian Int64, its 8 bytes at its offset.
            offsets = np.frombuffer(column.buffers()[1], dtype="<i4")[column.offset :][: n + 1]
            starts, lengths = offsets[:-1], np.diff(offsets)
            if np.any(lengths[valid] != 8):
                raise RuntimeError(f"ClickHouse wrote Time64 column {name!r} other than as 8 bytes")
            data = np.frombuffer(column.buffers()[2] or b"", dtype=np.uint8)
            at = starts[valid]
            held = data[at[:, None] + np.arange(8)].reshape(-1).view("<i8")
            ticks[valid] = held
        if scale <= 6:
            micros = ticks * 10 ** (6 - scale)
        else:
            micros = np.floor_divide(ticks, 10 ** (scale - 6))
        kept = micros[valid]
        if kept.size and (kept.min() < 0 or kept.max() >= _DAY_MICROS):
            raise ValueError(
                f"ClickHouse Time64 column {name!r} holds a value outside a day, which "
                "PostgreSQL's time does not"
            )
        return pa.array(micros, type=pa.time64("us"), mask=~valid)

    return read


def _to_micros(column: pa.Array) -> pa.Array:
    """An Arrow time to the microsecond, floored to it: ClickHouse writes none outside a day."""
    import pyarrow as pa

    return column.cast(pa.time64("us"), safe=False)


def _interval(field: int, each: int) -> Retype:
    def read(column: pa.Array) -> pa.Array:
        import pyarrow as pa

        def parts(count: int | None) -> tuple[int, int, int] | None:
            if count is None:
                return None
            held = [0, 0, 0]
            held[field] = count * each
            months, days, micros = held
            return months, days, micros * 1000  # Arrow's are nanoseconds

        return pa.array([parts(v) for v in column.to_pylist()], type=pa.month_day_nano_interval())

    return read


def typed_schema(schema: pa.Schema, plan: dict[int, tuple[pa.DataType, Retype]]) -> pa.Schema:
    for i, (to, _) in plan.items():
        schema = schema.set(i, schema.field(i).with_type(to))
    return schema


def typed_batch(
    batch: pa.RecordBatch, schema: pa.Schema, plan: dict[int, tuple[pa.DataType, Retype]]
) -> pa.RecordBatch:
    import pyarrow as pa

    columns = list(batch.columns)
    for i, (_, read) in plan.items():
        columns[i] = read(columns[i])
    return pa.RecordBatch.from_arrays(columns, schema=schema)


def typed_stream(
    schema: pa.Schema,
    batches: Iterator[pa.RecordBatch],
    plan: dict[int, tuple[pa.DataType, Retype]],
) -> tuple[pa.Schema, Iterator[pa.RecordBatch]]:
    if not plan:
        return schema, batches
    typed = typed_schema(schema, plan)

    def read() -> Iterator[pa.RecordBatch]:
        try:
            for batch in batches:
                yield typed_batch(batch, typed, plan)
        finally:
            close = getattr(batches, "close", None)
            if close is not None:
                close()

    return typed, read()


def typed_table(table: pa.Table, plan: dict[int, tuple[pa.DataType, Retype]]) -> pa.Table:
    import pyarrow as pa

    if not plan:
        return table
    typed = typed_schema(table.schema, plan)
    return pa.Table.from_batches(
        [typed_batch(b, typed, plan) for b in table.to_batches()], schema=typed
    )
