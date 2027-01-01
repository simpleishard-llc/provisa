# Copyright (c) 2026 Kenneth Stott
# Canary: 8c3e1a5f-7b2d-4e96-a0c4-3d9f6b1e2a74
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1865 (amended 2026-09-30): row_materialize applies only when the engine DECLARES it cannot
direct-attach the source. An engine that declares it can attaches and reads live; the flag is
ignored, and a failed attach is an error -- never a detour through the row cache."""

# Requirements: REQ-1865

from __future__ import annotations

from tests.bound_statements import duck, physical_bound
import asyncio
from types import SimpleNamespace

import pytest

from provisa.federation.engine import build_duckdb_engine
from provisa.federation.query_residency import (
    active_row_materialize_tables,
    pushdown_row_materialize,
    row_materialized_tables_by_name,
)

pytestmark = pytest.mark.unit

# REQ-1912: a statement bound for the engine names a row-level table at its replica.
_NODE_REPLICA = '"org_acme_replicas"."graph__s__order_node"'


def _table(source_id: str, table_name: str):
    from provisa.core.models import Column, Table

    return Table(
        source_id=source_id,
        domain_id="d",
        schema_name="s",
        table_name=table_name,
        row_materialize=True,
        cache_ttl=300,
        columns=[
            Column(name="id", visible_to=["org_admin"], data_type="integer", is_primary_key=True)
        ],
    )


class _NoEngineCalls:
    """Stands in for the runtime wrapper: the real DuckDB engine declaration, recording any engine
    call."""

    def __init__(self) -> None:
        self.engine = build_duckdb_engine()
        self.calls: list[str] = []

    def address_replicas(self, sql):
        return sql  # this stand-in's tables are all read where the statement names them

    @staticmethod
    def bound(tree, values):
        # REQ-913: the probe written from its tree for the engine's driver.
        return physical_bound(tree, values, "duckdb")

    async def execute_engine(self, sql, *_a, **_k):
        self.calls.append(sql)
        return SimpleNamespace(column_names=[], rows=[])


@pytest.fixture(autouse=True)
def _one_organisation(monkeypatch):
    """A deployment of one organization, as provisa.api.app declares it for a single-tenant state.
    The API layer says it at import, which these tests do not make."""
    from provisa.core import secrets_providers

    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)


@pytest.fixture
def registry(monkeypatch):
    sources = [
        SimpleNamespace(
            id="docs", type=SimpleNamespace(value="sqlserver"), cache_ttl=None, change_signal="ttl"
        ),  # DuckDB attaches
        SimpleNamespace(
            id="graph", type=SimpleNamespace(value="neo4j"), cache_ttl=None, change_signal="ttl"
        ),  # DuckDB cannot
    ]
    tables = [_table("docs", "order_docs"), _table("graph", "order_node")]

    async def _sources(state):
        return sources

    async def _tables(state):
        return tables

    ensured: list[str] = []

    async def _ensure(_engine, _backend, _state, _schema, name, _columns):
        ensured.append(name)  # this stand-in has no store; the probe reads nothing from it

    monkeypatch.setattr("provisa.federation.registry_view.registered_sources", _sources)
    monkeypatch.setattr("provisa.federation.registry_view.registered_tables", _tables)
    monkeypatch.setattr("provisa.federation.query_residency._ensure_row_cache_table", _ensure)
    return SimpleNamespace(ensured=ensured)


def test_the_duckdb_engine_declares_sqlserver_attachable_and_neo4j_not():
    from provisa.federation.strategy import engine_attaches

    engine = build_duckdb_engine()
    assert engine_attaches(engine, "sqlserver")
    assert not engine_attaches(engine, "neo4j")


def test_row_materialize_applies_only_where_the_engine_cannot_attach(registry):
    state = SimpleNamespace(federation_engine=_NoEngineCalls())
    active = asyncio.run(active_row_materialize_tables(state))
    assert [t.table_name for t in active] == ["order_node"]
    assert set(asyncio.run(row_materialized_tables_by_name(state))) == {"order_node"}


def test_a_declared_attach_table_runs_no_key_pushdown(registry):
    """The query JOINs the attachable table; pushdown must not probe, fetch or land it."""
    engine = _NoEngineCalls()
    state = SimpleNamespace(federation_engine=engine, org_id="acme")
    sql = 'SELECT o.id FROM "s"."orders" AS o JOIN "s"."order_docs" AS d ON d.id = o.id'
    assert (
        asyncio.run(pushdown_row_materialize(state, _physical(sql, "duckdb"), reader_role=None))
        == set()
    )
    assert engine.calls == []  # no probe query at all
    assert registry.ensured == []  # and no replica created for it


def test_a_non_attachable_row_materialize_join_still_probes(registry):
    """Control: the SAME join shape against the table DuckDB cannot attach does run the probe --
    proving the test above passes because of the attach rule, not a vacuous pushdown."""
    engine = _NoEngineCalls()
    state = SimpleNamespace(federation_engine=engine, org_id="acme")
    sql = f'SELECT o.id FROM "s"."orders" AS o JOIN {_NODE_REPLICA} AS n ON n.id = o.id'
    asyncio.run(pushdown_row_materialize(state, _physical(sql, "duckdb"), reader_role=None))
    assert len(engine.calls) == 1
    assert registry.ensured == ["graph__s__order_node"]  # created before the probe read it


def test_a_failed_attach_is_an_error_not_a_row_cache_detour(registry):
    """A declared-attach source whose attach fails raises -- at attach and at query time -- with the
    attach's own cause; nothing routes the table through row_materialize instead."""
    import duckdb

    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime

    rt = DuckDBFederationRuntime()
    src = SimpleNamespace(
        id="lite",
        type=SimpleNamespace(value="sqlite"),
        path="/nonexistent/dir/x.db",
        host=None,
        port=None,
        database=None,
        username=None,
        password=None,
        base_url=None,
        federation_hints={},
        mapping={},
        schema_name="main",
        table_name="t",
    )
    with pytest.raises(duckdb.Error, match="Unable to open database"):
        rt.attach_source(src)
    with pytest.raises(duckdb.Error, match="Unable to open database"):
        asyncio.run(rt.run(duck("SELECT * FROM main.t")))


