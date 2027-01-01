# Copyright (c) 2026 Kenneth Stott
# Canary: b342b63a-bdbd-4b58-9dc3-e4052b66fe40
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a statement with values, written by an engine's backend, is run by that engine's own
runtime and its driver with those values (REQ-913). The rows are landed by the runtime and read
back by two values, one of them used twice and written before the other, beside strings holding
each driver's own markers.

The URL-driven engines run on real PostgreSQL, YugabyteDB, Greenplum, MariaDB, TiDB, SQL Server and
Oracle (SingleStore: test_singlestore_bulk_load_e2e.py; Redshift: test_redshift_engine_statement_values.py;
CockroachDB, openGauss, Exasol, Db2 and SAP HANA: the Conformance (functions) legs). Fabric's and Synapse's runtime runs on SQL
Server, which takes the same T-SQL through the same ODBC driver: only its connection
step (the Azure sign-in) is replaced. Fabric and Synapse themselves are not reached here."""

# Requirements: REQ-913

from __future__ import annotations

import os
from typing import Any

import pytest
import pytest_asyncio

from provisa.federation.engine import build_engine
from tests.integration import engine_statement_values as values

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _url(scheme: str, at: str, port_env: str, rest: str) -> Any:
    return lambda: f"{scheme}://{at}@localhost:{os.environ[port_env]}/{rest}"


_ENGINES = {
    "sqlalchemy": (
        _url("postgresql+psycopg2", "provisa:provisa", "PG_PORT", "provisa"),
        [],
    ),
    "yugabytedb": (
        _url("postgresql+psycopg2", "yugabyte", "YUGABYTEDB_PORT", "yugabyte"),
        [pytest.mark.requires_yugabytedb],
    ),
    "greenplum": (
        _url("postgresql+psycopg2", "gpadmin", "GREENPLUM_PORT", "postgres"),
        [pytest.mark.requires_greenplum],
    ),
    "mariadb": (
        _url("mariadb+pymysql", "root:provisa", "MARIADB_PORT", "provisa"),
        [pytest.mark.requires_mariadb],
    ),
    "tidb": (
        _url("mysql+pymysql", "root", "TIDB_PORT", "test"),
        [pytest.mark.requires_tidb],
    ),
    "mssql": (
        _url(
            "mssql+pyodbc",
            "sa:Provisa_2026%21",
            "SQLSERVER_PORT",
            "master?driver=ODBC+Driver+18+for+SQL+Server&Encrypt=yes&TrustServerCertificate=yes",
        ),
        [pytest.mark.requires_sqlserver],
    ),
    "oracle": (
        _url("oracle+oracledb", "system:provisa", "ORACLE_PORT", "?service_name=FREEPDB1"),
        [pytest.mark.requires_oracle],
    ),
}


@pytest.mark.parametrize(
    "kind", [pytest.param(kind, marks=marks) for kind, (_, marks) in _ENGINES.items()]
)
async def test_a_url_engine_runs_a_statement_with_its_values(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROVISA_ENGINE_URL", _ENGINES[kind][0]())
    assert await values.answers(kind) == values.expected(kind)


@pytest_asyncio.fixture(params=["fabric", "synapse"])
async def warehouse(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    """The Fabric or Synapse backend and its runtime, signed in to a local SQL Server."""
    import pyodbc

    from provisa.executor.drivers.zoned import mssql_connection
    from provisa.federation.mssql_warehouse_runtime import MssqlWarehouseRuntime

    # The whole connection step is replaced: a local server has no Azure sign-in and no capacity.
    def _connect(_self: MssqlWarehouseRuntime) -> Any:
        return mssql_connection(
            pyodbc.connect(
                "DRIVER={ODBC Driver 18 for SQL Server};"
                f"SERVER=localhost,{os.environ['SQLSERVER_PORT']};DATABASE=master;"
                "UID=sa;PWD=Provisa_2026!;Encrypt=yes;TrustServerCertificate=yes"
            )
        )

    kind: str = request.param
    monkeypatch.setattr(MssqlWarehouseRuntime, "_connect", _connect)
    monkeypatch.setenv(f"{kind.upper()}_SQL_SERVER", "localhost")
    monkeypatch.setenv(f"{kind.upper()}_DATABASE", "master")
    backend = build_engine(kind).backend
    runtime = backend._new_runtime()
    try:
        await values.land(runtime)
        yield kind, backend, runtime
    finally:
        runtime.close()


@pytest.mark.requires_sqlserver
async def test_the_fabric_and_synapse_runtime_runs_a_statement_with_its_values(warehouse) -> None:
    kind, backend, runtime = warehouse

    def _ids(call: tuple[Any, ...], terminal: str) -> list[int]:
        if terminal == "rows":
            return [r[0] for r in runtime.run_sync(*call).rows]
        if terminal == "arrow":
            return runtime.run_arrow(*call).column(0).to_pylist()
        _schema, batches = runtime.run_arrow_stream(*call)
        return [i for batch in batches for i in batch.column(0).to_pylist()]

    got: dict[tuple[str, str], Any] = {}
    for name, statement in values.statements(kind).items():
        for terminal in ("rows", "arrow", "arrow-stream"):
            try:
                got[name, terminal] = _ids(values.bound(backend, statement), terminal)
            except Exception as exc:  # noqa: BLE001 -- compared below, never dropped
                got[name, terminal] = f"{type(exc).__name__}: {str(exc)[:200]}"
    assert got == values.expected(kind, ("rows", "arrow", "arrow-stream"))


_IDS = f'SELECT id FROM "{values.SCHEMA}"."{values.TABLE}" ORDER BY id'


@pytest.mark.requires_sqlserver
async def test_the_fabric_and_synapse_runtime_answers_a_statement_while_another_is_read(
    warehouse, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two requests read the engine at once: a statement answered while another's rows are still
    being read takes nothing from it. One ODBC connection serves one statement at a time
    ("Connection is busy with results for another command"), which failed a served query whenever
    another was in flight (integration run 52975288646)."""
    from provisa.federation import mssql_warehouse_runtime

    _kind, _backend, runtime = warehouse
    monkeypatch.setattr(mssql_warehouse_runtime, "_ARROW_CHUNK_ROWS", 2)
    _schema, batches = runtime.run_arrow_stream(_IDS)
    assert runtime.run_arrow(_IDS).column(0).to_pylist() == [1, 2, 3, 4, 5]
    assert [i for batch in batches for i in batch.column(0).to_pylist()] == [1, 2, 3, 4, 5]


