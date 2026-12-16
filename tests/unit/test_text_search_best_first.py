# Copyright (c) 2026 Kenneth Stott
# Canary: 79e1a742-0c98-40f1-9267-68a9055dff86
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282: the keyword read returns the rows that match the most words first. The read is a
tree every engine reads: here it runs on an in-process DuckDB, where the row holding every word
sits behind more rows holding one word than the read may return.
tests/integration/test_search_text_on_stores.py runs it on each engine CI runs."""

# Requirements: REQ-2282

from __future__ import annotations

import duckdb
import pytest
from sqlglot import exp

from provisa.vector.text_embedding import Companion
from provisa.vector.text_search import SearchColumn, _keyword_read, keyword_score, words

QUESTION = "late deliveries warehouse"
#: More rows holding one word than the read returns, then the rows holding two and three.
ONE_WORD = 50
LIMIT = 5


def _column(keys: tuple[str, ...] = ("id",)) -> SearchColumn:
    return SearchColumn(
        companion=Companion(table_id=1, domain_id="d", table_name="notes", column_name="body"),
        domain="d",
        table="notes",
        column="body",
        table_ref=exp.to_table("notes"),
        column_sql=exp.column("body"),
        key_sql=tuple(exp.column(k) for k in keys),
        state="plain",
        source="src",
    )


@pytest.fixture
def notes():
    con = duckdb.connect()
    con.execute("CREATE TABLE notes (id INTEGER, body TEXT)")
    rows = [(i, f"note {i} was late") for i in range(1, ONE_WORD + 1)]
    rows += [
        (ONE_WORD + 1, "Late delivery again"),
        (ONE_WORD + 2, "the warehouse logged LATE DELIVERIES twice"),
        (ONE_WORD + 3, "a delivery for the warehouse"),
    ]
    con.executemany("INSERT INTO notes VALUES (?, ?)", rows)
    yield con
    con.close()


def _read(con: duckdb.DuckDBPyConnection, limit: int = LIMIT) -> list[tuple]:
    sql = _keyword_read(_column(), words(QUESTION), limit).sql(dialect="duckdb")
    return con.execute(sql).fetchall()


def test_the_row_holding_every_word_comes_first(notes):
    rows = _read(notes)
    assert rows[0] == (ONE_WORD + 2, "the warehouse logged LATE DELIVERIES twice")


def test_rows_come_by_how_many_words_they_hold_then_by_key(notes):
    rows = _read(notes)
    assert [r[0] for r in rows] == [ONE_WORD + 2, ONE_WORD + 1, ONE_WORD + 3, 1, 2]
    held = [keyword_score(text, words(QUESTION)) for _, text in rows]
    assert held == sorted(held, reverse=True)


def test_the_same_rows_answer_every_time(notes):
    assert _read(notes, 10) == _read(notes, 10)


def test_a_key_of_several_columns_orders_ties_by_each(notes):
    sql = _keyword_read(_column(("region", "id")), words(QUESTION), LIMIT).sql(dialect="postgres")
    assert sql.endswith("DESC NULLS LAST, region ASC, id ASC LIMIT 5")


def test_a_word_is_counted_once_whichever_of_its_forms_the_text_holds(notes):
    """delivery and deliveries are one word: a text holding both counts it once."""
    notes.execute("INSERT INTO notes VALUES (0, 'delivery after delivery, deliveries late')")
    rows = _read(notes)
    assert rows[0][0] == ONE_WORD + 2
    assert rows[1][0] == 0
