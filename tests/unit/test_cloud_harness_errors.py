# Copyright (c) 2026 Kenneth Stott
# Canary: 6812ad73-b437-4c5b-a2d9-38307c6c59b7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Databricks warehouse harness names a refused start by the service's own answer.

Run 48389900201: twelve Databricks tests failed on a warehouse start whose 400 body (the
workspace gatekeeper's INACTIVE deny) the log never showed. No live account is reached here."""

# Requirements: REQ-254

from __future__ import annotations

import pytest

from tests.integration import databricks_warehouse

# --- Databricks ------------------------------------------------------------------------------


class _Refused:
    status_code = 400
    text = (
        '{"error_code":"BAD_REQUEST","message":"Cannot create the resource, please try again '
        'later.","details":[{"reason":"DENY_NEW_AND_EXISTING_RESOURCES",'
        '"metadata":{"denyReason":"INACTIVE"}}]}'
    )


class _Dbx:
    def __init__(self):
        self.posts = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, url):
        self.posts += 1
        return _Refused()


def test_a_start_refused_past_the_bound_raises_with_the_refusals_body(monkeypatch):
    http = _Dbx()
    clock = [0.0]
    monkeypatch.setenv("DATABRICKS_HTTP_PATH", "/sql/1.0/warehouses/abc123")
    monkeypatch.setenv("DATABRICKS_SERVER_HOSTNAME", "dbx.example")
    monkeypatch.setattr(databricks_warehouse, "_client", lambda: http)
    monkeypatch.setattr(databricks_warehouse, "_state", lambda c, wid: "STOPPED")
    monkeypatch.setattr(databricks_warehouse.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        databricks_warehouse.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s)
    )
    with pytest.raises(
        RuntimeError, match="abc123 start refused: HTTP 400: .*denyReason.*INACTIVE"
    ):
        databricks_warehouse.ensure_warehouse_running()
    assert http.posts > 1  # the gatekeeper's deny is retried until the bound, then named
