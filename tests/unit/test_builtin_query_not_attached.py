# Copyright (c) 2026 Kenneth Stott
# Canary: 3e9d6a41-7c2b-4f58-9e1a-b6d04c8f2a17
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A built-in source's query is not attached (REQ-2267, amended 2026-12-04 by the maintainer,
A QUERY IS NOT ATTACHED).

A built-in source's parameterised reads, generated as queries, are never attached live: its type's
descriptor states which registered tables its code serves as tables (``serves_as_table``), the
engine's attach walk attaches only those, and every other registered table of the source is read
through its endpoint path, as before live attach. The default demo registers such tables:
petstore-api's ``get_pet_by_id`` and graphql-demo's ``animal_breed``, ``employee``,
``assignments_by_breed``, ``assignments_by_employee`` and ``schedule_by_employee``. Their code is
written as a save writes it (tests/unit/test_builtin_demo_attach_names.py).
"""

# Requirements: REQ-2267, REQ-2100
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from provisa.api.data import materialization
from provisa.codesource import attach
from provisa.codesource.languages import BUILTIN_TYPES, CODE_SOURCE_TYPES
from provisa.codesource.manifest import QUERY, TABLE
from provisa.core.source_type_descriptor import descriptor
from provisa.federation import codehost_connectors
from provisa.federation.codehost_connectors import DevSource, DuckDBCodeHostConnector
from provisa.federation.native_backend import NativeEngineBackend
from provisa.federation.replica_address import ReplicaRoutes
from tests.sql_text import materialize_api_to_engine_cache
from tests.unit.test_builtin_demo_attach_names import (
    _DEMO_CONFIG,
    _graphql_manifest,
    _petstore_manifest,
    _registered,
)

pytestmark = pytest.mark.unit

_ORG = "acme"

#: The default demo's tables of each built-in source its code generates as queries.
_PETSTORE_QUERIES = {"get_pet_by_id"}
_GRAPHQL_QUERIES = {
    "animal_breed",
    "employee",
    "assignments_by_breed",
    "assignments_by_employee",
    "schedule_by_employee",
}


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(codehost_connectors, "_PREPARED", {})
    monkeypatch.setattr(codehost_connectors, "_DEV", {})
    monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: _ORG)


@pytest.fixture
def petstore(tmp_path):
    return "petstore-api", "openapi", _petstore_manifest(tmp_path / "petstore-api")


@pytest.fixture
def graphql_demo(tmp_path, monkeypatch):
    return (
        "graphql-demo",
        "graphql_remote",
        _graphql_manifest(tmp_path / "graphql-demo", monkeypatch),
    )


@pytest.fixture(params=["petstore", "graphql_demo"])
def demo_source(request):
    return request.getfixturevalue(request.param)


def _exports(manifest, kind: str) -> set[str]:
    return {e.name for e in manifest.exports if e.kind == kind}


def _served(manifest) -> set[str]:
    """The table exports the sidecar serves as tables: those requiring no parameter. A table
    export that requires one (petstore's ``get_order_by_id``, ``get_user_by_name``) is a
    parameterised read, its calls bound by the statement (REQ-1986): read through its endpoint
    path, as a query is."""
    return {
        e.name
        for e in manifest.exports
        if e.kind == TABLE and not any(p.required for p in e.parameters)
    }


#: The demo's registered tables of each built-in source holding a column its code's row does not
#: (graphql-demo's ``schedules.employee_id``, read as ``employee_id: employee { id }`` from the
#: endpoint's ``employee`` object): no table the sidecar serves, read through the endpoint path.
_UNSERVED_COLUMNS = {"petstore-api": set(), "graphql-demo": {"schedules"}}


def _registered_columns(source_id: str) -> dict[str, list[dict]]:
    """The columns the demo registers for each table of ``source_id``, as ``state.tables`` rows
    hold them, by table name (a name registered twice: each registration's columns)."""
    from provisa.compiler.naming import apply_sql_name

    config = yaml.safe_load(_DEMO_CONFIG.read_text())
    out: dict[str, list[dict]] = {}
    for t in config["tables"]:
        if t["source_id"] != source_id:
            continue
        out.setdefault(apply_sql_name(t["table"]), []).extend(
            {
                "column_name": c["name"],
                "native_filter_type": c.get("native_filter_type"),
                "gql_selection": c.get("gql_selection"),
            }
            for c in t["columns"]
        )
    return out


def _tables(source_id: str, source_type: str) -> list[dict]:
    """The source's registered tables, as ``state.tables`` rows, with the columns the demo
    registers for them."""
    columns = _registered_columns(source_id)
    return [
        {
            "id": i,
            "source_id": source_id,
            "schema_name": source_type,
            "table_name": name,
            "region": None,
            "cache_ttl": None,
            "arguments": None,
            "columns": columns[name],
        }
        for i, name in enumerate(sorted(_registered(source_id)), start=1)
    ]


def _named_connector(source_id: str, source_type: str, manifest) -> DuckDBCodeHostConnector:
    """The bound engine's attach connector for the type, with the source named to it by the
    schema build (codesource.attach._prepare_dev): its code as prepared, whose sidecar serves it."""
    connector = DuckDBCodeHostConnector(source_type)
    prepared = SimpleNamespace(source_id=source_id, manifest=manifest)
    connector.remember_dev(_ORG, {source_id: DevSource(prepared, source_type)})
    return connector


def _runtime_row(source_type: str) -> dict:
    return {
        "type": source_type,
        "region": None,
        "path": "http://api.example/spec",
        "host": None,
        "port": None,
        "base_url": None,
        "database": None,
        "username": None,
        "password_ref": "",
        "replicate": None,
        "load_protected": False,
        "cache_ttl": None,
        "federation_hints": {},
        # A built-in source's mapping as its save writes it: built-in code, no mode (dev).
        "mapping": {"code": {"kind": "builtin"}, "content_hash": "h1"},
        "max_live_concurrency": None,
        "pool_max": 10,  # REQ-1909: a sources row always carries it
        "download_from": None,
    }


def _state(source_id: str, source_type: str, connector: Any) -> SimpleNamespace:
    return SimpleNamespace(
        source_types={source_id: source_type},
        source_catalogs={source_id: source_id.replace("-", "_")},
        runtime_sources={source_id: _runtime_row(source_type)},
        federation_engine=SimpleNamespace(
            engine=SimpleNamespace(scan_connectors={source_type: connector})
        ),
        replica_routes=ReplicaRoutes(floored={}, kept_for_good=frozenset()),
        source_cache={source_id: {"cache_enabled": True, "cache_ttl": None}},
        foreign_regions={None: SimpleNamespace()},
        tables=_tables(source_id, source_type),
        config=SimpleNamespace(sources=[], tables=[]),
        model_db=None,
        hot_manager=None,
        relationships=[],
    )


def test_the_demos_query_tables_are_its_code_queries(petstore, graphql_demo):
    for (source_id, _type, manifest), queries in (
        (petstore, _PETSTORE_QUERIES),
        (graphql_demo, _GRAPHQL_QUERIES),
    ):
        assert _exports(manifest, QUERY) & _registered(source_id) == queries
        assert not queries & _exports(manifest, TABLE)


@pytest.mark.parametrize("source_type", ["openapi", "graphql_remote", "odata"])
def test_a_builtin_type_states_which_tables_its_code_serves(source_type):
    assert descriptor(source_type).serves_as_table is not None


@pytest.mark.parametrize("source_type", sorted(CODE_SOURCE_TYPES - set(BUILTIN_TYPES)))
def test_a_code_language_serves_every_table_of_its_code(source_type):
    assert descriptor(source_type).serves_as_table is None


def test_only_a_builtins_table_exports_are_attached(demo_source):
    source_id, source_type, manifest = demo_source
    state = _state(source_id, source_type, _named_connector(source_id, source_type, manifest))
    attached = {t["table_name"] for t in state.tables if attach.attached(state, t)}
    assert attached == (_served(manifest) & _registered(source_id)) - _UNSERVED_COLUMNS[source_id]
    assert not attached & _exports(manifest, QUERY)


def test_a_builtin_not_named_yet_has_nothing_attached(demo_source):
    source_id, source_type, _manifest = demo_source
    state = _state(source_id, source_type, DuckDBCodeHostConnector(source_type))
    assert not any(attach.attached(state, t) for t in state.tables)


# -- the engine's attach walk ----------------------------------------------------------------------


class _Runtime:
    def __init__(self) -> None:
        self.attached: list[str] = []

    def attach_source(self, merged: Any) -> None:
        self.attached.append(merged.table_name)


class _Backend(NativeEngineBackend):
    def __init__(self, connector: Any) -> None:
        super().__init__(SimpleNamespace(name="duckdb", connector_for_source=lambda _s: connector))
        self._runtime = _Runtime()

    def _new_runtime(self) -> Any:  # pragma: no cover
        raise NotImplementedError("the walk is given its runtime")


def test_the_attach_walk_attempts_only_a_builtins_table_exports(demo_source):
    source_id, source_type, manifest = demo_source
    connector = _named_connector(source_id, source_type, manifest)
    state = _state(source_id, source_type, connector)
    backend = _Backend(connector)
    with backend._walk_lock:
        complete = backend._walk_registry(state, state.config)
    assert (
        set(backend._runtime.attached)
        == (_served(manifest) & _registered(source_id)) - _UNSERVED_COLUMNS[source_id]
    )
    # The queries are skipped by design: no attach of them failed, and the walk is complete.
    assert complete
    assert not backend._failed


# -- the endpoint path -----------------------------------------------------------------------------


def _read(state, monkeypatch, table: dict) -> list[str]:
    """The tables a statement reading ``table`` sends through the endpoint path."""
    endpoint_reads: list[str] = []

    async def _nothing(*_a, **_k):
        return None

    async def _endpoint(tn, ep, *_a, **_k):
        endpoint_reads.append(tn)

    async def _gql_remote(tn, *_a, **_k):
        endpoint_reads.append(tn)

    name = table["table_name"]
    monkeypatch.setattr(materialization, "_fill_bound_reads_by_keys", _nothing)
    monkeypatch.setattr(materialization, "_missing_parameters", lambda *_a: [])
    monkeypatch.setattr("provisa.codesource.direct.direct_tables", lambda *_a: [])
    if state.source_types[table["source_id"]] == "openapi":
        monkeypatch.setattr(
            materialization, "_statement_endpoints", lambda *_a: {name: SimpleNamespace(columns=[])}
        )
        monkeypatch.setattr(materialization, "_mat_api_ep_table", _endpoint)
        # The endpoint is a stand-in: no SPARQL or QuickBooks pushdown applies to it.
        monkeypatch.setattr("provisa.sparql.pushdown.pushed_arguments", lambda *_a: None)
        monkeypatch.setattr("provisa.quickbooks.pushdown.pushed_arguments", lambda *_a: None)
    else:
        monkeypatch.setattr(materialization, "_statement_endpoints", lambda *_a: {})
        monkeypatch.setattr(
            materialization, "_lookup_gql_remote_table", lambda *_a: ({}, {"arguments": []})
        )
        # REQ-1914: the read takes the registration for its model's version.
        monkeypatch.setattr(
            materialization, "_called_gql_remote_table", lambda *_a: ({}, {"arguments": []})
        )
        monkeypatch.setattr(materialization, "_mat_gql_remote_table", _gql_remote)
    sql = f'SELECT * FROM "{state.source_catalogs[table["source_id"]]}"."{table["schema_name"]}"."{name}"'
    asyncio.run(materialize_api_to_engine_cache(sql, state, table_ids=[table["id"]]))
    return endpoint_reads


def test_each_query_table_is_read_through_its_endpoint_path(demo_source, monkeypatch):
    source_id, source_type, manifest = demo_source
    state = _state(source_id, source_type, _named_connector(source_id, source_type, manifest))
    served = _served(manifest) - _UNSERVED_COLUMNS[source_id]
    endpoint_read = set()
    for table in state.tables:
        reads = _read(state, monkeypatch, table)
        if table["table_name"] in served:
            # A table export is read by the engine attaching it: nothing is fetched for it here.
            assert reads == []
        else:
            assert reads == [table["table_name"]]
            endpoint_read.add(table["table_name"])
    assert endpoint_read >= _exports(manifest, QUERY) & _registered(source_id)
    assert endpoint_read >= _UNSERVED_COLUMNS[source_id]
