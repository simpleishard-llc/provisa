# Copyright (c) 2026 Kenneth Stott
# Canary: f866096e-e93a-48ca-ad9a-e8359720fbf5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2491 (2), REQ-2486 (amended 2026-12-26): a gRPC source is attached through its built-in
code source on every engine, none of which reads gRPC in place; an engine's own native in-place
connector for a type still wins over the code host beside it."""

# Requirements: REQ-2491, REQ-2486

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.codesource.languages import ATTACHED_CODE_TYPES, BUILTIN_TYPES
from provisa.federation import engine as engine_module
from provisa.federation import trino_connectors
from provisa.federation.codehost_connectors import CodeHost

ENGINES = ["build_trino_engine", "build_pg_engine", "build_duckdb_engine"]


def _source(source_type: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=f"{source_type}-src",
        type=SimpleNamespace(value=source_type),
        federation_hints={},
        mapping={"code": {"kind": "builtin"}},
    )


def test_grpc_remote_is_a_built_in_code_source():
    assert BUILTIN_TYPES["grpc_remote"] == "provisa.grpc_remote.code_source"
    assert "grpc_remote" in ATTACHED_CODE_TYPES


@pytest.mark.parametrize("build", ENGINES)
def test_a_grpc_source_is_attached_through_the_code_host(build):
    engine = getattr(engine_module, build)()
    assert "grpc_remote" in engine.code_host_types
    assert isinstance(engine.connector_for_source(_source("grpc_remote")), CodeHost)


@pytest.fixture
def native_is_also_code(monkeypatch):
    """Elasticsearch and PostgreSQL among the code host types, beside gRPC."""
    widened = ATTACHED_CODE_TYPES | {"elasticsearch", "postgresql"}
    monkeypatch.setattr(trino_connectors, "ATTACHED_CODE_TYPES", widened)
    monkeypatch.setattr(engine_module, "ATTACHED_CODE_TYPES", widened)
    return widened


def test_trino_keeps_its_native_connector_beside_the_grpc_code_host(native_is_also_code):
    engine = engine_module.build_trino_engine()
    assert isinstance(
        engine.connector_for_source(_source("elasticsearch")),
        trino_connectors.TrinoElasticsearchConnector,
    )
    assert isinstance(engine.connector_for_source(_source("grpc_remote")), CodeHost)


@pytest.mark.parametrize("build", ["build_pg_engine", "build_duckdb_engine"])
def test_the_postgres_scanner_wins_beside_the_grpc_code_host(native_is_also_code, build):
    engine = getattr(engine_module, build)()
    assert not isinstance(engine.connector_for_source(_source("postgresql")), CodeHost)
    assert isinstance(engine.connector_for_source(_source("grpc_remote")), CodeHost)
