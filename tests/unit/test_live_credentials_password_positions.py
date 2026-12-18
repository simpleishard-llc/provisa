# Copyright (c) 2026 Kenneth Stott
# Canary: 95a55ac4-3db4-4795-8973-648d39ef36f0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What stands after PASSWORD in a kept SQL statement (REQ-2087, amended 2026-12-15): a credential,
held or not, in every form Postgres reads one, and nothing else around it. Every value here is made
up."""

# Requirements: REQ-2087

from __future__ import annotations

import time

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

TYPED = "hunter2xyz"


@pytest.fixture(autouse=True)
def _one_org():
    redaction.reset()
    redaction.set_org("acme", [], {}, lambda reference: reference)
    token = set_current_org("acme")
    yield
    reset_current_org(token)
    redaction.reset()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT password FROM users WHERE id = $1",
        "ALTER ROLE app PASSWORD NULL",
        "GRANT SELECT ON password_history TO app",
    ],
)
def test_what_names_no_credential_after_password_stays(sql):
    """A column named password and NULL say no credential; a parameter is no literal."""
    assert redaction.redact_statement(sql, "acme", "sql") == sql


def test_a_statement_naming_a_password_column_hides_every_literal():
    """REQ-2087, amended 2026-12-16: a statement that names a credential field anywhere hides every
    literal it writes; its names stay."""
    sql = "INSERT INTO users (name, password) VALUES ('ann', 'x')"
    assert redaction.redact_statement(sql, "acme", "sql") == (
        "INSERT INTO users (name, password) VALUES "
        "('[REDACTED:credential_field]', '[REDACTED:credential_field]')"
    )


def test_a_statement_naming_a_password_column_hides_its_numbers():
    """REQ-2087, amended 2026-12-16 after review 16: a number is a literal too; the names stay."""
    sql = "SELECT password FROM users WHERE id = 1"
    assert redaction.redact_statement(sql, "acme", "sql") == (
        "SELECT password FROM users WHERE id = [REDACTED:credential_field]"
    )


def test_a_reference_written_as_a_role_statements_password_is_replaced():
    """A role statement's password is replaced whatever its value looks like (REQ-2087, amended
    2026-12-15): Postgres sets the text of a reference as the password, as it sets any other."""
    sql = "ALTER ROLE app PASSWORD '${secret:APP_PW}'"
    out = redaction.redact_statement(sql, "acme", "sql")
    assert "APP_PW" not in out, out


def test_a_bare_word_after_password_outside_a_role_statement_stays():
    """Only a role statement's grammar takes a password there: elsewhere the word is the
    statement's own."""
    sql = "SELECT password typed_name FROM users"
    assert redaction.redact_statement(sql, "acme", "sql") == sql


def test_the_statement_after_a_role_statement_keeps_its_words():
    sql = f"ALTER ROLE app PASSWORD {TYPED}; SELECT password other_col FROM t"
    out = redaction.redact_statement(sql, "acme", "sql")
    assert TYPED not in out, out
    assert "other_col" in out, out


def test_a_dollar_quoted_password_is_never_continued():
    """A dollar-quoted literal is not continued by the next line's literal: that one is the
    statement's own, hidden as its own literal since the statement names a password (REQ-2087,
    amended 2026-12-16: a statement naming a credential field hides every literal)."""
    sql = f"ALTER ROLE app PASSWORD $${TYPED}$$\n'kept_value'"
    out = redaction.redact_statement(sql, "acme", "sql")
    assert out == (
        "ALTER ROLE app PASSWORD $$[REDACTED:credential_field]$$\n'[REDACTED:credential_field]'"
    ), out


def test_a_literal_on_the_same_line_is_no_continuation():
    """Each literal is its own: the user's is hidden as a literal of a statement naming a password
    (REQ-2087, amended 2026-12-16), not as part of the password's."""
    sql = f"CREATE USER MAPPING FOR u SERVER s OPTIONS (password '{TYPED}', user 'kept_user')"
    out = redaction.redact_statement(sql, "acme", "sql")
    assert out == (
        "CREATE USER MAPPING FOR u SERVER s OPTIONS (password '[REDACTED:credential_field]', "
        "user '[REDACTED:credential_field]')"
    ), out


