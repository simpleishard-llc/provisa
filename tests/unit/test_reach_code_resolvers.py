# Copyright (c) 2026 Kenneth Stott
# Canary: c47d58ae-8f05-41c6-aa76-cc64bbc9656a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The reach the source type picker shows for code sources (REQ-947, REQ-2100, REQ-2267).

A code source type (Node.js, Python, Go, Rust, Spark) and a built-in code type (OData, and the
brands built on it) are read live on every engine with a CodeHost attach for the type: built
sources through their host, dev-mode sources through their pgwire sidecar. ClickHouse attaches
dev-mode sidecars alone (``attaches_built``): live in dev mode, a built source landed. An engine
with no CodeHost attach lands the type. The faces are read off the engine's own CodeHost
connectors, the same ones the attach walk asks (codesource.attach).
"""

# Requirements: REQ-947, REQ-2100, REQ-2267

from __future__ import annotations

import pytest

from provisa.federation.codehost_connectors import CodeHost
from provisa.federation.engine import (
    _ENGINE_BUILDERS,
    dev_live_source_types,
    engine_registry,
    live_source_types,
    reachable_source_types,
)

CODE_TYPE = "python"
BUILTIN_TYPE = "odata"


def _code_host(engine_key: str, source_type: str) -> CodeHost:
    connector = _ENGINE_BUILDERS[engine_key]().scan_connectors[source_type]
    assert isinstance(connector, CodeHost)
    return connector


@pytest.mark.parametrize("engine_key", ["duckdb", "trino", "pg"])
@pytest.mark.parametrize("source_type", [CODE_TYPE, BUILTIN_TYPE])
def test_code_type_is_live_where_the_engine_attaches_built_and_dev_sources(engine_key, source_type):
    assert _code_host(engine_key, source_type).attaches_built
    assert source_type in live_source_types(engine_key)
    assert source_type not in dev_live_source_types(engine_key)
    assert source_type in reachable_source_types(engine_key)


@pytest.mark.parametrize("source_type", [CODE_TYPE, BUILTIN_TYPE])
def test_clickhouse_reads_a_code_type_live_in_dev_mode_alone(source_type):
    assert not _code_host("clickhouse", source_type).attaches_built
    assert source_type not in live_source_types("clickhouse")
    assert source_type in dev_live_source_types("clickhouse")
    # A built source keeps its type's land reach.
    assert source_type in reachable_source_types("clickhouse")


@pytest.mark.parametrize("source_type", [CODE_TYPE, BUILTIN_TYPE])
def test_an_engine_with_no_code_host_attach_lands_the_type(source_type):
    assert source_type not in _ENGINE_BUILDERS["snowflake"]().scan_connectors
    assert source_type not in live_source_types("snowflake")
    assert source_type not in dev_live_source_types("snowflake")
    assert source_type in reachable_source_types("snowflake")


def test_the_faces_follow_attaches_built(monkeypatch):
    """The faces are the CodeHost connectors' own statement, not a list kept beside them."""
    from provisa.federation.clickhouse_connectors import ClickHouseCodeHostConnector

    monkeypatch.setattr(ClickHouseCodeHostConnector, "attaches_built", True)
    assert CODE_TYPE in live_source_types("clickhouse")
    assert CODE_TYPE not in dev_live_source_types("clickhouse")


def test_every_code_host_type_is_on_one_face_per_engine():
    for key in ("duckdb", "trino", "pg", "clickhouse"):
        hosts = {
            t for t, c in _ENGINE_BUILDERS[key]().scan_connectors.items() if isinstance(c, CodeHost)
        }
        live, dev = set(live_source_types(key)), set(dev_live_source_types(key))
        assert hosts <= live | dev, key
        assert not (dev & live), key


def test_registry_entries_carry_the_dev_live_face():
    engines = {e["key"]: e for e in engine_registry()}
    assert CODE_TYPE in engines["clickhouse"]["dev_live_source_types"]
    assert engines["duckdb"]["dev_live_source_types"] == []
