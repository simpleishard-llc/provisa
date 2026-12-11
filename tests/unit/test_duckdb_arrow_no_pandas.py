# Copyright (c) 2026 Kenneth Stott
# Canary: cec6efde-91d0-48e0-a1af-2b86f7aad322
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2403 cold start: the boot's DuckDB reads (hot-table row counts, the landed-table reconcile)
are small results, and building their rows does not import pandas. pyarrow imports pandas on its
first numpy conversion of any array (1.2 to 2.0 s), so a small result's rows are built without
it until pandas is loaded or a result is large enough to need numpy's speed
(duckdb_arrow._plain)."""

from __future__ import annotations

import subprocess
import sys
import textwrap
from decimal import Decimal

import duckdb
import pyarrow as pa

from provisa.executor.drivers.duckdb_arrow import LOSSLESS_ARROW, arrow_rows

# Requirements: REQ-2403, REQ-2194

_SMALL_READS = textwrap.dedent(
    """
    import sys
    import duckdb
    from provisa.executor.drivers.duckdb_arrow import LOSSLESS_ARROW, arrow_rows

    con = duckdb.connect()
    con.execute(LOSSLESS_ARROW)
    queries = [
        "SELECT count(*) FROM range(10)",
        "SELECT 'main' AS s, 't' AS t, ['a', 'b'] AS cols",
        "SELECT i::INTEGER i, i::DOUBLE f, i % 2 = 0 b, i::VARCHAR s, (i / 4)::DECIMAL(10, 2) d"
        " FROM range(200) r(i)",
    ]
    for sql in queries:
        arrow_rows(con.sql(sql).to_arrow_table())
    print("pandas" in sys.modules)
    """
)


def test_small_duckdb_results_build_rows_without_importing_pandas():
    out = subprocess.run(
        [sys.executable, "-c", _SMALL_READS], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "False", out.stderr


def test_small_result_rows_are_the_values_duckdb_rows_hold():
    con = duckdb.connect()
    con.execute(LOSSLESS_ARROW)
    sql = (
        "SELECT i::TINYINT a, i::UBIGINT u, i::FLOAT f, i % 3 = 0 b, i::VARCHAR s,"
        " (i / 4)::DECIMAL(10, 2) d FROM range(-5, 70) r(i) WHERE i >= 0"
    )
    assert arrow_rows(con.sql(sql).to_arrow_table()) == con.sql(sql).fetchall()


def test_sliced_and_chunked_columns_read_from_their_own_offset():
    table = pa.table(
        {
            "i": pa.chunked_array([pa.array([1, 2, 3], pa.int64()), pa.array([4, 5], pa.int64())]),
            "b": pa.chunked_array([pa.array([True, False, True]), pa.array([False, True])]),
            "f": pa.chunked_array([pa.array([0.5, 1.5, 2.5]), pa.array([3.5, 4.5])]),
        }
    ).slice(1, 3)
    assert arrow_rows(table) == [(2, False, 1.5), (3, True, 2.5), (4, False, 3.5)]


def test_large_result_rows_are_the_values_duckdb_rows_hold():
    con = duckdb.connect()
    con.execute(LOSSLESS_ARROW)
    sql = "SELECT i::BIGINT i, i::VARCHAR s, (i / 4)::DECIMAL(18, 2) d FROM range(5000) r(i)"
    rows = arrow_rows(con.sql(sql).to_arrow_table())
    assert rows == con.sql(sql).fetchall()
    assert rows[4999] == (4999, "4999", Decimal("1249.75"))
