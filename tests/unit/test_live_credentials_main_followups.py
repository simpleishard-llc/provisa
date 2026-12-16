# Copyright (c) 2026 Kenneth Stott
# Canary: f0acda30-0c38-4ab9-9e27-ab2049f29962
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Follow-ups from release review 14 of REQ-2087 that go to main, not 518: the PostgreSQL
syntax-error echo of a bare password (already in 517) and the name an UPDATE SET reads from."""

# Requirements: REQ-2087

from __future__ import annotations

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

VALUE = "zebra"


@pytest.fixture(autouse=True)
def _two_orgs():
    redaction.reset()
    for org in ("acme", "other"):
        redaction.set_org(org, [], {}, lambda reference: reference)
    token = set_current_org("acme")
    yield
    reset_current_org(token)
    redaction.reset()


def test_a_postgres_syntax_error_does_not_echo_the_bare_password_it_hides():
    """PostgreSQL's error for a bare password repeats it in ``at or near``; the LINE part is hidden,
    the same value two words before it is not."""
    message = (
        f'ERROR:  syntax error at or near "{VALUE}"\n'
        f"LINE 1: ALTER ROLE r PASSWORD {VALUE}\n"
        "                              ^"
    )
    assert VALUE not in redaction.redact(message, "acme")
    assert VALUE not in redaction.client_redact(message, "acme")


@pytest.mark.parametrize(
    ("sql", "read"),
    [
        ("UPDATE t SET password = s.pw FROM s WHERE t.id = s.id", "s.pw"),
        ("UPDATE t SET password = other_col", "other_col"),
        ("UPDATE t SET password = upper(other_col)", "upper"),
    ],
)
def test_an_update_keeps_the_column_it_assigns_from(sql, read):
    """A name is what the statement read, in UPDATE SET as in WHERE (``password = other_col`` keeps
    ``other_col`` in a WHERE clause): the valid PostgreSQL reading has no credential there."""
    assert read in redaction.redact_statement(sql, "acme", "sql")
