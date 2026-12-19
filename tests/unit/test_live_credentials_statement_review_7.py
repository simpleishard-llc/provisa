# Copyright (c) 2026 Kenneth Stott
# Canary: bcc7b9e5-4939-483e-b668-7035bf676743
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Release review 7 of what an audit row keeps of a SQL statement (REQ-2087, amended 2026-12-15):
every literal form after PASSWORD and every other place a dialect gives a secret never reaches the
row, and hiding costs time in proportion to the statement's length. Every value here is made up
and none is held: a statement that sets a password is the first time the server sees it."""

# Requirements: REQ-2087

from __future__ import annotations

import gc
import time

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


# High: a time cost that grows with the square of the statement's length.


def test_set_password_keywords_with_literals_between_cost_time_in_proportion():
    """MySQL's SET PASSWORD reads its value after the first = outside a literal. Read again for
    each PASSWORD word, from that word to the statement's end, a statement of many PASSWORD words
    and literals holding = costs the square of its length: 260 kB took 45 s on the event loop. The
    time is this thread's CPU time, not the wall clock, which counts what other workers on a loaded
    runner take from it (review 15's doubling check failed in Unit run 50422645674 on a load spike);
    a first, short text compiles the patterns, so the first measured text pays no setup."""
    took = []
    _kept("SET PASSWORD " + "password '=' " * 50)
    gc.collect()
    gc.freeze()
    try:
        for n in (2_500, 5_000):
            text = "SET PASSWORD " + "password '=' " * n
            start = time.thread_time()
            _kept(text)
            took.append(time.thread_time() - start)
    finally:
        gc.unfreeze()
    assert not (took[1] > 3 * took[0] and took[1] > 0.3), took


# High: a role named password takes the PASSWORD keyword as its own value.


@pytest.mark.parametrize(
    "sql",
    [
        f"CREATE ROLE password PASSWORD $${TYPED}$$",
        f"ALTER USER password PASSWORD U&'{TYPED}'",
        f"CREATE ROLE password PASSWORD 'ab'\n'{TYPED}'",
        f"CREATE ROLE sslpassword PASSWORD $${TYPED}$$",
    ],
)
def test_a_role_named_password_still_hides_the_password_after_password(sql):
    """The bare word after a role's name password is the keyword PASSWORD, not the password: the
    literal after the keyword is the password, in every form Postgres reads."""
    out = _kept(sql)
    assert TYPED not in out, out


def test_a_short_password_of_a_role_named_password_is_replaced():
    out = _kept("CREATE ROLE password PASSWORD 'abc'")
    assert "'abc'" not in out, out


# High: MySQL's double-quoted string is a string, not a name.


@pytest.mark.parametrize(
    "sql",
    [
        f'SET PASSWORD FOR u = "{TYPED}"',
        f'SET PASSWORD = PASSWORD("{TYPED}")',
        f'ALTER ROLE app PASSWORD "{TYPED}"',
    ],
)
def test_a_double_quoted_password_is_replaced(sql):
    """MySQL reads "..." as a string (the default sql_mode), so SET PASSWORD = "x" sets the
    password x; in a Postgres role statement the grammar takes only a password after PASSWORD, and
    a mistyped statement is kept too."""
    out = _kept(sql)
    assert TYPED not in out, out


# High: the current password named by REPLACE.


@pytest.mark.parametrize(
    "sql",
    [
        f"ALTER USER u IDENTIFIED BY 'newpw9x8y' REPLACE '{TYPED}'",
        f"ALTER USER u IDENTIFIED BY newpw9x8y REPLACE {TYPED}",
        f'ALTER USER u IDENTIFIED BY "newpw9x8y" REPLACE "{TYPED}"',
        f"SET PASSWORD = 'newpw9x8y' REPLACE '{TYPED}'",
    ],
)
def test_the_current_password_after_replace_is_replaced(sql):
    """MySQL (ALTER USER ... IDENTIFIED BY 'new' REPLACE 'current', SET PASSWORD ... REPLACE) and
    Oracle (IDENTIFIED BY new REPLACE old) take the current password after REPLACE."""
    out = _kept(sql)
    assert TYPED not in out, out


# High: DuckDB's CREATE SECRET takes a bare or double-quoted value as a string.


@pytest.mark.parametrize(
    "sql",
    [
        f"CREATE SECRET (TYPE s3, KEY_ID 'kid', SECRET {TYPED})",
        f'CREATE SECRET (TYPE s3, KEY_ID "kid", SECRET "{TYPED}")',
        f"CREATE SECRET s (TYPE postgres, PASSWORD {TYPED})",
    ],
)
def test_a_duckdb_secret_written_bare_or_double_quoted_is_replaced(sql):
    """DuckDB reads a CREATE SECRET option written as a name as its text (TYPE s3 is written so):
    SECRET x and SECRET "x" both store the secret x."""
    out = _kept(sql)
    assert TYPED not in out, out


# Medium: MySQL's backslash escape inside a string.


@pytest.mark.parametrize(
    "sql",
    [
        f"CREATE USER u IDENTIFIED BY 'a\\'{TYPED}'",
        f"SET PASSWORD FOR u = 'a\\' {TYPED}'",
    ],
)
def test_a_mysql_password_with_an_escaped_quote_is_replaced_whole(sql):
    """MySQL reads \\' inside a string as a quote, so the password runs to the last quote; read as
    Postgres reads it the literal closes early and the rest of the password is left."""
    out = _kept(sql)
    assert TYPED not in out, out


# Medium: Snowflake's CREATE OR REPLACE USER is a role statement.


def test_create_or_replace_user_is_a_role_statement():
    """Snowflake's CREATE OR REPLACE USER sets a password as CREATE USER does: whatever the value."""
    out = _kept("CREATE OR REPLACE USER u PASSWORD = 'abc'")
    assert "'abc'" not in out, out


# Low: a short value where a password or secret key stands.


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE USER MAPPING FOR u SERVER s OPTIONS (user 'u', password 'abc')",
        "CREATE SECRET (TYPE s3, SECRET 'abc')",
        "CREATE LOGIN l WITH PASSWORD = 'abc'",
    ],
)
def test_a_short_value_after_a_password_or_secret_key_is_replaced(sql):
    """The literal after PASSWORD is replaced whatever the value (REQ-2087 amended 2026-12-15):
    a three-character password is still a password."""
    out = _kept(sql)
    assert "'abc'" not in out, out
