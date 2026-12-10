# Copyright (c) 2026 Kenneth Stott
# Canary: 9e1c1029-bc47-4d80-82ca-c6e4bbd0df05
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""refresh_kaggle_source skips the download when Kaggle has nothing newer (REQ-1787)."""

# Requirements: REQ-1787

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

pytestmark = [pytest.mark.asyncio(loop_scope="session")]

_LOCAL_TS = 1_700_000_000.0  # the staged file's mtime


def _setup(monkeypatch, tmp_path: Path, remote_last_updated):
    from provisa.api.admin import schema_mutation

    staged = tmp_path / "kg"
    staged.mkdir()
    f = staged / "data.csv"
    f.write_text("a\n1\n")
    os.utime(f, (_LOCAL_TS, _LOCAL_TS))
    row = {
        "id": "kg",
        "path": str(staged),
        "password_ref": "${secret:k}",
        "federation_hints": {"kaggle_owner": "o", "kaggle_ref": "r"},
    }

    @asynccontextmanager
    async def _acquire():
        yield MagicMock()

    pool = MagicMock()
    pool.acquire = _acquire
    monkeypatch.setattr(schema_mutation, "_get_pool", AsyncMock(return_value=pool))
    monkeypatch.setattr("provisa.api.admin.capabilities.require_capability", lambda *a: None)
    monkeypatch.setattr("provisa.core.repositories.source.get", AsyncMock(return_value=row))
    monkeypatch.setattr("provisa.core.secrets.resolve_secrets", lambda value, **_marked: "token")

    @asynccontextmanager
    async def _bound():
        yield

    monkeypatch.setattr("provisa.core.secrets_store.bound_to_request_org", _bound)
    calls = {"stage": 0, "stop": 0}

    async def stage(token, owner, ref):
        calls["stage"] += 1

    def stop(source_id):
        calls["stop"] += 1

    monkeypatch.setattr("provisa.kaggle.downloader.stage_dataset", stage)
    monkeypatch.setattr("provisa.federation.pgwire_replica.stop_endpoint", stop)
    if isinstance(remote_last_updated, Exception):
        remote = AsyncMock(side_effect=remote_last_updated)
    else:
        remote = AsyncMock(return_value=remote_last_updated)
    monkeypatch.setattr("provisa.kaggle.client.get_dataset_last_updated", remote)
    info = MagicMock()
    info.context = {}
    return schema_mutation.Mutation(), info, calls


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


async def test_nothing_newer_on_kaggle_skips_stage_and_endpoint_teardown(monkeypatch, tmp_path):
    mutation, info, calls = _setup(monkeypatch, tmp_path, _iso(_LOCAL_TS - 3600))
    result = await mutation.refresh_kaggle_source(info, "kg")
    assert result.success is True
    assert result.code == "schema.kaggle_source_already_current"
    assert "already up to date" in result.message
    assert calls == {"stage": 0, "stop": 0}


async def test_lastupdated_equal_to_the_local_mtime_is_still_current(monkeypatch, tmp_path):
    mutation, info, calls = _setup(monkeypatch, tmp_path, _iso(_LOCAL_TS))
    result = await mutation.refresh_kaggle_source(info, "kg")
    assert result.code == "schema.kaggle_source_already_current"
    assert calls == {"stage": 0, "stop": 0}


async def test_newer_on_kaggle_refreshes(monkeypatch, tmp_path):
    mutation, info, calls = _setup(monkeypatch, tmp_path, _iso(_LOCAL_TS + 3600))
    result = await mutation.refresh_kaggle_source(info, "kg")
    assert result.success is True
    assert result.code == "schema.kaggle_source_refreshed"
    assert calls == {"stage": 1, "stop": 1}


async def test_a_failed_check_refreshes_unconditionally(monkeypatch, tmp_path):
    mutation, info, calls = _setup(monkeypatch, tmp_path, RuntimeError("kaggle unreachable"))
    result = await mutation.refresh_kaggle_source(info, "kg")
    assert result.code == "schema.kaggle_source_refreshed"
    assert calls == {"stage": 1, "stop": 1}


async def test_the_staged_mtime_is_the_newest_file_under_the_source_directory(tmp_path):
    from provisa.kaggle.downloader import staged_mtime

    assert staged_mtime(tmp_path) is None
    old = tmp_path / "a" / "old.csv"
    new = tmp_path / "b" / "new.csv"
    old.parent.mkdir()
    new.parent.mkdir()
    old.write_text("x")
    new.write_text("y")
    os.utime(old, (100.0, 100.0))
    os.utime(new, (200.0, 200.0))
    assert staged_mtime(tmp_path) == 200.0
