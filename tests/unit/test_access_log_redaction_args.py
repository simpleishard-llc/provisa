# Copyright (c) 2026 Kenneth Stott
# Canary: fc9f3f6b-6c87-46d9-8abf-b2ef44d0c65f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A redacted uvicorn access record still formats through uvicorn's AccessFormatter.

uvicorn's access record carries (client, method, path with query, HTTP version, status), and its
formatter unpacks those five arguments. The redacting filter on every handler (REQ-2087) must keep
that shape and redact inside it; a record whose arguments it collapsed to None failed to format
(``TypeError: cannot unpack non-iterable NoneType object``, UI e2e run 51032726886,
``GET /admin/orgs/e2e/secrets``)."""

from __future__ import annotations

import logging

import pytest
from uvicorn.logging import AccessFormatter

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.observability.redaction_otel import RedactingFilter
from provisa.security import redaction

SECRET = "made-up-access-secret-9137"


@pytest.fixture(autouse=True)
def _fresh_rules():
    redaction.reset()
    bound = set_current_org("acme")  # the org whose secret the path carries writes the record
    yield
    reset_current_org(bound)
    redaction.reset()


def _access_record(path: str) -> logging.LogRecord:
    return logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("10.0.0.1:5000", "GET", path, "1.1", 200),
        None,
    )


def _formatted(path: str) -> str:
    record = _access_record(path)
    assert RedactingFilter().filter(record)
    return AccessFormatter(use_colors=False).format(record)


def test_an_access_record_the_filter_redacts_still_formats():
    line = _formatted("/admin/orgs/e2e/secrets")
    assert '"GET /admin/orgs/e2e/secrets HTTP/1.1" 200' in line
    assert line.startswith("10.0.0.1:5000 - ")


def test_a_secret_in_the_access_path_is_redacted_in_the_formatted_line():
    redaction.set_org("acme", [], {"pw": SECRET}, lambda reference: reference)
    line = _formatted(f"/data/x?q={SECRET}")
    assert SECRET not in line
    assert '"GET /data/x?q=[REDACTED:auto:pw] HTTP/1.1" 200' in line
