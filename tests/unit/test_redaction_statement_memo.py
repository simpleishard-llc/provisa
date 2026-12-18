# Copyright (c) 2026 Kenneth Stott
# Canary: 9f314bd8-0572-41bc-9277-081bbfb76d38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A kept statement is redacted once per state of the rules and values held (REQ-2404's CPU bound
on a cached read, REQ-2087's redaction): the same statement again is the memo's, and any change
to the rules or values held gives the new result for the same text."""

# Requirements: REQ-2087, REQ-2404

from __future__ import annotations

import pytest

from provisa.security import redaction

SECRET = "Xq9vLm2pT7wZ"
STATEMENT = f"SELECT * FROM t WHERE note = 'B-1234 {SECRET}'"


def _resolve(reference: str) -> str:
    return reference


@pytest.fixture(autouse=True)
def _fresh():
    redaction.reset()
    redaction.set_org("acme", [], {}, _resolve)
    yield
    redaction.reset()


@pytest.fixture
def redactions(monkeypatch):
    """Each statement actually redacted (not given by the memo)."""
    done: list[str] = []
    redacted = redaction._statement_redacted

    def counted(state, text, org_id, language):
        done.append(text)
        return redacted(state, text, org_id, language)

    monkeypatch.setattr(redaction, "_statement_redacted", counted)
    return done


def test_the_same_statement_again_is_not_redacted_again(redactions):
    first = redaction.redact_statement(STATEMENT, "acme", "sql")
    assert redaction.redact_statement(STATEMENT, "acme", "sql") == first
    assert redactions == [STATEMENT]


def test_another_org_or_language_is_redacted_on_its_own(redactions):
    redaction.redact_statement(STATEMENT, "acme", "sql")
    redaction.redact_statement(STATEMENT, None, "sql")
    redaction.redact_statement(STATEMENT, "acme", "graphql")
    assert redactions == [STATEMENT] * 3


def test_a_rules_swap_gives_the_new_result_for_the_same_text(redactions):
    assert "B-1234" in redaction.redact_statement(STATEMENT, "acme", "sql")
    badge = redaction.parse_rules([{"name": "badge", "pattern": r"B-\d{4}"}], "org")
    redaction.set_org("acme", badge, {}, _resolve)
    after = redaction.redact_statement(STATEMENT, "acme", "sql")
    assert "B-1234" not in after
    assert "[REDACTED:badge]" in after
    redaction.set_org("acme", [], {}, _resolve)
    assert "B-1234" in redaction.redact_statement(STATEMENT, "acme", "sql")
    assert redactions == [STATEMENT] * 3


def test_a_secret_held_later_is_replaced_in_the_same_text():
    assert SECRET in redaction.redact_statement(STATEMENT, "acme", "sql")
    redaction.set_org("acme", [], {"db": SECRET}, _resolve)
    assert SECRET not in redaction.redact_statement(STATEMENT, "acme", "sql")


def test_a_state_put_in_force_directly_is_not_served_by_the_last_ones_memo():
    """A state put in force without ``_swap`` (a test's restore) is redacted by itself too."""
    before = redaction._state
    redaction.set_org("acme", [], {"db": SECRET}, _resolve)
    held = redaction._state
    assert SECRET not in redaction.redact_statement(STATEMENT, "acme", "sql")
    redaction._state = before
    try:
        assert SECRET in redaction.redact_statement(STATEMENT, "acme", "sql")
    finally:
        redaction._state = held


def test_reset_forgets_what_was_redacted(redactions):
    redaction.redact_statement(STATEMENT, "acme", "sql")
    redaction.reset()
    redaction.redact_statement(STATEMENT, "acme", "sql")
    assert redactions == [STATEMENT] * 2


def test_the_memo_keeps_at_most_its_size_the_least_recently_used_forgotten(monkeypatch, redactions):
    monkeypatch.setattr(redaction, "STATEMENT_MEMO_SIZE", 2)
    a, b, c = (f"SELECT {n} FROM t" for n in "abc")
    for text in (a, b, a, c):  # b is used least recently when c comes
        redaction.redact_statement(text, "acme", "sql")
    assert len(redaction._statement_memo.kept) == 2
    redaction.redact_statement(a, "acme", "sql")
    redaction.redact_statement(b, "acme", "sql")
    assert redactions == [a, b, c, b]
