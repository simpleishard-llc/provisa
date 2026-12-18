# Copyright (c) 2026 Kenneth Stott
# Canary: 93bca16f-1c2f-48aa-bf96-997c189c66f3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Release review 21 of what a log line keeps of a SQL statement or prose (REQ-2087, amended
2026-12-16 after review 20, f80211a8b6: a call whose name holds a credential word is a statement
whatever prose key=value pairs the line holds and wherever it stands; in a prose clause that holds a
credential word, a value after =, :, is or was is hidden as one after to is)."""

# Requirements: REQ-2087

from __future__ import annotations

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

DIGITS = "73914826"


@pytest.fixture(autouse=True)
def _two_orgs():
    redaction.reset()
    for org in ("acme", "other"):
        redaction.set_org(org, [], {}, lambda reference: reference)
    token = set_current_org("acme")
    yield
    reset_current_org(token)
    redaction.reset()


# A call's arguments are written in every dialect's literal and parameter forms, and the name may
# stand at the end of a line or be quoted. Before, only an opening parenthesis, a plain literal, a
# number, NULL or @variable after a space or tab began a call, so with a prose key=value earlier in
# the line the numbers stayed.


@pytest.mark.parametrize(
    "line",
    [
        f"request_id=7 sp_password N'old', {DIGITS}, 'sa'",
        f"request_id=7 sp_password E'old', {DIGITS}",
        f"request_id=7 sp_password X'ab', {DIGITS}",
        f"request_id=7 sp_password $1, {DIGITS}",
        f"request_id=7 sp_password :old, {DIGITS}",
        f"request_id=7 sp_password ?, {DIGITS}",
        f"request_id=7 sp_password\n  NULL, {DIGITS}",
        f"request_id=7 [sp_password] NULL, {DIGITS}",
        f'request_id=7 "sp_password" NULL, {DIGITS}',
    ],
    ids=[
        "n_literal",
        "e_literal",
        "x_literal",
        "dollar_parameter",
        "named_parameter",
        "question_parameter",
        "line_break_after_name",
        "bracketed_name",
        "double_quoted_name",
    ],
)
def test_a_credential_call_with_any_argument_form_is_a_statement(line):
    assert DIGITS not in redaction.redact(line, "acme")


# ``=`` written against a word (``bob=``, ``=73914826``) is still an ``=`` in the clause; before,
# only an ``=`` standing alone between spaces marked the next value.


@pytest.mark.parametrize(
    "line",
    [
        f"password for bob ={DIGITS}",
        f"password for bob= {DIGITS}",
        f"password for bob={DIGITS}",
        f"password reset for bob to={DIGITS}",
    ],
    ids=["equals_before_value", "equals_after_word", "equals_between", "to_equals"],
)
def test_an_equals_sign_written_against_a_word_in_a_credential_clause_marks_the_value(line):
    assert DIGITS not in redaction.redact(line, "acme")
