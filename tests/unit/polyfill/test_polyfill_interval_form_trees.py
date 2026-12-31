# Copyright (c) 2026 Kenneth Stott
# Canary: 5b9e2c47-81d3-4f6a-a0c5-3e7d14b8f962
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: the interval forms on ClickHouse (polyfill.intervals) are built as trees: each form's
text is a constant parsed once, its holes taking nodes (a held interval, a let's name, a number's
literal), and they write what they wrote when they were built as SQL text and parsed.

The fixture holds, for every interval statement of the interval, polyfill and pgwire unit tests'
sources, a digest (sha256, its first 20 hex digits) of its answer on ClickHouse, DuckDB and Trino
as transpiled at 19c2b96ca8, before the change: an error's answer is its type and text. The answers
that raise with an end mark since, or name an unaliased result that raises (REQ-2087), were recorded
again with that alone changed; so was DuckDB's answer of ``now()``, whose clock is written as a call
since, not as the keyword (REQ-039); so were DuckDB's three answers of a justify of a subquery, whose
form is a subquery of a CASE that is named as PostgreSQL names one ending in a call's element, by the
call (REQ-2204): a name nothing reads. A digest is of the answer as any process writes it: the mark a
form raises with holds a secret of this one."""

# Requirements: REQ-039, REQ-913, REQ-2087, REQ-2204, REQ-2236

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
import sqlglot.expressions as exp

from provisa.core.pg_error import as_any_process_writes
from provisa.transpiler.polyfill import intervals
from provisa.transpiler.transpile import transpile

_BEFORE = json.loads(
    (Path(__file__).with_name("fixtures") / "interval_forms_before_trees.json").read_text("utf-8")
)
_CASES = [
    (dialect, statement, digests[at])
    for statement, digests in _BEFORE["answers"].items()
    for at, dialect in enumerate(_BEFORE["dialects"])
]


def _answer(statement: str, dialect: str) -> str:
    try:
        return transpile(statement, dialect, generated=False)
    except Exception as error:  # noqa: BLE001 -- the fixture records a refusal by its type and text
        return "ERR " + type(error).__name__ + ": " + str(error)[:300]


@pytest.mark.parametrize(("dialect", "statement", "want"), _CASES)
def test_the_forms_write_what_they_wrote(dialect, statement, want):
    answer = as_any_process_writes(_answer(statement, dialect))
    assert hashlib.sha256(answer.encode()).hexdigest()[:20] == want, answer[:2000]


def test_a_literal_is_its_fields_as_number_literals():
    """An interval literal's fields are literal nodes in the form's holes, a negative one a minus
    of its literal, as ClickHouse's parser reads it."""
    held = intervals._literal(14, -3, 5_000_000)
    numbers = [node for node in held.find_all(exp.Literal, bfs=False) if not node.is_string]
    assert [n.this for n in numbers] == ["14", "3", "5000000"]
    assert isinstance(numbers[1].parent, exp.Neg)
    assert held.sql(dialect="clickhouse") == (
        "tuple(toNullable(toInt32(14)), toNullable(toInt32(-3)), toNullable(toInt64(5000000)))"
    )


def test_a_let_reads_its_names_as_identifiers():
    """A let is a lambda over one-element arrays whose body reads each name as the parser reads a
    lambda's parameter: an identifier, never a column."""
    sql = intervals._Sql()
    held = intervals._literal(0, 1, 0)
    tree = sql.let([held], lambda x: intervals._field(x, 2))
    (lambda_,) = tree.find_all(exp.Lambda)
    assert [p.name for p in lambda_.expressions] == ["provisa_iv1"]
    assert not list(lambda_.this.find_all(exp.Column))
    assert tree.sql(dialect="clickhouse") == (
        "arrayElement(arrayMap(provisa_iv1 -> tupleElement(provisa_iv1, 2), "
        "[tuple(toNullable(toInt32(0)), toNullable(toInt32(1)), toNullable(toInt64(0)))]), 1)"
    )
