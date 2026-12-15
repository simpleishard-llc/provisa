# Copyright (c) 2026 Kenneth Stott
# Canary: 8e3a51c7-2b9d-4f06-a1c4-7d5e93b02f18
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What an audit row keeps of a SQL statement that holds a credential where no name stands, or
that the dialect never reads (REQ-2087, amended 2026-12-15). A refused statement is audited too
(provisa/audit/writer.py: route None for a refused statement). Every value here is made up."""

# Requirements: REQ-2087

from __future__ import annotations

import time

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

PW = "Kestrel7lampQz"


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
        f"ALTER ROLE app PASSWORD {PW}",
        f"CREATE USER app WITH PASSWORD {PW}",
        f"CREATE ROLE app LOGIN PASSWORD {PW} VALID UNTIL 'infinity'",
        f"ALTER ROLE app PASSWORD /* the new one */ {PW}",
        f"/* rotate */ ALTER USER app ENCRYPTED PASSWORD {PW}",
        f"SELECT 'a;b'; alter group app password {PW}",
    ],
)
def test_a_held_value_written_bare_where_the_grammar_takes_a_password_is_replaced(sql):
    """Postgres takes a string or NULL after PASSWORD, never a name: the bare word there is no name
    the statement read, and the statement is refused and audited with it."""
    redaction.note_secret_value("credential", PW)
    out = redaction.redact_statement(sql, "acme", "sql")
    assert PW not in out, out


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT password {PW} FROM t",
        f"SELECT 'ALTER ROLE app' AS password, {PW} FROM t",
        f"ALTER ROLE app PASSWORD 'x'; SELECT password {PW} FROM t",
    ],
)
def test_a_held_value_after_password_outside_a_role_statement_is_a_name_it_read(sql):
    """Only a role statement takes a password after PASSWORD: elsewhere the word after it is a
    name the statement read (here a column alias or a column), and stays."""
    redaction.note_secret_value("credential", PW)
    out = redaction.redact_statement(sql, "acme", "sql")
    assert PW in out, out


@pytest.mark.parametrize(
    "sql",
    [
        "ALTER ROLE app PASSWORD 'harvest'; SELECT '",
        "ALTER ROLE app PASSWORD 'harvest' /* never closed",
    ],
)
def test_a_credential_position_before_a_quote_or_comment_never_closed_is_replaced(sql):
    out = redaction.redact_statement(sql, "acme", "sql")
    assert "harvest" not in out, out


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 'AKIAIOSFODNN7EXAMPLE', '",
        "SELECT 'Bearer abcdefghijklmnopqrstuvwxyz012345' /* never closed",
    ],
)
def test_a_built_in_shape_in_a_closed_literal_of_a_statement_never_closed_is_replaced(sql):
    out = redaction.redact_statement(sql, "acme", "sql")
    assert "AKIAIOSFODNN7EXAMPLE" not in out and "abcdefghijklmnopqrstuvwxyz012345" not in out, out


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT 'a\\' , \"{PW}\" , '",
        f"SELECT x FROM t WHERE p = E'\\\\' \"{PW}\" '",
    ],
)
def test_a_quoted_held_value_in_a_statement_the_dialect_never_reads_is_replaced(sql):
    """The statement does not lex, so no word of it is a name the statement read; read as a reader
    of backslash escapes reads it (standard_conforming_strings off, MySQL), the value is inside a
    literal."""
    redaction.note_secret_value("credential", PW)
    out = redaction.redact_statement(sql, "acme", "sql")
    assert PW not in out, out


def test_held_values_among_credential_positions_cost_time_in_proportion():
    """A held value written many times as a name, with many credential positions after it: each
    held value is checked against the positions in proportion to the text, not to their product."""
    import gc

    redaction.note_secret_value("credential", PW)
    size = 100_000
    unit = "PASSWORD 'harvest' "
    took = []
    gc.collect()
    gc.freeze()
    try:
        for n in (size, 2 * size):
            count = n // (len(PW) + len(unit) + 3)
            text = f"x {PW} " * count + unit * count
            start = time.perf_counter()
            redaction.redact_statement(text, "acme", "sql")
            took.append(time.perf_counter() - start)
    finally:
        gc.unfreeze()
    assert not (took[1] > 3 * took[0] and took[1] > 0.3 or took[1] > 2), took
