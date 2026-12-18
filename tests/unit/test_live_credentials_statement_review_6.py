# Copyright (c) 2026 Kenneth Stott
# Canary: b5e21cb1-a867-43ce-bcf8-244bfbaec4a8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Release review 6 of what an audit row keeps of a SQL statement (REQ-2087, amended 2026-12-15):
whatever literal follows PASSWORD, in every form the dialect reads, and every other place a
statement gives a secret, never reaches the row, whatever the value. Every value here is made up
and none is held: a statement that sets a password is the first time the server sees it."""

# Requirements: REQ-2087

from __future__ import annotations

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

TYPED = "Typedpw99x"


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


# High: forms of the Postgres grammar that the amendment names.


def test_a_password_literal_continued_after_a_carriage_return_is_replaced_whole():
    """Postgres reads a lone carriage return as a newline (scan.l: newline [\\n\\r]), so 'ab' and
    the literal after it are one password; the short first piece hides nothing of the second."""
    out = _kept(f"ALTER ROLE app PASSWORD 'ab'\r'{TYPED}'")
    assert TYPED not in out, out


@pytest.mark.parametrize(
    "sql",
    [
        f"CREATE USER MAPPING FOR u SERVER s OPTIONS (user 'u', \"password\" '{TYPED}')",
        f"ALTER USER MAPPING FOR u SERVER s OPTIONS (SET \"password\" '{TYPED}')",
        f"CREATE SERVER s FOREIGN DATA WRAPPER postgres_fdw OPTIONS (\"password\" '{TYPED}')",
    ],
)
def test_an_options_password_key_written_as_a_quoted_name_is_still_the_password_key(sql):
    """An option's name is a ColLabel: "password" quoted names the same option as password."""
    out = _kept(sql)
    assert TYPED not in out, out


@pytest.mark.parametrize(
    "value",
    ["Kestrel7.password", "${" + TYPED + "}", "[REDACTED:" + TYPED + "]"],
)
def test_a_literal_after_password_in_a_role_statement_is_replaced_whatever_the_value(value):
    """The grammar takes only a password after PASSWORD in a role statement, so no value written
    there is a field, a reference or a mark already made: each is the password Postgres sets."""
    out = _kept(f"ALTER ROLE app PASSWORD '{value}'")
    assert value not in out, out


# Medium: other places a statement gives a secret.


@pytest.mark.parametrize(
    "sql",
    [
        f"CREATE USER MAPPING FOR u SERVER s OPTIONS (sslpassword '{TYPED}')",
        f"CREATE USER MAPPING FOR u SERVER s OPTIONS (\"sslpassword\" '{TYPED}')",
    ],
)
def test_the_sslpassword_option_of_a_user_mapping_is_replaced(sql):
    """postgres_fdw passes libpq's sslpassword, the key file's passphrase, as a user mapping
    option; its value is a credential as password's is."""
    out = _kept(sql)
    assert TYPED not in out, out


@pytest.mark.parametrize(
    "sql",
    [
        f"DO $$BEGIN ALTER ROLE app PASSWORD $x${TYPED}$x$; END$$",
        f"DO $$BEGIN ALTER ROLE app PASSWORD U&'{TYPED}'; END$$",
        f"DO $$BEGIN ALTER ROLE app PASSWORD 'ab'\n'{TYPED}'; END$$",
    ],
)
def test_a_password_set_inside_a_do_body_is_replaced_in_every_string_form(sql):
    """A DO body is SQL Postgres runs: the forms replaced after PASSWORD at the top level are
    replaced inside it too (the plain and E forms already are)."""
    out = _kept(sql)
    assert TYPED not in out, out


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT * FROM t WHERE password = U&'{TYPED}'",
        f"UPDATE t SET password = 'ab'\n'{TYPED}'",
    ],
)
def test_a_password_field_value_in_u_amp_or_continued_form_is_replaced(sql):
    """password = '...' is replaced; the U& and continued forms of the same literal are too."""
    out = _kept(sql)
    assert TYPED not in out, out


@pytest.mark.parametrize(
    "sql",
    [
        f"CREATE SECRET s (TYPE s3, KEY_ID 'AKIAX', secret '{TYPED}')",
        f"CREATE SECRET s (TYPE huggingface, token '{TYPED}')",
        f"CREATE SECRET s (TYPE azure, client_secret '{TYPED}')",
        f"CREATE SECRET s (TYPE s3, secret_access_key '{TYPED}')",
    ],
)
def test_a_duckdb_secret_key_in_lower_case_is_replaced(sql):
    """DuckDB reads CREATE SECRET's keys in any case; SECRET 'x' in upper case is replaced, so the
    same key in lower case is too."""
    out = _kept(sql)
    assert TYPED not in out, out


# Low: dialects other than Postgres, and statements Postgres rejects.


@pytest.mark.parametrize(
    "sql",
    [
        f"ALTER USER app IDENTIFIED BY {TYPED}",
        f'ALTER USER app IDENTIFIED BY "{TYPED}"',
        f"CREATE USER u IDENTIFIED WITH caching_sha2_password BY '{TYPED}'",
        f"SET PASSWORD FOR u = '{TYPED}'",
    ],
)
def test_a_password_set_in_oracle_or_mysql_role_syntax_is_replaced(sql):
    out = _kept(sql)
    assert TYPED not in out, out


@pytest.mark.parametrize(
    "sql",
    [
        f"ALTER ROLE app PASSWORD '{TYPED}",
        f"ALTER ROLE app PASSWORD ab({TYPED})",
    ],
)
def test_what_follows_password_in_a_role_statement_that_does_not_lex_is_replaced(sql):
    """A mistyped statement is still kept: an unclosed literal or a value broken by a parenthesis
    after PASSWORD is still the password the caller typed."""
    out = _kept(sql)
    assert TYPED not in out, out
