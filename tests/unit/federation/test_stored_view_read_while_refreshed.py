# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 8f59a822-e419-4ff2-81cc-772caffd8b64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A materialized view is read from its stored rows while it is refreshed (REQ-1922): on the
PostgreSQL engine a reader is given the rows before the refresh or those after it, never none."""

# Requirements: REQ-1922, REQ-135

from __future__ import annotations

from types import SimpleNamespace

import psycopg
import pytest

from tests.helpers import build_through_a_stand_in_pipeline, hold_registered_tables

from provisa.federation.engine import build_pg_engine
from provisa.federation.pg_runtime import PgFederationRuntime
from provisa.federation.replica_address import ReplicaRoutes
from provisa.federation.runtime import EngineRuntime
from provisa.mv.models import MVDefinition
from provisa.mv.refresh import refresh_mv
from provisa.mv.registry import MVRegistry

_SCHEMA = "mv_read_while_refreshed"


@pytest.fixture
def engine(embedded_postgres, monkeypatch):
    build_through_a_stand_in_pipeline(monkeypatch)
    hold_registered_tables(monkeypatch, "src", schema=_SCHEMA)
    monkeypatch.setenv("PROVISA_ENGINE_URL", embedded_postgres.dsn())
    monkeypatch.setenv("PROVISA_MATERIALIZE_URL", embedded_postgres.dsn())
    runtime = PgFederationRuntime(engine_dsn=embedded_postgres.dsn())
    built = build_pg_engine()
    monkeypatch.setattr(built.backend, "_runtime", runtime)
    state = SimpleNamespace(
        source_types={},
        source_catalogs={},
        tables=[],
        replica_routes=ReplicaRoutes(),
        view_sql_map={},
        schema_build_cache={"tables": []},
    )
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA {_SCHEMA}")
        conn.execute(f"CREATE TABLE {_SCHEMA}.src AS SELECT 1 AS id, 'a' AS name")
        yield EngineRuntime(built, state), conn
        runtime.close()
        conn.execute(f"DROP SCHEMA {_SCHEMA} CASCADE")


def _view() -> MVDefinition:
    return MVDefinition(
        id="v",
        source_tables=[],
        target_catalog="postgresql",
        target_schema=_SCHEMA,
        target_table="v",
        target_catalog_qualified=False,
        sql=f"SELECT id, name FROM {_SCHEMA}.src",
    )


def _tables(conn) -> set[str]:
    listed = "SELECT table_name FROM information_schema.tables WHERE table_schema = %s"
    return {name for (name,) in conn.execute(listed, [_SCHEMA])}


@pytest.mark.parametrize("of_files", [False, True], ids=["of tables", "of files"])
async def test_a_reader_is_given_the_rows_before_a_refresh_or_those_after(
    engine, monkeypatch, of_files
):
    """A view of files has its rows staged as they are read, before they are replaced (REQ-788)."""
    runtime, conn = engine
    monkeypatch.setattr(runtime, "reads_files", lambda _tree, _authorization: of_files)
    mv, registry = _view(), MVRegistry()
    registry.register(mv)
    await refresh_mv(runtime, mv, registry)
    assert mv.last_error is None
    conn.execute(f"UPDATE {_SCHEMA}.src SET name = 'b'")

    given, staged = [], set()
    run = runtime.execute_engine

    async def _then_read(*args, **kwargs):
        result = await run(*args, **kwargs)
        given.append(conn.execute(f"SELECT id, name FROM {_SCHEMA}.v").fetchall())
        staged.update(_tables(conn) - {"src", "v"})
        return result

    monkeypatch.setattr(runtime, "execute_engine", _then_read)
    await refresh_mv(runtime, mv, registry)
    assert mv.last_error is None
    assert given[0] == [(1, "a")] and given[-1] == [(1, "b")]
    assert all(rows in ([(1, "a")], [(1, "b")]) for rows in given), given
    assert len(staged) == 1  # the rows are staged once
    assert _tables(conn) == {"src", "v"}


async def test_a_refresh_that_cannot_read_its_rows_leaves_those_stored(engine):
    runtime, conn = engine
    mv, registry = _view(), MVRegistry()
    mv.sql = f"SELECT 1 / id AS v FROM {_SCHEMA}.src"
    registry.register(mv)
    await refresh_mv(runtime, mv, registry)
    assert mv.last_error is None
    conn.execute(f"UPDATE {_SCHEMA}.src SET id = 0")
    await refresh_mv(runtime, mv, registry)
    assert mv.last_error is not None and "division by zero" in mv.last_error
    assert conn.execute(f"SELECT v FROM {_SCHEMA}.v").fetchall() == [(1,)]
    assert _tables(conn) == {"src", "v"}
