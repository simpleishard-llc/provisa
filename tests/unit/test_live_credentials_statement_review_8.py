# Copyright (c) 2026 Kenneth Stott
# Canary: a772f3b3-889f-464c-a055-41738f7641f8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Release review 8 of what an audit row and a log line keep of a SQL statement (REQ-2087, amended
2026-12-15, whatever the value, everywhere): a value in a password or secret position is hidden
whatever its quoting, in every statement kind, with any white space or comment between, and a log
line keeps no literal form after PASSWORD. Every value here is made up and none is held: a statement
that sets a credential is the first time the server sees it."""

# Requirements: REQ-2087

from __future__ import annotations

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

TYPED = "Zq7reviewEight"


@pytest.fixture(autouse=True)
def _two_orgs():
    redaction.reset()
    for org in ("acme", "other"):
        redaction.set_org(org, [], {}, lambda reference: reference)
    token = set_current_org("acme")
    yield
    reset_current_org(token)
    redaction.reset()


def _kept(sql: str) -> str:
    return redaction.redact_statement(sql, "acme", "sql")


# High: Postgres ends a line comment at a carriage return (scan.l: non_newline [^\n\r]), so what
# follows the carriage return is code. Read as running to the next \n, the comment swallows it.


@pytest.mark.parametrize(
    "sql",
    [
        f"ALTER ROLE bob PASSWORD --c\r'{TYPED}'",
        f"ALTER ROLE bob PASSWORD -- c\r{TYPED}",
        f"SELECT 1 --c\rALTER ROLE bob PASSWORD '{TYPED}'",
        f"CREATE USER MAPPING FOR bob SERVER s OPTIONS (password --c\r'{TYPED}')",
        f"UPDATE t SET password = --c\r'{TYPED}'",
        f"CREATE SECRET s (TYPE s3, SECRET --c\r'{TYPED}')",
        f"ALTER USER bob IDENTIFIED BY --c\r'{TYPED}'",
        f"ALTER ROLE bob PASSWORD 'x' --c\r'{TYPED}'",
    ],
)
def test_a_line_comment_ends_at_a_carriage_return(sql):
    out = _kept(sql)
    assert TYPED not in out, out


# Medium: a double-quoted value outside a role, CREATE SECRET or SET PASSWORD statement.


@pytest.mark.parametrize(
    "sql",
    [
        f'CREATE SERVER s FOREIGN DATA WRAPPER postgres_fdw OPTIONS (password "{TYPED}")',
        f"CREATE USER MAPPING FOR bob SERVER s OPTIONS (user 'bob', password \"{TYPED}\")",
        f'SELECT 1 WHERE password = "{TYPED}"',
        f'UPDATE users SET password = "{TYPED}"',
        f'SET my.password = "{TYPED}"',
        f'SET s3_secret_access_key = "{TYPED}"',
    ],
)
def test_a_double_quoted_value_in_a_password_position_is_hidden_in_every_statement(sql):
    out = _kept(sql)
    assert TYPED not in out, out


# Medium: an OPTIONS list's key that names a credential, other than password and sslpassword,
# takes its value with nothing between (Supabase's stripe_wrapper api_key, a token, a client
# secret), and an option key written as a quoted name.


@pytest.mark.parametrize(
    "sql",
    [
        f"CREATE SERVER s FOREIGN DATA WRAPPER stripe_wrapper OPTIONS (api_key '{TYPED}')",
        f"CREATE SERVER s FOREIGN DATA WRAPPER w OPTIONS (token '{TYPED}')",
        f"CREATE SERVER s FOREIGN DATA WRAPPER w OPTIONS (client_secret '{TYPED}')",
        f"CREATE SERVER s FOREIGN DATA WRAPPER w OPTIONS (secret_access_key '{TYPED}')",
        f"CREATE SERVER s FOREIGN DATA WRAPPER w OPTIONS (\"token\" '{TYPED}')",
        f"ALTER SERVER s OPTIONS (SET api_key '{TYPED}')",
    ],
)
def test_an_options_key_that_names_a_credential_hides_its_value(sql):
    out = _kept(sql)
    assert TYPED not in out, out


# Medium: Postgres's SET takes TO as well as =, and a bare word or a quoted name as the value.


@pytest.mark.parametrize(
    "sql",
    [
        f"SET my.password TO '{TYPED}'",
        f"SET s3_session_token TO '{TYPED}'",
        f"SET SESSION my.password = {TYPED}",
        f"SET my.password TO {TYPED}",
    ],
)
def test_set_hides_a_credential_setting_value_after_to_or_bare(sql):
    out = _kept(sql)
    assert TYPED not in out, out


# Medium: a log line (a debug span's db.statement, a driver's error text) keeps no literal form
# after PASSWORD and no role statement's bare value.


@pytest.mark.parametrize(
    "line",
    [
        f"executing: ALTER ROLE bob PASSWORD $${TYPED}$$",
        f"executing: ALTER ROLE bob PASSWORD $t${TYPED}$t$",
        f"executing: ALTER ROLE bob PASSWORD U&'{TYPED}'",
        f"executing: ALTER ROLE bob PASSWORD 'ab'\n'{TYPED}'",
        f"executing: ALTER ROLE bob PASSWORD {TYPED}",
        f"executing: ALTER USER bob WITH PASSWORD {TYPED}",
        f"executing: CREATE USER MAPPING FOR bob SERVER s OPTIONS (password $${TYPED}$$)",
        f"executing: CREATE USER MAPPING FOR bob SERVER s OPTIONS (password /*c*/ '{TYPED}')",
    ],
)
def test_a_log_line_keeps_no_literal_form_after_password(line):
    for redacted in (redaction.redact(line, "acme"), redaction.client_redact(line, "acme")):
        assert TYPED not in redacted, redacted


# Low: a role's or a login's password written in a form the grammar rejects or a hash.


@pytest.mark.parametrize(
    "sql",
    [
        f'ALTER ROLE bob PASSWORD U&"{TYPED}"',
        f"ALTER USER bob IDENTIFIED BY VALUES '{TYPED}'",
        f"CREATE LOGIN bob WITH PASSWORD = 0x0100{TYPED} HASHED",
    ],
)
def test_a_password_in_another_written_form_is_hidden(sql):
    out = _kept(sql)
    assert TYPED not in out, out


# What a carriage return fix must keep: code after the comment is still read as code.


def test_code_after_a_carriage_return_comment_stays_readable():
    sql = "SELECT a --note\rFROM t WHERE id = 1"
    assert _kept(sql) == sql
