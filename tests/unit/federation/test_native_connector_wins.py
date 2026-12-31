# Copyright (c) 2026 Kenneth Stott
# Canary: 0c4b8e21-7d63-4a95-b1f2-58e9a6d3c047
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2486 (amended 2026-12-26): an engine that has its own native in-place connector for a
source type keeps it; the built-in code source is the reach only on an engine with none.

The code host types are patched to hold a type each engine reads natively (Elasticsearch on
Trino, PostgreSQL on DuckDB and the PostgreSQL engine), as a built-in type of it would add it."""

# Requirements: REQ-2486, REQ-2491

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from provisa.codesource.languages import ATTACHED_CODE_TYPES
from provisa.federation import engine as engine_module
from provisa.federation import trino_connectors
from provisa.federation.codehost_connectors import CodeHost
from provisa.federation.connector_base import ProbeResult


def _source(source_type: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=f"{source_type}-src",
        type=SimpleNamespace(value=source_type),
        federation_hints={},
        mapping={"code": {"kind": "builtin"}},
    )


@pytest.fixture
def native_is_also_code(monkeypatch):
    """Elasticsearch and PostgreSQL among the code host types."""
    widened = ATTACHED_CODE_TYPES | {"elasticsearch", "postgresql"}
    monkeypatch.setattr(trino_connectors, "ATTACHED_CODE_TYPES", widened)
    monkeypatch.setattr(engine_module, "ATTACHED_CODE_TYPES", widened)
    return widened


def test_trino_keeps_its_elasticsearch_connector(native_is_also_code):
    connectors = trino_connectors.build_trino_connectors()
    reaches = [c for c in connectors if c.source_type == "elasticsearch"]
    assert [type(c) for c in reaches] == [trino_connectors.TrinoElasticsearchConnector]


def test_trino_engine_reads_elasticsearch_natively(native_is_also_code):
    engine = engine_module.build_trino_engine()
    assert "elasticsearch" not in engine.code_host_types
    chosen = engine.connector_for_source(_source("elasticsearch"))
    assert isinstance(chosen, trino_connectors.TrinoElasticsearchConnector)


def test_a_landing_reach_leaves_the_code_host(native_is_also_code):
    """Trino's reach of an OpenAPI source lands it in PostgreSQL: it reads nothing in place, so
    the code host stays the type's attach."""
    engine = engine_module.build_trino_engine()
    assert "openapi" in engine.code_host_types
    assert isinstance(engine.scan_connectors["openapi"], CodeHost)


@pytest.mark.parametrize("build", ["build_pg_engine", "build_duckdb_engine"])
def test_postgres_scanner_wins_on_duckdb_and_postgres(native_is_also_code, build):
    engine = getattr(engine_module, build)()
    assert "postgresql" not in engine.code_host_types
    assert not isinstance(engine.connector_for_source(_source("postgresql")), CodeHost)


def test_discover_keeps_the_native_connector(native_is_also_code):
    """Probing keeps the rule: of the connectors found available, the native one wins."""
    engine = engine_module.build_trino_engine()

    async def _available(_fetch):
        return ProbeResult(True, "ok")

    for c in engine._candidates:
        c.probe = _available  # type: ignore[method-assign]
    asyncio.run(engine.discover(lambda _sql: None))
    assert "elasticsearch" not in engine.code_host_types
    assert isinstance(
        engine.connectors["elasticsearch"], trino_connectors.TrinoElasticsearchConnector
    )


def test_natives_win_drops_only_shadowed_code_hosts():
    from provisa.federation.codehost_connectors import natives_win

    es = trino_connectors.TrinoElasticsearchConnector()
    openapi_land = trino_connectors.TrinoOpenapiConnector()
    es_host = trino_connectors.TrinoCodeHostConnector("elasticsearch")
    openapi_host = trino_connectors.TrinoCodeHostConnector("openapi")
    kept = natives_win([es_host, es, openapi_land, openapi_host])
    assert kept == [es, openapi_land, openapi_host]


