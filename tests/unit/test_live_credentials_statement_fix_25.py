# Copyright (c) 2026 Kenneth Stott
# Canary: 6160d1a4-8b49-4918-9ecf-75b144867850
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Fix 25 of what a log line keeps of a call or prose (REQ-2087, amended 2026-12-16 after review
20, f80211a8b6). A name holding a credential word names a call where what follows it, past any
space, line break or comment, begins an argument: anything but an operator, a mark of punctuation
and a word other than NULL and DEFAULT. In a credential prose clause an ``=`` written against
either word marks the value."""

# Requirements: REQ-2087

from __future__ import annotations

import gc
import math
import time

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


@pytest.mark.parametrize(
    "line",
    [
        f"request_id=7 sp_password U&'old', {DIGITS}",
        f"request_id=7 sp_password _utf8'old', {DIGITS}",
        f"request_id=7 sp_password -1, {DIGITS}",
        f"request_id=7 sp_password .5, {DIGITS}",
        f"request_id=7 sp_password DEFAULT, {DIGITS}",
        f"request_id=7 sp_password @old, {DIGITS}",
        f"request_id=7 sp_password :1, {DIGITS}",
        f"request_id=7 sp_password #old, {DIGITS}",
        f"request_id=7 `sp_password` NULL, {DIGITS}",
        f"request_id=7 [dbo].[sp_password] NULL, {DIGITS}",
        f"request_id=7 sp_password /* note */ NULL, {DIGITS}",
        f"request_id=7 sp_password -- note\n NULL, {DIGITS}",
        f"request_id=7 sp_password\r\n\t'old', {DIGITS}",
        f'request_id=7 "sp_password"\n  $1, {DIGITS}',
    ],
    ids=[
        "unicode_literal",
        "introducer",
        "signed_number",
        "dot_number",
        "default",
        "variable",
        "numbered_parameter",
        "temp_name",
        "backquoted_name",
        "bracketed_dotted_name",
        "block_comment_after_name",
        "line_comment_after_name",
        "crlf_and_tab",
        "quoted_name_line_break",
    ],
)
def test_any_argument_after_a_credential_name_begins_a_call(line):
    assert DIGITS not in redaction.redact(line, "acme")


@pytest.mark.parametrize(
    ("line", "kept"),
    [
        ("attempt=2 token refreshed for 3 hosts", "3 hosts"),
        ("attempt=2 token, retried 3 times", "3 times"),
        ("attempt=2 password reset. user=bob id=42", "id=42"),
    ],
    ids=["word_after_name", "comma_after_name", "pair_after_the_clause"],
)
def test_a_word_or_a_mark_after_a_credential_name_begins_no_call(line, kept):
    assert kept in redaction.redact(line, "acme")


@pytest.mark.parametrize(
    "line",
    [
        f"password for bob ='{DIGITS}'",
        f"password for bob=({DIGITS})",
        f"secret for svc :={DIGITS}",
        f"token for job== {DIGITS}",
        f"user=bob password set; then password for bob={DIGITS}",
    ],
    ids=["quoted_after_equals", "wrapped_after_equals", "colon_equals", "double_equals",
         "second_clause"],
)  # fmt: skip
def test_an_equals_sign_against_a_word_marks_the_value(line):
    assert DIGITS not in redaction.redact(line, "acme")


def _timed(texts: list[str]) -> list[float]:
    """The least CPU time of three reads of each text by this thread: the work done, not the wall
    clock, which counts the time other test workers on a shared runner take from it (the
    bracketed_names proportion failed in Unit run 50730464837 at 3.1 times on wall clock, with
    redaction unchanged). A first, short text compiles the patterns, so no read pays setup."""
    took = []
    redaction.redact(texts[0][:1_000], "acme")
    gc.collect()
    gc.freeze()
    try:
        for text in texts:
            least = math.inf
            for _ in range(3):
                start = time.thread_time()
                redaction.redact(text, "acme")
                least = min(least, time.thread_time() - start)
            took.append(least)
    finally:
        gc.unfreeze()
    return took


@pytest.mark.parametrize(
    "build",
    [
        lambda n: "k=1 " + "sp_password\n\n /* c */ ?, 7 " * n,
        lambda n: "k=1 " + "[sp_password] " * n + "\n" * n + "N'x'",
        lambda n: "password for bob " + "x=7 " * n,
    ],
    ids=["calls_past_space_and_comments", "bracketed_names", "prose_equals"],
)
def test_calls_and_prose_equals_cost_time_in_proportion(build):
    took = _timed([build(10_000), build(20_000)])
    assert not (took[1] > 3 * took[0] and took[1] > 0.3), took
