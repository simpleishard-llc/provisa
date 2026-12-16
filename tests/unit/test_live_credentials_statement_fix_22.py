# Copyright (c) 2026 Kenneth Stott
# Canary: b594d5d0-336c-4e44-8028-3760f2ffb7bb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Fix 22 of what a log line keeps of a SQL statement and of prose (REQ-2087, amended 2026-12-16
after review 19: the first-SQL-word boundary is a log line's, once per line; a line with no SQL word
naming a credential through an identifier and writing no prose key=value is a statement; in prose a
value directly after a credential word is hidden)."""

# Requirements: REQ-2087

from __future__ import annotations

import time

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

DIGITS = "73914826"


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
    "line",
    [
        f"sp_password NULL, {DIGITS}, 'sa'",
        f"dbo.change_password 1, {DIGITS}",
        f"ATTACH 'host=h' AS db (TYPE postgres, PASSWORD {DIGITS})",
        f"COPY users FROM 's3://b/k' CREDENTIALS 'x' TOKEN {DIGITS}",
    ],
    ids=["tsql_call_no_exec", "schema_call", "attach_option", "copy_token"],
)
def test_a_line_with_no_sql_word_naming_a_credential_by_identifier_is_a_statement(line):
    assert DIGITS not in redaction.redact(line, "acme")


@pytest.mark.parametrize(
    "line",
    [
        f"login failed password {DIGITS}; SELECT 1",
        f"token {DIGITS} executing: SELECT 1",
        f"password reset for 'bob' to {DIGITS}",
        f"user=bob password reset to {DIGITS}",
    ],
    ids=["after_password", "after_token", "to_in_clause", "to_beside_a_prose_pair"],
)
def test_a_value_in_prose_after_a_credential_word_is_hidden(line):
    assert DIGITS not in redaction.redact(line, "acme")


@pytest.mark.parametrize(
    ("line", "kept"),
    [
        ("max_tokens=4096 executing: SELECT 1", "4096"),
        ("personal-token-99", "99"),
        ("password authentication failed for user bob", "authentication"),
        ("attempt=2 token refreshed. retrying to 3 hosts", "3"),
    ],
    ids=["prose_pair", "hyphenated_word", "prose_word", "to_in_a_later_clause"],
)
def test_prose_keeps_what_follows_no_credential_word(line, kept):
    assert kept in redaction.redact(line, "acme")


def test_a_line_reads_in_time_linear_in_its_length():
    """Many credential words in prose, a literal naming one before each identifier: each word
    read a bounded number of times."""

    def seconds(n: int) -> float:
        line = "x 'password' token-1 " * n + "password reset to 5 " * n
        started = time.perf_counter()
        redaction.redact(line, "acme")
        return time.perf_counter() - started

    seconds(200)
    small, large = seconds(2_000), seconds(16_000)
    assert large < small * 8 * 4, (small, large)
