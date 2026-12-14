# Copyright (c) 2026 Kenneth Stott
# Canary: 44d71cef-a2b9-4778-829b-2809a2653cef
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A query that cannot open one of its files fails, and the process that ran it goes on serving.

DuckDB 2.0 opens a scan's files ahead of reading them (``read_ahead_depth``, new in 2.0). A recursive
query, which is how a Cypher variable-length path runs, that could not open one of them ended the
whole process with a segmentation fault, or never returned: every org's queries went with it. Seen
as a lost worker in the unit tests (run 49210347377). Every DuckDB Provisa opens has it off."""

# Requirements: REQ-862, REQ-2006

from __future__ import annotations

import subprocess
import sys

import pytest

from provisa.core import engine_memory

pytestmark = pytest.mark.unit

# With read-ahead on, every process died within 1,100 of these queries, most within 110 (DuckDB 2.0.0).
# The thread counts are a 16-processor server's, named so a smaller machine meets the same races.
_QUERIES = 2000

# Run in a process of its own: what it guards against takes the process down.
_READS = """
import os, sys
import duckdb
from provisa.core import engine_memory

folder, queries = sys.argv[1], int(sys.argv[2])
con = engine_memory.connect(extra={"threads": 16, "async_threads": 64})
for n in range(20):
    con.execute(f"COPY (SELECT {n} AS id, 'x' AS v) TO '{folder}/f{n:02}.parquet' (FORMAT parquet)")
con.execute(f"CREATE VIEW t AS SELECT DISTINCT ON (id) * FROM read_parquet('{folder}/*.parquet')")
os.chmod(f"{folder}/f18.parquet", 0)
refused = 0
for _ in range(queries):
    try:
        con.execute(
            "WITH RECURSIVE r(n) AS (SELECT 0::BIGINT UNION ALL "
            "SELECT r.n + 1 FROM r JOIN t ON t.id = r.n + 1 WHERE r.n < 3) SELECT count(*) FROM r"
        ).fetchall()
    except duckdb.IOException as e:
        assert "Cannot open file" in str(e) and "f18.parquet" in str(e), e
        refused += 1
os.chmod(f"{folder}/f18.parquet", 0o600)
print(refused, con.execute("SELECT count(*) FROM t").fetchall())
"""


def test_a_recursive_query_that_cannot_open_a_file_fails_and_the_process_goes_on(tmp_path):
    ran = subprocess.run(
        [sys.executable, "-c", _READS, str(tmp_path), str(_QUERIES)],
        capture_output=True,
        text=True,
        timeout=200,
    )
    assert ran.returncode == 0, (ran.returncode, ran.stderr[-2000:])
    # Each query was refused by name, and the same connection reads the folder once it can.
    assert ran.stdout.split("\n")[0] == f"{_QUERIES} [(20,)]"


@pytest.mark.parametrize("extra", [None, {"memory_limit": "256MiB", "threads": 2}])
def test_every_database_provisa_opens_reads_no_file_ahead(extra):
    con = engine_memory.connect(extra=extra)
    try:
        setting = "SELECT current_setting('read_ahead_depth')"
        assert engine_memory.first_row(con.execute(setting)) == (0,)
        assert engine_memory.first_row(con.cursor().execute(setting)) == (0,)
    finally:
        con.close()
