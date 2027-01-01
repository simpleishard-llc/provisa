# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 8d7debfd-756d-4f7f-85ae-64b780850e15
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A write led by WITH on DuckDB, which cannot run one, is written in two steps (REQ-039). A
statement reading the rows it writes is answered as PostgreSQL answers it (lead decision
2026-12-19): the two steps run on DuckDB as the pipeline sends them, then the statement's own
query is read over the rows written (keyed_writes.answer), each in its served, masked form and
inside the role's row rules. What PostgreSQL answers in one statement is
tests/unit/test_write_admission.py's."""

# Requirements: REQ-039, REQ-1366

from __future__ import annotations

from typing import Any

import pytest

from provisa.security.masking import MaskingRule, MaskType
from tests.sql_text import apply_governance
from tests.unit.test_write_admission import _granted_beyond_reads

_ROWS = [(1, "east", "a"), (2, "west", "b"), (3, "east", "c")]


def _bound(statement: Any, values: list | None) -> str:
    """``statement`` as DuckDB is handed it: its ``$n`` bound to ``values``."""
    import sqlglot.expressions as exp

    from provisa.transpiler.transpile import transpile

    tree = statement.copy()
    for node in list(tree.find_all(exp.Parameter)):
        assert values is not None
        node.replace(exp.convert(values[int(node.name) - 1]))
    return transpile(tree, "duckdb", generated=False)


def _written_on_duckdb(governed: str) -> tuple[list[str], list[tuple], list[tuple]]:
    """The two steps of ``governed`` run on a DuckDB holding ``sales.orders``: the statement's
    answer (its column names and rows) and every row of the table after it."""
    import duckdb
    import sqlglot

    from provisa.pgwire.keyed_writes import answer, split, writes

    con = duckdb.connect()
    try:
        con.execute("CREATE SCHEMA sales")
        con.execute("CREATE TABLE sales.orders (id BIGINT PRIMARY KEY, region TEXT, note TEXT)")
        con.executemany("INSERT INTO sales.orders VALUES (?, ?, ?)", _ROWS)
        two = split(sqlglot.parse_one(governed, read="postgres"))
        keys = con.execute(_bound(two.read, None)).fetchall() if two.read is not None else None
        returned: list[tuple] = []
        for statement, values in writes(two, keys):
            returned.extend(con.execute(_bound(statement, values)).fetchall())
        names, rows = answer(two, returned, None, keys)
        after = con.execute("SELECT * FROM sales.orders ORDER BY id").fetchall()
        return names, rows, after
    finally:
        con.close()


_WRITES = [
    "WITH w AS (UPDATE sales.orders SET note = 'x' WHERE id IN (SELECT id FROM sales.orders) "
    "RETURNING id, note) ",
    "WITH w AS (UPDATE sales.orders SET note = 'x' WHERE id > 0 RETURNING id, note) ",
]


@pytest.mark.parametrize("write", _WRITES)
@pytest.mark.parametrize(
    ("read", "names", "answered"),
    [
        ("SELECT id FROM w ORDER BY id", ["id"], [(1,), (3,)]),
        ("SELECT id FROM w AS x(note, id) ORDER BY id", ["id"], [("x",), ("x",)]),
        ("SELECT count(*) AS n, max(id) AS top FROM w", ["n", "top"], [(2, 3)]),
        ("SELECT id FROM w WHERE id > 1", ["id"], [(3,)]),
        ("SELECT id FROM w ORDER BY id DESC LIMIT 1", ["id"], [(3,)]),
        (
            "SELECT id, row_number() OVER (ORDER BY id DESC) AS r FROM w ORDER BY id",
            ["id", "r"],
            [(1, 2), (3, 1)],
        ),
    ],
)
def test_duckdb_answers_a_read_of_the_rows_written_as_postgresql_does(write, read, names, answered):
    governed = apply_governance(write + read, _granted_beyond_reads(two_steps=True))
    got_names, rows, after = _written_on_duckdb(governed)
    assert (got_names, rows) == (names, answered)
    # The read rule keeps the west order out of the write.
    assert after == [(1, "east", "x"), (2, "west", "b"), (3, "east", "x")]


@pytest.mark.parametrize("write", _WRITES)
def test_duckdb_reads_the_rows_written_masked(write):
    gov = _granted_beyond_reads(two_steps=True)
    gov.masking_rules = {
        (1, "note"): (MaskingRule(mask_type=MaskType.constant, value="***"), "varchar")
    }
    governed = apply_governance(write + "SELECT max(note) AS m, count(*) AS n FROM w", gov)
    names, rows, _after = _written_on_duckdb(governed)
    assert (names, rows) == (["m", "n"], [("***", 2)])
