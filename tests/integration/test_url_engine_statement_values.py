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
Oracle (SingleStore: test_singlestore_bulk_load_e2e.py). Fabric's and Synapse's runtime runs on SQL
Server, which takes the same T-SQL through the same ODBC driver: only its Azure sign-in is
replaced. Fabric and Synapse themselves are not reached here."""

# Requirements: REQ-913

from __future__ import annotations

import os
from typing import Any

import pytest
import pytest_asyncio

from provisa.federation.engine import build_engine
from provisa.federation.native_backend import runtime_args

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_SCHEMA, _TABLE = "provisa_values", "items"
_COLUMNS = [("id", "integer"), ("name", "text")]
_ROWS = [
    {"id": 1, "name": "owl"},
    {"id": 2, "name": "owl"},
    {"id": 3, "name": "newt"},
    {"id": 4, "name": "$2 ? %s :1 %(p1)s @1"},
    {"id": 5, "name": "cat"},
]
_FROM = f'FROM "{_SCHEMA}"."{_TABLE}"'
#: (the statement, its values, the ids it reads)
_STATEMENTS = {
    "two-values": (
        f'SELECT "id" {_FROM} WHERE "name" = $2 AND "id" > $1 AND "name" <> \'$2 ? %s :1\' '
        f'AND "name" LIKE \'%w%\' AND "name" = $2 ORDER BY "id"',
        [1, "owl"],
        [2],
    ),
    "markers-in-a-value-and-a-string": (
        f'SELECT "id" {_FROM} WHERE "name" = $1 AND "name" = \'$2 ? %s :1 %(p1)s @1\'',
        ["$2 ? %s :1 %(p1)s @1"],
        [4],
    ),
    "no-values": (f'SELECT "id" {_FROM} WHERE "name" LIKE \'%w%\' ORDER BY "id"', [], [1, 2, 3]),
}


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


def _bound(backend: Any, name: str) -> tuple[Any, ...]:
    """What the engine's runtime is given for the statement: as NativeEngineBackend runs it."""
    sql, values, _ids = _STATEMENTS[name]
    return runtime_args(
        backend.bound_physical(backend.lower_physical(sql, generated=False), values)
    )


async def _land(runtime: Any) -> None:
    await runtime.land_table(
        schema=_SCHEMA, table=_TABLE, columns=_COLUMNS, rows=_ROWS, shape="replace"
    )


@pytest.mark.parametrize(
    "kind", [pytest.param(kind, marks=marks) for kind, (_, marks) in _ENGINES.items()]
)
async def test_a_url_engine_runs_a_statement_with_its_values(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROVISA_ENGINE_URL", _ENGINES[kind][0]())
    backend = build_engine(kind).backend
    runtime = backend._new_runtime()
    got: dict[tuple[str, str], Any] = {}
    try:
        await _land(runtime)
        for name in _STATEMENTS:
            # Each failure is kept beside the others: one run says what every terminal does.
            for terminal in ("run", "run_sync"):
                try:
                    call = _bound(backend, name)
                    result = (
                        await runtime.run(*call) if terminal == "run" else runtime.run_sync(*call)
                    )
                    got[name, terminal] = [int(r[0]) for r in result.rows]
                except Exception as exc:  # noqa: BLE001 -- compared below, never dropped
                    got[name, terminal] = f"{type(exc).__name__}: {str(exc)[:200]}"
    finally:
        runtime.close()
    assert got == {
        (name, terminal): ids
        for name, (_, _, ids) in _STATEMENTS.items()
        for terminal in ("run", "run_sync")
    }


@pytest_asyncio.fixture(params=["fabric", "synapse"])
async def warehouse(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    """The Fabric or Synapse backend and its runtime, signed in to a local SQL Server."""
    import pyodbc

    from provisa.executor.drivers.zoned import mssql_connection
    from provisa.federation.mssql_warehouse_runtime import MssqlWarehouseRuntime

    def _open(_self: MssqlWarehouseRuntime) -> Any:
        return mssql_connection(
            pyodbc.connect(
                "DRIVER={ODBC Driver 18 for SQL Server};"
                f"SERVER=localhost,{os.environ['SQLSERVER_PORT']};DATABASE=master;"
                "UID=sa;PWD=Provisa_2026!;Encrypt=yes;TrustServerCertificate=yes"
            )
        )

    kind = request.param
    monkeypatch.setattr(MssqlWarehouseRuntime, "_open", _open)
    monkeypatch.setenv(f"{kind.upper()}_SQL_SERVER", "localhost")
    monkeypatch.setenv(f"{kind.upper()}_DATABASE", "master")
    # No capacity is named: there is none to resume for a local server.
    monkeypatch.setattr("provisa.federation.fabric_capacity.capacity_configured", lambda: False)
    backend = build_engine(kind).backend
    runtime = backend._new_runtime()
    try:
        await _land(runtime)
        yield backend, runtime
    finally:
        runtime.close()


@pytest.mark.requires_sqlserver
async def test_the_fabric_and_synapse_runtime_runs_a_statement_with_its_values(warehouse) -> None:
    backend, runtime = warehouse

    def _ids(call: tuple[Any, ...], terminal: str) -> list[int]:
        if terminal == "rows":
            return [r[0] for r in runtime.run_sync(*call).rows]
        if terminal == "arrow":
            return runtime.run_arrow(*call).column(0).to_pylist()
        _schema, batches = runtime.run_arrow_stream(*call)
        return [i for batch in batches for i in batch.column(0).to_pylist()]

    got: dict[tuple[str, str], Any] = {}
    for name in _STATEMENTS:
        for terminal in ("rows", "arrow", "arrow-stream"):
            try:
                got[name, terminal] = _ids(_bound(backend, name), terminal)
            except Exception as exc:  # noqa: BLE001 -- compared below, never dropped
                got[name, terminal] = f"{type(exc).__name__}: {str(exc)[:200]}"
    assert got == {
        (name, terminal): ids
        for name, (_, _, ids) in _STATEMENTS.items()
        for terminal in ("rows", "arrow", "arrow-stream")
    }
