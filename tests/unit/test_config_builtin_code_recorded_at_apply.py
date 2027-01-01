# Copyright (c) 2026 Kenneth Stott
# Canary: 37900f07-4a76-48d5-a803-c3b74d6e6061
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A built-in source (OpenAPI, remote GraphQL, OData) a configuration declares is stored with
its built-in code recorded at the apply, as every save of a built-in source records it
(REQ-2267).

Stored as declared, the schema build after the source's first table registration wrote the code
and recorded it on the source's row (``codesource.attach._prepare_dev``) -- a write to the model
made after that build had read the ``model`` stamp it loads at (REQ-1914), so the control plane
held a newer stamp than the runtime and the config watcher rebuilt it between two plain reads."""

# Requirements: REQ-2267, REQ-1914

from __future__ import annotations

import contextlib
from types import SimpleNamespace

import pytest
from sqlalchemy import select

import provisa.api.app  # noqa: F401  (says whether the deployment holds many organizations)
from provisa.codesource.bundle import BundleRefused
from provisa.core import secrets_store
from provisa.core.config_loader import apply_config, parse_config_dict
from provisa.core.models import GraphQLRemoteConfig
from provisa.core.schema_org import sources

pytestmark = pytest.mark.asyncio

URL = "http://remote.test:4000/graphql"
RECORDED = {"code": {"kind": "builtin"}, "secrets": {}, "content_hash": "c0de"}
LIMITS = object()


@pytest.fixture(autouse=True)
def no_vault(monkeypatch):
    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)


@pytest.fixture
def written(monkeypatch):
    """The built-in's code writing stubbed (``codesource.builtin.write`` reads the remote): what
    is under test is what the apply stores. Each write is kept as it was asked for."""
    import provisa.api.app as app

    calls: list[tuple] = []
    ctx = SimpleNamespace(org_id="default")

    async def context_for(state):
        return ctx

    async def seed(source_id, source_type, mapping, path, given_ctx, limits, *, base_url, reached):
        calls.append((source_id, source_type, dict(mapping), path, given_ctx, limits, base_url))
        mapping.update(RECORDED)

    monkeypatch.setattr(app.state, "config", SimpleNamespace(graphql_remote=LIMITS), raising=False)
    monkeypatch.setattr("provisa.codesource.source.context_for", context_for)
    monkeypatch.setattr("provisa.codesource.attach.seed_config_declared_builtin", seed)
    return SimpleNamespace(calls=calls, ctx=ctx, monkeypatch=monkeypatch)


def _config(mapping: dict | None = None) -> dict:
    source: dict = {"id": "remote", "type": "graphql_remote", "path": URL, "cache_ttl": 300}
    if mapping is not None:
        source["mapping"] = mapping
    return {"sources": [source], "domains": [], "roles": [], "tables": []}


async def _apply(db, raw: dict) -> None:
    async with db.acquire() as conn:
        await apply_config(parse_config_dict(raw), conn)


async def _mapping(db) -> dict:
    async with db.acquire() as conn:
        row = (
            await conn.execute_core(select(sources.c.mapping).where(sources.c.id == "remote"))
        ).fetchone()
    assert row is not None
    return dict(row.mapping)


async def test_a_declared_built_in_source_is_stored_with_its_code_recorded(control_plane, written):
    db = control_plane.org()
    await _apply(db, _config({"namespace": "remote"}))
    assert await _mapping(db) == {"namespace": "remote", **RECORDED}
    assert written.calls == [
        ("remote", "graphql_remote", {"namespace": "remote"}, URL, written.ctx, LIMITS, None)
    ]


async def test_applied_again_the_code_is_recorded_again_not_lost(control_plane, written):
    # An apply replaces the source's definition; the mapping it stores still carries the code.
    db = control_plane.org()
    await _apply(db, _config())
    await _apply(db, _config())
    assert await _mapping(db) == RECORDED
    assert len(written.calls) == 2


async def test_applied_before_any_config_file_is_loaded_the_declared_limits_are_used(
    control_plane, written
):
    # REQ-164: a first start has no config file until the setup wizard writes one, and the server
    # serves meanwhile with no configuration loaded: an import applied then declares its source.
    import provisa.api.app as app

    written.monkeypatch.setattr(app.state, "config", None)
    db = control_plane.org()
    await _apply(db, _config({"namespace": "remote"}))
    assert await _mapping(db) == {"namespace": "remote", **RECORDED}
    assert [call[5] for call in written.calls] == [GraphQLRemoteConfig()]


async def test_code_that_cannot_be_written_now_leaves_the_source_as_declared(
    control_plane, written
):
    async def refused(*args, **kwargs):
        raise BundleRefused("builtin_unreadable", "the schema cannot be read")

    written.monkeypatch.setattr("provisa.codesource.attach.seed_config_declared_builtin", refused)
    db = control_plane.org()
    await _apply(db, _config({"namespace": "remote"}))
    assert await _mapping(db) == {"namespace": "remote"}


async def test_a_built_sources_code_is_not_written_at_the_apply(control_plane, written):
    db = control_plane.org()
    built = {"mode": "built"}
    await _apply(db, _config(built))
    assert await _mapping(db) == built
    assert written.calls == []
