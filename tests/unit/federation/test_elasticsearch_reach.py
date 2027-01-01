# Copyright (c) 2026 Kenneth Stott
# Canary: 9a2d6f13-5b7e-4c08-8e41-d3b0c6a7f925
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2487: an Elasticsearch source is a built-in code source, attached live through its code
host by every engine with no native in-place connector for it (DuckDB, PostgreSQL); on the Trino
engine Trino's own Elasticsearch connector keeps reading it (REQ-2486 amendment 2026-12-26), and
no code is written for it there. A native search (REQ-2017) is never attached: it is read through
the source's reader."""

# Requirements: REQ-2487, REQ-2486

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from provisa.codesource.languages import ATTACHED_CODE_TYPES, BUILTIN_TYPES
from provisa.federation import engine as engine_module
from provisa.federation import trino_connectors
from provisa.federation.codehost_connectors import CodeHost

pytestmark = pytest.mark.unit


def _source() -> SimpleNamespace:
    return SimpleNamespace(
        id="es-src",
        type=SimpleNamespace(value="elasticsearch"),
        federation_hints={},
        mapping={"code": {"kind": "builtin"}},
    )


def test_elasticsearch_is_a_built_in_code_source():
    assert BUILTIN_TYPES["elasticsearch"] == "provisa.elasticsearch.code_source"
    assert "elasticsearch" in ATTACHED_CODE_TYPES


@pytest.mark.parametrize("build", ["build_duckdb_engine", "build_pg_engine"])
def test_duckdb_and_postgres_attach_it_through_the_code_host(build):
    engine = getattr(engine_module, build)()
    assert "elasticsearch" in engine.code_host_types
    assert isinstance(engine.connector_for_source(_source()), CodeHost)


def test_trino_keeps_its_own_elasticsearch_connector():
    engine = engine_module.build_trino_engine()
    assert "elasticsearch" not in engine.code_host_types
    chosen = engine.connector_for_source(_source())
    assert isinstance(chosen, trino_connectors.TrinoElasticsearchConnector)


def _state(build: str) -> SimpleNamespace:
    engine = getattr(engine_module, build)()
    return SimpleNamespace(federation_engine=SimpleNamespace(engine=engine))


@pytest.mark.parametrize(
    ("build", "native"),
    [("build_trino_engine", True), ("build_duckdb_engine", False), ("build_pg_engine", False)],
)
def test_only_trino_reads_it_natively(build, native):
    from provisa.codesource.attach import reads_natively

    assert reads_natively(_state(build), "elasticsearch") is native
    assert reads_natively(_state(build), "trino") is False


def test_a_save_on_trino_writes_no_code_and_reads_no_cluster(monkeypatch):
    """The source's cluster is never read on Trino: its host may name a node only Trino's
    network reaches."""
    from provisa.api import app as app_module
    from provisa.api.admin import _code_source_registration as registration
    from provisa.codesource import builtin

    async def refuse(*args, **kwargs):
        raise AssertionError("no code is written for a source the engine reads natively")

    monkeypatch.setattr(builtin, "write", refuse)
    monkeypatch.setattr(app_module, "state", _state("build_trino_engine"))
    mapping: dict = {"tables": []}
    refusal = asyncio.run(
        registration.record_code(
            "es-src",
            "elasticsearch",
            mapping,
            None,
            base_url=None,
            reached=builtin.Reached("elasticsearch", 9200, "", "", ""),
        )
    )
    assert refusal is None
    assert "code" not in mapping


@pytest.mark.parametrize(
    ("query_template", "attached"),
    [(None, True), ('{"index": "products", "query": {"match_all": {}}}', False)],
)
def test_a_native_search_is_never_attached(monkeypatch, query_template, attached):
    from provisa.codesource import attach
    from provisa.core.source_type_descriptor import descriptor

    monkeypatch.setattr(attach, "builtin_serves_as_table", lambda state, sid, name: True)
    state = SimpleNamespace(
        tables=[{"source_id": "es-src", "table_name": "products", "query_template": query_template}]
    )
    hook = descriptor("elasticsearch").serves_as_table
    assert hook is not None
    assert hook(state, "es-src", "products") is attached
