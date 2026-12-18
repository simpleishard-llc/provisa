# Copyright (c) 2026 Kenneth Stott
# Canary: 820c013f-93eb-4a11-a004-e4dd9eb43924
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A count of model tokens is not a credential, and an apostrophe inside a word never opens a
quoted value (REQ-2087, amended 2026-12-17, 21b32534a0): text such as ``role analyst spent 900
tokens`` or ``held a call to 512 output tokens`` is shown whole, role name and numbers included."""

# Requirements: REQ-2087

from __future__ import annotations

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction


@pytest.fixture(autouse=True)
def _one_org():
    redaction.reset()
    redaction.set_org("acme", [], {}, lambda reference: reference)
    token = set_current_org("acme")
    yield
    reset_current_org(token)
    redaction.reset()


@pytest.mark.parametrize(
    "text",
    [
        "role analyst spent 900 tokens",
        "role 'analyst' caps one LLM call at 500 tokens; this one used 900 tokens",
        "role 'analyst' has spent its LLM budget for the hour: 150 tokens of 100 tokens",
        "the budget held a call to 512 output tokens",
        "fake:model stopped at its limit of 4096 output tokens",
        "caps one LLM call at 1,000 tokens; this one used 1,001 tokens",
        "used 1 token",
    ],
)
def test_a_count_of_model_tokens_is_shown_whole(text):
    assert redaction.redact(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "the model's answer to passage 2 was cut off (the role's LLM budget held a call)",
        "the model's password check failed for the admin's role",
        "can't read the user's secret store",
    ],
)
def test_an_apostrophe_inside_a_word_opens_no_quoted_value(text):
    assert redaction.redact(text) == text


def test_the_scan_failure_naming_its_budget_is_shown_whole():
    text = (
        "the model's answer to passage 2 (section 'Terms', page 3) was cut off with that passage "
        "read alone: fake:model stopped at its limit of 4096 output tokens (the role's LLM budget "
        "held a call to 500 output tokens)"
    )
    assert redaction.redact(text) == text


@pytest.mark.parametrize(
    ("text", "hidden"),
    [
        ("token 73914826 executing: x", "73914826"),
        ("login failed password 73914826", "73914826"),
        ("token 73914826 used 900 tokens", "73914826"),
        ("the user's password is 73914826", "73914826"),
        ("can't execute ALTER ROLE r PASSWORD 'x9'", "x9"),
        ("the model's answer; api_key = 73914826", "73914826"),
    ],
)
def test_a_credential_beside_a_count_or_an_apostrophe_is_still_hidden(text, hidden):
    out = redaction.redact(text)
    assert hidden not in out
    assert "[REDACTED:credential_field]" in out
