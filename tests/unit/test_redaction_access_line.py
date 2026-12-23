# Copyright (c) 2026 Kenneth Stott
# Canary: 3c1e6f0a-8d2b-4f4e-9a57-2b7d0e9c4a11
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A credential word that is a segment of a URL path names a resource, not a credential's field
(REQ-2087): a uvicorn access line for ``GET /admin/orgs/e2e/secrets`` keeps its client address,
HTTP version and status (found in UI e2e run 51032726886, job 157563668914). A credential's value
written in the same line, in the query string or after a credential word outside the path, is still
replaced. Each case holds for the records (:func:`redact`) and for what a client is sent
(:func:`client_redact`)."""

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


#: The line the UI e2e run logged (run 51032726886, job 157563668914).
ACCESS_LINE = 'INFO:     127.0.0.1:54321 - "GET /admin/orgs/e2e/secrets HTTP/1.1" 200 OK'


@pytest.mark.parametrize(
    "line",
    [
        ACCESS_LINE,
        '127.0.0.1:54321 - "GET /admin/orgs/e2e/secrets HTTP/1.1" 200',
        'INFO:     10.0.0.7:40112 - "DELETE /admin/orgs/e2e/secrets/db_password HTTP/1.1" 204',
        'INFO:     10.0.0.7:40112 - "POST /api/orgs/e2e/tokens HTTP/1.1" 201 Created',
        'INFO:     10.0.0.7:40112 - "GET /admin/credentials?page=2 HTTP/1.1" 200 OK',
    ],
)
def test_a_credential_word_in_a_url_path_hides_nothing_in_the_access_line(line):
    for out in _both(line):
        assert out == line


@pytest.mark.parametrize(
    ("line", "value"),
    [
        (
            'INFO:     127.0.0.1:54321 - "GET /admin/secrets?token=73914826 HTTP/1.1" 200 OK',
            "73914826",
        ),
        ('INFO:     127.0.0.1:54321 - "GET /x?password=hunter22x HTTP/1.1" 200 OK', "hunter22x"),
        ("GET /admin/orgs/e2e/secrets failed: password 73914826 rejected", "73914826"),
    ],
)
def test_a_credential_value_beside_the_path_is_still_hidden(line, value):
    for out in _both(line):
        assert value not in out
