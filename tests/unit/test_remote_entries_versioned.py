# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0c41f2-8a37-4b6e-9f1c-2e7a63b8d915
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1914: a remote source's registration -- the address a GraphQL, OpenAPI or gRPC source is
called at -- is held at the version of its source it was made from, handed to a call for the version
of the model the call was compiled under, and made again whenever that version moves."""

# Requirements: REQ-1914

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select, update

from provisa.api.errors import SourceBeingRebuilt
from provisa.api.org_runtime import OrgRuntime, SourcesRead
from provisa.core import source_version
from provisa.core.repositories import source as source_repo
from provisa.core.schema_org import sources
from provisa.executor.pool import RemoteEntries

READ_AT = 5


def _read(now: dict[str, int] | None = None) -> SourcesRead:
    """The sources of a model read at ``READ_AT``, on a worker that knows the versions ``now``."""
    runtime = OrgRuntime(org_id="default")
    runtime.source_versions_now = dict(now or {})
    return SourcesRead(runtime, READ_AT)


# -- handed out for a version ----------------------------------------------------------------------


def test_a_registration_of_the_models_connection_is_handed_out() -> None:
    held = RemoteEntries()
    held.hold("gql", {"url": "https://a.example/graphql"}, version=3)
    assert held.of(_read({"gql": 3})).get("gql")["url"] == "https://a.example/graphql"


def test_a_registration_made_after_the_model_was_read_is_refused_it() -> None:
    """A worker holds the registration of a change before it refuses the models read before the
    change (the rebuild makes it before it raises its versions): an old model never reaches the
    new address."""
    held = RemoteEntries()
    held.hold("gql", {"url": "https://b.example/graphql"}, version=READ_AT + 2)
    with pytest.raises(SourceBeingRebuilt):
        held.of(_read({"gql": 3})).get("gql")


def test_a_registration_older_than_the_connection_known_is_refused_to_every_model() -> None:
    held = RemoteEntries()
    held.hold("gql", {"url": "https://a.example/graphql"}, version=2)
    with pytest.raises(SourceBeingRebuilt):
        held.of(_read({"gql": 4})).get("gql")


def test_a_registration_as_it_stands_is_handed_out_whatever_its_version() -> None:
    held = RemoteEntries()
    held.hold("gql", {"url": "https://b.example/graphql"}, version=READ_AT + 2)
    assert held.now("an admin's work on the source").get("gql")["url"].startswith("https://b")


def test_a_registration_behind_its_source_is_named() -> None:
    held = RemoteEntries()
    held.hold("gql", {}, version=2)
    held.hold("api", {}, version=4)
    assert held.behind({"gql": 3, "api": 4}) == {"gql"}


# -- made again whenever the version moves, on every worker ----------------------------------------


GQL = "gql-remote"
GRPC = "grpc-remote"
API = "api-remote"


@pytest.fixture
def org(control_plane, monkeypatch) -> SimpleNamespace:
    """A worker of org ``default`` whose registrations are loaded from its control plane."""
    import provisa.api.app as app
    from provisa.core.models import GraphQLRemoteConfig

    runtime = OrgRuntime(org_id="default")
    state = SimpleNamespace(
        _active_runtime=lambda: runtime,
        model_db=control_plane.org(),
        admin_db=control_plane.platform,
        active_org_id="default",
        multitenancy=False,
        graphql_remote_sources=runtime.graphql_remote_sources,
        grpc_remote_sources=runtime.grpc_remote_sources,
        openapi_specs=runtime.openapi_specs,
        config=SimpleNamespace(graphql_remote=GraphQLRemoteConfig()),
    )
    monkeypatch.setattr(app, "state", state)
    return state


async def _save(db: Any, source_id: str, source_type: str, **values: Any) -> None:  # noqa: ANN401
    row = {
        "id": source_id,
        "type": source_type,
        "host": "",
        "port": 0,
        "database": "",
        "username": "",
        "dialect": "",
        "description": "",
        "federation_hints": {},
        **values,
    }
    async with db.acquire() as conn:
        await source_repo.save_row(conn, row, update_columns=[])


async def _move(db: Any, source_id: str, **values: Any) -> int:  # noqa: ANN401
    """Point ``source_id`` elsewhere, and return its new version."""
    async with db.acquire() as conn:
        await conn.execute_core(update(sources).where(sources.c.id == source_id).values(**values))
        return (await source_version.read_on(conn))[source_id]


async def test_a_moved_graphql_source_is_registered_again_where_it_is_now(org) -> None:
    from provisa.api.app_loaders import _load_graphql_remote_sources_from_db

    await _save(org.model_db, GQL, "graphql_remote", path="https://a.example/graphql")
    await _load_graphql_remote_sources_from_db()
    assert org.graphql_remote_sources[GQL]["url"] == "https://a.example/graphql"

    moved_to = await _move(org.model_db, GQL, path="https://b.example/graphql")
    await _load_graphql_remote_sources_from_db()

    assert org.graphql_remote_sources[GQL]["url"] == "https://b.example/graphql"
    assert org.graphql_remote_sources.version(GQL) == moved_to


async def test_a_graphql_source_that_has_not_moved_keeps_what_its_registration_learned(
    org,
) -> None:
    """A plain source's registration keeps the schema read from its endpoint, and each table
    registered since, while its connection stays as it was."""
    from provisa.api.app_loaders import _load_graphql_remote_sources_from_db

    await _save(org.model_db, GQL, "graphql_remote", path="https://a.example/graphql")
    await _load_graphql_remote_sources_from_db()
    held = org.graphql_remote_sources[GQL]
    held["schema"] = {"read": "once"}
    await _load_graphql_remote_sources_from_db()
    assert org.graphql_remote_sources[GQL] is held


async def test_a_moved_grpc_source_is_registered_again_where_it_is_now(org, monkeypatch) -> None:
    from provisa.api.admin import grpc_remote_router
    from provisa.api.app_loaders import _load_grpc_remote_sources_from_db

    made: list[str] = []

    async def _entry(source_id: str, proto_path: str, server_address: str, **_kw: Any) -> dict:  # noqa: ANN401
        made.append(server_address)
        return {"server_address": server_address, "proto_path": proto_path}

    monkeypatch.setattr(grpc_remote_router, "grpc_remote_entry", _entry, raising=False)
    await _save(org.model_db, GRPC, "grpc_remote", host="a.example:50051", path="/protos/s.proto")
    await _load_grpc_remote_sources_from_db()
    moved_to = await _move(org.model_db, GRPC, host="b.example:50051")
    await _load_grpc_remote_sources_from_db()

    assert made == ["a.example:50051", "b.example:50051"]
    assert org.grpc_remote_sources[GRPC]["server_address"] == "b.example:50051"
    assert org.grpc_remote_sources.version(GRPC) == moved_to


def _spec(tmp_path: Any, name: str, server: str) -> str:  # noqa: ANN401
    path = tmp_path / f"{name}.json"
    path.write_text(
        json.dumps(
            {
                "openapi": "3.0.0",
                "info": {"title": name, "version": "1"},
                "servers": [{"url": server}],
                "paths": {},
            }
        )
    )
    return str(path)


async def test_a_moved_openapi_source_is_read_again_where_it_is_now(org, tmp_path) -> None:
    from provisa.api.app_loaders import _load_openapi_specs

    await _save(org.model_db, API, "openapi", path=_spec(tmp_path, "a", "https://a.example/v1"))
    await _load_openapi_specs()
    assert org.openapi_specs[API]["base_url"] == "https://a.example/v1"

    moved_to = await _move(org.model_db, API, path=_spec(tmp_path, "b", "https://b.example/v1"))
    await _load_openapi_specs()

    assert org.openapi_specs[API]["base_url"] == "https://b.example/v1"
    assert org.openapi_specs.version(API) == moved_to


async def test_an_openapi_source_that_has_not_moved_is_not_read_again(org, tmp_path) -> None:
    from provisa.api.app_loaders import _load_openapi_specs

    await _save(org.model_db, API, "openapi", path=_spec(tmp_path, "a", "https://a.example/v1"))
    await _load_openapi_specs()
    held = org.openapi_specs[API]
    await _load_openapi_specs()
    assert org.openapi_specs[API] is held


def test_every_rebuild_makes_each_kind_of_registration_again_where_its_source_moved() -> None:
    """The model's rebuild runs on every worker after each change, the one that saved it among
    them: each registration is made again there, not only at a full configuration load."""
    import ast
    import inspect

    from provisa.api import app

    called = {
        node.func.id
        for node in ast.walk(ast.parse(inspect.getsource(app._rebuild_schemas_impl)))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert {
        "_load_graphql_remote_sources_from_db",
        "_load_grpc_remote_sources_from_db",
        "_load_openapi_specs",
    } <= called


async def test_a_removed_source_leaves_no_registration_of_any_kind(org, monkeypatch) -> None:
    from provisa.api import model_reload

    for held in (org.graphql_remote_sources, org.grpc_remote_sources, org.openapi_specs):
        held.hold("gone", {}, version=1)
    runtime = org._active_runtime()
    runtime.source_rows = {"gone": ("x",)}
    monkeypatch.setattr(
        "provisa.api.admin.schema_common._drop_source_on_engine", lambda state, sid: None
    )
    org.source_pools = SimpleNamespace(behind=lambda versions: set(), remove=_nothing)

    await model_reload._reconcile_sources({})

    assert "gone" not in org.graphql_remote_sources
    assert "gone" not in org.grpc_remote_sources
    assert "gone" not in org.openapi_specs


async def _nothing(*_a: Any) -> None:  # noqa: ANN401
    return None


async def test_the_version_read_with_the_rows_is_the_one_held(org) -> None:
    """Read before and after the rows: a source that moved while they were read is left to the
    build its change starts, never held at a version its rows are not of."""
    from provisa.api.app_loaders import _load_graphql_remote_sources_from_db

    await _save(org.model_db, GQL, "graphql_remote", path="https://a.example/graphql")
    async with org.model_db.acquire() as conn:
        stored = (await source_version.read_on(conn))[GQL]
        row = (await conn.execute_core(select(sources.c.path).where(sources.c.id == GQL))).one()
    await _load_graphql_remote_sources_from_db()
    assert org.graphql_remote_sources.version(GQL) == stored
    assert org.graphql_remote_sources[GQL]["url"] == row.path


# -- a cloned environment --------------------------------------------------------------------------


def test_a_cloned_environment_keeps_the_registration_its_own_row_describes() -> None:
    """The environment takes PROD's registrations as its own, at its own versions: a move of
    PROD's source after the clone is not read under the environment's model."""
    prod = OrgRuntime(org_id="default")
    env = OrgRuntime(org_id="default", env="dev")
    prod.graphql_remote_sources.hold("gql", {"url": "https://a.example/graphql"}, version=10)
    prod.openapi_specs.hold("api", {"base_url": "https://a.example/v1"}, version=11)

    env.take_registrations_of(prod, {"gql": 3, "api": 4})
    prod.graphql_remote_sources.hold("gql", {"url": "https://b.example/graphql"}, version=12)

    read = SourcesRead(env, READ_AT)
    assert env.graphql_remote_sources.of(read).get("gql")["url"] == "https://a.example/graphql"
    assert env.openapi_specs.of(read).get("api")["base_url"] == "https://a.example/v1"


def test_a_cloned_environment_takes_no_registration_of_a_source_it_does_not_serve() -> None:
    prod = OrgRuntime(org_id="default")
    env = OrgRuntime(org_id="default", env="dev")
    prod.grpc_remote_sources.hold("grpc", {"server_address": "a:1"}, version=10)
    env.take_registrations_of(prod, {})
    assert "grpc" not in env.grpc_remote_sources


def test_a_registration_behind_on_prod_builds_the_environment_in_full() -> None:
    """The env copies PROD's registrations only while each is of the connection PROD knows."""
    prod = OrgRuntime(org_id="default")
    prod.grpc_remote_sources.hold("grpc", {"server_address": "a:1"}, version=10)
    assert not prod.registrations_behind()
    prod.source_versions_now = {"grpc": 12}
    assert prod.registrations_behind() == {"grpc"}
