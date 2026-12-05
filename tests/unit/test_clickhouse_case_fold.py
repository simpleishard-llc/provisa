# Copyright (c) 2026 Kenneth Stott
# Canary: f56d8d42-ddf9-438e-967d-f0e277176b0c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
"""PostgreSQL's lower() and upper() fold every letter; ClickHouse's lower() and upper() fold ASCII
alone, and lowerUTF8()/upperUTF8() fold every letter (REQ-2236)."""

import pytest
import sqlglot

from provisa.transpiler.transpile import transpile


@pytest.mark.parametrize(
    ("statement", "written"),
    [
        ("SELECT lower('ÖBB Газпром')", "lowerUTF8('ÖBB Газпром')"),
        ("SELECT upper('öbb газпром')", "upperUTF8('öbb газпром')"),
        ("SELECT lower(upper(name)) FROM t", "lowerUTF8(upperUTF8(name))"),
    ],
)
def test_clickhouse_folds_every_letter(statement: str, written: str) -> None:
    sql = transpile(statement, "clickhouse", generated=False)
    assert written in sql
    assert "LOWER(" not in sql.upper().replace("LOWERUTF8(", "")
    assert "UPPER(" not in sql.upper().replace("UPPERUTF8(", "")


def test_clickhouse_fold_in_a_filter() -> None:
    sql = transpile(
        "SELECT id FROM t WHERE lower(name) = lower('ÖBB')", "clickhouse", generated=False
    )
    assert sql.count("lowerUTF8(") == 2


def test_clickhouse_fold_written_from_any_tree() -> None:
    """A Lower node any step builds is written in the Unicode form, not only a parsed one."""
    tree = sqlglot.exp.select(sqlglot.exp.Lower(this=sqlglot.exp.column("name"))).from_("t")
    assert "lowerUTF8(name)" in tree.sql(dialect="clickhouse")


@pytest.mark.parametrize("dialect", ["duckdb", "trino", "postgres"])
def test_other_dialects_keep_lower(dialect: str) -> None:
    sql = transpile("SELECT lower(name) FROM t", dialect, generated=False)
    assert "UTF8" not in sql.upper()
