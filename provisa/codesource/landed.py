# Copyright (c) 2026 Kenneth Stott
# Canary: 0c9b61fe-7d24-4a58-b3e1-96f2a80d4c17
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The rows a code table's functions answered, as the table registers them (REQ-1984), held as the
Arrow the worker sent (REQ-2194): a store that takes Arrow is given it (:meth:`CodeRead.arrow`), and
Python rows are built only for a reader that asks for them (:attr:`CodeRead.rows`).

A column whose wire type is the one it is registered with stays Arrow throughout. Any other -- text
that carries a number or JSON, a list, an object, a field of one, a column registered as another
type -- is read value by value and checked against its registered type, a column at a time."""

# Requirements: REQ-1984, REQ-2194
from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property
from typing import TYPE_CHECKING, Any

import pyarrow as pa

if TYPE_CHECKING:
    from provisa.mongodb.pipeline_rows import OutputColumn

#: The registered types a wire column of each Arrow type already is.
_ALREADY: tuple[tuple[Any, frozenset[str]], ...] = (
    (
        pa.types.is_int64,
        frozenset({"smallint", "integer", "int", "bigint", "int2", "int4", "int8"}),
    ),
    (pa.types.is_float64, frozenset({"float", "double", "real", "float4", "float8"})),
    (pa.types.is_boolean, frozenset({"boolean", "bool"})),
    (pa.types.is_string, frozenset({"text", "varchar", "char", "string"})),
    (pa.types.is_timestamp, frozenset({"timestamp", "timestamptz", "datetime"})),
    (pa.types.is_date32, frozenset({"date"})),
)


def _is_already(field: pa.Field, column: OutputColumn) -> bool:
    from provisa.codesource.arrow_rows import IR_KEY

    if column.path not in (None, field.name) or IR_KEY in (field.metadata or {}):
        return False
    base = column.data_type.strip().lower().split("(")[0].strip()
    return any(is_type(field.type) and base in types for is_type, types in _ALREADY)


class CodeRead:
    """One read of the table ``name``: ``sent``, the worker's rows, as its registered columns
    ``outputs``, which land as ``columns``. ``given``: what each row is given in place of what the
    function answered, by the wire's field, None where a row keeps its own (a loader's keys,
    REQ-2100). A value that is not of its column's type is refused by name as the read is made."""

    def __init__(
        self,
        name: str,
        sent: pa.Table,
        outputs: Sequence[OutputColumn],
        columns: list[tuple[str, str]],
        given: dict[str, list[Any]] | None = None,
    ) -> None:
        self.columns = columns
        self.num_rows: int = sent.num_rows
        self._outputs = outputs
        self._held = _held(name, sent, outputs, given or {})

    @cached_property
    def rows(self) -> list[dict]:
        """The rows as Python values, for a reader that needs them."""
        from provisa.codesource.arrow_rows import column_values

        names = [c.name for c in self._outputs]
        values = [
            held if isinstance(held, list) else column_values(held, field)
            for held, field in self._held
        ]
        return [dict(zip(names, row, strict=True)) for row in zip(*values, strict=True)]

    def arrow(self) -> pa.RecordBatch:
        """The rows as one record batch of the types they land as."""
        from provisa.core.ir_arrow import arrow_schema, arrow_value
        from provisa.federation.runtime_support import cast_arrow_column

        schema = arrow_schema(self.columns)
        arrays = []
        for (held, _), (name, ir), target in zip(self._held, self.columns, schema, strict=True):
            if isinstance(held, list):
                arrays.append(pa.array([arrow_value(v, ir) for v in held], type=target.type))
            else:
                arrays.append(_one(cast_arrow_column(held, target.type, name)))
        return pa.RecordBatch.from_arrays(arrays, schema=schema)


def _one(column: pa.ChunkedArray) -> pa.Array:
    return pa.concat_arrays(column.chunks) if column.num_chunks else pa.array([], column.type)


def _held(
    name: str, sent: pa.Table, outputs: Sequence[OutputColumn], given: dict[str, list[Any]]
) -> list[tuple[Any, pa.Field | None]]:
    """Each output column: the worker's Arrow with its field, or its values, each as its registered
    type. The first row holding a value that is not of its type is refused, as rows are read."""
    from provisa.codesource.arrow_rows import column_values
    from provisa.mongodb.pipeline_rows import PipelineOutputMismatch, typed_values

    held: list[tuple[Any, pa.Field | None]] = []
    refused: list[tuple[int, PipelineOutputMismatch]] = []
    for output in outputs:
        root = (output.path or output.name).split(".")[0]
        at = sent.schema.get_field_index(root)
        if at < 0:  # the function's rows have no such field: null, as a document's missing one
            held.append(([None] * sent.num_rows, None))
            continue
        field, column = sent.schema.field(at), sent.column(at)
        if root not in given and _is_already(field, output):
            held.append((column, field))
            continue
        values = column_values(column, field)
        for row, value in enumerate(given.get(root, ())):
            if value is not None:
                values[row] = value
        typed, mismatch = typed_values(name, output, values)
        if mismatch is not None:
            refused.append(mismatch)
        held.append((typed, None))
    if refused:
        raise min(refused, key=lambda found: found[0])[1]
    return held
