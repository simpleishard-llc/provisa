# Copyright (c) 2026 Kenneth Stott
# Canary: 2e7b9d54-6a13-4c8f-b0e2-5d4a7c91f836
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""person_name(given, middle, family, suffix) (REQ-2281, REQ-2236): its translated SQL on every
dialect of the grid, and DuckDB executing it with NULL and empty parts."""

# Requirements: REQ-2281, REQ-2236

from __future__ import annotations

import duckdb
import pytest
import sqlglot

from provisa.transpiler.polyfill import GRID
from provisa.transpiler.polyfill.grid import DIALECTS
from provisa.transpiler.transpile import transpile

_CALL = "SELECT person_name(g, m, f, s) AS v FROM t"


def test_every_dialect_has_a_form() -> None:
    feature = next(f for f in GRID.features if f.name == "person_name")
    assert set(feature.read.rules[0].forms) == set(DIALECTS)


# PostgreSQL's own column is a source's dialect the translator leaves a statement alone for
# (function_macros.inline, NATIVE): its form is read from the grid.
@pytest.mark.parametrize("dialect", sorted(set(DIALECTS) - {"postgres"}))
def test_translated_on_every_dialect(dialect: str) -> None:
    sql = transpile(_CALL, dialect, generated=False)
    assert "person_name" not in sql.lower(), sql
    assert "TRIM" in sql.upper(), sql
    if dialect in ("db2", "saphana", "oracle", "redshift"):
        assert "||" in sql and "CONCAT" not in sql.upper(), sql  # two-argument CONCAT only
    for column in ("g", "m", "f", "s"):
        assert column in sql.lower(), sql


@pytest.fixture(scope="module")
def con() -> duckdb.DuckDBPyConnection:
    return duckdb.connect()


def _name(con: duckdb.DuckDBPyConnection, g: str, m: str, f: str, s: str) -> str | None:
    sql = transpile(f"SELECT person_name({g}, {m}, {f}, {s}) AS v", "duckdb", generated=False)
    return con.execute(sql).fetchone()[0]


@pytest.mark.parametrize(
    ("parts", "expected"),
    [
        (("'Ada'", "'Augusta'", "'Lovelace'", "'Jr.'"), "Ada Augusta Lovelace Jr."),
        (("'Ada'", "NULL", "'Lovelace'", "NULL"), "Ada Lovelace"),
        (("'Ada'", "''", "'Lovelace'", "''"), "Ada Lovelace"),
        (("NULL", "NULL", "'Lovelace'", "NULL"), "Lovelace"),
        (("'  Ada '", "'   '", "' Lovelace  '", "NULL"), "Ada Lovelace"),
        (("NULL", "NULL", "NULL", "NULL"), ""),
        (("''", "''", "''", "''"), ""),
        (("'Ada'", "NULL", "NULL", "'III'"), "Ada III"),
    ],
)
def test_duckdb_executes_with_null_and_empty_parts(
    con: duckdb.DuckDBPyConnection, parts: tuple[str, str, str, str], expected: str
) -> None:
    assert _name(con, *parts) == expected


def test_duckdb_over_a_table(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE t AS SELECT * FROM (VALUES "
        "('Ada', NULL, 'Lovelace', NULL), ('Alan', 'Mathison', 'Turing', ''), "
        "(NULL, NULL, NULL, NULL)) AS x(g, m, f, s)"
    )
    rows = con.execute(transpile(f"{_CALL} ORDER BY 1", "duckdb", generated=False)).fetchall()
    assert [r[0] for r in rows] == ["", "Ada Lovelace", "Alan Mathison Turing"]


def test_postgres_form_is_the_grid_form() -> None:
    node = sqlglot.parse_one("person_name(g, m, f, s)", dialect="postgres")
    applied = GRID.read(node, "postgres")
    assert applied is not None and applied.feature.name == "person_name"
    assert isinstance(applied.form, str) and "TRIM" in applied.form
