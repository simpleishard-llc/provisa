# Copyright (c) 2026 Kenneth Stott
# Canary: fc45e728-cbf5-4652-bdf9-08b4401fb386
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Credential forms of a kept statement and a log line beyond review 13's (REQ-2087, amended
2026-12-15): a credential column paired with a value by position in a row, every entry of a list a
comparison takes, a bare value of any credential key in a property list, a PL/pgSQL declaration in
any statement of a block's DECLARE section, and a log line that keeps a dollar quote's close.
Every value here is made up and none is held."""

# Requirements: REQ-2087

from __future__ import annotations

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

VALUE = "zebra"


@pytest.fixture(autouse=True)
def _org():
    redaction.reset()
    redaction.set_org("acme", [], {}, lambda reference: reference)
    token = set_current_org("acme")
    yield
    reset_current_org(token)
    redaction.reset()


def _kept(sql: str) -> tuple[str, str]:
    return redaction.redact_statement(sql, "acme", "sql"), redaction.redact(sql, "acme")


@pytest.mark.parametrize(
    "sql",
    [
        # A row pairs the credential column with its value by position.
        "SELECT * FROM t WHERE (password, u) = ('zebra', 'u')",
        "SELECT * FROM t WHERE (u, password) <> ('u', 'zebra')",
        "SELECT * FROM t WHERE ('zebra', 'u') = (password, u)",
        "UPDATE t SET (n, password) = ('a', 'zebra')",
        "UPDATE t SET (n, password) = ROW('a', 'zebra')",
        # A reversed IN.
        "SELECT * FROM t WHERE 'zebra' IN (password)",
        "SELECT * FROM t WHERE 'zebra' NOT IN (u, password)",
        # Every entry of the list a comparison takes.
        "SELECT * FROM t WHERE password = ANY(ARRAY['a', 'zebra'])",
        "SELECT * FROM t WHERE password <> ALL (ARRAY['a', ('zebra')])",
        "SELECT * FROM t WHERE password IN ('a', CAST('zebra' AS text))",
        # A bare value of any credential key in a property list.
        "CREATE SERVER s FOREIGN DATA WRAPPER x OPTIONS (host 'h', password zebra, port '1')",
        "CREATE SERVER s FOREIGN DATA WRAPPER x OPTIONS (api_key zebra)",
        "ALTER SERVER s OPTIONS (SET api_key zebra)",
        'CREATE CATALOG c USING x WITH ("connection-password" = zebra, "connection-user" = u)',
        "CREATE SECRET s (TYPE s3, KEY_ID 'k', SECRET ('zebra'))",
        # A declaration after another in a block's DECLARE section, and a block written as a string.
        "DO $$ DECLARE a int := 1; password text := 'zebra'; BEGIN NULL; END $$",
        "DO 'DECLARE password text := ''zebra''; BEGIN NULL; END'",
    ],
)
def test_the_value_is_hidden_in_the_kept_statement_and_the_log_line(sql):
    for out in _kept(sql):
        assert VALUE not in out, out


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT dblink_connect($$host=h password=zebra$$)",
        "CREATE SUBSCRIPTION s CONNECTION $x$host=h password=zebra$x$ PUBLICATION p",
    ],
)
def test_the_log_line_keeps_the_dollar_quotes_close(sql):
    statement, line = _kept(sql)
    assert VALUE not in line and VALUE not in statement
    tag = "$x$" if "$x$" in sql else "$$"
    assert line.count(tag) == 2, line
    assert line == statement, (line, statement)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT password FROM t WHERE x = 'zebra'",
        "SELECT f(password, x) = ('a', 'zebra')",
        "SELECT * FROM t WHERE (password, u) IN (('a', 'b')) AND c = 'zebra'",
        "SELECT CAST(password AS text), 'zebra' FROM t",
    ],
)
def test_every_literal_of_a_statement_naming_a_credential_field_is_hidden(sql):
    """REQ-2087, amended 2026-12-16 (supersedes the per-form comparison list): a statement that
    names a credential field anywhere hides every literal it writes, compared with the column or
    not."""
    for out in _kept(sql):
        assert VALUE not in out, out


def test_a_double_quoted_name_inside_a_cast_is_kept():
    """A double-quoted name inside a cast is a column's name, kept in the statement."""
    sql = 'SELECT * FROM t WHERE password = CAST("zebra" AS text)'
    assert VALUE in redaction.redact_statement(sql, "acme", "sql")
