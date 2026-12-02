# Copyright (c) 2026 Kenneth Stott
# Canary: 9a2c4d71-6b08-4f53-8e12-3c7a0d4f9b74
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-826: federate(datasource, table) strategy resolution."""

from __future__ import annotations

import pytest

from provisa.core.models import Source, SourceType
from provisa.federation.engine import (
    UnreachableSource,
    build_duckdb_engine,
    build_sqlalchemy_engine,
    build_trino_engine,
)
from provisa.federation.strategy import Strategy, federate, requires_residency


def _src(sid: str, type_: SourceType, **kw) -> Source:
    return Source(id=sid, type=type_, host="h", port=1, database="d", username="u", **kw)


# ---- strategy per (source, engine) capability -------------------------------


def test_live_db_via_attach_is_virtual():
    assert federate(_src("pg", SourceType.postgresql), build_trino_engine()) is Strategy.VIRTUAL
    assert federate(_src("pg", SourceType.postgresql), build_duckdb_engine()) is Strategy.VIRTUAL


def test_file_via_scanner_view_is_scan():
    assert (
        federate(_src("e", SourceType.csv, path="/e.csv"), build_duckdb_engine()) is Strategy.SCAN
    )


def test_warehouse_native_lands_is_materialized():
    # A self-only sqlalchemy engine lands every source into its own store.
    eng = build_sqlalchemy_engine("mysql://h/db")
    assert federate(_src("pg", SourceType.postgresql), eng) is Strategy.MATERIALIZED


def test_pgwire_connector_source_is_virtual_on_duckdb():  # REQ-1690
    """DuckDB attaches the Calcite pgwire server live through its postgres extension; an engine
    with no reach of its own still lands the replica."""
    splunk = _src("splunk", SourceType.splunk, password="tok")
    assert federate(splunk, build_duckdb_engine()) is Strategy.VIRTUAL
    assert federate(_src("sp", SourceType.sharepoint), build_duckdb_engine()) is Strategy.VIRTUAL
    assert federate(splunk, build_sqlalchemy_engine("mysql://h/db")) is Strategy.MATERIALIZED


def test_a_fetch_only_source_is_materialized():
    # sqlite has no live/scan representation on Trino (FETCH) → loaded into the store.
    assert federate(_src("lite", SourceType.sqlite), build_trino_engine()) is Strategy.MATERIALIZED


def test_an_openapi_source_is_attached_live_on_trino():
    # REQ-2267: a built-in code source asks for the code host attach of its sidecar.
    api = _src("api", SourceType.openapi, base_url="http://x")
    assert federate(api, build_trino_engine()) is Strategy.VIRTUAL
    assert federate(api, build_trino_engine(), replicated=True) is Strategy.MATERIALIZED


def test_nosql_source_is_virtual_on_trino():
    # Trino has a native mongodb connector (REQ-842), so mongodb is federated in place (VIRTUAL),
    # not materialized — the engine's connector set is its true reach.
    assert federate(_src("m", SourceType.mongodb), build_trino_engine()) is Strategy.VIRTUAL


def test_same_source_different_strategy_per_engine():
    # firebird ATTACHes live via DuckDB's community extension (REQ-1730), but Trino has no
    # firebird connector at all → falls to the materialize-only fallback instead.
    # (csv/parquet used to make this point too, until Trino gained its own single-file
    # connectors — TrinoCsvConnector/TrinoParquetConnector, REQ-1730 — and started SCANning
    # them live the same as DuckDB.)
    fb = _src("fb", SourceType.firebird, password="p")
    assert federate(fb, build_duckdb_engine()) is Strategy.VIRTUAL
    assert federate(fb, build_trino_engine()) is Strategy.MATERIALIZED


def test_a_replicated_read_overrides_attachable():
    # A live DB whose reads the operator's settings put on the replica → MATERIALIZED even
    # though attachable.
    strat = federate(_src("pg", SourceType.postgresql), build_trino_engine(), replicated=True)
    assert strat is Strategy.MATERIALIZED


def test_unreachable_when_neither_attach_scan_nor_materializable():
    # saphana: no Trino connector on the raw builder (only reached via complete_reach()'s
    # driver-registry fallback, not called here) and not materialize-only → genuinely unreachable.
    # (parquet used to make this point too, until Trino gained TrinoParquetConnector, REQ-1730,
    # and started SCANning it live — see test_same_source_different_strategy_per_engine.)
    with pytest.raises(UnreachableSource):
        federate(_src("o", SourceType.saphana), build_trino_engine())


def test_engine_federate_method_matches():
    eng = build_duckdb_engine()
    src = _src("pg", SourceType.postgresql)
    assert eng.federate(src) is federate(src, eng)


# ---- residency (REQ-825 stage-4b prep phase) --------------------------------


def test_only_materialized_requires_residency():
    assert requires_residency(Strategy.MATERIALIZED) is True
    assert requires_residency(Strategy.VIRTUAL) is False
    assert requires_residency(Strategy.SCAN) is False
