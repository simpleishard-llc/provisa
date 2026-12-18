# Copyright (c) 2026 Kenneth Stott
# Canary: dbb72a8c-1863-4af4-b3df-4e60213d3f61
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Release review 5 of what an audit row keeps of a SQL statement (REQ-2087, amended 2026-12-15):
a credential written where the Postgres grammar takes only a password, in a form the dialect reads
or a statement it does not, never reaches the row. Every value here is made up."""

# Requirements: REQ-2087

from __future__ import annotations

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

RANDOM = "Kestrel7lampQz"
GUESSABLE = "bluebird"
TYPED = "hunter2xyz"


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
        f"ALTER ROLE app PASSWORD {TYPED}",
        f"CREATE USER app WITH PASSWORD {TYPED}",
        f"CREATE ROLE app LOGIN PASSWORD {TYPED} VALID UNTIL 'infinity'",
    ],
)
def test_a_bare_word_after_password_in_a_role_statement_is_replaced_held_or_not(sql):
    """The word there is a credential, never a name (amended 2026-12-15), and whatever stands
    where a credential stands is replaced, held by Provisa or not: a new role's password was never
    held before the statement that sets it."""
    out = redaction.redact_statement(sql, "acme", "sql")
    assert TYPED not in out, out


@pytest.mark.parametrize("value", [GUESSABLE, "12345678"])
def test_a_guessable_held_value_written_bare_after_password_is_replaced(value):
    """A guessable value is replaced where a credential stands; after PASSWORD in a role statement
    is such a place, quoted or not."""
    redaction.note_secret_value("credential", value)
    out = redaction.redact_statement(f"ALTER ROLE app PASSWORD {value}", "acme", "sql")
    assert value not in out, out


@pytest.mark.parametrize(
    "sql",
    [
        f"ALTER ROLE app WITH PASSWORD\n            '{TYPED}'",
        f"CREATE USER app WITH PASSWORD\n\n\n\n\n\n\n\n\n'{TYPED}'",
        f"CREATE USER MAPPING FOR u SERVER s OPTIONS (user 'u', password\n          '{TYPED}')",
    ],
)
def test_a_password_literal_on_an_indented_line_is_replaced(sql):
    """A formatter puts the literal on its own indented line; the white space between the keyword
    and its literal does not change where the credential stands."""
    out = redaction.redact_statement(sql, "acme", "sql")
    assert TYPED not in out, out


@pytest.mark.parametrize(
    "sql",
    [
        f"ALTER ROLE app WITH PASSWORD $${TYPED}$$",
        f"ALTER ROLE app WITH PASSWORD $pw${TYPED}$pw$",
        f"ALTER ROLE app WITH PASSWORD U&'{TYPED}'",
    ],
)
def test_a_password_in_any_string_form_postgres_reads_is_replaced(sql):
    """Postgres takes a dollar-quoted or a U& string after PASSWORD as it takes a plain one."""
    out = redaction.redact_statement(sql, "acme", "sql")
    assert TYPED not in out, out


def test_a_guessable_held_value_dollar_quoted_after_password_is_replaced():
    redaction.note_secret_value("credential", GUESSABLE)
    out = redaction.redact_statement(f"ALTER ROLE app PASSWORD $${GUESSABLE}$$", "acme", "sql")
    assert GUESSABLE not in out, out


def test_a_password_literal_continued_on_the_next_line_is_replaced_whole():
    """Two literals separated only by a newline are one literal to Postgres: the password is
    'ab' and 'cdefghij123' together, and no part of it is kept."""
    out = redaction.redact_statement(
        "ALTER ROLE app WITH PASSWORD 'ab'\n'cdefghij123'", "acme", "sql"
    )
    assert "cdefghij123" not in out, out


def test_a_comment_between_the_words_of_a_role_statement_head_does_not_hide_its_password():
    """ALTER/**/ROLE is ALTER ROLE to Postgres."""
    redaction.note_secret_value("credential", RANDOM)
    out = redaction.redact_statement(f"ALTER/**/ROLE app PASSWORD {RANDOM}", "acme", "sql")
    assert RANDOM not in out, out


def test_an_escape_string_never_closed_leaves_a_statement_that_names_nothing():
    """E'abc\\' never closes in Postgres: the backslash escapes the quote. The statement does not
    lex, so a held value written as a quoted name in it is replaced."""
    redaction.note_secret_value("credential", RANDOM)
    sql = f"SELECT \"{RANDOM}\" FROM t WHERE x = E'abc\\'"
    out = redaction.redact_statement(sql, "acme", "sql")
    assert RANDOM not in out, out