@pytest.mark.parametrize("build", ["build_trino_engine", "build_pg_engine", "build_duckdb_engine"])
def test_trino_source_is_attached_through_the_code_host(build):
    """No engine reads a remote Trino in place with a connector of its own, so each attaches a
    Trino source through its built-in code source."""
    engine = getattr(engine_module, build)()
    assert "trino" in engine.code_host_types
    assert isinstance(engine.connector_for_source(_source("trino")), CodeHost)


def _neo4j(reach: str | None) -> SimpleNamespace:
    source = _source("neo4j")
    source.federation_hints = {} if reach is None else {"reach": reach}
    return source


@pytest.mark.parametrize("build", ["build_trino_engine", "build_pg_engine", "build_duckdb_engine"])
def test_a_neo4j_source_asking_to_be_read_live_is_attached_through_its_code(build):
    """REQ-2491 (4): no engine reads Neo4j in place with a connector of its own, so a source that
    asks to be read live (``reach: scan``) is attached through its built-in code source."""
    engine = getattr(engine_module, build)()
    assert "neo4j" in engine.code_host_types
    assert isinstance(engine.connector_for_source(_neo4j("scan")), CodeHost)


@pytest.mark.parametrize("build", ["build_trino_engine", "build_pg_engine", "build_duckdb_engine"])
def test_a_neo4j_source_left_as_it_is_is_a_refreshed_copy(build):
    """REQ-2491 (4): a refreshed copy stays the default, read by the API caller and landed."""
    engine = getattr(engine_module, build)()
    assert not isinstance(engine.connector_for_source(_neo4j(None)), CodeHost)
    assert not engine.asks_in_place(_neo4j(None))
    assert engine.asks_in_place(_neo4j("scan"))


@pytest.mark.parametrize("build", ["build_trino_engine", "build_pg_engine", "build_duckdb_engine"])
def test_neo4j_is_no_type_the_engine_reads_live_by_default(build):
    """REQ-2491 (4): its code host is one source's opt-in reach, not the type's: the type is
    landed (its copy), never listed among the types every source of which is read live."""
    from provisa.federation.engine import _code_host_reach

    live, dev_only, _ = _code_host_reach(getattr(engine_module, build)())
    assert "neo4j" not in live and "neo4j" not in dev_only


def test_a_native_neo4j_connector_would_win_over_the_code_host(monkeypatch):
    """REQ-2486 (amended 2026-12-26): were an engine to read Neo4j in place with a connector of
    its own, the code host the code host types add for it would be dropped and the native one
    would be the type's reach."""
    native = trino_connectors.TrinoElasticsearchConnector()
    native.source_type = "neo4j"  # type: ignore[misc]
    original = trino_connectors.build_trino_connectors

    def with_native():
        built = [c for c in original() if c.source_type != "neo4j"]
        built.append(trino_connectors.TrinoCodeHostConnector("neo4j"))
        built.append(native)
        from provisa.federation.codehost_connectors import natives_win

        return natives_win(built)

    monkeypatch.setattr(trino_connectors, "build_trino_connectors", with_native)
    engine = engine_module.build_trino_engine()
    assert "neo4j" not in engine.code_host_types
    assert engine.connector_for("neo4j") is native
    assert engine.connector_for_source(_neo4j(None)) is native


def test_trino_reads_prometheus_with_its_own_connector():
    """REQ-2491: Prometheus is a built-in code source, and Trino keeps its prometheus connector
    (REQ-2486 amendment 2026-12-26): its code host is dropped there, with nothing patched."""
    connectors = trino_connectors.build_trino_connectors()
    reaches = [c for c in connectors if c.source_type == "prometheus"]
    assert [type(c) for c in reaches] == [trino_connectors.TrinoPrometheusConnector]
    engine = engine_module.build_trino_engine()
    assert "prometheus" not in engine.code_host_types
    assert engine.reads_natively("prometheus")
    chosen = engine.connector_for_source(_source("prometheus"))
    assert isinstance(chosen, trino_connectors.TrinoPrometheusConnector)


