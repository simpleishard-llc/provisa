# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0e7c2a-9d41-4f63-a8e2-71c4d9f30b6e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Exasol's error, once ``security.source_errors`` tells it, keeps Exasol's code: its websocket
DBAPI driver's own error is empty, and pyexasol's beneath it, its cause, carries Exasol's code and
text (``pg_error.driver_sqlstate``). The told error keeps no cause, so it was told with no
SQLSTATE: the client read XX000, with an empty message where the statement's values are its own
(functions conformance run 52054943529: exasol's edge calls of class 22 raised as XX000)."""

# Requirements: REQ-2087, REQ-2167

from __future__ import annotations

import pytest
import sqlglot

from provisa.core.pg_error import MARK, postgres_error, raised_text
from provisa.pgwire.server import _sqlstate_of
from provisa.security.source_errors import _CONVERTED, told
from provisa.transpiler.bind_style import BoundStatement
from tests.unit.pgwire.test_driver_sqlstate import _exasol_chain

#: A statement whose every value is its own: it reads no relation.
_OWN = BoundStatement(
    "SELECT 12.34 / 0 AS v", (), None, lowered=sqlglot.parse_one("SELECT 12.34 / 0 AS v")
)
#: A statement that reads a row a role's rules may filter out.
_READS = BoundStatement(
    "SELECT a FROM t", (), None, lowered=sqlglot.parse_one("SELECT a FROM t"), of_a_role=True
)
_CAST = "data exception - invalid character value for cast; Value: 'hidden' in cast of expression"


def _chains(code: str, text: str, query: str = "SELECT 1") -> list[Exception]:
    """The error under SQLAlchemy's, and the websocket driver's alone (a raw DBAPI cursor's)."""
    wrapped = _exasol_chain(code, text, query)
    return [wrapped, getattr(wrapped, "orig")]


@pytest.mark.parametrize("shape", [0, 1])
@pytest.mark.parametrize(
    ("code", "text", "sqlstate"),
    [
        ("22012", "data exception - division by zero", "22012"),
        ("22018", _CAST, "22018"),
        ("22002", "VM error: user function failed", "38000"),
    ],
)
def test_a_statement_of_its_own_values_is_told_exasol_s_code_and_text(shape, code, text, sqlstate):
    err = told(_chains(code, text)[shape], _OWN)
    assert (_sqlstate_of(err), str(err)) == (sqlstate, text)
    answered = postgres_error(err)
    assert answered is not None
    assert (answered.sqlstate, str(answered)) == (sqlstate, text)


@pytest.mark.parametrize("shape", [0, 1])
@pytest.mark.parametrize(
    ("code", "text", "sqlstate", "words"),
    [
        ("22012", "data exception - division by zero", "22012", "division by zero"),
        # A value a cast refused is told alike on every engine, its type and value unread.
        ("22018", _CAST, "22018", _CONVERTED),
    ],
)
def test_a_statement_over_rows_is_told_exasol_s_code_by_its_condition(
    shape, code, text, sqlstate, words
):
    err = told(_chains(code, text)[shape], _READS)
    assert (_sqlstate_of(err), str(err)) == (sqlstate, words)
    assert "hidden" not in f"{err}{err!r}{err.args}"


@pytest.mark.parametrize("shape", [0, 1])
def test_a_mark_in_the_statement_exasol_repeats_is_not_read(shape):
    """pyexasol's verbose text repeats the statement, whose marks a form wrote and did not raise:
    Exasol's own code is told."""
    query = (
        f"SELECT CASE WHEN a = 0 THEN '{raised_text('22003', 'input is out of range')}' END FROM t"
    )
    err = told(_chains("22012", "data exception - division by zero", query)[shape], _READS)
    assert (_sqlstate_of(err), str(err)) == ("22012", "division by zero")


@pytest.mark.parametrize("shape", [0, 1])
def test_a_mark_exasol_raised_is_read(shape):
    """Read where the statement sent writes the mark with its SQLSTATE: a form's provisa_raise."""
    sql = f"SELECT CAST(provisa_raise('{MARK} 22003', 'input is out of range') AS INT) FROM t"
    writes = BoundStatement(sql, (), None, lowered=sqlglot.parse_one(sql), of_a_role=True)
    raised = raised_text("22003", "input is out of range")
    err = told(_chains("22002", f"VM error: {raised}")[shape], writes)
    assert (_sqlstate_of(err), str(err)) == ("22003", "input is out of range")


@pytest.mark.parametrize("shape", [0, 1])
def test_a_mark_exasol_raised_of_a_statement_writing_none_is_not_read(shape):
    """A role's statement that writes no mark: the mark is a value's (a row's, raised by a
    function of the source's), and Exasol's own code is told."""
    raised = raised_text("22003", "input is out of range")
    err = told(_chains("22002", f"VM error: {raised}")[shape], _READS)
    assert _sqlstate_of(err) == "38000"
    assert "input is out of range" not in f"{err}{err!r}{err.args}"
