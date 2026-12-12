# Copyright (c) 2026 Kenneth Stott
# Canary: 8d26e101-0b73-4b51-a333-2a35b6012720
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An Arrow record batch appended to a PostgreSQL table through one ``COPY ... FROM STDIN``
(REQ-990, REQ-2404): the batch is spelled as CSV by Arrow, so no row and no number of it is a
Python object, and none is written into a statement."""

# Requirements: REQ-990, REQ-2404

from __future__ import annotations

import io
from collections.abc import Sequence
from typing import TYPE_CHECKING

import sqlglot.expressions as exp

if TYPE_CHECKING:
    import pyarrow as pa


def copy_statement(schema: str, table: str, names: Sequence[str]) -> str:
    """``COPY "schema"."table" (names) FROM STDIN WITH (FORMAT csv)``."""
    from provisa.federation.pg_quoting import pg_table
    from provisa.federation.sql_nodes import schema as schema_node

    return exp.Copy(
        this=schema_node(pg_table(schema, table), list(names)),
        kind=True,
        files=[exp.var("STDIN")],
        params=[exp.CopyParameter(this=exp.var("FORMAT"), expression=exp.var("csv"))],
    ).sql("postgres")


def _field(column: pa.Array) -> pa.Array:
    """``column`` as PostgreSQL's text of each value: a list as ``{a,b}``, each float the shortest
    digits that read back as it. A list of anything but floats is refused: text elements need
    quoting of their own, which no caller has."""
    import pyarrow as pa
    import pyarrow.compute as pc

    if not pa.types.is_list(column.type):
        return column.cast(pa.string())
    if not pa.types.is_floating(column.type.value_type):
        raise TypeError(f"a COPY of {column.type} is not written: only lists of floats are")
    if column.values.null_count:
        raise ValueError("a list holding a NULL is not written as a COPY field")
    items = pa.ListArray.from_arrays(
        column.offsets, column.values.cast(pa.string()), mask=column.is_null()
    )
    joined = pc.call_function("binary_join", [items, ","])
    return pc.call_function("binary_join_element_wise", ["{", joined, "}", ""])


def csv_rows(batch: pa.RecordBatch) -> io.BytesIO:
    """``batch`` as COPY's CSV: every value quoted, so an empty text is told from a NULL."""
    import pyarrow as pa
    import pyarrow.csv as pacsv

    out = io.BytesIO()
    fields = pa.RecordBatch.from_arrays(
        [_field(c) for c in batch.columns], names=batch.schema.names
    )
    options = pacsv.WriteOptions(include_header=False, quoting_style="all_valid")
    pacsv.write_csv(fields, out, options)
    out.seek(0)
    return out


def copy_into_store(store_dsn: str, schema: str, table: str, batch: pa.RecordBatch) -> None:
    """Append ``batch`` to ``schema.table`` of the PostgreSQL store ``store_dsn``, on a connection
    of its own, as one transaction."""
    import psycopg

    from provisa.federation.replica_target import libpq_dsn

    rows = csv_rows(batch)
    with psycopg.connect(libpq_dsn(store_dsn)) as conn, conn.cursor() as cur:
        with cur.copy(copy_statement(schema, table, batch.schema.names)) as copy:  # type: ignore[arg-type]
            copy.write(rows.getbuffer())