def _cpu_seconds(texts: list[str]) -> list[float]:
    """The fewest CPU seconds of :data:`REPEATS` redactions of each text, taken in turn.

    A ratio of wall times measures the runner as much as the redaction: a loaded CI shard stalled
    one size and not the other (0.30 s against 0.93 s, unit run 50228651284). The process's own CPU
    time leaves out the time it waits for a core, and the least of several runs taken in turn leaves
    out what a busy core added to one of them, so the ratio is the redaction's own (REQ-2087: each
    part of the statement is read a bounded number of times). Each run starts from a fresh state,
    so none is answered from the statement memo."""
    import gc

    best = [float("inf")] * len(texts)
    gc.collect()
    gc.freeze()
    try:
        for _ in range(REPEATS):
            for i, text in enumerate(texts):
                redaction.reset()
                redaction.set_org("acme", [], {}, lambda reference: reference)
                start = time.process_time()
                redaction.redact_statement(text, "acme", "sql")
                best[i] = min(best[i], time.process_time() - start)
    finally:
        gc.unfreeze()
    return best


REPEATS = 3


def _lexes(text: str) -> bool:
    return redaction._sql_parts(text).open_from is None


def test_password_positions_cost_time_in_proportion():
    """Many PASSWORD keywords after long white space, and long white space between a keyword and its
    literal: each part of the statement is read a bounded number of times."""
    size = 100_000
    texts = []
    for n in (size, 2 * size):
        head = "ALTER ROLE app" + " " * (n // 2)
        unit = "PASSWORD pw_value_x "
        texts.append(
            head + unit * (n // (2 * len(unit))) + "PASSWORD" + " " * (n // 4) + "'tail_pw'"
        )
    took = _cpu_seconds(texts)
    assert not (took[1] > 3 * took[0] and took[1] > 0.3), took


_RUN_TOGETHER_UNITS = ["password=", "password={", "password+", "PASSWORD $$", "password\n"]
_RUN_TOGETHER_HEADS = ["", "ALTER ROLE app "]


def _run_together(head: str, unit: str, size: int) -> list[str]:
    """The statement at ``size`` and at twice ``size``: the second is the first's keywords written
    twice over, so both end alike. Cut at a character count, one size can end inside a dollar quote
    the other closes ("PASSWORD $$": 9,090 quotes at 100,000 characters, 18,181 at 200,000), and a
    statement that does not lex is redacted by another reader at another cost per character: the
    ratio compared two readers, not two sizes."""
    count = size // len(unit)
    return [head + unit * count, head + unit * (2 * count)]


@pytest.mark.parametrize("unit", _RUN_TOGETHER_UNITS)
@pytest.mark.parametrize("head", _RUN_TOGETHER_HEADS)
def test_the_sizes_compared_are_read_alike(head, unit):
    """Both sizes of a timing comparison lex alike, so one reader's cost is compared with itself."""
    small, large = _run_together(head, unit, 100_000)
    assert _lexes(small) == _lexes(large), (head, unit)


@pytest.mark.parametrize("unit", _RUN_TOGETHER_UNITS)
@pytest.mark.parametrize("head", _RUN_TOGETHER_HEADS)
def test_password_keywords_run_together_cost_time_in_proportion(head, unit):
    """Keywords written inside one long bare value, or one after another with nothing between:
    the value is read once, not once for each keyword in it."""
    took = _cpu_seconds(_run_together(head, unit, 100_000))
    assert not (took[1] > 3 * took[0] and took[1] > 0.3), took


@pytest.mark.parametrize("head", _RUN_TOGETHER_HEADS)
def test_keywords_in_a_dollar_quote_never_closed_cost_time_in_proportion(head):
    """A statement whose last dollar quote never closes is redacted as its log line reads it
    (REQ-2087, amended 2026-12-16): that reader too reads each keyword once."""
    small, large = (text + "$$" for text in _run_together(head, "PASSWORD $$", 100_000))
    assert not _lexes(small) and not _lexes(large)
    took = _cpu_seconds([small, large])
    assert not (took[1] > 3 * took[0] and took[1] > 0.3), took
