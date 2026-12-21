# Copyright (c) 2026 Kenneth Stott
# Canary: dcdb3d70-f682-4dae-ad3a-490d1c61d1e4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A string literal whose whole text is one identifier-shaped word containing a credential word
names the field and stays shown, as an identifier does; every other literal in that statement or
line is still hidden (REQ-2087, amended 2026-12-21)."""

# Requirements: REQ-2087

from __future__ import annotations

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

VALUE = "Zq7hunter2Xy"


@pytest.fixture(autouse=True)
def _org():
    redaction.reset()
    redaction.set_org("acme", [], {}, lambda reference: reference)
    token = set_current_org("acme")
    yield
    reset_current_org(token)
    redaction.reset()


@pytest.mark.parametrize(
    "line",
    [
        "[V003] Column 'secret' is not visible to this role",
        "PermissionError: [V003] Column 'password_hash' is not visible to this role",
        "column 'api_key' does not exist",
    ],
)
def test_a_literal_that_only_names_a_credential_field_is_shown_in_a_line(line):
    assert redaction.redact(line, "acme") == line


@pytest.mark.parametrize(
    ("text", "name"),
    [
        (f"SELECT * FROM t WHERE k = 'password' AND v = '{VALUE}'", "'password'"),
        (f"SELECT * FROM t WHERE v = '{VALUE}' AND k = 'secret'", "'secret'"),
        (f"Duplicate entry '{VALUE}' for key 'password'", "'password'"),
        (f"[V003] Column 'secret' is not visible, value '{VALUE}'", "'secret'"),
    ],
)
def test_the_name_is_shown_and_a_value_next_to_it_is_hidden(text, name):
    line = redaction.redact(text, "acme")
    assert name in line, line
    assert VALUE not in line, line
    kept = redaction.redact_statement(text, "acme", "sql")
    assert name in kept, kept
    assert VALUE not in kept, kept


@pytest.mark.parametrize(
    "text",
    [
        "UPDATE users SET password = 'mysecret' WHERE id = 1",
        "SELECT * FROM users WHERE password = 'mysecret'",
        "ALTER USER bob PASSWORD 'mysecret'",
    ],
)
def test_a_word_where_a_credential_stands_is_still_hidden(text):
    """Only a literal that names the field stays: one standing where a credential stands is the
    credential, whatever its shape."""
    assert "mysecret" not in redaction.redact(text, "acme")
    assert "mysecret" not in redaction.redact_statement(text, "acme", "sql")


@pytest.mark.parametrize(
    "text",
    [
        f"SELECT * FROM t WHERE k = 'API Key' AND v = '{VALUE}'",
        f"SELECT * FROM t WHERE k = 'my password' AND v = '{VALUE}'",
    ],
)
def test_a_literal_that_is_not_one_word_is_still_hidden(text):
    line = redaction.redact(text, "acme")
    assert VALUE not in line, line
    assert "'API Key'" not in line and "'my password'" not in line, line
