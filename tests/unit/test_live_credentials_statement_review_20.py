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
