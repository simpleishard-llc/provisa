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


@pytest.mark.parametrize("engine_key", ["duckdb", "trino"])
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
    """REQ-2491 (4): but a type read live only by a source that asks (Neo4j, SPARQL), which is on
    neither: the type is landed, its code host one source's opt-in reach."""
    from provisa.codesource.languages import LIVE_BY_CHOICE_TYPES

    for key in ("duckdb", "trino", "pg", "clickhouse"):
        hosts = {
            t for t, c in _ENGINE_BUILDERS[key]().scan_connectors.items() if isinstance(c, CodeHost)
        }
        live, dev = set(live_source_types(key)), set(dev_live_source_types(key))
        assert hosts - LIVE_BY_CHOICE_TYPES <= live | dev, key
        assert not (dev & live), key
        assert not (LIVE_BY_CHOICE_TYPES & (live | dev)), key


def test_registry_entries_carry_the_dev_live_face():
    engines = {e["key"]: e for e in engine_registry()}
    assert CODE_TYPE in engines["clickhouse"]["dev_live_source_types"]
    assert engines["duckdb"]["dev_live_source_types"] == []


def test_pg_without_the_identity_directory_reads_built_sources_by_refusal_dev_live(monkeypatch):
    """A pg engine sharing no identity directory refuses a built source by name
    (``refuse_built``): live in dev mode alone, and named as needing the directory."""
    from provisa.federation.codehost_connectors import PG_FILES_AT_ENV, PG_FILES_ENV
    from provisa.federation.engine import identity_gated_source_types

    monkeypatch.delenv(PG_FILES_ENV, raising=False)
    monkeypatch.delenv(PG_FILES_AT_ENV, raising=False)
    assert CODE_TYPE not in live_source_types("pg")
    assert CODE_TYPE in dev_live_source_types("pg")
    assert CODE_TYPE in identity_gated_source_types("pg")
    assert CODE_TYPE in reachable_source_types("pg")


def test_pg_without_the_identity_directory_reads_a_builtin_type_live(monkeypatch):
    """A built-in code source (OData, OpenAPI, remote GraphQL) is written into a server-owned code
    directory and served by a sidecar Provisa spawns (REQ-2267, amended 2026-11-24 and
    2026-11-30): never a built source, so the identity directory a built source needs does not
    gate it, and a pg engine reads it live without one."""
    from provisa.federation.codehost_connectors import PG_FILES_AT_ENV, PG_FILES_ENV
    from provisa.federation.engine import identity_gated_source_types

    monkeypatch.delenv(PG_FILES_ENV, raising=False)
    monkeypatch.delenv(PG_FILES_AT_ENV, raising=False)
    assert BUILTIN_TYPE in live_source_types("pg")
    assert BUILTIN_TYPE not in dev_live_source_types("pg")
    assert BUILTIN_TYPE not in identity_gated_source_types("pg")
    assert BUILTIN_TYPE in reachable_source_types("pg")


@pytest.mark.parametrize("source_type", [CODE_TYPE, BUILTIN_TYPE])
def test_pg_with_the_identity_directory_reads_code_sources_live(monkeypatch, tmp_path, source_type):
    from provisa.federation.codehost_connectors import PG_FILES_AT_ENV, PG_FILES_ENV
    from provisa.federation.engine import identity_gated_source_types

    monkeypatch.setenv(PG_FILES_ENV, str(tmp_path))
    monkeypatch.setenv(PG_FILES_AT_ENV, "/srv/provisa-files")
    assert source_type in live_source_types("pg")
    assert source_type not in dev_live_source_types("pg")
    assert source_type not in identity_gated_source_types("pg")


def test_clickhouse_is_dev_live_but_not_identity_gated():
    from provisa.federation.engine import identity_gated_source_types

    assert CODE_TYPE in dev_live_source_types("clickhouse")
    assert CODE_TYPE not in identity_gated_source_types("clickhouse")


@pytest.mark.parametrize("engine_key", ["duckdb", "trino"])
def test_engines_given_the_identity_are_never_gated(engine_key):
    from provisa.federation.engine import identity_gated_source_types

    assert identity_gated_source_types(engine_key) == []


def test_the_landing_judgement_reads_a_gated_pg_engine_in_place(monkeypatch):
    """Without the directory a pg engine still attaches dev-mode sources in place and refuses a
    built one (nothing lands): its code types are read in place, as before."""
    from provisa.api.admin._landing_ttl import _code_host_built_types
    from provisa.federation.codehost_connectors import PG_FILES_AT_ENV, PG_FILES_ENV

    monkeypatch.delenv(PG_FILES_ENV, raising=False)
    monkeypatch.delenv(PG_FILES_AT_ENV, raising=False)
    assert CODE_TYPE in _code_host_built_types(_ENGINE_BUILDERS["pg"]())
    assert CODE_TYPE not in _code_host_built_types(_ENGINE_BUILDERS["clickhouse"]())