class _FailingProbe(_NoEngineCalls):
    def address_replicas(self, sql):
        return sql  # this stand-in's tables are all read where the statement names them

    async def execute_engine(self, sql, *_a, **_k):
        raise RuntimeError("probe boom")


def test_a_failed_key_pushdown_probe_raises(registry):
    """A failed probe used to be logged and skipped, leaving the table unlanded and the query
    answered from whatever the row cache already held."""
    state = SimpleNamespace(federation_engine=_FailingProbe(), org_id="acme")
    sql = f'SELECT o.id FROM "s"."orders" AS o JOIN {_NODE_REPLICA} AS n ON n.id = o.id'
    with pytest.raises(RuntimeError, match="probe boom"):
        asyncio.run(pushdown_row_materialize(state, _physical(sql, "duckdb"), reader_role=None))


class _ProbeFindsKeys(_NoEngineCalls):
    def address_replicas(self, sql):
        return sql  # this stand-in's tables are all read where the statement names them

    async def execute_engine(self, sql, *_a, **_k):
        self.calls.append(sql)
        return SimpleNamespace(column_names=["id", "__pushdown_order_node"], rows=[(1, 1), (2, 2)])


def test_a_failed_keyed_fetch_raises(registry, monkeypatch):
    """Confirmed live: ClickHouse rejected large_federated_join's 1M-key fetch, the failure was
    logged and skipped, and the query returned 3030 rows instead of ~3.03M. It must raise."""
    import provisa.federation.query_residency as qr
    from provisa.events.source_loader import SourceRowLoader

    async def _nothing_cached(*_a, **_k):
        return None, {}

    async def _fetch_fails(self, *_a, **_k):
        raise RuntimeError("Max query size exceeded")

    monkeypatch.setattr("provisa.events.app_wiring.build_adapter_loaders", lambda *_a: {})
    monkeypatch.setattr("provisa.events.app_wiring.build_keyed_adapter_loaders", lambda *_a: {})
    monkeypatch.setattr(qr, "resolve_landing_args_for", lambda *_a: SimpleNamespace(columns=[]))
    monkeypatch.setattr(qr, "_ensure_and_read_row_cache", _nothing_cached)
    monkeypatch.setattr(SourceRowLoader, "load_keys", _fetch_fails)
    sources = [
        SimpleNamespace(
            id="docs", type=SimpleNamespace(value="sqlserver"), cache_ttl=300, change_signal="ttl"
        ),
        SimpleNamespace(
            id="graph", type=SimpleNamespace(value="neo4j"), cache_ttl=300, change_signal="ttl"
        ),
    ]

    async def _sources(state):
        return sources

    monkeypatch.setattr("provisa.federation.registry_view.registered_sources", _sources)
    state = SimpleNamespace(federation_engine=_ProbeFindsKeys(), org_id="acme")
    sql = f'SELECT o.id FROM "s"."orders" AS o JOIN {_NODE_REPLICA} AS n ON n.id = o.id'
    with pytest.raises(RuntimeError, match="Max query size exceeded"):
        asyncio.run(pushdown_row_materialize(state, _physical(sql, "duckdb"), reader_role=None))


