# Copyright (c) 2026 Kenneth Stott
# Canary: ebac8545-b653-4363-83bf-6d7fdc8774b1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2488: YugabyteDB and Greenplum are read live through the PostgreSQL connectors -- DuckDB's
PostgreSQL scanner and postgres_fdw -- on both engines, not landed as a replica (REQ-950, REQ-951).
CockroachDB is not part of it. Proven against the real databases in
tests/integration/test_pg_forks_live_e2e.py."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.core.models import Source, SourceType
from provisa.federation.connector_base import Mechanism
from provisa.federation.connector_duckdb import DuckDBPostgresConnector, PostgresFdwConnector
from provisa.federation.engine import build_duckdb_engine, build_pg_engine, live_source_types
from provisa.federation.strategy import Strategy, federate

_FORKS = ["yugabytedb", "greenplum"]


def _src(stype: str) -> Source:
    return Source(
        id=f"s-{stype}",
        type=SourceType(stype),
        host="h",
        port=5433,
        database="db",
        username="u",
        password="p",
    )


@pytest.mark.parametrize("stype", _FORKS)
@pytest.mark.parametrize("build", [build_duckdb_engine, build_pg_engine])
def test_a_fork_is_federated_in_place_on_both_engines(build, stype):
    engine = build()
    connector = engine.connectors[stype]
    assert connector.mechanism is Mechanism.ATTACH_RW
    assert connector.reads_in_place
    assert federate(_src(stype), engine) is Strategy.VIRTUAL


@pytest.mark.parametrize("engine_key", ["duckdb", "pg"])
def test_the_source_types_list_tags_both_forks_live_and_not_cockroachdb(engine_key):
    live = set(live_source_types(engine_key))
    assert {"yugabytedb", "greenplum"} <= live
    assert "cockroachdb" not in live


@pytest.mark.parametrize("stype", _FORKS)
def test_the_duckdb_scanner_attaches_a_fork_as_it_attaches_postgresql(stype):
    fork = DuckDBPostgresConnector(stype).details(_src(stype))
    base = DuckDBPostgresConnector().details(_src(stype))
    assert fork == base
    assert "TYPE postgres" in fork["attach"] or "TYPE 'postgres'" in fork["attach"]


@pytest.mark.parametrize("stype", _FORKS)
def test_postgres_fdw_attaches_a_fork_as_it_attaches_postgresql(stype):
    # The attach view of a source, as pg_backend hands it over: it carries the catalog.
    src = SimpleNamespace(**vars(_src(stype)), catalog=f"s-{stype}")
    fork = PostgresFdwConnector(stype).details(src)
    assert fork == PostgresFdwConnector().details(src)
    assert any("postgres_fdw" in ddl for ddl in fork["attach_ddl"])


@pytest.mark.parametrize("stype", _FORKS)
@pytest.mark.parametrize("make", [DuckDBPostgresConnector, PostgresFdwConnector])
def test_a_fork_turns_off_what_it_does_not_support(make, stype):
    """Both connectors update and delete a remote row by its ctid: YugabyteDB has no ctid, and a
    Greenplum ctid names a row only within one segment. So neither writes a fork upstream (its
    writes take its native driver, as PostgreSQL's do); and neither is a proven store or a
    measured key-range read."""
    connector = make(stype)
    cap = connector.capability()
    assert cap.write is False
    assert cap.key_range is False
    assert connector.materialized_store is False
    assert cap.predicate_pushdown is True


@pytest.mark.parametrize("make", [DuckDBPostgresConnector, PostgresFdwConnector])
def test_each_fork_has_its_own_key_and_postgresql_keeps_its_own(make):
    keys = {make(t).key or make(t).source_type for t in ["postgresql", *_FORKS]}
    assert len(keys) == 3
    assert make().source_type == "postgresql"
    assert make().capability().write is True
    assert make().materialized_store is True


@pytest.mark.parametrize("make", [DuckDBPostgresConnector, PostgresFdwConnector])
def test_cockroachdb_is_refused_by_name(make):
    with pytest.raises(ValueError, match="cockroachdb"):
        make("cockroachdb")


@pytest.mark.parametrize("stype", _FORKS)
def test_a_fork_cap_below_the_worker_count_is_refused_at_save_on_duckdb(stype, monkeypatch):
    """REQ-1909: the scanner divides a fork's live-read cap over the workers' pools as it does
    PostgreSQL's, so a cap below the worker count is refused when the source is saved, not at its
    next attach."""
    from provisa.api.admin.schema_mutation import _validate_source_load_management
    from provisa.api.admin.types import SourceInput

    monkeypatch.setattr("provisa.core.boot_lock.expected_workers", lambda: 4)
    monkeypatch.setattr("provisa.api.admin.schema_mutation._engine_name", lambda: "duckdb")
    result = _validate_source_load_management(
        SourceInput(id=f"s-{stype}", type=stype, max_live_concurrency=3)
    )
    assert result is not None and result.success is False
    assert result.code == "schema.max_live_concurrency_below_workers"
