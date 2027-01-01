# Copyright (c) 2026 Kenneth Stott
# Canary: ef6db2ba-74ae-47a4-8838-cbd3733bd12e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Register Table on a MongoDB source the engine holds no attach of (DuckDB 2.0.1 has no build of
the mongo extension): its database, collections and columns are listed over its own driver, and an
engine that attaches it still lists it through its catalog."""

from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager
from datetime import datetime
from types import SimpleNamespace

import pytest

import provisa.api.app as app
from provisa.api.admin import introspect, schema_query
from provisa.core import secrets_store
from provisa.federation import registry_view
from provisa.federation.engine import build_engine
from provisa.mongodb.fetch import MongoConnection

_DOCS = [{"_id": 1, "rating": 5, "made": datetime(2026, 1, 2), "by": {"name": "alice"}}]


class _Collection:
    def find(self):
        return self

    def limit(self, n):
        return iter(_DOCS[:n])


class _Database(dict):
    def __missing__(self, name):
        return _Collection()

    def list_collection_names(self):
        return ["system.views", "reviews", "_schema", "orders"]


class _Client:
    def __getitem__(self, name):
        return _Database()

    def list_database_names(self):
        return ["shop", "local", "admin", "config", "crm"]


@pytest.fixture
def source(monkeypatch):
    held = SimpleNamespace(
        id="m",
        type=SimpleNamespace(value="mongodb"),
        host="localhost",
        port=27017,
        database="shop",
        username=None,
        password=None,
        federation_hints={},
        replicate=None,
        load_protected=False,
    )

    async def _registered(state, conn=None):
        return [held]

    in_vault = []

    @asynccontextmanager
    async def _vault():
        in_vault.append(True)
        try:
            yield
        finally:
            in_vault.pop()

    @contextmanager
    def _client(self):
        assert in_vault  # REQ-1695: its password may be a reference into the org's vault
        yield _Client()

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _vault)
    monkeypatch.setattr(registry_view, "registered_sources", _registered)
    monkeypatch.setattr(MongoConnection, "client", _client)
    monkeypatch.setitem(app.state.source_types, "m", "mongodb")
    monkeypatch.setattr(
        app.state, "federation_engine", SimpleNamespace(engine=build_engine()), raising=False
    )
    return held


@pytest.mark.asyncio
async def test_the_source_s_database_is_its_schema(source):
    assert await introspect.native_schemas("m", "mongodb", None, None) == ["shop"]


@pytest.mark.asyncio
async def test_a_source_naming_no_database_lists_every_database_but_the_server_s_own(source):
    source.database = None
    assert await introspect.native_schemas("m", "mongodb", None, None) == ["crm", "shop"]


@pytest.mark.asyncio
async def test_its_collections_are_its_tables(source):
    listed = await introspect.native_tables("m", "mongodb", "shop", None, None, app.state)
    assert [t.name for t in listed] == ["orders", "reviews"]


@pytest.mark.asyncio
async def test_a_collection_s_columns_are_typed_from_its_documents(source):
    found = await schema_query._introspect_available_columns("m", "shop", "reviews")
    assert [(c.name, c.data_type, c.path) for c in found] == [
        ("_id", "integer", None),
        ("rating", "integer", None),
        ("made", "timestamp", None),
        ("by_name", "text", "by.name"),
    ]


@pytest.mark.asyncio
async def test_the_engine_lists_it_only_where_it_attaches_it(source, monkeypatch):
    assert not await schema_query._engine_lists(app.state, "m", "mongodb")
    monkeypatch.setattr(schema_query, "_engine_reaches_live", lambda state, kind: True)

    async def _attached(state, source_id):
        return None

    monkeypatch.setattr(introspect, "unattached_source", _attached)
    assert await schema_query._engine_lists(app.state, "m", "mongodb")