def _physical(sql: str, dialect: str):
    """``sql`` as the engine's physical tree in ``dialect`` (``EngineRuntime.physical_tree``):
    what the key pushdown probes (REQ-913)."""
    import sqlglot

    return sqlglot.parse_one(sql, read=dialect)


def _code_attached_registry(monkeypatch):
    """A remote GraphQL source, a built-in code source the DuckDB engine attaches through its
    pgwire sidecar (REQ-2267), with a row_materialize table, beside the neo4j one DuckDB cannot
    attach."""
    sources = [
        SimpleNamespace(
            id="hasura",
            type=SimpleNamespace(value="graphql_remote"),
            cache_ttl=300,
            change_signal="ttl",
            federation_hints={},
            mapping={},
        ),
        SimpleNamespace(
            id="graph",
            type=SimpleNamespace(value="neo4j"),
            cache_ttl=300,
            change_signal="ttl",
            federation_hints={},
            mapping={},
        ),
    ]
    tables = [_table("hasura", "albums"), _table("graph", "order_node")]

    async def _sources(state):
        return sources

    async def _tables(state):
        return tables

    monkeypatch.setattr("provisa.federation.registry_view.registered_sources", _sources)
    monkeypatch.setattr("provisa.federation.registry_view.registered_tables", _tables)
    return sources, tables


def test_row_materialize_is_ignored_for_a_code_source_the_engine_attaches(monkeypatch):
    """REQ-1865 with REQ-2267: the engine reads a remote GraphQL source live through its sidecar
    (federate resolves it VIRTUAL), so its row_materialize flag is ignored there, as for any
    attached source. Judging the attach by the source's type alone missed the sidecar: the row
    cache fetched the statement's keys from the remote and the engine then read the remote again
    through the sidecar -- two remote requests for one read."""
    from provisa.federation.strategy import Strategy, federate

    sources, _tables = _code_attached_registry(monkeypatch)
    engine = _NoEngineCalls()
    assert federate(sources[0], engine.engine) is Strategy.VIRTUAL
    state = SimpleNamespace(federation_engine=engine)
    active = asyncio.run(active_row_materialize_tables(state))
    assert [t.table_name for t in active] == ["order_node"]
    assert set(asyncio.run(row_materialized_tables_by_name(state))) == {"order_node"}


def test_the_in_memory_row_level_tables_ignore_a_code_source_the_engine_attaches():
    """The same rule on the in-memory registry the schema build and every statement's key bounds
    read (``strategy.row_level_tables``)."""
    from provisa.federation.strategy import row_level_tables

    state = SimpleNamespace(
        federation_engine=_NoEngineCalls(),
        source_types={"hasura": "graphql_remote", "graph": "neo4j"},
        source_federation_hints={},
        runtime_sources={"hasura": {"mapping": {}}, "graph": {"mapping": {}}},
        tables=[
            {"id": 1, "source_id": "hasura", "table_name": "albums", "row_materialize": True},
            {"id": 2, "source_id": "graph", "table_name": "order_node", "row_materialize": True},
        ],
    )
    assert [t["table_name"] for t in row_level_tables(state, state.tables)] == ["order_node"]
