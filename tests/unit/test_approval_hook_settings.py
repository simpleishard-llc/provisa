# Copyright (c) 2026 Kenneth Stott
# Canary: 2a8f5d13-7c96-4e0b-b4d1-0e6c9a3f7b52
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The settings API of the approval hook's remembered approvals (REQ-203): read and set in the
configured hook's block (``auth.approval_hook.remember_s``), off by default, refused out of range
or with no hook configured."""

# Requirements: REQ-203, REQ-247

import os
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from provisa.api.admin.approval_hook_router import router
from provisa.auth.approval_hook import load_approval_hook_config


def _client(tmp_path: Path, config: dict) -> tuple[TestClient, Path]:
    path = tmp_path / "provisa.yaml"
    path.write_text(yaml.safe_dump(config))
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), path


@pytest.fixture
def configured(tmp_path: Path):
    hook = {"type": "webhook", "url": "http://abac.local/evaluate", "timeout_ms": 300}
    client, path = _client(tmp_path, {"sources": [], "auth": {"approval_hook": hook}})
    with patch.dict(os.environ, {"PROVISA_CONFIG": str(path)}):
        yield client, path


def test_off_by_default(configured):
    client, _ = configured
    body = client.get("/admin/approval-hook").json()
    assert body == {
        "configured": True,
        "remember_s": 0.0,
        "remember_on_s": 5.0,
        "remember_max_s": 60.0,
    }


def test_turned_on_it_is_stored_in_the_hooks_block_and_the_hook_is_built_with_it(configured):
    client, path = configured
    saved = client.put("/admin/approval-hook", json={"remember_s": 5})
    assert saved.status_code == 200
    assert saved.json() == {"success": True, "remember_s": 5.0, "restart_required": True}
    block = yaml.safe_load(path.read_text())["auth"]["approval_hook"]
    assert block == {
        "type": "webhook",
        "url": "http://abac.local/evaluate",
        "timeout_ms": 300,
        "remember_s": 5.0,
    }
    config = load_approval_hook_config(block)
    assert config is not None and config.remember_s == 5.0
    assert client.get("/admin/approval-hook").json()["remember_s"] == 5.0
    client.put("/admin/approval-hook", json={"remember_s": 0})
    assert client.get("/admin/approval-hook").json()["remember_s"] == 0.0


@pytest.mark.parametrize("refused", [-1, 61, "5", None, True, 0.5])
def test_a_time_out_of_range_is_refused(configured, refused):
    client, path = configured
    before = path.read_text()
    answer = client.put("/admin/approval-hook", json={"remember_s": refused})
    assert answer.status_code == 400
    assert "remember_s" in answer.json()["detail"]
    assert path.read_text() == before


@pytest.mark.parametrize("body", [b"[5]", b"5", b'"remember_s"', b"null", b"", b"{remember_s"])
def test_a_body_that_is_not_an_object_is_refused(configured, body):
    client, path = configured
    before = path.read_text()
    answer = client.put(
        "/admin/approval-hook", content=body, headers={"content-type": "application/json"}
    )
    assert answer.status_code == 400
    assert path.read_text() == before


def test_with_no_hook_configured_nothing_is_remembered(tmp_path: Path):
    client, path = _client(tmp_path, {"sources": []})
    with patch.dict(os.environ, {"PROVISA_CONFIG": str(path)}):
        assert client.get("/admin/approval-hook").json()["configured"] is False
        assert client.put("/admin/approval-hook", json={"remember_s": 5}).status_code == 409
    assert yaml.safe_load(path.read_text()) == {"sources": []}
