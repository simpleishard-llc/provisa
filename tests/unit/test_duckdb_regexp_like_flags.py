# Copyright (c) 2026 Kenneth Stott
# Canary: 437878f3-7721-41f2-bc40-ca4f8fb2067c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""regexp_like(string, pattern, flags) on DuckDB (REQ-2236, REQ-913): the flags reach DuckDB's
REGEXP_MATCHES as its options, and the call is strict as PostgreSQL's is, so NULL flags answer
NULL where DuckDB refuses NULL options ("Regex options field must not be NULL"). The pipeline's
tree keeps the flags that writing the statement as PostgreSQL text dropped."""

# Requirements: REQ-2236, REQ-913

from __future__ import annotations

import duckdb
import pytest
import sqlglot

from provisa.transpiler.transpile import transpile, transpile_to_duckdb


def _answer(sql: str) -> object:
    return duckdb.connect().execute(sql).fetchone()[0]  # type: ignore[index]


def test_flags_are_written_as_duckdb_options():
    written = transpile_to_duckdb("SELECT regexp_like('Abc', 'b', 'i') AS v", generated=False)
    assert "'i'" in written
    assert _answer(written) is True


def test_case_flag_from_the_tree_reaches_duckdb():
    tree = sqlglot.parse_one("SELECT regexp_like('ABC', 'b', 'i') AS v", read="postgres")
    assert _answer(transpile(tree, "duckdb", generated=False)) is True


@pytest.mark.parametrize(
    "sql",
    [
        'SELECT pg_catalog."regexp_like"(NULL::text, NULL::text, NULL::text) AS v',
        "SELECT regexp_like('a', 'b', NULL::text) AS v",
        "SELECT regexp_like('a', 'b', NULL) AS v",
    ],
)
def test_null_flags_answer_null_as_a_strict_call(sql: str):
    assert _answer(transpile_to_duckdb(sql, generated=False)) is None


def test_null_flags_from_the_tree_answer_null():
    tree = sqlglot.parse_one("SELECT regexp_like('a', 'b', NULL::text) AS v", read="postgres")
    assert _answer(transpile(tree, "duckdb", generated=False)) is None