@pytest.mark.requires_sqlserver
async def test_the_fabric_and_synapse_runtime_lands_a_table_while_another_is_read(
    warehouse, monkeypatch: pytest.MonkeyPatch
) -> None:
    from provisa.federation import mssql_warehouse_runtime

    _kind, _backend, runtime = warehouse
    monkeypatch.setattr(mssql_warehouse_runtime, "_ARROW_CHUNK_ROWS", 2)
    _schema, batches = runtime.run_arrow_stream(_IDS)
    await runtime.land_table(
        schema=values.SCHEMA,
        table="beside",
        columns=values.COLUMNS,
        rows=values.ROWS[:1],
        shape="replace",
    )
    assert [i for batch in batches for i in batch.column(0).to_pylist()] == [1, 2, 3, 4, 5]
    beside = runtime.run_arrow(f'SELECT id FROM "{values.SCHEMA}"."beside"')
    assert beside.column(0).to_pylist() == [1]


@pytest.mark.requires_sqlserver
async def test_what_the_fabric_and_synapse_cache_session_writes_is_read_by_a_statement(
    warehouse, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The API-result cache writes through ``isolated_sync`` and a statement reads what it wrote,
    each on a connection of its own, also while another statement is being read."""
    from provisa.federation import mssql_warehouse_runtime

    _kind, backend, runtime = warehouse
    monkeypatch.setattr(mssql_warehouse_runtime, "_ARROW_CHUNK_ROWS", 2)
    monkeypatch.setattr(backend, "_runtime_for", lambda _state: runtime)
    monkeypatch.setattr(backend, "mv_store_broker", lambda _state: None)
    _schema, batches = runtime.run_arrow_stream(_IDS)
    with backend.isolated_sync(None) as session:
        session.execute(f"DROP TABLE IF EXISTS [{values.SCHEMA}].[cached]")
        session.execute(f"CREATE TABLE [{values.SCHEMA}].[cached] (id INT)")
        session.execute(f"INSERT INTO [{values.SCHEMA}].[cached] VALUES (7)")
    cached = runtime.run_arrow(f"SELECT id FROM [{values.SCHEMA}].[cached]")
    assert cached.column(0).to_pylist() == [7]
    assert [i for batch in batches for i in batch.column(0).to_pylist()] == [1, 2, 3, 4, 5]
