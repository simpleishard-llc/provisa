# Copyright (c) 2026 Kenneth Stott
# Canary: 474acd9c-6d6a-48f7-b040-6df870d6fc68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Release review 20 of what an audit row and a log line keep of a SQL statement (REQ-2087, amended
2026-12-16 after review 16: a statement names a credential field when any string literal in it
contains a credential word, the literal read as the dialect reads it)."""

# Requirements: REQ-2087

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction
from tests import frozen_heap
from tests.redaction_costs import assert_cost_in_proportion

DIGITS = "73914826"
VALUE = "Zq7plainVal9"


@pytest.fixture(autouse=True)
def _two_orgs():
    redaction.reset()
    for org in ("acme", "other"):
        redaction.set_org(org, [], {}, lambda reference: reference)
    token = set_current_org("acme")
    yield
    reset_current_org(token)
    redaction.reset()


# Postgres joins two string constants separated only by whitespace holding a line break (a line
# comment may stand before the break) into one constant: ``'tok'\n'en'`` is the literal ``'token'``.
# The held-value reader joins them (_JOINED_STRINGS); the credential-word reader does not, so the
# statement's other literals stay in both the kept statement and the log line.


@pytest.mark.parametrize(
    "spelling",
    [
        "'tok'\n'en'",
        "'pa'\n'ssword'",
        "'sec' -- split\n'ret'",
        "'tok'\r'en'",
        "E'tok'\n'en'",
    ],
    ids=["line_feed", "password", "comment_before_break", "carriage_return", "e_literal"],
)
@pytest.mark.parametrize("value", [VALUE, DIGITS], ids=["string", "number"])
def test_a_credential_word_spelled_across_continued_literals_names_the_field(spelling, value):
    literal = value if value == DIGITS else f"'{value}'"
    sql = f"SELECT * FROM settings WHERE k = {spelling} AND v = {literal}"
    kept = redaction.redact_statement(sql, "acme", "sql")
    line = redaction.redact(sql, "acme")
    assert value not in kept, kept
    assert value not in line, line


# A call whose name holds a credential word is a statement whatever prose key=value pairs the line
# holds and wherever it stands; before, a prose key=value or a later SQL word left its numbers.


@pytest.mark.parametrize(
    "line",
    [
        f"request_id=7 sp_password NULL, {DIGITS}",
        f"source=mssql1 sp_password NULL, {DIGITS}, 'sa'",
        f"password_reset({DIGITS}) then SELECT 1",
        f"job=nightly password_reset({DIGITS})",
    ],
    ids=["prose_pair_before", "prose_pair_and_literal", "sql_word_after", "prose_pair_call"],
)
def test_a_call_named_for_a_credential_is_a_statement_wherever_it_stands(line):
    assert DIGITS not in redaction.redact(line, "acme")
    assert DIGITS not in redaction.redact_statement(line, "acme", "sql")


def test_a_call_named_for_a_credential_hides_its_literals():
    line = f"source=mssql1 sp_password NULL, {DIGITS}, '{VALUE}'"
    assert VALUE not in redaction.redact(line, "acme")
    assert VALUE not in redaction.redact_statement(line, "acme", "sql")


def test_prose_numbers_before_a_credential_call_stay():
    assert "request_id=7 " in redaction.redact(f"request_id=7 sp_password NULL, {DIGITS}", "acme")


# In a prose clause holding a credential word, a value after =, :, is or was is hidden as one
# after to is.


@pytest.mark.parametrize(
    "line",
    [
        f"password for bob = {DIGITS}",
        f'password for bob is "{DIGITS}"',
        f"user=bob the token was {DIGITS}",
        f"user=bob changed password: old {DIGITS}",
    ],
    # A prose key=value keeps the line from being read as a statement, so only the prose reader
    # hides the value.
    ids=["equals", "is_quoted", "was", "colon"],
)
def test_a_prose_value_after_a_mark_in_a_credential_clause_is_hidden(line):
    assert DIGITS not in redaction.redact(line, "acme")


def test_a_prose_value_in_another_clause_stays():
    assert "3 times" in redaction.redact("password for bob is expired; retried 3 times", "acme")


@pytest.mark.parametrize(
    "build",
    [
        lambda n: "k=1 " + "sp_password NULL, 7 " * n,
        lambda n: "k=1 " + "password" * n + " 7",
        lambda n: "SELECT 'tok'\n" + "'en'\n" * n,
        lambda n: "password for bob is " + "x " * n + "7",
    ],
    ids=["calls", "one_long_name", "continued_literals", "prose_clause"],
)
def test_credential_calls_continued_literals_and_prose_cost_time_in_proportion(monkeypatch, build):
    def hide(n: int) -> None:
        text = build(n)
        redaction.redact_statement(text, "acme", "sql")
        redaction.redact(text, "acme")

    assert_cost_in_proportion(monkeypatch, hide, 10_000)


def _costing(monkeypatch, seconds):
    """A text of ``n`` units whose hiding takes ``seconds(n)`` of this thread's CPU, every time."""
    spent = 0.0

    def hide(n: int) -> None:
        nonlocal spent
        spent += seconds(n)

    monkeypatch.setattr(frozen_heap, "time", SimpleNamespace(thread_time=lambda: spent))
    return hide


def test_a_runner_slowed_throughout_is_no_cost_of_the_text(monkeypatch):
    """Unit run 52246959014: the least of three readings of 10 000 and 20 000 continued literals
    was 0.556 and 1.976 s, where the calls redaction makes, and its time on an idle core, double
    exactly. The runner's other cores were busy throughout, so every reading of the longer text
    took 1.78 times its work."""
    hide = _costing(monkeypatch, lambda n: n * 0.0000556 * (1.78 if n == 20_000 else 1))
    assert_cost_in_proportion(monkeypatch, hide, 10_000)


def test_a_square_of_twice_the_proportional_cost_is_over_the_bound(monkeypatch):
    """What the bound catches: a part that grows with the square of the text, once it costs over
    twice what the rest does."""
    hide = _costing(monkeypatch, lambda n: n / 20_000 + 2.1 * (n / 20_000) ** 2)
    with pytest.raises(AssertionError):
        assert_cost_in_proportion(monkeypatch, hide, 10_000)
