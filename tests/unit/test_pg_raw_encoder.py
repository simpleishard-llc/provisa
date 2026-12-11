# Copyright (c) 2026 Kenneth Stott
# Canary: 5a0e4e6a-6f28-4e70-b917-80e581b5b2a7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A direct PostgreSQL read reaches the encoder as libpq holds it (REQ-2194): the driver hands
the encoder psycopg's PGresult, never Python rows, and the answer is byte for byte the one the
rows psycopg loads (with the driver's own loaders) gave. A row consumer still gets those rows."""

# Requirements: REQ-2194, REQ-2403

from __future__ import annotations

import uuid

import psycopg
import pytest

from provisa.compiler.sql_types import ColumnRef
from provisa.executor import json_encoders as je
from provisa.executor.drivers import postgresql as pgd

_COLUMNS = (
    "b bool, i2 int2, i4 int4, i8 int8, o oid, f4 float4, f8 float8, n numeric, t text, "
    "v varchar(20), ch char(5), nm name, j json, jb jsonb, u uuid, d date, ts timestamp, "
    "tz timestamptz"
)

# Ordinary values and every edge the driver's loaders special-case: NULLs, the float and numeric
# NaN and infinities, negative zero, the infinite and BC dates and timestamps, a year past 9999,
# an offset with seconds, a big numeric, escapes and non-ASCII text.
_ROWS = """
 (true, 1, -2, 9223372036854775807, 4000000000, 1.1, 1.000000000000001, 17.70,
  'héllo "q"' || chr(10), 'v', 'ab', 'nm', '{"a":1}', '{"b": [1,2]}',
  'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11', '2024-02-29', '2024-01-01 00:03:10.5',
  '2024-07-01 12:00:00+00'),
 (false, -32768, 0, -1, 0, 'NaN', 'Infinity', 'NaN', '', '', '', '', 'null', 'null', NULL,
  'infinity', '-infinity', 'infinity'),
 (NULL, NULL, NULL, NULL, NULL, '-Infinity', -0.0, -0.00, NULL, NULL, NULL, NULL, NULL, NULL,
  NULL, '0044-03-15 BC', '10000-01-01 00:00:00', '1850-01-01 00:00:00-04:56:02'),
 (true, 0, 0, 0, 0, 1e30, 1e-300, 123456789012345678901234567890.123456789, 'x', 'y', 'z', 'w',
  '[1]', '{}', 'A0EEBC99-9C0B-4EF8-BB6D-6BB9BD380A11', '1970-01-01',
  '1969-12-31 23:59:59.999999', '2024-03-10 02:30:00'),
 (true, 0, 0, 0, 0, 0, 0, 'Infinity', 'x', 'y', 'z', 'w', '[1]', '{}', NULL, '2000-01-01',
  '2000-01-01 00:00:00', '-infinity')
"""


@pytest.fixture
def conn(embedded_postgres):
    con = psycopg.connect(embedded_postgres.dsn(), autocommit=True)
    pgd._configure(con)
    table = f"pgraw_{uuid.uuid4().hex[:8]}"
    con.execute(f"CREATE TABLE {table} ({_COLUMNS})")
    con.execute(f"INSERT INTO {table} VALUES {_ROWS}")
    yield con, table
    con.execute(f"DROP TABLE {table}")
    con.close()


def _columns(cur: psycopg.Cursor) -> list[ColumnRef]:
    names = [d.name for d in cur.description or []]
    return [ColumnRef(alias=None, column=n, field_name=n, nested_in=None) for n in names]


@pytest.mark.parametrize("zone", ["UTC", "America/New_York", "+05:30"])
def test_the_libpq_read_answers_as_the_rows_did(conn, zone):
    con, table = conn
    con.execute(f"SET TimeZone = '{zone}'")
    cur = con.cursor()
    cur.execute(f"SELECT * FROM {table}")
    raw = pgd._raw_rows(con, cur)
    assert raw is not None, "every column of the table is a type the libpq reader reads"
    types = pgd.PostgreSQLDriver()._type_names(con, [d.type_code for d in cur.description or []])
    encoders = je._encoders()
    from_rows = encoders.RowBatches([list(raw)], [None if t is None else str(t) for t in types])
    from_libpq = je.result_batches(_Result([raw]))
    assert type(from_libpq).__name__ == "PgBatches"
    columns = _columns(cur)
    assert je.graphql_field(from_libpq, columns).body == je.graphql_field(from_rows, columns).body


def test_the_encoder_makes_no_python_row(conn):
    """The batch is handed over undecoded: nothing loads its rows on the way to the encoder."""
    con, table = conn
    cur = con.cursor()
    cur.execute(f"SELECT i4, n, t FROM {table}")
    raw = pgd._raw_rows(con, cur)
    assert raw is not None
    je.graphql_field(je.result_batches(_Result([raw])), _columns(cur))
    assert raw._rows is None


def test_a_row_consumer_still_reads_rows(conn):
    con, table = conn
    cur = con.cursor()
    cur.execute(f"SELECT i4, t FROM {table} ORDER BY i4 NULLS LAST, t LIMIT 2")
    raw = pgd._raw_rows(con, cur)
    assert raw is not None
    assert len(raw) == 2
    assert list(raw) == [(-2, 'héllo "q"\n'), (0, "")]
    assert raw[0] == (-2, 'héllo "q"\n')


def test_a_column_type_the_reader_does_not_read_keeps_the_rows(conn):
    con, _ = conn
    cur = con.cursor()
    cur.execute("SELECT interval '1 day' AS i")
    assert pgd._raw_rows(con, cur) is None


def test_the_libpq_read_releases_the_gil(embedded_postgres):
    """REQ-2403: reading the cells from libpq's buffer and encoding them runs with the GIL released,
    so another Python thread keeps running through the whole call. A GIL held through any part of
    it (the read was once done while the argument was taken, with the GIL) stops that thread for
    that part: the longest pause it sees is then a fifth of the call or more."""
    import sys
    import threading
    import time

    con = psycopg.connect(embedded_postgres.dsn(), autocommit=True)
    pgd._configure(con)
    cur = con.cursor()
    cur.execute(
        "SELECT g::int8 AS a, (g % 97)::int4 AS b, (g / 7.0)::numeric(12,2) AS c, "
        "md5(g::text) AS d, (g * 1.5)::float8 AS e FROM generate_series(1, 200000) g"
    )
    raw = pgd._raw_rows(con, cur)
    assert raw is not None
    batches = je.result_batches(_Result([raw]))
    plan = je.plan_tuples(_columns(cur))
    encoders = je._encoders()
    encoders.graphql.encode_field(batches, plan, None)  # warm

    ticks: list[float] = []
    stop = threading.Event()

    def count() -> None:
        while not stop.is_set():
            ticks.append(time.perf_counter())

    old = sys.getswitchinterval()
    sys.setswitchinterval(0.001)
    ratios = []
    try:
        t = threading.Thread(target=count)
        t.start()
        for _ in range(5):
            time.sleep(0.01)
            start = time.perf_counter()
            encoders.graphql.encode_field(batches, plan, None)
            end = time.perf_counter()
            inside = [x for x in ticks if start <= x <= end]
            points = [start, *inside, end]
            gap = max(b - a for a, b in zip(points, points[1:]))
            ratios.append(gap / (end - start))
        stop.set()
        t.join()
    finally:
        sys.setswitchinterval(old)
        con.close()
    assert min(ratios) < 0.1, ratios


class _Result:
    """The ResultStream surface result_batches reads: a row result's batches."""

    column_types = None

    def __init__(self, batches: list) -> None:
        self._batches = batches

    def batches(self):
        yield from self._batches
