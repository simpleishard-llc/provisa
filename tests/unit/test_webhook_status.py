# Copyright (c) 2026 Kenneth Stott
# Canary: daa9e035-df98-4e68-b412-269159697de5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A webhook that answers anything but a 2xx has failed (REQ-209): its call says so, by the status
alone. Neither the answer nor the address is told, which may hold a secret."""

# Requirements: REQ-209, REQ-858

from __future__ import annotations

import pytest

from provisa.api.errors import ApiError
from provisa.core.models import Webhook
from tests.webhook_call import REPLY, ROLE, Endpoint, call_webhook

pytestmark = pytest.mark.unit


def _call(status: int, monkeypatch) -> list[dict]:
    hook = Webhook(
        name="version_of",
        url="https://api.example.com/version?key=s3cret",
        kind="query",
        domain_id="shop",
        visible_to=[ROLE],
    )
    return call_webhook(
        hook, {}, hook=None, endpoint=Endpoint(status=status), monkeypatch=monkeypatch
    )


@pytest.mark.parametrize("status", [302, 400, 401, 404, 500, 503])
def test_any_status_but_a_2xx_is_a_failure_told_by_its_status_alone(monkeypatch, status):
    with pytest.raises(ApiError) as failed:
        _call(status, monkeypatch)
    assert (failed.value.status_code, failed.value.code) == (502, "functions.statement_failed")
    told = f"{failed.value.detail} {failed.value.params}"
    assert f"HTTP {status}" in told and "version_of" in told
    for kept in ("s3cret", "example.com", REPLY["region"]):
        assert kept not in told


@pytest.mark.parametrize("status", [200, 201, 202])
def test_a_2xx_is_its_answer(monkeypatch, status):
    assert _call(status, monkeypatch) == [REPLY]
