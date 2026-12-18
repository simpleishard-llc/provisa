# Copyright (c) 2026 Kenneth Stott
# Canary: 05fa22a5-b0b5-4f29-a63c-8f16846d7c82
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Release review 18 of what an audit row and a log line keep of a SQL statement (REQ-2087, amended
2026-12-16 after reviews 15 and 16: a statement names a credential field when any identifier or
any string literal in it contains a credential word, api key among them, in any case or spelling;
then every literal in it is hidden in both the kept statement and the log line, whatever form the
comparison, list or row takes; a value made only of digits is a credential too)."""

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


def _kept(sql: str) -> tuple[str, str]:
    return redaction.redact_statement(sql, "acme", "sql"), redaction.redact(sql, "acme")


@pytest.mark.parametrize(
    "sql",
    [
        f"INSERT INTO users (name, password) VALUES ('bob', {DIGITS})",
        f"SELECT * FROM users WHERE password IN ({DIGITS}, 1)",
        f"UPDATE users SET password1 = {DIGITS}",
        f"SELECT * FROM users WHERE password_hash = {DIGITS}",
        f"SELECT * FROM users WHERE dbPass = {DIGITS}",
    ],
    ids=["values_row", "in_list", "password1", "password_hash", "dbpass"],
)
def test_a_numeric_literal_in_a_statement_naming_a_credential_is_hidden(sql):
    kept, line = _kept(sql)
    assert DIGITS not in kept, kept
    assert DIGITS not in line, line


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT * FROM t WHERE \"api key\" = '{VALUE}'",
        f"SELECT * FROM t WHERE k = 'api key' AND v = '{VALUE}'",
        f"SELECT * FROM t WHERE k = 'API Key' AND v = '{VALUE}'",
    ],
    ids=["quoted_name", "literal", "literal_mixed_case"],
)
def test_api_key_written_with_a_space_names_a_credential(sql):
    kept, line = _kept(sql)
    assert VALUE not in kept, kept
    assert VALUE not in line, line


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT * FROM t WHERE k = 'p\\assword' AND v = '{VALUE}'",
        f'SELECT * FROM t WHERE k = "p\\assword" AND v = "{VALUE}"',
    ],
    ids=["single_quoted", "double_quoted"],
)
def test_a_mysql_escape_spelling_a_credential_word_names_it_without_another_mark(sql):
    """MySQL reads ``'p\\assword'`` as ``password``; the text holds no other MySQL mark."""
    kept, line = _kept(sql)
    assert VALUE not in kept, kept
    assert VALUE not in line, line
