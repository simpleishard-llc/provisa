# Copyright (c) 2026 Kenneth Stott
# Canary: d0416c62-1652-4890-b30b-9b8a6647e049
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Release review 22 of what a log line and an error message keep of a credential an engine echoes
back (REQ-2087: a log line or an error message that carries SQL hides credentials as a kept
statement does; whatever stands where a credential stands is replaced, held by Provisa or not)."""

# Requirements: REQ-2087

from __future__ import annotations

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

VALUE = "Hunter2xyz"


@pytest.fixture(autouse=True)
def _two_orgs():
    redaction.reset()
    for org in ("acme", "other"):
        redaction.set_org(org, [], {}, lambda reference: reference)
    token = set_current_org("acme")
    yield
    reset_current_org(token)
    redaction.reset()


# PostgreSQL's unique and foreign-key violations name the column and echo the value typed into the
# statement: DETAIL:  Key (<column>)=(<value>) already exists. asyncpg, psycopg and SQLAlchemy put
# that text in the exception the server logs and returns. Before, the value stayed whenever the
# column was a credential column.


@pytest.mark.parametrize(
    "line",
    [
        f"DETAIL:  Key (password)=({VALUE}) already exists.",
        f"DETAIL:  Key (api_token)=({VALUE}) already exists.",
        f'Key (token)=({VALUE}) is not present in table "sessions".',
        f"Key (client_secret)=({VALUE}) already exists.",
        f'Key ("Password")=({VALUE}) already exists.',
        f"Key (tenant_id, api_key)=(7, {VALUE}) already exists.",
        "asyncpg.exceptions.UniqueViolationError: duplicate key value violates unique constraint"
        f' "sessions_token_key"\nDETAIL:  Key (token)=({VALUE}) already exists.',
    ],
)
def test_postgres_key_detail_hides_a_credential_columns_value(line: str) -> None:
    assert VALUE not in redaction.redact(line)
    assert VALUE not in redaction.client_redact(line)


# MySQL's duplicate-entry message, written inside a double-quoted string as pymysql, aiomysql and
# SQLAlchemy render the error: (1062, "Duplicate entry '<value>' for key '<table>.<key>'"). The
# same message unwrapped is hidden; wrapped in double quotes its literals were read as a name.


@pytest.mark.parametrize(
    "line",
    [
        f"(1062, \"Duplicate entry '{VALUE}' for key 'users.password'\")",
        f"pymysql.err.IntegrityError: (1062, \"Duplicate entry '{VALUE}' for key 'password'\")",
        f"error: \"Duplicate entry '{VALUE}' for key 'users.api_token'\"",
    ],
)
def test_mysql_duplicate_entry_in_double_quotes_hides_the_value(line: str) -> None:
    assert VALUE not in redaction.redact(line)
    assert VALUE not in redaction.client_redact(line)


# The unwrapped message already hidden stays hidden (a guard for the fix).


def test_unwrapped_duplicate_entry_stays_hidden() -> None:
    line = f"Duplicate entry '{VALUE}' for key 'users.password'"
    assert VALUE not in redaction.redact(line)


# SQL Server's duplicate-key error repeats the value after the constraint or index it names.


@pytest.mark.parametrize(
    "line",
    [
        "Violation of UNIQUE KEY constraint 'UQ_users_password'. Cannot insert duplicate key in"
        f" object 'dbo.users'. The duplicate key value is ({VALUE}).",
        "Cannot insert duplicate key row in object 'dbo.sessions' with unique index"
        f" 'IX_sessions_token'. The duplicate key value is ({VALUE}).",
    ],
)
def test_sql_server_duplicate_key_value_hides_a_credential_keys_value(line: str) -> None:
    assert VALUE not in redaction.redact(line)
    assert VALUE not in redaction.client_redact(line)


# A key that names no credential keeps the value the engine repeats: the error stays readable.


@pytest.mark.parametrize(
    "line",
    [
        f"DETAIL:  Key (email)=({VALUE}) already exists.",
        f"(1062, \"Duplicate entry '{VALUE}' for key 'users.email'\")",
        "Violation of UNIQUE KEY constraint 'UQ_users_email'. Cannot insert duplicate key in"
        f" object 'dbo.users'. The duplicate key value is ({VALUE}).",
    ],
)
def test_a_key_naming_no_credential_keeps_its_value(line: str) -> None:
    assert VALUE in redaction.redact(line)


def test_a_credential_columns_value_beside_another_column_is_the_one_hidden() -> None:
    out = redaction.redact(f"Key (region, api_key)=(north, {VALUE}) already exists.")
    assert out.startswith("Key (region, api_key)=(north, [REDACTED"), out
