# Copyright (c) 2026 Kenneth Stott
# Canary: 5f0c1f0e-6f0b-4d0c-9a51-2b7f0f6c1d11
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Probe, to be removed: the type CockroachDB names of a cursor's column."""

import os

import psycopg2
import pytest

pytestmark = [pytest.mark.integration, pytest.mark.requires_cockroachdb]


def test_probe():
    con = psycopg2.connect(
        host="localhost", port=int(os.environ["COCKROACHDB_PORT"]), dbname="defaultdb", user="root"
    )
    said = []
    with con.cursor() as cur:
        cur.execute("CREATE TABLE IF NOT EXISTS probe_iv (a interval[], b int[], c date[], d text)")
        cur.execute(
            "INSERT INTO probe_iv VALUES (ARRAY[interval '3 mons'], ARRAY[1], ARRAY[date '2024-01-02'], 'x')"
        )
    con.commit()
    for sql in (
        "SELECT ARRAY[interval '3 mons', NULL], ARRAY[1], ARRAY[1.5], ARRAY[date '2024-01-02']",
        "SELECT a, b, c, d FROM probe_iv",
        "SELECT version()",
    ):
        for name in (None, "c1"):
            cur = con.cursor(name)
            cur.execute(sql)
            row = cur.fetchone()
            said.append(f"{name} {sql}: {row} {[d[1] for d in cur.description]}")
            cur.close()
            con.rollback()
    raise AssertionError("\n".join(said))
