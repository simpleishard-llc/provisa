# Copyright (c) 2026 Kenneth Stott
# Canary: 0d4ea852-2d73-4bf3-be46-e3bdbebceba9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Release review 11 of what an audit row and a log line keep of a SQL statement (REQ-2087, amended
2026-12-15: whatever the value, everywhere; every dialect's forms; log lines read SQL too, with one
reader for statements, log lines and spans; an unclosed literal hides to the end everywhere;
positional secrets are a stated limit and are not tested here). Every value here is made up and
none is held: a statement that sets a credential is the first time the server sees it."""

# Requirements: REQ-2087

from __future__ import annotations

import re
from pathlib import Path

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

TYPED = "Zq7reviewEleven"
ROOT = Path(__file__).resolve().parents[2]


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


def _every_reading(sql: str) -> dict[str, str]:
    """The statement as an audit row keeps it, and as a log line, an error or a span carries it."""
    return {
        "kept": _kept(sql),
        "log": redaction.redact(sql, "acme"),
        "client": redaction.client_redact(sql, "acme"),
    }


def _leaks(sql: str) -> dict[str, str]:
    return {where: text for where, text in _every_reading(sql).items() if TYPED in text}


# High: the kept statement stops reading at the first quote or comment it reads as never closed,
# while a log line's reader starts again at the next statement word after it. A MySQL literal with a
# backslash-escaped quote, a MySQL block comment (which does not nest) or a stray quote earlier in
# the text leaves the audit row keeping a password the log line of the same text hides.


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT 'it\\'s'; CREATE USER u IDENTIFIED BY '{TYPED}'",
        f"SELECT 'it\\'s'; ALTER ROLE r PASSWORD '{TYPED}'",
        f"INSERT INTO t VALUES ('a\\'b'); ALTER USER u WITH PASSWORD '{TYPED}'",
        f"/* /* */ ALTER USER u IDENTIFIED BY '{TYPED}'",
        f"SELECT ' ; ALTER ROLE r PASSWORD '{TYPED}'",
        f"ALTER ROLE r PASSWORD ab'{TYPED}",
    ],
    ids=[
        "mysql_escaped_quote_identified",
        "mysql_escaped_quote_role",
        "mysql_escaped_quote_values",
        "mysql_block_comment_does_not_nest",
        "stray_quote_before",
        "unclosed_after_bare_password",
    ],
)
def test_kept_statement_hides_what_the_log_line_of_it_hides(sql: str) -> None:
    assert _leaks(sql) == {}


# High: MySQL's own comment forms are not read. ``#`` begins a line comment, and ``/*! ... */`` is
# code MySQL runs (mysqldump writes it), so the value IDENTIFIED BY takes stands after or inside it.


@pytest.mark.parametrize(
    "sql",
    [
        f"ALTER USER u IDENTIFIED BY # note\n'{TYPED}'",
        f"ALTER USER u IDENTIFIED BY /*!50000 '{TYPED}' */",
        f"CREATE USER 'u'@'h' /*!80000 IDENTIFIED BY '{TYPED}' */",
    ],
    ids=["hash_line_comment", "versioned_comment_value", "versioned_comment_clause"],
)
def test_mysql_comment_forms_do_not_hide_a_password(sql: str) -> None:
    assert _leaks(sql) == {}


# High: an option key written as a backquoted name (Spark, Databricks and MySQL quote names so) is
# not read as a key, so the password after it is kept in every reading.


@pytest.mark.parametrize(
    "sql",
    [
        f"CREATE TABLE t USING jdbc OPTIONS (`url` 'jdbc:x', `user` 'u', `password` '{TYPED}')",
        f'CREATE TABLE t USING jdbc OPTIONS (`password` "{TYPED}")',
        f"CREATE SECRET s (TYPE s3, `secret` '{TYPED}')",
    ],
    ids=["spark_options", "spark_options_double_quoted", "duckdb_secret"],
)
def test_backquoted_option_key_hides_its_value(sql: str) -> None:
    assert _leaks(sql) == {}


# Medium: T-SQL's DECLARE names a credential variable and gives its value after the type.


@pytest.mark.parametrize(
    "sql",
    [
        f"DECLARE @password nvarchar(50) = N'{TYPED}'",
        f"DECLARE @api_key varchar(64) = '{TYPED}', @x int = 1",
    ],
    ids=["password", "api_key"],
)
def test_tsql_declare_of_a_credential_variable_hides_its_value(sql: str) -> None:
    assert _leaks(sql) == {}


# Medium: a key written as a U& name with its own escape character (UESCAPE) is the same key.


def test_unicode_key_with_uescape_hides_its_value() -> None:
    sql = (
        f"CREATE SERVER s FOREIGN DATA WRAPPER w OPTIONS (U&\"p!0061ssword\" UESCAPE '!' '{TYPED}')"
    )
    assert _leaks(sql) == {}


# Medium: docs/security.md says only a string literal is replaced in a kept SQL statement, so no
# quote can hide the columns a statement read; the reader replaces a double-quoted value after a
# credential's field and a join too (REQ-2087, amended 2026-12-15: single-, double- or
# dollar-quoted). The documentation must state what the code does.


def test_security_doc_states_a_double_quoted_value_is_replaced() -> None:
    assert TYPED not in _kept(f'SELECT id FROM users WHERE password = "{TYPED}"')
    doc = (ROOT / "docs" / "security.md").read_text(encoding="utf-8")
    paragraph = next(p for p in doc.split("\n\n") if p.startswith("The audit log keeps"))
    assert re.search(r"double[- ]quoted", paragraph), paragraph


# Low: a predicate on a credential column other than an equality keeps its value.


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT 1 FROM users WHERE password LIKE '{TYPED}'",
        f"SELECT 1 FROM users WHERE password IN ('{TYPED}')",
        f"SELECT 1 FROM users WHERE api_key IS NOT DISTINCT FROM '{TYPED}'",
    ],
    ids=["like", "in", "is_not_distinct_from"],
)
def test_credential_column_predicate_hides_its_value(sql: str) -> None:
    assert _leaks(sql) == {}


# Low: Postgres's ssl_passphrase_command carries the passphrase in its command.


def test_ssl_passphrase_command_hides_its_value() -> None:
    assert _leaks(f"ALTER SYSTEM SET ssl_passphrase_command = 'echo {TYPED}'") == {}
