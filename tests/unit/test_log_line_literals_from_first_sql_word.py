# Copyright (c) 2026 Kenneth Stott
# Canary: 3f82c8ca-091f-4a6c-8f05-8b176b7be11e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A log line's statement begins at its first SQL word for its literals as for its numbers
(REQ-2087, amended 2026-12-16 after review 19): a quoted name in prose before it (a refusal naming
its source) is no statement literal and stays, while a credential the statement holds is hidden."""

# Requirements: REQ-2087

from __future__ import annotations

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction
from provisa.sparql.source import OwnEndpointNeedsCredential


@pytest.fixture(autouse=True)
def _org():
    redaction.reset()
    redaction.set_org("acme", [], {}, lambda reference: reference)
    token = set_current_org("acme")
    yield
    reset_current_org(token)
    redaction.reset()


@pytest.mark.parametrize("redact", [redaction.redact, redaction.client_redact])
def test_a_refusal_keeps_the_source_it_names(redact):
    said = redact(str(OwnEndpointNeedsCredential("graph")), "acme")
    assert "sparql source 'graph' reads" in said


def test_prose_before_the_first_sql_word_keeps_its_quoted_name():
    said = redaction.redact(
        "source 'graph' refused: UPDATE users SET password = 'hunter-pw' WHERE id = 7", "acme"
    )
    assert "source 'graph' refused" in said
    assert "hunter-pw" not in said
    assert "= 7" not in said


def test_a_value_after_a_credential_word_in_prose_is_still_hidden():
    said = redaction.redact("source 'graph' login failed password 73914826", "acme")
    assert "73914826" not in said


def test_a_call_named_for_a_credential_before_the_first_sql_word_hides_its_literals():
    said = redaction.redact("password_reset('Zq7plainVal9') then SELECT 1", "acme")
    assert "Zq7plainVal9" not in said


def test_a_line_with_no_sql_word_still_hides_every_literal():
    said = redaction.redact("connect(host='h', password='x')", "acme")
    assert (
        said
        == "connect(host='[REDACTED:credential_field]', password='[REDACTED:credential_field]')"
    )
