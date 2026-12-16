# Copyright (c) 2026 Kenneth Stott
# Canary: b5256ec2-c6b7-4973-8c58-749f9ce3f993
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Release review 14 of what an audit row and a log line keep of a SQL statement (REQ-2087, amended
2026-12-15: whatever the value, everywhere; one reader for statements, log lines and spans; row and
ANY forms are credential positions; every form of a comparison with a credential column hides its
value; a valid PostgreSQL statement is kept as PostgreSQL reads it). Positional secrets (INSERT
VALUES rows, function arguments) are a stated limit and are not tested here."""

# Requirements: REQ-2087

from __future__ import annotations

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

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


# A cast on a credential's field is read past only when its type is one bare word: a type with a
# modifier, a schema, quotes, an array mark or two words leaves the compared value readable.
@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT * FROM t WHERE password::varchar(20) = '{VALUE}'",
        f"SELECT * FROM t WHERE password::numeric(10,2) = '{VALUE}'",
        f"SELECT * FROM t WHERE password::character varying = '{VALUE}'",
        f"SELECT * FROM t WHERE password::pg_catalog.text = '{VALUE}'",
        f"SELECT * FROM t WHERE password::\"text\" = '{VALUE}'",
        f"SELECT * FROM t WHERE password::text[] = '{VALUE}'",
        f"SELECT * FROM t WHERE '{VALUE}'::varchar(20) = password",
    ],
)
def test_a_cast_field_of_any_type_name_hides_the_compared_value(sql):
    kept, line = _kept(sql)
    assert VALUE not in kept, kept
    assert VALUE not in line, line


# A row comparison by IN, and a parenthesized element of a row, are row forms (amended 2026-12-15:
# a credential column paired with a value by position in a row constructor).
@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT * FROM t WHERE (u, password) IN (('u', '{VALUE}'))",
        f"SELECT * FROM t WHERE (u, password) IN (('u', 'a'), ('v', '{VALUE}'))",
        f"SELECT * FROM t WHERE ROW(u, password) IN (ROW('u', '{VALUE}'))",
        f"SELECT * FROM t WHERE (u, (password)) = ('u', ('{VALUE}'))",
    ],
)
def test_a_row_in_list_and_a_parenthesized_row_element_hide_the_paired_value(sql):
    kept, line = _kept(sql)
    assert VALUE not in kept, kept
    assert VALUE not in line, line


# ANY over a nested array literal, and an IN list whose earlier element is an expression.
@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT * FROM t WHERE password = ANY(ARRAY[['a'], ['{VALUE}']])",
        f"SELECT * FROM t WHERE password = ANY(ARRAY[ARRAY['a'], ARRAY['{VALUE}']])",
        f"SELECT * FROM t WHERE password IN (f('a', 'b'), '{VALUE}')",
        f"SELECT * FROM t WHERE password IN (1+2, '{VALUE}')",
    ],
)
def test_every_element_of_an_array_or_in_list_compared_with_a_credential_is_hidden(sql):
    kept, line = _kept(sql)
    assert VALUE not in kept, kept
    assert VALUE not in line, line


# A typed literal is the compared value as PostgreSQL reads it (type 'string'); the log line hides
# the type name instead and keeps the value. MySQL's introducer too in the kept row.
@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT * FROM t WHERE password = varchar(10) '{VALUE}'",
        f"SELECT * FROM t WHERE password = pg_catalog.text '{VALUE}'",
        f"SELECT * FROM t WHERE password = _utf8mb4'{VALUE}'",
    ],
)
def test_a_typed_literal_compared_with_a_credential_is_hidden(sql):
    kept, line = _kept(sql)
    assert VALUE not in kept, kept
    assert VALUE not in line, line


def test_a_postgres_syntax_error_does_not_echo_the_bare_password_it_hides():
    """PostgreSQL's error for a bare password repeats it in ``at or near``; the LINE part is hidden,
    the same value two words before it is not."""
    message = (
        f'ERROR:  syntax error at or near "{VALUE}"\n'
        f"LINE 1: ALTER ROLE r PASSWORD {VALUE}\n"
        "                              ^"
    )
    assert VALUE not in redaction.redact(message, "acme")
    assert VALUE not in redaction.client_redact(message, "acme")


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT * FROM t WHERE c = '{HELD[:8]}'\n'{HELD[8:]}'",
        f"SELECT * FROM t WHERE c = U&'{HELD[:4]}\\0051{HELD[5:]}'",
    ],
)
def test_a_held_random_value_is_hidden_in_a_continued_or_unicode_escaped_literal(sql):
    """PostgreSQL reads both literals as the held value itself, as it reads ``E'..\\x51..'``,
    which is hidden."""
    assert HELD[4] == "Q"
    redaction.note_secret_value("credential", HELD)
    kept, line = _kept(sql)
    assert HELD[8:] not in kept, kept
    assert HELD[8:] not in line, line


@pytest.mark.parametrize(
    ("sql", "read"),
    [
        ("UPDATE t SET password = s.pw FROM s WHERE t.id = s.id", "s.pw"),
        ("UPDATE t SET password = other_col", "other_col"),
        ("UPDATE t SET password = upper(other_col)", "upper"),
    ],
)
def test_an_update_keeps_the_column_it_assigns_from(sql, read):
    """A name is what the statement read, in UPDATE SET as in WHERE (``password = other_col`` keeps
    ``other_col`` in a WHERE clause): the valid PostgreSQL reading has no credential there."""
    assert read in redaction.redact_statement(sql, "acme", "sql")
