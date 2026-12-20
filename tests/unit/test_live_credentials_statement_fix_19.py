# Copyright (c) 2026 Kenneth Stott
# Canary: 3b0f7d52-8a4e-4c1b-9e57-6d2f1a9c0e84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What an audit row and a log line keep of a SQL statement (REQ-2087, amended 2026-12-16 after
review 16): a statement names a credential field when any identifier or string literal in it
contains a credential word; only a quoted option key inside an OPTIONS or WITH property list is a
key; statement boundaries follow every dialect's control words; where a backslash precedes a quote
the MySQL reading runs as well."""

# Requirements: REQ-2087

from __future__ import annotations

import gc
import time

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

VALUE = "Zq7hunter2Xy"


@pytest.fixture(autouse=True)
def _one_org():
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
        f"SELECT * FROM users WHERE password_hash = crypt('{VALUE}', password_hash)",
        f"SELECT * FROM users WHERE password1 = '{VALUE}'",
        f"SELECT passwords FROM users WHERE name = '{VALUE}'",
        f"UPDATE users SET password_confirm = '{VALUE}'",
        f"SELECT * FROM logins WHERE userpass = '{VALUE}'",
        f"SELECT * FROM logins WHERE dbPass = '{VALUE}'",
        f"SELECT * FROM logins WHERE pw_hash = md5('{VALUE}')",
        f"SELECT * FROM settings WHERE name = 'password' AND value = '{VALUE}'",
        f"SELECT format('UPDATE users SET password = %L', '{VALUE}')",
        f"SELECT * FROM t WHERE \"Password_Hash\" = '{VALUE}'",
    ],
    ids=[
        "suffixed_name",
        "numbered_name",
        "plural_name",
        "confirm_name",
        "word_ending_in_pass",
        "camel_case_pass",
        "pw_prefix",
        "literal_names_the_field",
        "format_string_names_the_field",
        "quoted_name",
    ],
)
def test_a_name_or_literal_containing_a_credential_word_hides_every_literal(sql):
    kept, line = _kept(sql)
    assert VALUE not in kept, kept
    assert VALUE not in line, line


def test_a_statement_naming_no_credential_word_keeps_its_literals():
    sql = f"SELECT * FROM passengers WHERE name = '{VALUE}' -- password"
    kept, _ = _kept(sql)
    assert VALUE in kept, kept


def test_a_credential_word_names_only_its_own_statement():
    sql = f"SELECT name FROM t WHERE a = '{VALUE}'; SELECT password_hash FROM users"
    kept, _ = _kept(sql)
    assert VALUE in kept, kept


def test_an_options_key_written_as_a_string_stays():
    sql = f"CREATE TABLE t USING jdbc OPTIONS ('url' 'jdbc:x', 'password' '{VALUE}')"
    kept, line = _kept(sql)
    assert "'password'" in kept, kept
    assert VALUE not in kept, kept
    assert VALUE not in line, line


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT * FROM users WHERE ('{VALUE}' <> password)",
        f"SELECT * FROM users WHERE pw_hash IN ('{VALUE}', 'b')",
        f"SELECT ('{VALUE}' = password) FROM users",
    ],
    ids=["not_equal", "in_list_first", "select_list"],
)
def test_a_literal_followed_by_a_comparison_is_no_key(sql):
    kept, line = _kept(sql)
    assert VALUE not in kept, kept
    assert VALUE not in line, line


@pytest.mark.parametrize(
    "sql",
    [
        f"IF @new = '{VALUE}' UPDATE users SET password = @new",
        f"WHILE @n = '{VALUE}' UPDATE users SET password = @n",
        f"IF @a = 1 SELECT 1 ELSE UPDATE users SET password = '{VALUE}'",
        f"PREPARE q AS UPDATE users SET password = $1 WHERE name = '{VALUE}'",
    ],
    ids=["if", "while", "else", "prepare"],
)
def test_control_words_keep_a_body_with_its_statement(sql):
    kept, line = _kept(sql)
    assert VALUE not in kept, kept
    assert VALUE not in line, line


def test_the_mysql_reading_runs_where_a_backslash_precedes_a_quote():
    # Postgres reads '\' as a closed literal and the rest of the line as a comment, so its reading
    # names no credential field; MySQL reads '\' -- ' as one literal and then names password.
    sql = f"SELECT '{VALUE}', '\\' -- ', password FROM users"
    kept, line = _kept(sql)
    assert VALUE not in kept, kept
    assert VALUE not in line, line


def _took(text: str) -> float:
    # CPU time of this process: time the process spends descheduled while a loaded CI runner
    # serves other work is not counted, so the ratio measures the code, not the machine.
    start = time.process_time()
    _kept(text)
    return time.process_time() - start


def _doubling_times(unit: str) -> list[float]:
    # Best of five rounds, each round timing every size once. A sibling worker sharing the core
    # slows the CPU time of a stretch of consecutive calls; interleaving the sizes spreads that
    # stretch across sizes, so each size keeps an uncontended round.
    texts = [unit * (size // len(unit)) for size in (50_000, 100_000, 200_000)]
    gc.collect()
    gc.freeze()
    try:
        _kept(texts[0])
        best = [float("inf")] * len(texts)
        for _ in range(5):
            for i, text in enumerate(texts):
                best[i] = min(best[i], _took(text))
        return best
    finally:
        gc.unfreeze()


def _assert_each_doubling_at_most_about_doubles(took: list[float]) -> None:
    for smaller, larger in zip(took, took[1:]):
        assert not (larger > 3 * smaller and larger > 0.3), took


@pytest.mark.parametrize(
    "unit",
    [
        "SELECT pw_hash, 'a\\' -- ', 'b' FROM t WHERE c = 'password';\n",
        "IF @a = 'x' UPDATE u SET dbPass = 'y' ",
        "('a' = pass1) OR ",
        "'\\'",
    ],
    ids=["statements", "control_words", "parenthesized", "backslashes"],
)
def test_each_doubling_at_most_about_doubles_the_time(unit):
    _assert_each_doubling_at_most_about_doubles(_doubling_times(unit))


def test_time_the_process_spends_descheduled_is_not_counted(monkeypatch):
    # A loaded CI runner took this process off the CPU during one measurement (run 50555159770:
    # [0.284, 0.870, 0.995] for a linear scan); a sleep inside the timed call stands in for that.
    unit = "('a' = pass1) OR "
    middle = len(unit * (100_000 // len(unit)))
    redact = redaction.redact

    def descheduled(sql: str, org: str) -> str:
        if len(sql) == middle:
            time.sleep(0.5)
        return redact(sql, org)

    monkeypatch.setattr(redaction, "redact", descheduled)
    _assert_each_doubling_at_most_about_doubles(_doubling_times(unit))


def test_contention_over_consecutive_measurements_inflates_no_size(monkeypatch):
    # Under `-n auto` a sibling xdist worker on the same physical core (SMT) slows this process's
    # CPU time for a stretch of consecutive measurements (run 50558833575, control_words:
    # [0.121, 0.381, 0.498] for a linear scan). CPU burned in the three timed calls starting with
    # the first one on the middle text stands in for that.
    unit = "('a' = pass1) OR "
    middle = len(unit * (100_000 // len(unit)))
    redact = redaction.redact
    calls = {"made": 0, "burst_from": 0}

    def contended(sql: str, org: str) -> str:
        calls["made"] += 1
        if len(sql) == middle and not calls["burst_from"]:
            calls["burst_from"] = calls["made"]
        if calls["burst_from"] and calls["made"] < calls["burst_from"] + 3:
            spin_until = time.process_time() + 0.5
            while time.process_time() < spin_until:
                pass
        return redact(sql, org)

    monkeypatch.setattr(redaction, "redact", contended)
    _assert_each_doubling_at_most_about_doubles(_doubling_times(unit))