@pytest.mark.parametrize("build", ["build_pg_engine", "build_duckdb_engine"])
def test_an_engine_with_no_prometheus_connector_attaches_its_code_host(build):
    """REQ-2491: DuckDB and the PostgreSQL engine have no Prometheus connector of their own, so
    a Prometheus source is attached through its built-in code source there."""
    engine = getattr(engine_module, build)()
    assert "prometheus" in engine.code_host_types
    assert not engine.reads_natively("prometheus")
    assert isinstance(engine.connector_for_source(_source("prometheus")), CodeHost)


def test_trino_reads_pinot_with_its_own_connector():
    """REQ-2491 (2): Pinot is a built-in code type, and Trino keeps its Pinot connector for it."""
    assert "pinot" in ATTACHED_CODE_TYPES
    assert not any(
        isinstance(c, CodeHost)
        for c in trino_connectors.build_trino_connectors()
        if c.source_type == "pinot"
    )
    engine = engine_module.build_trino_engine()
    assert "pinot" not in engine.code_host_types
    chosen = engine.connector_for_source(_source("pinot"))
    assert isinstance(chosen, trino_connectors.TrinoPinotConnector)


@pytest.mark.parametrize("build", ["build_pg_engine", "build_duckdb_engine"])
def test_pinot_is_attached_through_the_code_host_off_trino(build):
    """No other engine has a Pinot connector of its own: each reads a Pinot source through its
    built-in code source."""
    engine = getattr(engine_module, build)()
    assert "pinot" in engine.code_host_types
    assert isinstance(engine.connector_for_source(_source("pinot")), CodeHost)


@pytest.mark.parametrize(
    ("build", "native"),
    [("build_trino_engine", True), ("build_pg_engine", False), ("build_duckdb_engine", False)],
)
def test_pinot_is_read_natively_only_on_trino(build, native):
    from provisa.codesource.attach import reads_natively

    state = SimpleNamespace(
        federation_engine=SimpleNamespace(engine=getattr(engine_module, build)())
    )
    assert reads_natively(state, "pinot") is native
    assert reads_natively(state, "openapi") is False  # Trino lands an OpenAPI source


def test_a_pinot_save_on_trino_writes_no_code(monkeypatch):
    """A Pinot source saved on the Trino engine is read by Trino's connector: its save writes no
    built-in code and reaches nothing of the source's (its controller here is unreachable)."""
    from provisa.api import app as app_module
    from provisa.api.admin import _code_source_registration as registration
    from provisa.codesource import builtin

    trino = SimpleNamespace(engine=engine_module.build_trino_engine())
    monkeypatch.setattr(app_module, "state", SimpleNamespace(federation_engine=trino))

    async def _never(*args, **kwargs):
        raise AssertionError("no built-in code is written for a source Trino reads natively")

    monkeypatch.setattr(builtin, "write", _never)
    mapping: dict = {}
    refused = asyncio.run(
        registration.record_code("pinot-src", "pinot", mapping, None, base_url=None)
    )
    assert refused is None
    assert mapping == {}


@pytest.mark.parametrize("build", ["build_trino_engine", "build_pg_engine", "build_duckdb_engine"])
def test_cosmosdb_source_is_attached_through_the_code_host(build):
    """REQ-2491: no engine reads Azure Cosmos DB in place with a connector of its own, so each
    attaches a Cosmos DB source through its built-in code source."""
    engine = getattr(engine_module, build)()
    assert "cosmosdb" in engine.code_host_types
    assert isinstance(engine.connector_for_source(_source("cosmosdb")), CodeHost)


def test_a_native_cosmosdb_connector_would_win_over_the_code_host():
    """REQ-2486 amended 2026-12-26, for the type REQ-2491 adds: were an engine to ship a native
    in-place Cosmos DB connector, natives_win keeps it and drops the code host."""
    from provisa.federation.codehost_connectors import natives_win

    class NativeCosmos(trino_connectors.TrinoElasticsearchConnector):
        source_type = "cosmosdb"

    native = NativeCosmos()
    host = trino_connectors.TrinoCodeHostConnector("cosmosdb")
    assert natives_win([host, native]) == [native]


# -- REQ-2491: Druid, a built-in type Trino reads with its own connector ---------------------------


