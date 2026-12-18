# Copyright (c) 2026 Kenneth Stott
# Canary: f26070e7-395c-437b-8425-1ed7cd2c9187
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The credential word rule is scoped to its physical line (REQ-2087, amended 2026-12-17,
13af6f92c7): a credential word in a multi-line record (a traceback, a multi-line log message or
error) hides the literals of the physical line that holds it, together with any statement or
literal that line begins and that continues onto later lines; the other lines keep their literals.
A path or name holding a credential word affects only its own line. The key-value, secret-value
and pattern rules still apply to every line. Each case holds for the records (:func:`redact`) and
for what a client is sent (:func:`client_redact`)."""

# Requirements: REQ-2087

from __future__ import annotations

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

ORG = "acme"


@pytest.fixture(autouse=True)
def _one_org():
    redaction.reset()
    redaction.set_org(ORG, [], {}, lambda reference: reference)
    token = set_current_org(ORG)
    yield
    reset_current_org(token)
    redaction.reset()


def _both(text: str) -> list[str]:
    return [redaction.redact(text, ORG), redaction.client_redact(text, ORG)]


def _lines(text: str) -> list[list[str]]:
    return [out.split("\n") for out in _both(text)]


TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "/home/app/.config/credentials/loader.py", line 12, in load\n'
    "    conn = connect('warehouse-host', 'sales')\n"
    "ValueError: unknown table 'orders' in schema 'public'"
)


def test_a_path_under_a_credentials_directory_hides_nothing_on_other_lines():
    for lines in _lines(TRACEBACK):
        expected = TRACEBACK.split("\n")
        assert lines[0] == expected[0]
        assert lines[2] == expected[2]
        assert lines[3] == expected[3]


def test_a_credential_word_hides_the_literals_of_its_own_line_only():
    text = (
        "connecting to 'warehouse-host'\n"
        "login failed for user 'bob' with password 'hunter22x'\n"
        "retrying against 'replica-2'"
    )
    for lines in _lines(text):
        assert lines[0] == "connecting to 'warehouse-host'"
        assert "hunter22x" not in lines[1]
        assert lines[2] == "retrying against 'replica-2'"


def test_a_statement_the_line_begins_is_hidden_onto_later_lines():
    text = (
        "executing: UPDATE accounts SET api_token = 'tok-77341'\n"
        "  WHERE owner = 'carol-secret-owner';\n"
        "next step 'kept-value'"
    )
    for lines in _lines(text):
        assert "tok-77341" not in lines[0]
        assert "carol-secret-owner" not in lines[1]
        assert lines[2] == "next step 'kept-value'"


def test_a_statement_begun_on_an_earlier_line_keeps_that_lines_literals():
    text = "SELECT name FROM users WHERE region = 'emea-west'\n  AND password = 'hunter22x'"
    for lines in _lines(text):
        assert lines[0] == "SELECT name FROM users WHERE region = 'emea-west'"
        assert "hunter22x" not in lines[1]


def test_a_literal_the_line_begins_is_hidden_where_it_continues():
    text = "token rejected: 'first-part\nsecond-part'\nthen 'kept-value'"
    # The literal's value, its line break included, is replaced by one marker.
    for out in _both(text):
        assert "first-part" not in out
        assert "second-part" not in out
        assert out.endswith("\nthen 'kept-value'")


def test_a_continued_literal_the_line_begins_is_hidden_on_every_piece():
    text = "secret is 'abcd'\n'efgh-continued'\ndone; then 'kept-value'"
    for lines in _lines(text):
        assert "abcd" not in lines[0]
        assert "efgh-continued" not in lines[1]
        assert lines[2].endswith("then 'kept-value'")


def test_a_credential_word_on_a_later_line_keeps_the_earlier_lines():
    text = "loading 'model-a' from 'bucket-a'\nworker 3 started\nthe secret 'abc-xyz' was refused"
    for lines in _lines(text):
        assert lines[0] == "loading 'model-a' from 'bucket-a'"
        assert lines[1] == "worker 3 started"
        assert "abc-xyz" not in lines[2]


@pytest.mark.parametrize(
    ("line", "hidden"),
    [
        ("password=hunter22x", "hunter22x"),
        ("key AKIAIOSFODNN7EXAMPLE", "AKIAIOSFODNN7EXAMPLE"),
        ("auth Bearer abcdefghijklmnop1234", "abcdefghijklmnop1234"),
    ],
)
def test_key_value_and_pattern_rules_apply_to_every_line(line, hidden):
    text = f"first 'a1-kept'\n{line}\nthird 'c3-kept'"
    for lines in _lines(text):
        assert lines[0] == "first 'a1-kept'"
        assert hidden not in lines[1]
        assert lines[2] == "third 'c3-kept'"


def test_a_held_secret_is_hidden_on_every_line():
    redaction.set_org(ORG, [], {"warehouse": "Zq8vLw3mXk2pR7tY"}, lambda reference: reference)
    text = "token refreshed for 'svc'\nconnecting with Zq8vLw3mXk2pR7tY\nok 'kept-value'"
    for lines in _lines(text):
        assert "Zq8vLw3mXk2pR7tY" not in lines[1]
        assert lines[2] == "ok 'kept-value'"


def test_a_single_line_still_hides_every_literal_of_its_statement():
    text = "login failed for 'bob' with password 'hunter22x' from 'host-9'"
    for out in _both(text):
        assert "hunter22x" not in out
        assert "host-9" not in out
