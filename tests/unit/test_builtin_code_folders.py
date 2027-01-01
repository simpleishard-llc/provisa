# Copyright (c) 2026 Kenneth Stott
# Canary: 28d0f444-cfa0-4081-903a-60aba467e5bd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A built-in source's code directories are kept while an environment of the org records them
(REQ-2267, REQ-1524): the others go at a schema build, and a deleted source's with it."""

# Requirements: REQ-2267, REQ-1524, REQ-2248

from __future__ import annotations

import os
import shutil
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import insert, update
from sqlalchemy.schema import CreateSchema

from provisa.codesource import attach, builtin_folders
from provisa.core import org_files
from provisa.core.env_data import _table
from provisa.core.environments import org_schema
from provisa.core.request_context import serving
from provisa.core.schema_admin import environments, orgs
from provisa.federation import codehost_connectors
from provisa.federation.codehost_connectors import DevSource

pytestmark = pytest.mark.unit

_ORG = "acme"
_SOURCE = "orders-api"
A, B, C = "a" * 64, "b" * 64, "c" * 64


class _Org:
    """An org of two environments: its registry rows, each environment's ``sources`` table, and
    its folder."""

    def __init__(self, plane, root) -> None:
        self.db, self.root = plane, root / "orgs" / _ORG / "code" / "builtin"

    async def lay_out(self) -> None:
        async with self.db.acquire() as conn:
            await conn.execute_core(insert(orgs).values(id=_ORG, name=_ORG))
            await conn.execute_core(insert(environments).values(org_id=_ORG, name="prod"))
        await self.registered("dev")
        for env in ("prod", "dev"):
            schema = org_schema(_ORG, env)
            with self.db.engine.begin() as raw:
                raw.execute(CreateSchema(schema))
                _table("sources", schema).create(raw)

    async def registered(self, env: str) -> None:
        async with self.db.acquire() as conn:
            await conn.execute_core(
                insert(environments).values(
                    org_id=_ORG, name=env, parent="prod", data_mode="unbound"
                )
            )

    async def record(self, env: str, content: str | None, source: str = _SOURCE) -> None:
        mapping = {} if content is None else {"code": {"kind": "builtin"}, "content_hash": content}
        async with self.db.acquire() as conn:
            await conn.execute_core(
                insert(_table("sources", org_schema(_ORG, env))).values(
                    id=source, type="openapi", mapping=mapping
                )
            )

    async def retire(self, env: str) -> None:
        sources = _table("sources", org_schema(_ORG, env))
        async with self.db.acquire() as conn:
            await conn.execute_core(update(sources).values(retired=True))

    def write(self, *contents: str, source: str = _SOURCE, age: float = 86400.0) -> None:
        for content in contents:
            directory = self.root / source / content
            directory.mkdir(parents=True)
            (directory / "code.json").write_text("{}")
            then = time.time() - age
            os.utime(directory, (then, then))

    def held(self, source: str = _SOURCE) -> set[str]:
        folder = self.root / source
        return {each.name for each in folder.iterdir()}

    def planes(self):
        return self.db, self.db

    async def build(self, env: str = "prod") -> None:
        """What a schema build of ``env`` with no source of its own to prepare does."""
        with serving(_ORG, env):
            await attach.prepare(SimpleNamespace(admin_db=self.db, model_db=self.db))


@pytest.fixture
async def org(tmp_path, monkeypatch, control_plane):
    monkeypatch.setattr(org_files, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(codehost_connectors, "_DEV", {})
    held = _Org(control_plane.platform, tmp_path)
    held.root.mkdir(parents=True)
    await held.lay_out()
    return held


async def test_a_build_removes_the_code_no_environment_records(org):
    org.write(A, B, C)
    org.write(A, source="gone-api")
    await org.record("prod", A)
    await org.record("dev", B)
    await org.build()
    assert org.held() == {A, B}
    assert org.held("gone-api") == set()


async def test_code_just_written_waits_for_a_later_build(org, monkeypatch):
    """A save writes its code before it records it."""
    await org.record("prod", A)
    org.write(A)
    org.write(B, age=0)
    await org.build()
    assert org.held() == {A, B}
    monkeypatch.setattr(builtin_folders, "KEPT_FOR_S", -1.0)
    await org.build()
    assert org.held() == {A}


async def test_code_in_use_here_is_kept_and_for_a_while_after(org):
    """Dev's last build here named B; the model no longer records it."""
    await org.record("prod", A)
    org.write(A, B)
    prepared = SimpleNamespace(content_hash=B)
    named = {_SOURCE: DevSource(prepared, "shop")}  # pyright: ignore[reportArgumentType]
    codehost_connectors._DEV[("duckdb", "openapi", _ORG, "dev")] = named
    await org.build()
    assert org.held() == {A, B}
    builtin_folders.used_until_now(_ORG, _SOURCE, B)
    codehost_connectors.forget_environment(_ORG, "dev")
    await org.build()
    assert org.held() == {A, B}


async def test_a_source_with_no_content_recorded_keeps_its_code(org):
    """A type whose code each schema build writes from its tables records none in the model."""
    await org.record("dev", None)
    org.write(A, B)
    await org.build()
    assert org.held() == {A, B}


async def test_nothing_is_removed_while_an_environment_cannot_be_read(org, caplog):
    org.write(A, B)
    await org.record("prod", A)
    await org.registered("staging")  # its schema is not made yet
    await org.build()
    assert org.held() == {A, B}
    assert "was not removed" in caplog.text


async def test_a_deleted_sources_folder_goes_once_no_environment_holds_it(org):
    org.write(A, B, C)
    (org.root / _SOURCE / "openapi_source.json").write_text("{}")  # an earlier release's
    await org.record("prod", A)
    await org.record("dev", B)
    await org.retire("prod")
    await builtin_folders.remove_deleted(_ORG, _SOURCE, org.planes, set())
    assert org.held() == {B, "openapi_source.json"}
    await org.retire("dev")
    await builtin_folders.remove_deleted(_ORG, _SOURCE, org.planes, set())
    assert not (org.root / _SOURCE).exists()
    assert not any(org_files.org_tmp(_ORG).iterdir())


async def test_a_deletion_keeps_the_code_another_environment_has_just_written(org, monkeypatch):
    """Prod deletes the source; dev's save has written B and not recorded it yet."""
    await org.record("prod", A)
    org.write(A)
    org.write(B, age=0)
    (org.root / _SOURCE / "openapi_source.json").write_text("{}")  # an earlier release's
    await org.retire("prod")
    await builtin_folders.remove_deleted(_ORG, _SOURCE, org.planes, set())
    assert org.held() == {B}
    await org.record("dev", B)
    monkeypatch.setattr(builtin_folders, "KEPT_FOR_S", -1.0)
    await org.build()
    assert org.held() == {B}


@pytest.mark.parametrize("whole", [False, True])
async def test_a_build_goes_on_past_a_folder_another_process_removed(org, monkeypatch, whole):
    """It goes between this process's listing of it and its look at it: a content, or the source."""
    await org.record("prod", A)
    org.write(A, B)
    listed = builtin_folders._contents

    def _then_gone(source):
        if whole:
            shutil.rmtree(source)
            return listed(source)
        found = listed(source)
        shutil.rmtree(source / B)
        return found

    monkeypatch.setattr(builtin_folders, "_contents", _then_gone)
    await org.build()
    assert whole or org.held() == {A}
