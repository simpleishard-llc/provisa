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

import gc
import time

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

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


def _timed(texts: list[str]) -> list[float]:
    """The CPU time this thread spends hiding each text: the work done, not the wall clock, which
    counts the time other workers and processes on a loaded runner take from it (review 15's
    doubling check failed in Unit run 50422645674 on a load spike). A first, short text compiles
    the patterns, so the first measured text pays no setup."""
    took = []
    redaction.redact_statement(texts[0][:1_000], "acme", "sql")
    redaction.redact(texts[0][:1_000], "acme")
    gc.collect()
    gc.freeze()
    try:
        for text in texts:
            start = time.thread_time()
            redaction.redact_statement(text, "acme", "sql")
            redaction.redact(text, "acme")
            took.append(time.thread_time() - start)
    finally:
        gc.unfreeze()
    return took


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
def test_credential_calls_continued_literals_and_prose_cost_time_in_proportion(build):
    took = _timed([build(10_000), build(20_000)])
    assert not (took[1] > 3 * took[0] and took[1] > 0.3), took