def test_trino_reads_druid_with_its_own_connector():
    """No patching: Druid is a built-in code type, and Trino keeps its Druid connector."""
    assert "druid" in ATTACHED_CODE_TYPES
    engine = engine_module.build_trino_engine()
    assert "druid" not in engine.code_host_types
    assert engine.reads_natively("druid")
    chosen = engine.connector_for_source(_source("druid"))
    assert isinstance(chosen, trino_connectors.TrinoDruidConnector)
    reaches = [c for c in trino_connectors.build_trino_connectors() if c.source_type == "druid"]
    assert [type(c) for c in reaches] == [trino_connectors.TrinoDruidConnector]


@pytest.mark.parametrize("build", ["build_pg_engine", "build_duckdb_engine"])
def test_druid_is_attached_through_the_code_host_elsewhere(build):
    """An engine with no Druid connector of its own reads it through its built-in code source."""
    engine = getattr(engine_module, build)()
    assert "druid" in engine.code_host_types
    assert not engine.reads_natively("druid")
    assert isinstance(engine.connector_for_source(_source("druid")), CodeHost)


def _sparql(reach: str | None) -> SimpleNamespace:
    source = _source("sparql")
    source.federation_hints = {} if reach is None else {"reach": reach}
    return source


@pytest.mark.parametrize("build", ["build_trino_engine", "build_pg_engine", "build_duckdb_engine"])
def test_a_sparql_source_asking_to_be_read_live_is_attached_through_its_code(build):
    """REQ-2491 (4): no engine reads SPARQL in place with a connector of its own, so a source that
    asks to be read live (``reach: scan``) is attached through its built-in code source."""
    engine = getattr(engine_module, build)()
    assert "sparql" in engine.code_host_types
    assert isinstance(engine.connector_for_source(_sparql("scan")), CodeHost)


@pytest.mark.parametrize("build", ["build_trino_engine", "build_pg_engine", "build_duckdb_engine"])
def test_a_sparql_source_left_as_it_is_is_a_refreshed_copy(build):
    """REQ-2491 (4): a refreshed copy stays the default, read by the API caller and landed."""
    engine = getattr(engine_module, build)()
    assert not isinstance(engine.connector_for_source(_sparql(None)), CodeHost)
    assert not engine.asks_in_place(_sparql(None))
    assert engine.asks_in_place(_sparql("scan"))


def test_a_native_sparql_connector_would_win_over_the_code_host():
    """REQ-2486 (amended 2026-12-26): were an engine to read SPARQL in place with a connector of
    its own, the code host the code host types add for it is dropped."""
    from provisa.federation.codehost_connectors import natives_win

    native = trino_connectors.TrinoElasticsearchConnector()
    native.source_type = "sparql"  # type: ignore[misc]
    host = trino_connectors.TrinoCodeHostConnector("sparql")
    assert natives_win([host, native]) == [native]


# -- REQ-2491: Qdrant is attached through the code host, a native connector winning where one is --


@pytest.mark.parametrize("build", ["build_trino_engine", "build_pg_engine", "build_duckdb_engine"])
def test_qdrant_is_attached_through_the_code_host(build):
    """No engine reads Qdrant in place with a connector of its own, so each attaches a Qdrant
    source's collection tables through its built-in code source."""
    engine = getattr(engine_module, build)()
    assert "qdrant" in ATTACHED_CODE_TYPES
    assert "qdrant" in engine.code_host_types
    chosen = engine.connector_for_source(_source("qdrant"))
    assert isinstance(chosen, CodeHost)
    assert chosen.reads_in_place


def test_a_native_qdrant_connector_would_win_over_the_code_host():
    """An engine given a native in-place Qdrant connector keeps it: the code host is dropped."""
    from provisa.federation.codehost_connectors import natives_win

    class _NativeQdrant(trino_connectors.TrinoElasticsearchConnector):
        source_type = "qdrant"

    native = _NativeQdrant()
    host = trino_connectors.TrinoCodeHostConnector("qdrant")
    assert native.reads_in_place
    assert natives_win([host, native]) == [native]
