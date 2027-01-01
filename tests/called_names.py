# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 3b7f2d18-64ce-4a09-b5d1-87e0c92f4a6d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Statements that read a function's result by the name PostgreSQL gives it, where sqlglot reads
calls of several names as one node (REQ-2204). They read no table, so any engine runs them."""

from __future__ import annotations

_ROWS = "(SELECT 1 AS x, 'ab' AS a UNION ALL SELECT 2 AS x, 'cde' AS a) AS t"

#: Each call, and PostgreSQL's name of it (held to a real server by test_called_name_columns.py).
CALLS = {
    "now()": "now",
    "pg_catalog.now()": "now",
    "(now())": "now",
    "CAST(now() AS date)": "now",
    "variance(x)": "variance",
    "var_samp(x)": "var_samp",
    "variance(x) OVER ()": "variance",
    "char_length(a)": "char_length",
    "character_length(a)": "character_length",
}

SHAPES = {
    "alone": "SELECT {call} FROM {rows}",
    "column of a subquery": "SELECT s.{name} FROM (SELECT {call} FROM {rows}) AS s",
    "column of a CTE": "WITH s AS (SELECT {call} FROM {rows}) SELECT {name} FROM s",
    "star of a subquery": "SELECT * FROM (SELECT {call} FROM {rows}) AS s",
    "star of a CTE": "WITH s AS (SELECT {call} FROM {rows}) SELECT s.* FROM s",
    "column of a union": (
        "SELECT s.{name} FROM (SELECT {call} FROM {rows} UNION ALL SELECT {call} FROM {rows}) AS s"
    ),
    "sort key": "SELECT {call} FROM {rows} ORDER BY {name}",
    "group key": (
        "SELECT count(*) AS n FROM (SELECT {call} FROM {rows}) AS s GROUP BY {name} ORDER BY n"
    ),
    "scalar subquery": "SELECT (SELECT {call} FROM {rows} LIMIT 1)",
}


def statement(shape: str, call: str) -> str:
    return SHAPES[shape].format(call=call, name=CALLS[call], rows=_ROWS)


def expected(shape: str, call: str) -> list[str]:
    """PostgreSQL's names of the columns of :func:`statement`."""
    return ["n" if shape == "group key" else CALLS[call]]
