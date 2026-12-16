# Copyright (c) 2026 Kenneth Stott
# Canary: b2999147-f29f-41a4-bc31-e48fb28ff99a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Release review 12 of what an audit row and a log line keep of a SQL statement (REQ-2087, amended
2026-12-15: whatever the value, everywhere; every dialect's forms; one reader for statements, log
lines and spans; an unclosed literal hides to the end everywhere; positional secrets and a valid
PostgreSQL statement kept as PostgreSQL reads it are stated limits and are not tested here). Every
value here is made up and none is held."""

# Requirements: REQ-2087

from __future__ import annotations

import random

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction
from tests.unit.test_live_credentials_scoped import (
    _CLOSERS,
    _FIELDS,
    _JOINS,
    _OPENERS,
    _code,
    _continued_name,
    _credential_names_hidden,
    _mysql_read,
    _numbers_hidden,
    _opens_where_a_credential_stands,
    _out_code,
    _read_until_open,
    _same_code,
    _same_read,
)

MARKER = "[REDACTED:credential_field]"


@pytest.fixture(autouse=True)
def _two_orgs():
    redaction.reset()
    for org in ("acme", "other"):
        redaction.set_org(org, [], {}, lambda reference: reference)
    token = set_current_org("acme")
    yield
    reset_current_org(token)
    redaction.reset()


def _broken(sql: str, out: str) -> bool:
    """Whether ``out`` breaks the generated family's rule for ``sql`` (the same check as
    test_no_written_comment_or_quote_hides_a_table in test_live_credentials_scoped)."""
    code = _code(sql)
    numbers = _numbers_hidden(sql)
    if code is not None:
        return not _same_code(
            _out_code(out), _credential_names_hidden(code), _mysql_read(sql), numbers
        )
    read, rest = _read_until_open(sql)
    continued = _continued_name(read, rest, sql)
    opened = read[:-1] if continued else read
    hidden = _credential_names_hidden(opened)
    before = sql[: len(sql) - len(rest) - (len(read[-1]) if continued else 0)]
    if _opens_where_a_credential_stands(opened, before, rest):
        return not out.endswith(MARKER) or not _same_code(
            _out_code(out[: -len(MARKER)]), hidden, True, numbers
        )
    expected = (hidden + read[-1:] if continued else hidden), rest
    return not _same_read(out, expected, numbers)


@pytest.mark.parametrize("seed", range(1, 21))
def test_the_generated_family_holds_at_every_seed(seed):
    """The generated family of test_live_credentials_scoped run at seeds 1 to 20 (it runs at 11
    alone): every failing statement of the seed is listed, not only the first."""
    r = random.Random(seed)
    failures = []
    for _ in range(3000):
        before = (
            r.choice(_OPENERS) + " " + r.choice(_FIELDS) + r.choice(_JOINS) + r.choice(_OPENERS)
        )
        after = r.choice(_CLOSERS) + r.choice(_OPENERS)
        sql = f"SELECT {before} max(ssn_col) FROM hr.payroll_tab {after} WHERE 1 = 1"
        out = redaction.redact_statement(sql, "acme", "sql")
        if _broken(sql, out):
            failures.append((sql, out))
    assert not failures, "\n".join(f"{s!r}\n  -> {o!r}" for s, o in failures[:20]) + (
        f"\n({len(failures)} failing)"
    )


# --- the generated family's own reading of a never-closed statement --------------------------------


@pytest.mark.parametrize(
    ("sql", "kept"),
    [
        # A dollar-quoted value is never continued by a quote written against it: the quote opens a
        # literal of its own, after the value, where no credential stands.
        (
            "SELECT ( pwd:=$$ max(ssn_col) FROM hr.payroll_tab $$' WHERE 1 = 1",
            "SELECT ( pwd:=$$[REDACTED:credential_field]$$' WHERE 1 = 1",
        ),
        # A quoted name with a comment between it and a quote never closed: the comment is kept.
        # The quote never closed has the statement read as MySQL reads it too, which reads
        # " token=" as a string literal holding a credential word: hidden, as a literal hidden by
        # either reading is (REQ-2087, amended 2026-12-16 after review 16).
        (
            'SELECT " token="/* max(ssn_col) FROM hr.payroll_tab */" WHERE 1 = 1',
            'SELECT "[REDACTED:credential_field]"/* max(ssn_col) FROM hr.payroll_tab */" WHERE 1 = 1',
        ),
    ],
)
def test_the_seed_shapes_read_as_postgres_reads_them(sql, kept):
    """Every shape the generated family fails at seeds 1 to 20 (listed by
    test_the_generated_family_holds_at_every_seed) is one of these two kinds: the family's own
    reading takes a dollar-quoted value as continued by a quote written against it, and a quoted
    name as continued by a quote with a comment or a literal between. Postgres reads each as kept
    here, and the product keeps it so, but for what the MySQL reading hides."""
    assert redaction.redact_statement(sql, "acme", "sql") == kept


# --- a log line hides what the audit row hides (REQ-2087, amended 2026-12-15) ---------------------

VALUE = "Zq9reviewTwelve"


@pytest.mark.parametrize(
    "sql",
    [
        "SET PASSWORD FOR u = 'Zq9reviewTwelve'",
        "SET PASSWORD FOR 'u'@'h' = 'Zq9reviewTwelve'",
        "SET PASSWORD FOR u = PASSWORD('Zq9reviewTwelve')",
        "SET LOCAL my.secret TO 'Zq9reviewTwelve'",
        "SET SESSION my.token TO 'Zq9reviewTwelve'",
        "SET LOCAL my.token TO Zq9reviewTwelve",
    ],
)
@pytest.mark.parametrize("prefix", ["statement: ", "executing "])
def test_a_log_line_hides_what_the_audit_row_hides(sql, prefix):
    assert VALUE not in redaction.redact_statement(sql, "acme", "sql")
    line = redaction.client_redact(prefix + sql, "acme")
    assert VALUE not in line, line


# --- a stray quote written against a statement's first word ---------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 'ALTER ROLE r PASSWORD $$Zq9reviewTwelve$$",
        "SELECT 'ALTER ROLE r PASSWORD $t$Zq9reviewTwelve$t$",
        "SELECT 'ALTER ROLE r PASSWORD Zq9reviewTwelve",
    ],
)
def test_a_stray_quote_against_the_statement_word_hides_its_password(sql):
    """``SELECT ' ALTER ROLE r PASSWORD $$x$$`` hides x; the same with no space after the stray
    quote must too: which quote was the stray one is not known."""
    assert VALUE not in redaction.redact_statement(sql.replace("'A", "' A"), "acme", "sql")
    assert VALUE not in redaction.redact_statement(sql, "acme", "sql")
    assert VALUE not in redaction.client_redact("stmt: " + sql, "acme")


# --- docs/security.md: a double-quoted value after a credential's field and a join -----------------


def test_a_double_quoted_value_after_a_field_and_a_join_is_hidden():
    """docs/security.md: ``password = "x"``, which MySQL reads as a string, is hidden."""
    out = redaction.redact_statement(f'SELECT * FROM t WHERE password = "{VALUE}"', "acme", "sql")
    assert VALUE not in out, out


@pytest.mark.parametrize(
    "sql",
    [
        'SELECT * FROM t WHERE password IN ("a", "Zq9reviewTwelve")',
        'SELECT * FROM t WHERE password BETWEEN "a" AND "Zq9reviewTwelve"',
        'SELECT * FROM t WHERE password = "a" "Zq9reviewTwelve"',
        "SELECT * FROM t WHERE password = 'a' \"Zq9reviewTwelve\"",
    ],
)
def test_every_double_quoted_value_of_a_join_is_hidden(sql):
    """The joins whose single-quoted values are all hidden (IN's list, BETWEEN's second bound) hide
    their double-quoted ones too, and MySQL joins a string written next to the value into it."""
    out = redaction.redact_statement(sql, "acme", "sql")
    assert VALUE not in out, out


# --- a credential column's value in any comparison -------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM t WHERE password = text 'Zq9reviewTwelve'",
        "SELECT * FROM t WHERE (password) = 'Zq9reviewTwelve'",
        "SELECT * FROM t WHERE password COLLATE \"C\" = 'Zq9reviewTwelve'",
        "SELECT * FROM t WHERE 'Zq9reviewTwelve'::text = password",
        "SELECT * FROM t WHERE ('Zq9reviewTwelve') = password",
        "SELECT CASE password WHEN 'Zq9reviewTwelve' THEN 1 END FROM t",
    ],
)
def test_a_credential_column_compared_in_any_form_hides_its_value(sql):
    out = redaction.redact_statement(sql, "acme", "sql")
    assert VALUE not in out, out
