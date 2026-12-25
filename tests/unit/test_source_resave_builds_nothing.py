# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0f3c4e-7d21-4a96-9e58-c2a1f7d6340b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A source's setting saved as it already is builds no model (REQ-1914).

The Sources form saves an OpenAPI, GraphQL, gRPC or dbt source by its register route, which stores
the source and builds the model, and then sends its allowed domains. Those are what the source was
just stored with, so the model in force is the stored one; building it again cost each such save a
second whole build (12 s of the openapi case's 180 s in UI e2e run 51781708663)."""

# Requirements: REQ-1914, REQ-204, REQ-1141

from __future__ import annotations

from typing import Any, cast
from unittest.mock import patch

import pytest

from provisa.api.admin.schema_mutation import Mutation
from provisa.core import config_stamp
from tests.unit.gate_identity import grant
from tests.unit.test_landing_ttl_admin import _db, _model_store

pytestmark = pytest.mark.asyncio


class _Runtime:
    """What ``_rebuild_schemas`` decides by: the ``build`` stamp the model in force was built at,
    against the one the store's triggers hold now. Patched under the mutations' own pass-through
    (schema_helpers), which is the real one here."""

    def __init__(self, db: Any, stamp: int) -> None:
        self.db, self.stamp, self.builds = db, stamp, 0

    @classmethod
    async def built_now(cls, db: Any) -> _Runtime:
        return cls(db, (await config_stamp.read(db))[config_stamp.BUILD])

    async def rebuild(self, *, if_stale: bool = False) -> bool:
        stored = (await config_stamp.read(self.db))[config_stamp.BUILD]
        if if_stale and stored == self.stamp:
            return False
        self.stamp = stored
        self.builds += 1
        return False


async def test_the_allowed_domains_a_source_already_has_build_nothing(control_plane, monkeypatch):
    async with _db(control_plane, source_signal="ttl", source_ttl=60) as db:
        info = grant(monkeypatch, "source_registration")[0]
        runtime = await _Runtime.built_now(db)
        with _model_store(db), patch("provisa.api.app._rebuild_schemas", runtime.rebuild):

            async def save(listed: list[str], **flags: bool) -> None:
                saved = await cast(Any, Mutation()).update_source_allowed_domains(
                    info, "s", listed, **flags
                )
                assert saved.success is True, saved.message

            await save(["sales"], approval_hook=False)
            built = runtime.builds
            await save(["sales"], approval_hook=False)
            assert runtime.builds == built  # nothing changed, nothing built
            await save([], approval_hook=False)
            assert runtime.builds == built + 1  # the domains did
            await save([], approval_hook=True)
            assert runtime.builds == built + 2  # the approval flag did


async def test_the_load_protection_a_source_already_has_builds_nothing(control_plane, monkeypatch):
    async with _db(control_plane, source_signal="ttl", source_ttl=60) as db:
        info = grant(monkeypatch, "source_registration")[0]
        runtime = await _Runtime.built_now(db)
        with _model_store(db), patch("provisa.api.app._rebuild_schemas", runtime.rebuild):

            async def save(protected: bool) -> None:
                saved = await cast(Any, Mutation()).update_source_load_protection(
                    info, source_id="s", load_protected=protected
                )
                assert saved.success is True, saved.message

            await save(True)
            built = runtime.builds
            assert built == 1
            await save(True)
            assert runtime.builds == built
            await save(False)
            assert runtime.builds == built + 1
