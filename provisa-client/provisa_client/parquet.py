# Copyright (c) 2026 Kenneth Stott
# Canary: 367bc19d-3e28-4e13-9509-8d3f854ad2b8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An Arrow Flight answer written to a Parquet file as it arrives (REQ-2070).

The answer is written under another name beside the file asked for and renamed once it is whole,
so a read that fails leaves nothing under that name."""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

#: The bytes of rows held before they are written as one row group. A group for each batch the
#: server sends (8,192 rows at most) would make the file's index, held until its end, grow with
#: the rows.
_GROUP_BYTES = 64 * 1024 * 1024

#: What an interval is written as: Parquet has no type that holds one whole. Its names are
#: ``pandas.DateOffset``'s own.
_INTERVAL = pa.struct([("months", pa.int32()), ("days", pa.int32()), ("nanoseconds", pa.int64())])


@dataclass(frozen=True)
class SavedParquet:
    """The file an answer was written to, its rows and its size in bytes, and what the server said
    of the answer (that it was cut at a row limit, for one). It displays as a line in a notebook,
    with one more for each thing the server said."""

    path: str
    rows: int
    bytes: int
    warnings: tuple[str, ...]

    def __repr__(self) -> str:
        wrote = f"{self.path}: {self.rows:,} rows, {self.bytes:,} bytes"
        return "\n".join([wrote, *self.warnings])


def save(read: Callable[[], Any], path: str | os.PathLike[str], *, replace: bool) -> SavedParquet:
    """Write the Flight stream ``read`` opens to ``path``. A file already there is refused before
    ``read`` is called, unless ``replace``."""
    target = Path(path).expanduser()
    _refuse_existing(target, replace)
    partial = target.with_name(f"{target.name}.{uuid.uuid4().hex}.partial")
    try:
        with partial.open("xb") as sink:
            rows, said = _write(read(), sink)
        _refuse_existing(target, replace)
        os.replace(partial, target)
    finally:  # an interrupted kernel included; after the rename there is nothing here to remove
        partial.unlink(missing_ok=True)
    return SavedParquet(str(target), rows, target.stat().st_size, said)


def _refuse_existing(target: Path, replace: bool) -> None:
    if target.is_dir():
        raise IsADirectoryError(f"{target} is a folder")
    if target.exists() and not replace:
        raise FileExistsError(f"{target} exists; it is replaced only when asked (replace)")


def _write(stream: Any, sink: Any) -> tuple[int, tuple[str, ...]]:
    """The rows written, and what the server said of the answer."""
    rows, held, held_bytes = 0, [], 0
    said: list[str] = []
    try:
        schema = pa.schema(
            [f.with_type(_stored(f.type)) for f in stream.schema], metadata=stream.schema.metadata
        )
        with pq.ParquetWriter(sink, schema) as out:
            for chunk in stream:
                if chunk.app_metadata is not None:
                    said += _said(chunk.app_metadata.to_pybytes().decode())
                if chunk.data is None or not chunk.data.num_rows:
                    continue
                held.append(_as_stored(chunk.data, schema))
                held_bytes += held[-1].nbytes
                rows += chunk.data.num_rows
                if held_bytes >= _GROUP_BYTES:
                    _write_group(out, held, schema)
                    held, held_bytes = [], 0
            if held:
                _write_group(out, held, schema)
    except BaseException:
        stream.cancel()  # the server stops reading for a file that will not be
        raise
    return rows, tuple(said)


def _write_group(out: pq.ParquetWriter, held: list[pa.RecordBatch], schema: pa.Schema) -> None:
    table = pa.Table.from_batches(held, schema)
    out.write_table(table, row_group_size=table.num_rows)


def _said(metadata: str) -> list[str]:
    """What a batch's metadata says to the reader: the answer's warnings (REQ-1350), which are
    JSON, or the license notice (REQ-1137), which is text."""
    if metadata.startswith("{"):
        return [warning["message"] for warning in json.loads(metadata)["provisa_warnings"]]
    return [metadata]


def _stored(t: pa.DataType) -> pa.DataType:
    """The type a column of ``t`` is written as: ``t``, its intervals at any depth as
    :data:`_INTERVAL`."""
    if pa.types.is_interval(t):
        return _INTERVAL
    if pa.types.is_struct(t):
        return pa.struct([f.with_type(_stored(f.type)) for f in t])
    if pa.types.is_map(t):
        return pa.map_(
            t.key_field.with_type(_stored(t.key_type)), t.item_field.with_type(_stored(t.item_type))
        )
    if pa.types.is_fixed_size_list(t):
        return pa.list_(t.value_field.with_type(_stored(t.value_type)), t.list_size)
    if pa.types.is_large_list(t):
        return pa.large_list(t.value_field.with_type(_stored(t.value_type)))
    if pa.types.is_list(t):
        return pa.list_(t.value_field.with_type(_stored(t.value_type)))
    return t


def _as_stored(batch: pa.RecordBatch, schema: pa.Schema) -> pa.RecordBatch:
    columns = [
        # An interval's Python value is the tuple (months, days, nanoseconds), which a struct of
        # those three is built from.
        column if column.type == field.type else pa.array(column.to_pylist(), field.type)
        for column, field in zip(batch.columns, schema, strict=True)
    ]
    return pa.RecordBatch.from_arrays(columns, schema=schema)
