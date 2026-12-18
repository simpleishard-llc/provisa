# Copyright (c) 2026 Kenneth Stott
# Canary: f0acda30-0c38-4ab9-9e27-ab2049f29962
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Follow-ups from release review 14 of REQ-2087 that go to main, not 518: the PostgreSQL
syntax-error echo of a bare password (already in 517) and the name an UPDATE SET reads from."""

# Requirements: REQ-2087

from __future__ import annotations

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

VALUE = "zebra"


@pytest.fixture(autouse=True)
def _two_orgs():
    redaction.reset()
    for org in ("acme", "other"):
        redaction.set_org(org, [], {}, lambda reference: reference)
    token = set_current_org("acme")
    yield
    reset_current_org(token)
    redaction.reset()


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


def test_a_syntax_error_keeps_the_token_its_line_shows():
    """The echo is hidden only where the LINE text hides the token: an error over a statement with
    nothing hidden keeps the word PostgreSQL stopped at."""
    message = 'ERROR:  syntax error at or near "FORM"\nLINE 1: SELECT a FORM t\n                 ^'
    assert redaction.redact(message, "acme") == message
    assert redaction.client_redact(message, "acme") == message


def test_a_syntax_error_hides_the_echo_of_a_password_a_name_also_spells():
    """A role named as its password: the LINE keeps the name and hides the password, so the token
    shows less often there than the statement wrote it, and the echo is hidden."""
    message = (
        f'ERROR:  syntax error at or near "{VALUE}"\n'
        f"LINE 1: ALTER ROLE {VALUE} PASSWORD {VALUE}\n"
        "                                  ^"
    )
    redacted = redaction.redact(message, "acme")
    assert redacted.startswith('ERROR:  syntax error at or near "[REDACTED')
    assert redacted.count(VALUE) == 1


def test_a_syntax_error_hides_the_echo_of_a_quoted_password():
    """A password PostgreSQL stopped at inside a literal is echoed with its quotes; the LINE hides
    the value between them, so the echo is hidden to its closing quote."""
    message = (
        f"ERROR:  syntax error at or near \"'{VALUE} x'\"\n"
        f"LINE 1: ALTER ROLE r WITH PASSWORD '{VALUE} x' x\n"
        "                                   ^"
    )
    assert VALUE not in redaction.redact(message, "acme")
    assert VALUE not in redaction.client_redact(message, "acme")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT password[1] FROM t",
        "SELECT password [2:3] FROM t",
        "UPDATE t SET password[1] = other_col",
    ],
)
def test_a_subscript_of_a_credential_column_stays(sql):
    """A subscript's numbers are positions in the column, never a value written to it."""
    assert redaction.redact_statement(sql, "acme", "sql") == sql


@pytest.mark.parametrize(
    ("sql", "value"),
    [
        ("SELECT * FROM t WHERE password[1] = 73914826", "73914826"),
        ("UPDATE t SET password[1] = 'x9q'", "x9q"),
        ("SELECT ARRAY[73914826] FROM t WHERE password = other_col", "73914826"),
        ("ALTER DATABASE d SET my.password TO x9q", "x9q"),
        ("SET my.password = x9q", "x9q"),
    ],
)
def test_a_value_beside_a_subscript_or_a_setting_is_still_hidden(sql, value):
    """What the statement writes to or compares with the credential stays hidden: a subscript keeps
    only its positions, ARRAY's brackets hold values, and a setting's bare value is its value."""
    assert value not in redaction.redact_statement(sql, "acme", "sql")
