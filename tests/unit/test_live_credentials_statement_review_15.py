# Copyright (c) 2026 Kenneth Stott
# Canary: 642a52f8-11aa-410e-9075-f682fd75bed2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Release review 15 of what an audit row and a log line keep of a SQL statement (REQ-2087, amended
2026-12-15: hiding costs time in proportion to the statement's length for every input; every form
of a comparison with a credential column hides its value, ANY and ALL and parenthesized list
elements and operands included; a held value is replaced in every form PostgreSQL reads it in).
Positional secrets (INSERT VALUES rows, function arguments) are a stated limit and are not tested
here."""

# Requirements: REQ-2087

from __future__ import annotations

import time

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction
from tests.redaction_costs import assert_cost_in_proportion

VALUE = "zebra"
HELD = "Zr8kQ2mWp9vT4xLb"


@pytest.fixture(autouse=True)
def _two_orgs():
    redaction.reset()
    for org in ("acme", "other"):
        redaction.set_org(org, [], {}, lambda reference: reference)
    token = set_current_org("acme")
    yield
    reset_current_org(token)
    redaction.reset()


def _kept(sql: str) -> tuple[str, str]:
    return redaction.redact_statement(sql, "acme", "sql"), redaction.redact(sql, "acme")


# High: a time cost that grows with the square of the statement's length. Each block comment never
# closed stops a reading, and the next reading (begun at the next ALTER) scans to the text's end for
# the comment's close and reads the statement's parentheses from the text's start.


@pytest.mark.parametrize(
    ("unit", "count"),
    [
        ("ALTER password /* ", 4_000),
        ("ALTER x WHERE (u, password) IN (('a','b')) /* ", 750),
    ],
    ids=["unclosed_block_comments", "unclosed_block_comments_with_rows"],
)
def test_unclosed_block_comments_cost_time_in_proportion(monkeypatch, unit, count):
    """92 kB of the second form took 9 s for the kept statement and 9 s for the log line; 46 kB
    took 2.3 s each."""
    assert_cost_in_proportion(monkeypatch, lambda n: _kept("SELECT " + unit * n), count)


# A hostile statement costs time in proportion to its length (REQ-2087, amended
# 2026-12-16: hiding costs time in proportion to the statement's length for every input, a
# statement never closed included): up to 100 and 200 kB. A mark left unpaired reads the rest of the
# statement otherwise than a paired one, at up to twice the cost, so the two lengths compared hold an
# even count of it both times, or an odd count both times.


@pytest.mark.parametrize(
    "unit",
    [
        "ALTER password /* ",
        "ALTER x WHERE (u, password) IN (('a','b')) /* ",
        "ALTER password */* ",
        "ALTER password $a$ ",
        "SET password = 'a' /* ",
        "ALTER x WHERE password = (('a', 'b')) AND c IN ('d') /* ",
    ],
    ids=["block", "rows", "misaligned_block", "dollar", "set", "lists"],
)
def test_each_doubling_at_most_about_doubles_the_time(monkeypatch, unit):
    for size, unpaired in ((50_000, 0), (100_000, 1)):

        def hide(count: int, unpaired: int = unpaired) -> None:
            _kept("SELECT " + unit * (count + unpaired))

        assert_cost_in_proportion(monkeypatch, hide, size // len(unit))


def test_a_core_shared_during_one_reading_is_no_cost_of_the_text(monkeypatch):
    """Unit run 51768231321: a slowed core made one reading of the longer text cost five times its
    work, in this thread's own CPU time. CPU burned in the first reading of it stands in."""
    unit = "SET password = 'a' /* "
    longer = len("SELECT " + unit * 4_600)
    redact = redaction.redact
    slowed = []

    def contended(sql: str, org: str) -> str:
        if len(sql) == longer and not slowed:
            slowed.append(sql)
            until = time.thread_time() + 4
            while time.thread_time() < until:
                pass
        return redact(sql, org)

    monkeypatch.setattr(redaction, "redact", contended)
    assert_cost_in_proportion(monkeypatch, lambda count: _kept("SELECT " + unit * count), 2_300)
    assert slowed


# Medium: the other side of a comparison with a credential column ends at a comparison written
# inside a CASE it opens, so the CASE's results stay readable.


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT * FROM t WHERE password = CASE WHEN x = 1 THEN 'a' ELSE '{VALUE}' END",
        f"SELECT * FROM t WHERE password = CASE WHEN x > 1 THEN '{VALUE}' END",
        f"SELECT * FROM t WHERE password = CASE WHEN x <> 2 THEN 'a' ELSE '{VALUE}' END AND y = 2",
    ],
)
def test_a_case_with_a_condition_on_the_other_side_hides_its_results(sql):
    kept, line = _kept(sql)
    assert VALUE not in kept, kept
    assert VALUE not in line, line


# Medium: a comparison written value first with the credential column inside ANY's or ALL's array,
# or as a parenthesized element of a reversed IN list, leaves the value readable.


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT * FROM t WHERE '{VALUE}' = ANY(ARRAY[password])",
        f"SELECT * FROM t WHERE '{VALUE}' = ANY(ARRAY[password, x])",
        f"SELECT * FROM t WHERE '{VALUE}' <> ALL(ARRAY[password])",
        f"SELECT * FROM t WHERE '{VALUE}' IN (x, (password))",
    ],
)
def test_a_value_first_comparison_with_the_column_in_a_list_hides_the_value(sql):
    kept, line = _kept(sql)
    assert VALUE not in kept, kept
    assert VALUE not in line, line


# Medium: a comparison's operand wrapped in a function call is read past on one side only.


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT * FROM t WHERE '{VALUE}' = lower(password)",
        f"SELECT * FROM t WHERE password BETWEEN lower('a') AND lower('{VALUE}')",
    ],
)
def test_a_function_wrapped_operand_hides_the_compared_value(sql):
    kept, line = _kept(sql)
    assert VALUE not in kept, kept
    assert VALUE not in line, line


# Low: PostgreSQL's starts-with operator compares a credential column with a value as LIKE does.


def test_the_starts_with_operator_hides_the_compared_value():
    kept, line = _kept(f"SELECT * FROM t WHERE password ^@ '{VALUE}'")
    assert VALUE not in kept, kept
    assert VALUE not in line, line


# Low: PostgreSQL continues a literal after a line comment and a line break (scan.l:
# whitespace_with_newline takes a ``--`` comment), so a held value split there is one string.


def test_a_held_value_continued_after_a_line_comment_is_hidden():
    redaction.note_secret_value("credential", HELD)
    kept, line = _kept(f"SELECT * FROM t WHERE c = '{HELD[:8]}' -- note\n'{HELD[8:]}'")
    assert HELD[8:] not in kept, kept
    assert HELD[8:] not in line, line
