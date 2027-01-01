# Copyright (c) 2026 Kenneth Stott
# Canary: 39735130-50a8-491b-862e-3aa619355090
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A remote GraphQL source added over the admin REST route is saved with its built-in code
recorded, as every save of a built-in source records it (REQ-2267).

Saved without it, the schema build after the source's first table registration wrote the code and
recorded it on the source's row (``codesource.attach._prepare_dev``) -- a write to the model made
after that build had read the ``model`` stamp it loads at (REQ-1914). The control plane then held
a newer stamp than the runtime, the config watcher rebuilt the runtime between two plain reads,
and the second read missed every cache keyed by the loaded model."""

# Requirements: REQ-2267, REQ-1914

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import select, update

from provisa.api.admin import graphql_remote_router as router_mod
from provisa.api.admin.graphql_remote_router import (
    GraphQLRemoteSourceRequest,
    register_graphql_remote_source,
)
from provisa.api.errors import ApiError
from provisa.api.org_runtime import OrgRuntime
from provisa.core.schema_org import sources
from provisa.graphql_remote import brands, mapper
from provisa.graphql_remote import discovered as _discovered  # noqa: F401 -- see ``org``
from tests.bound_statements import held_remote

URL = "http://remote.test:4000/graphql"
RECORDED = {"code": {"kind": "builtin"}, "secrets": [], "content_hash": "c0de"}


@pytest.fixture
def org(control_plane, monkeypatch):
    """Org ``default``'s control plane as the process serves it, with the remote's schema read
    and the built-in's code recording stubbed: what is under test is what the save stores."""
    import provisa.api.app as app

    async def no_rebuild():
        return None

    async def introspect(url, auth=None):
        return {"types": []}

    db = control_plane.org()
    runtime = OrgRuntime(org_id="default")
    state = SimpleNamespace(
        _active_runtime=lambda: runtime,
        model_db=db,
        admin_db=control_plane.platform,
        active_org_id="default",
        graphql_remote_sources=held_remote({}),
        multitenancy=False,
    )
    monkeypatch.setattr(app, "state", state)
    monkeypatch.setattr(app, "_rebuild_schemas", no_rebuild)
    monkeypatch.setattr(router_mod, "require_capability_request", lambda request, cap: None)
    monkeypatch.setattr("provisa.graphql_remote.introspect.introspect_schema", introspect)
    # brands and discovered are imported above, before map_schema is stood in for: a module first imported while
    # the stand-in is in place binds it (``from ...mapper import map_schema``) for the rest of the
    # process, and every later test reads no tables from any remote schema.
    monkeypatch.setattr(mapper, "map_schema", lambda *a, **k: ([], [], []))
    monkeypatch.setattr(brands, "offered_mutation_count", lambda s: 0)
    recorded: list[tuple] = []

    async def record_code(source_id, source_type, mapping, path=None, *, base_url):
        recorded.append((source_id, source_type, dict(mapping), path, base_url))
        mapping.update(RECORDED)
        return None

    monkeypatch.setattr("provisa.api.admin._code_source_registration.record_code", record_code)
    return SimpleNamespace(db=db, recorded=recorded, monkeypatch=monkeypatch)


async def _add() -> None:
    body = GraphQLRemoteSourceRequest(source_id="remote", url=URL, namespace="remote")
    await register_graphql_remote_source(cast(Any, SimpleNamespace()), body)


async def _mapping(db) -> dict | None:
    async with db.acquire() as conn:
        row = (
            await conn.execute_core(select(sources.c.mapping).where(sources.c.id == "remote"))
        ).fetchone()
    return None if row is None else dict(row.mapping)


async def test_the_saved_source_records_its_built_in_code(org):
    await _add()
    assert await _mapping(org.db) == RECORDED
    assert org.recorded == [("remote", "graphql_remote", {}, URL, None)]


async def test_a_source_added_again_keeps_what_its_row_holds_beside_the_code(org):
    await _add()
    specs = {"tables": {"albums": {"query_field": "albums"}}}
    async with org.db.acquire() as conn:
        await conn.execute_core(
            update(sources).where(sources.c.id == "remote").values(mapping={**RECORDED, **specs})
        )
    await _add()
    assert await _mapping(org.db) == {**RECORDED, **specs}
    assert org.recorded[-1] == ("remote", "graphql_remote", {**RECORDED, **specs}, URL, None)


async def test_code_that_cannot_be_written_refuses_the_save_by_name(org):
    async def refused(source_id, source_type, mapping, path=None, *, base_url):
        # record_code's refusal (a MutationResult): the route reads its code and message.
        return SimpleNamespace(
            success=False, message="the schema cannot be read", code="builtin_unreadable"
        )

    org.monkeypatch.setattr("provisa.api.admin._code_source_registration.record_code", refused)
    with pytest.raises(ApiError) as raised:
        await _add()
    assert raised.value.status_code == 422
    assert raised.value.code == "builtin_unreadable"
    assert raised.value.detail == "the schema cannot be read"
    assert await _mapping(org.db) is None
