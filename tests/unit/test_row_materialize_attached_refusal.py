# Copyright (c) 2026 Kenneth Stott
# Canary: 01ab22b2-842f-431c-b7a4-251f636983cf
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1865 (amended 2026-12-07, IGNORED WHEN ATTACHED): saving row_materialize on a table of a
code source the bound engine attaches is refused with that reason; the same table on an engine
that does not attach the source is judged as before."""

# Requirements: REQ-1865

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.federation.engine import build_duckdb_engine

pytestmark = pytest.mark.unit


@pytest.fixture
def remote_graphql(monkeypatch):
    """A stored remote GraphQL source in dev mode whose ``albums`` fetches its rows by ``id``."""
    from provisa.api.admin import _graphql_table_registration, _landing_ttl

    async def _stored_type(_conn, _source_id):
        return "graphql_remote"

    async def _stored_reach(_conn, source_id, source_type):
        return SimpleNamespace(
            id=source_id, type=SimpleNamespace(value=source_type), mapping={}, federation_hints={}
        )

    async def _key_fetches(_state, _source_id, _table_name):
        return {"id": {"style": "where_in", "field": "albums", "arg": "where", "key": "id"}}

    monkeypatch.setattr(_landing_ttl, "_stored_type", _stored_type)
    monkeypatch.setattr(_landing_ttl, "_stored_reach", _stored_reach)
    monkeypatch.setattr(_graphql_table_registration, "stored_key_fetches", _key_fetches)
    return _landing_ttl


def _engine(monkeypatch, engine):
    from provisa.api import app

    monkeypatch.setattr(app.state, "federation_engine", engine)


@pytest.mark.asyncio
async def test_a_table_of_a_code_source_the_engine_attaches_is_refused_with_that_reason(
    monkeypatch, remote_graphql
):
    _engine(monkeypatch, build_duckdb_engine())  # attaches graphql_remote through its sidecar
    refused = await remote_graphql.row_materialize_save_refusal(
        None, "hasura", "albums", True, ["id"]
    )
    assert refused is not None and refused.success is False
    assert refused.code == "schema.row_materialize_attached"
    assert refused.message == (
        "albums: row_materialize is ignored for a code source the engine attaches: the engine "
        "reads source 'hasura' live through its code host"
    )


@pytest.mark.asyncio
async def test_the_flag_unset_is_not_refused(monkeypatch, remote_graphql):
    _engine(monkeypatch, build_duckdb_engine())
    assert (
        await remote_graphql.row_materialize_save_refusal(None, "hasura", "albums", False, ["id"])
        is None
    )


@pytest.mark.asyncio
async def test_an_engine_that_does_not_attach_the_source_accepts_it(monkeypatch, remote_graphql):
    engine = build_duckdb_engine()
    engine.scan_connectors.pop("graphql_remote")  # no code host for the type: it is landed
    _engine(monkeypatch, engine)
    assert (
        await remote_graphql.row_materialize_save_refusal(None, "hasura", "albums", True, ["id"])
        is None
    )
