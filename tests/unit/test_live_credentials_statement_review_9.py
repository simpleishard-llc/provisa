# Copyright (c) 2026 Kenneth Stott
# Canary: 410e3cf6-e5d5-4b29-b13f-fabf2cd42d43
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Release review 9 of what an audit row and a log line keep of a SQL statement (REQ-2087, amended
2026-12-15: whatever the value, everywhere; every dialect's forms; log lines read SQL too, with one
reader for statements, log lines and spans). Every value here is made up and none is held: a
statement that sets a credential is the first time the server sees it."""

# Requirements: REQ-2087

from __future__ import annotations

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

TYPED = "Zq7reviewNine"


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


def _every_reading(sql: str) -> list[str]:
    """The statement as an audit row keeps it, and as a log line, an error or a span carries it."""
    return [_kept(sql), redaction.redact(sql, "acme"), redaction.client_redact(sql, "acme")]


# High: a role statement's password written bare after = or := (Snowflake's and Redshift's
# CREATE USER ... PASSWORD = value, a mistyped ALTER ROLE). The amendment hides a role statement's
# password whatever the value looks like, and whatever its length.


@pytest.mark.parametrize(
    "sql",
    [
        f"ALTER USER bob PASSWORD = {TYPED}",
        f"CREATE USER bob PASSWORD = {TYPED}",
        f"CREATE USER bob WITH PASSWORD = {TYPED}",
        f"ALTER ROLE bob WITH PASSWORD = {TYPED}",
        f"CREATE ROLE bob PASSWORD := {TYPED}",
    ],
)
def test_a_role_password_written_bare_after_a_join_is_hidden(sql):
    for out in _every_reading(sql):
        assert TYPED not in out, out


def test_a_short_role_password_written_bare_after_a_join_is_hidden():
    sql = "ALTER ROLE bob PASSWORD = q7z"
    for out in _every_reading(sql):
        assert "q7z" not in out, out


# High: MySQL joins string literals written next to each other into one ('a' 'b' is 'ab'), so a
# password after IDENTIFIED BY or SET PASSWORD runs through every literal that follows it.


@pytest.mark.parametrize(
    "sql",
    [
        f"ALTER USER bob IDENTIFIED BY 'x' '{TYPED}'",
        f"ALTER USER bob IDENTIFIED BY 'x' \"{TYPED}\"",
        f"SET PASSWORD = 'x' '{TYPED}'",
        f"SET PASSWORD FOR bob = 'x' '{TYPED}'",
    ],
)
def test_mysql_adjacent_literals_after_a_password_are_one_password(sql):
    for out in _every_reading(sql):
        assert TYPED not in out, out


# High: MySQL's character set introducer before a literal (_utf8mb4'x', _binary'x', _latin1 'x')
# leaves the literal the password: the introducer is replaced and the password kept.


@pytest.mark.parametrize(
    "sql",
    [
        f"CREATE USER bob IDENTIFIED BY _binary'{TYPED}'",
        f"CREATE USER bob IDENTIFIED BY _latin1 '{TYPED}'",
        f"ALTER USER bob IDENTIFIED BY _utf8mb4'{TYPED}'",
        f"ALTER USER bob IDENTIFIED WITH mysql_native_password BY _utf8mb4'{TYPED}'",
        f"ALTER USER bob IDENTIFIED BY 'Zq7new' REPLACE _utf8mb4'{TYPED}'",
        f"SET PASSWORD = _utf8mb4'{TYPED}'",
        f"SET PASSWORD FOR bob = _utf8mb4'{TYPED}'",
    ],
)
def test_a_character_set_introducer_does_not_uncover_the_password(sql):
    for out in _every_reading(sql):
        assert TYPED not in out, out


# Medium: a literal never closed after a password or secret position outside a role or SET
# PASSWORD statement. A log line hides it and the kept statement does not, though one reader is
# required for both; a statement that does not lex names nothing past its open quote.


@pytest.mark.parametrize(
    "sql",
    [
        f"CREATE LOGIN bob WITH PASSWORD = '{TYPED}",
        f"CREATE SERVER s FOREIGN DATA WRAPPER w OPTIONS (password '{TYPED}",
        f"CREATE SECRET s (TYPE s3, SECRET '{TYPED}",
        f"UPDATE t SET token = '{TYPED}",
        f"SELECT * FROM t WHERE password = '{TYPED}",
    ],
)
def test_a_never_closed_literal_in_a_credential_position_is_hidden_as_a_log_line_hides_it(sql):
    for out in _every_reading(sql):
        assert TYPED not in out, out


# Medium: a setting whose dotted name names a credential (Spark's and Hadoop's
# spark.hadoop.fs.s3a.secret.key) set to a bare value. The log line hides it, the kept statement
# does not.


@pytest.mark.parametrize(
    "sql",
    [
        f"SET spark.hadoop.fs.s3a.secret.key={TYPED}",
        f"SET fs.s3a.secret.key = {TYPED}",
    ],
)
def test_a_dotted_credential_setting_hides_a_bare_value(sql):
    for out in _every_reading(sql):
        assert TYPED not in out, out


# Medium: the value after a credential field and = written in parentheses, cast, or concatenated.
# The kept statement keeps it; for the first two a log line hides it.


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT * FROM t WHERE password = ('{TYPED}')",
        f"SELECT * FROM t WHERE password = CAST('{TYPED}' AS text)",
        f"SELECT * FROM t WHERE password = 'ab' || '{TYPED}'",
        f"UPDATE users SET api_key = 'ab' || '{TYPED}'",
    ],
)
def test_a_wrapped_or_concatenated_value_after_a_credential_field_is_hidden(sql):
    for out in _every_reading(sql):
        assert TYPED not in out, out


# What the fixes must keep: a statement that only names a credential column stays readable.


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT password_policy FROM t WHERE x = y",
        "SELECT * FROM t WHERE password IS NULL",
        "SET search_path = public",
    ],
)
def test_statements_without_a_credential_stay_as_written(sql):
    assert _kept(sql) == sql
