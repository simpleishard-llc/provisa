# Copyright (c) 2026 Kenneth Stott
# Canary: 3f0b8c2e-7a41-4d6e-9b15-c2e8a6d4f917
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Release review 17 of what an audit row and a log line keep of a SQL statement (REQ-2087, amended
2026-12-16 after review 16: a statement names a credential field when any identifier or any string
literal in it contains a credential word, and then every literal in it is hidden in both the kept
statement and the log line; only a quoted option key inside an OPTIONS or WITH property list is
kept; where a backslash precedes a quote the MySQL reading runs as well, and a literal hidden by
either reading is hidden)."""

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


# Brief check: a quoted credential name with a trailing space is hidden in both (passes).


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT * FROM users WHERE \"password \" = '{VALUE}'",
        f"UPDATE users SET \"password \" = '{VALUE}'",
        f"INSERT INTO users (\"name\", \"password \") VALUES ('bob', '{VALUE}')",
    ],
    ids=["comparison", "assignment", "values_row"],
)
def test_a_quoted_credential_name_with_a_trailing_space_is_hidden(sql):
    kept, line = _kept(sql)
    assert VALUE not in kept, kept
    assert VALUE not in line, line


# Medium: a dollar-quoted literal is a string literal, but every dollar-quoted literal is skipped as
# a body the server runs (_credential_word_statements), so a credential word in one names nothing.
# Valid PostgreSQL, every quote closed.


@pytest.mark.parametrize(
    "sql",
    [
        f"UPDATE config SET value = '{VALUE}' WHERE key = $$smtp_password$$",
        f"SELECT * FROM config WHERE key = $$db_password$$ AND value = '{VALUE}'",
        f"SELECT * FROM config WHERE key = $k$api_token$k$ AND value = $${VALUE}$$",
    ],
    ids=["update_where_key", "select_key_value", "tagged_dollar"],
)
def test_a_credential_word_in_a_dollar_quoted_literal_names_the_field(sql):
    kept, line = _kept(sql)
    assert VALUE not in kept, kept
    assert VALUE not in line, line


# High: under the MySQL reading (run for a backquote or a backslash before a quote), a double-quoted
# string is MySQL's string literal, but _MYSQL_PART lists it as a quoted name, so a statement that
# names a credential column keeps it.


@pytest.mark.parametrize(
    "sql",
    [
        f'INSERT INTO `users` (`name`, `password`) VALUES ("bob", "{VALUE}")',
        f"INSERT INTO users (name, password) VALUES ('O\\'Brien', \"{VALUE}\")",
        f'UPDATE users SET pw_hint = "x", note = "{VALUE}" WHERE name = \'O\\\'Brien\'',
        f"SELECT * FROM t WHERE v = \"{VALUE}\" AND password = 'a\\'b'",
    ],
    ids=["backquoted_insert", "backslash_insert", "backslash_update", "backslash_select"],
)
def test_a_mysql_double_quoted_string_is_a_literal_of_a_statement_naming_a_credential(sql):
    kept, line = _kept(sql)
    assert VALUE not in kept, kept
    assert VALUE not in line, line


# Low: a literal whose value, as the dialect reads it, contains a credential word, written with
# escapes (an E literal's \x61, a U& literal's \0061, MySQL's backslash before an ordinary letter).
# A U& name so spelled is read (_credential_word_statements); a literal is searched as written only.


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT * FROM t WHERE k = E'p\\x61ssword' AND v = '{VALUE}'",
        f"SELECT * FROM t WHERE k = U&'p\\0061ssword' AND v = '{VALUE}'",
        f"SELECT * FROM t WHERE `k` = 'p\\assword' AND v = '{VALUE}'",
    ],
    ids=["e_hex_escape", "u_amp_escape", "mysql_backslash_letter"],
)
def test_a_credential_word_spelled_with_escapes_in_a_literal_names_the_field(sql):
    kept, line = _kept(sql)
    assert VALUE not in kept, kept
    assert VALUE not in line, line


# Low: a function named options (an unreserved word in PostgreSQL) is taken for an OPTIONS property
# list, so a literal opening its argument list and followed by "=" is kept as an option's key.


def test_a_function_named_options_is_no_property_list():
    sql = f"SELECT * FROM users WHERE options('{VALUE}' = password)"
    kept, line = _kept(sql)
    assert VALUE not in kept, kept
    assert VALUE not in line, line
