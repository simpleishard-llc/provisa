# Copyright (c) 2026 Kenneth Stott
# Canary: ee6752e7-bae9-44a8-81cc-a0fe5b62d0d6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Release review 16 of what an audit row and a log line keep of a SQL statement (REQ-2087, amended
2026-12-16: in a statement that names a credential field anywhere, every literal in that statement
is hidden in both the kept statement and the log line, whatever form the comparison, list, row,
function call, cast or expression takes, on either side)."""

# Requirements: REQ-2087

from __future__ import annotations

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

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


# High: a literal that opens a parenthesis and is followed by "=" (or by another literal) is taken
# for an option's key written as a string (_key_literal) and is left out of the statement's hidden
# literals, though the statement names a credential column. Valid PostgreSQL, every quote closed.


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT * FROM users WHERE ('{VALUE}' = password)",
        f"SELECT * FROM users WHERE ('{VALUE}'=password)",
        f"SELECT * FROM users WHERE name = 'bob' AND ('{VALUE}' = password)",
        f"SELECT count(*) FROM users u WHERE ('{VALUE}' = u.password)",
        f"SELECT * FROM users WHERE password = 'a' OR ('{VALUE}' = password)",
        f"SELECT coalesce('{VALUE}' = password, false) FROM users",
        f"SELECT * FROM users WHERE pw IN (SELECT 1 WHERE ('{VALUE}' = password))",
        f"SELECT * FROM users WHERE ('{VALUE}' = \"password\")",
        f"INSERT INTO users (name, password) VALUES ('bob', '{VALUE}'\n'')",
    ],
    ids=[
        "parenthesized_value_first",
        "parenthesized_value_first_no_space",
        "after_another_condition",
        "qualified_column",
        "second_comparison",
        "function_argument",
        "subquery",
        "quoted_column",
        "continued_value_in_row",
    ],
)
def test_a_literal_shaped_like_an_option_key_is_hidden(sql):
    kept, line = _kept(sql)
    assert VALUE not in kept, kept
    assert VALUE not in line, line


# Low: SQL Server's IF takes a statement (UPDATE ... SET) as its body; SET there is read as a new
# statement because IF is not among the statements that take SET as a clause, so the literal before
# SET is in a statement read as naming no credential field.


def test_a_tsql_if_body_is_one_statement_with_its_condition():
    sql = f"IF @new = '{VALUE}' UPDATE users SET password = @new WHERE name = 'bob'"
    kept, line = _kept(sql)
    assert VALUE not in kept, kept
    assert VALUE not in line, line
