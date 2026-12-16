# Copyright (c) 2026 Kenneth Stott
# Canary: 95a55ac4-3db4-4795-8973-648d39ef36f0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What stands after PASSWORD in a kept SQL statement (REQ-2087, amended 2026-12-15): a credential,
held or not, in every form Postgres reads one, and nothing else around it. Every value here is made
up."""

# Requirements: REQ-2087

from __future__ import annotations

import time

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

TYPED = "hunter2xyz"


@pytest.fixture(autouse=True)
def _one_org():
    redaction.reset()
    redaction.set_org("acme", [], {}, lambda reference: reference)
    token = set_current_org("acme")
    yield
    reset_current_org(token)
    redaction.reset()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT password FROM users WHERE id = $1",
        "ALTER ROLE app PASSWORD NULL",
        "GRANT SELECT ON password_history TO app",
    ],
)
def test_what_names_no_credential_after_password_stays(sql):
    """A column named password and NULL say no credential; a parameter is no literal."""
    assert redaction.redact_statement(sql, "acme", "sql") == sql


def test_a_statement_naming_a_password_column_hides_every_literal():
    """REQ-2087, amended 2026-12-16: a statement that names a credential field anywhere hides every
    literal it writes; its names stay."""
    sql = "INSERT INTO users (name, password) VALUES ('ann', 'x')"
    assert redaction.redact_statement(sql, "acme", "sql") == (
        "INSERT INTO users (name, password) VALUES "
        "('[REDACTED:credential_field]', '[REDACTED:credential_field]')"
    )


def test_a_statement_naming_a_password_column_hides_its_numbers():
    """REQ-2087, amended 2026-12-16 after review 16: a number is a literal too; the names stay."""
    sql = "SELECT password FROM users WHERE id = 1"
    assert redaction.redact_statement(sql, "acme", "sql") == (
        "SELECT password FROM users WHERE id = [REDACTED:credential_field]"
    )


def test_a_reference_written_as_a_role_statements_password_is_replaced():
    """A role statement's password is replaced whatever its value looks like (REQ-2087, amended
    2026-12-15): Postgres sets the text of a reference as the password, as it sets any other."""
    sql = "ALTER ROLE app PASSWORD '${secret:APP_PW}'"
    out = redaction.redact_statement(sql, "acme", "sql")
    assert "APP_PW" not in out, out


def test_a_bare_word_after_password_outside_a_role_statement_stays():
    """Only a role statement's grammar takes a password there: elsewhere the word is the
    statement's own."""
    sql = "SELECT password typed_name FROM users"
    assert redaction.redact_statement(sql, "acme", "sql") == sql


def test_the_statement_after_a_role_statement_keeps_its_words():
    sql = f"ALTER ROLE app PASSWORD {TYPED}; SELECT password other_col FROM t"
    out = redaction.redact_statement(sql, "acme", "sql")
    assert TYPED not in out, out
    assert "other_col" in out, out


def test_a_dollar_quoted_password_is_never_continued():
    """A dollar-quoted literal is not continued by the next line's literal: that one is the
    statement's own, hidden as its own literal since the statement names a password (REQ-2087,
    amended 2026-12-16: a statement naming a credential field hides every literal)."""
    sql = f"ALTER ROLE app PASSWORD $${TYPED}$$\n'kept_value'"
    out = redaction.redact_statement(sql, "acme", "sql")
    assert out == (
        "ALTER ROLE app PASSWORD $$[REDACTED:credential_field]$$\n'[REDACTED:credential_field]'"
    ), out


def test_a_literal_on_the_same_line_is_no_continuation():
    """Each literal is its own: the user's is hidden as a literal of a statement naming a password
    (REQ-2087, amended 2026-12-16), not as part of the password's."""
    sql = f"CREATE USER MAPPING FOR u SERVER s OPTIONS (password '{TYPED}', user 'kept_user')"
    out = redaction.redact_statement(sql, "acme", "sql")
    assert out == (
        "CREATE USER MAPPING FOR u SERVER s OPTIONS (password '[REDACTED:credential_field]', "
        "user '[REDACTED:credential_field]')"
    ), out


def test_password_positions_cost_time_in_proportion():
    """Many PASSWORD keywords after long white space, and long white space between a keyword and its
    literal: each part of the statement is read a bounded number of times."""
    import gc

    size = 100_000
    took = []
    gc.collect()
    gc.freeze()
    try:
        for n in (size, 2 * size):
            head = "ALTER ROLE app" + " " * (n // 2)
            unit = "PASSWORD pw_value_x "
            text = head + unit * (n // (2 * len(unit))) + "PASSWORD" + " " * (n // 4) + "'tail_pw'"
            start = time.perf_counter()
            redaction.redact_statement(text, "acme", "sql")
            took.append(time.perf_counter() - start)
    finally:
        gc.unfreeze()
    assert not (took[1] > 3 * took[0] and took[1] > 0.3 or took[1] > 2), took


@pytest.mark.parametrize(
    "unit", ["password=", "password={", "password+", "PASSWORD $$", "password\n"]
)
@pytest.mark.parametrize("head", ["", "ALTER ROLE app "])
def test_password_keywords_run_together_cost_time_in_proportion(head, unit):
    """Keywords written inside one long bare value, or one after another with nothing between:
    the value is read once, not once for each keyword in it."""
    import gc

    size = 100_000
    took = []
    gc.collect()
    gc.freeze()
    try:
        for n in (size, 2 * size):
            text = head + (unit * (n // len(unit) + 1))[:n]
            start = time.perf_counter()
            redaction.redact_statement(text, "acme", "sql")
            took.append(time.perf_counter() - start)
    finally:
        gc.unfreeze()
    assert not (took[1] > 3 * took[0] and took[1] > 0.3 or took[1] > 2), took
