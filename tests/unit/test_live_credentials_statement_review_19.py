# Copyright (c) 2026 Kenneth Stott
# Canary: 78de6f75-9950-4abf-b5e9-6e11b9b525cd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Release review 19 of what an audit row and a log line keep of a SQL statement (REQ-2087, amended
2026-12-16 after review 18: every literal of a statement naming a credential field is hidden,
numbers included; only in a log line does the statement begin at its first SQL word, so numbers in
prose before it stay)."""

# Requirements: REQ-2087

from __future__ import annotations

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

DIGITS = "73914826"
VALUE = "Zq7hunter2Xy"


@pytest.fixture(autouse=True)
def _two_orgs():
    redaction.reset()
    for org in ("acme", "other"):
        redaction.set_org(org, [], {}, lambda reference: reference)
    token = set_current_org("acme")
    yield
    reset_current_org(token)
    redaction.reset()


@pytest.mark.parametrize(
    "sql",
    [
        f"sp_password NULL, {DIGITS}, 'sa'",
        f"dbo.change_password 1, {DIGITS}",
        f"ATTACH 'host=h' AS db (TYPE postgres, PASSWORD {DIGITS})",
        f"COPY users FROM 's3://b/k' CREDENTIALS 'x' TOKEN {DIGITS}",
        f"password: {DIGITS} SELECT 1",
    ],
    ids=["tsql_call_no_exec", "schema_call", "attach_option", "copy_token", "before_select"],
)
def test_a_kept_statement_hides_every_number_whatever_its_first_word(sql):
    """The first-SQL-word boundary is a log line's: a kept statement is all statement, so a number
    in one naming a credential is hidden wherever it stands."""
    kept = redaction.redact_statement(sql, "acme", "sql")
    assert DIGITS not in kept, kept


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT 1; sp_password NULL, {DIGITS}, 'sa'",
        f"SELECT 1; dbo.change_password 1, {DIGITS}",
    ],
    ids=["tsql_call_no_exec", "schema_call"],
)
def test_after_a_lines_first_sql_word_every_statement_hides_its_numbers(sql):
    """Once a line's SQL has begun, a later statement naming a credential is no prose: its numbers
    are literals, as its strings are."""
    kept = redaction.redact_statement(sql, "acme", "sql")
    line = redaction.redact(sql, "acme")
    assert DIGITS not in kept, kept
    assert DIGITS not in line, line


@pytest.mark.parametrize(
    "value",
    [DIGITS, VALUE],
    ids=["number", "word"],
)
def test_a_credential_after_a_stray_quote_reads_the_same_kept_and_logged(value):
    """A statement that does not lex reads the same in the kept statement and the log line."""
    sql = f"UPDATE users SET note = 'x WHERE password = {value}"
    kept = redaction.redact_statement(sql, "acme", "sql")
    line = redaction.redact(sql, "acme")
    assert value not in line, line
    assert value not in kept, kept
