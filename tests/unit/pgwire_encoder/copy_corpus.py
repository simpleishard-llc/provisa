# Copyright (c) 2026 Kenneth Stott
# Canary: 2c91f6b7-4e03-4d8a-a5b9-70d1c86e3f25
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The binary COPYs the encoder is held to PostgreSQL 17 on (REQ-2498): each case of
``pg_type_cases`` with a NULL after its values, several types in one row, and a COPY of no rows.
PostgreSQL's answers are recorded in ``pg17_copy_answers.py``."""

# Requirements: REQ-2498

from __future__ import annotations

import struct
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import pyarrow as pa

from provisa._encoders import pgwire as encoder
from tests.unit.pgwire_encoder.pg_type_cases import CASES

#: The session each statement runs in.
SESSION = ("SET TimeZone = 'UTC'",)


@dataclass(frozen=True)
class Copy:
    """A COPY PostgreSQL answers, and the engine's columns it answers it from."""

    sql: str
    batch: pa.RecordBatch
    types: list[str]
    coercers: list[list[str]]


def _copy(columns: list[tuple], rows: int, where: str = "") -> Copy:
    """The COPY of ``columns`` (cases of ``pg_type_cases``), ``rows`` values of each and then a
    row of NULLs."""
    names = [f"c{i}" for i in range(len(columns))]
    arrays = [
        pa.concat_arrays([pa.array(column).slice(0, rows), pa.nulls(1, column.type)])
        for _, column, _, _, _ in columns
    ]
    values = [f"({k}, {', '.join(exprs[k] for *_, exprs, _ in columns)})" for k in range(rows)] + [
        f"({rows}, {', '.join('NULL' for _ in columns)})"
    ]
    sql = (
        f"COPY (SELECT {', '.join(names)} FROM (VALUES {', '.join(values)}) "
        f"v(k, {', '.join(names)}){where} ORDER BY k) TO STDOUT (FORMAT binary)"
    )
    batch = pa.RecordBatch.from_arrays(arrays, names=names)
    return Copy(
        sql,
        batch.slice(0, 0) if where else batch,
        [bvtype for bvtype, *_ in columns],
        [coercers for _, _, coercers, _, _ in columns],
    )


def _copies() -> dict[str, Copy]:
    seen: Counter[str] = Counter()
    copies = {}
    for case in CASES:
        bvtype, exprs = case[0], case[3]
        copies[f"{bvtype}-{seen[bvtype]}"] = _copy([case], len(exprs))
        seen[bvtype] += 1
    first = {case[0]: case for case in reversed(CASES)}
    mixed = [first[t] for t in ("INTEGER", "TEXT", "DATE", "TIMESTAMP", "TIMESTAMPTZ", "BOOL")]
    copies["several types"] = _copy(mixed, 2)
    copies["no rows"] = _copy(mixed, 2, " WHERE false")
    return copies


COPIES = _copies()


def payloads(messages: bytes) -> list[bytes]:
    """What each CopyData message of ``messages`` carries."""
    out, at = [], 0
    while at < len(messages):
        code, size = struct.unpack_from("!ci", messages, at)
        assert code == b"d", f"not a CopyData message: {code!r}"
        out.append(messages[at + 5 : at + 1 + size])
        at += 1 + size
    assert at == len(messages)
    return out


def encoded(copy: Copy, batches: Iterable[Any] | None = None, *, row_messages: bool) -> list[bytes]:
    """The payloads the encoder writes of ``copy``, from ``batches`` of its rows (its one)."""
    writes: list[bytes] = []
    encoder.copy_stream(
        [copy.batch] if batches is None else batches,
        copy.types,
        writes.append,
        copy.coercers,
        row_messages=row_messages,
    )
    return payloads(b"".join(writes))
