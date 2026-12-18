# Copyright (c) 2026 Kenneth Stott
# Canary: 2c623014-acb9-45fc-acb1-ba3b507c65b7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Release review 13 of what an audit row and a log line keep of a SQL statement (REQ-2087, amended
2026-12-15: whatever the value, everywhere; one reader for statements, log lines and spans; the one
exception to the PostgreSQL reading, a double-quoted value in every comparison form). Positional
secrets are a stated limit and are not tested here. Every value here is made up and none is held."""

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


def _kept(sql: str) -> tuple[str, str]:
    return redaction.redact_statement(sql, "acme", "sql"), redaction.redact(sql, "acme")


# A password in a connection string is hidden whatever the literal's quoting: dollar-quoted too.
_DOLLAR_CONNECTION_STRINGS = [
    "SELECT dblink_connect($$host=h password=zebra$$)",
    "SELECT dblink_connect($x$host=h password=zebra$x$)",
    "CREATE SUBSCRIPTION s CONNECTION $$host=h password=zebra$$ PUBLICATION p",
    "ATTACH $$host=h password=zebra$$ AS p (TYPE postgres)",
    "SELECT * FROM postgres_scan($$host=h password=zebra$$, 'public', 't')",
]

# OPTIONS (password ...) hides the value whatever its quoting, bare included.
_BARE_OPTION = ["CREATE SERVER s FOREIGN DATA WRAPPER x OPTIONS (password zebra)"]

# A credential's value in every comparison form, as an IN list or = takes it.
_COMPARISONS = [
    "SELECT * FROM t WHERE password = ANY(ARRAY['zebra'])",
    "SELECT * FROM t WHERE password = ANY('{zebra}')",
    "SELECT * FROM t WHERE password IN ('a', ('zebra'))",
    'SELECT * FROM t WHERE password IN ("a", ("zebra"))',
    'SELECT * FROM t WHERE password = (("zebra"))',
    'SELECT * FROM t WHERE "zebra" = password',
    'SELECT * FROM t WHERE "zebra" <> t.password',
]

# A plpgsql variable named for a credential, as T-SQL's DECLARE @password type = ... is read.
_DECLARED = [
    "DO $$ DECLARE password text := 'zebra'; BEGIN NULL; END $$",
    "DO $$ DECLARE password CONSTANT text := 'zebra'; BEGIN NULL; END $$",
    "DO $$ DECLARE password text DEFAULT 'zebra'; BEGIN NULL; END $$",
    "DO $$ DECLARE password varchar(50) = 'zebra'; BEGIN NULL; END $$",
]

# A continued literal is one string: a connection-string key or address split across its parts,
# or written with U& escapes, is read as the string PostgreSQL reads.
_CONTINUED = [
    "SELECT dblink_connect('host=h passw' 'ord=zebra')",
    "SELECT dblink_connect('host=h passw'\n'ord=zebra')",
    "SELECT dblink_connect(U&'host=h pass\\0077ord=zebra')",
]

# A value whose bare or parenthesized form follows a credential key the statement names.
_KEYED = [
    'CREATE CATALOG c USING x WITH ("connection-password" = zebra)',
    "CREATE SECRET s (TYPE s3, SECRET ('zebra'))",
]


@pytest.mark.parametrize(
    "sql",
    _DOLLAR_CONNECTION_STRINGS + _BARE_OPTION + _COMPARISONS + _DECLARED + _CONTINUED + _KEYED,
)
def test_a_credential_is_hidden_in_the_kept_statement_and_the_log_line(sql):
    statement, line = _kept(sql)
    assert VALUE not in statement, statement
    assert VALUE not in line, line


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM t WHERE c = 'postgresql://u:zeb' 'ra@h/d'",
        "SELECT dblink_connect('host=h password=zeb' 'ra')",
    ],
)
def test_a_continued_credential_is_hidden_in_every_part(sql):
    """'zeb' 'ra' is the one string 'zebra': no part of it stays, as a role statement's
    continued password hides every part."""
    for out in _kept(sql):
        assert "zeb" not in out and "'ra" not in out, out


@pytest.mark.parametrize(
    "sql",
    [
        'SELECT * FROM t WHERE password = "zebra"',
        'SELECT * FROM t WHERE password IN ("a", "zebra")',
        'SELECT * FROM t WHERE password BETWEEN "a" AND "zebra"',
        "SELECT * FROM t WHERE password = 'a' \"zebra\"",
    ],
)
def test_the_documented_double_quoted_forms_are_hidden(sql):
    """docs/security.md states these forms of the one exception to the PostgreSQL reading."""
    for out in _kept(sql):
        assert VALUE not in out, out
