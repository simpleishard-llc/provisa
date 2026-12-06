# Copyright (c) 2026 Kenneth Stott
# Canary: 7023eacb-511f-49f4-a91b-f6ac52934794
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every native runtime declares the lock the API-result cache terminal holds on its
``connection`` (``connection_lock``), and ``NativeEngineBackend.isolated_sync`` takes it
unconditionally (REQ-1912, REQ-2236). A runtime that declares none is refused by name: the
session never runs unlocked by default."""

# Requirements: REQ-1912, REQ-2236

from __future__ import annotations

import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from provisa.federation.bigquery_runtime import BigQueryFederationRuntime
from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime
from provisa.federation.databricks_runtime import DatabricksFederationRuntime
from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
from provisa.federation.mssql_warehouse_runtime import MssqlWarehouseRuntime
from provisa.federation.native_backend import NativeEngineBackend
from provisa.federation.pg_runtime import PgFederationRuntime
from provisa.federation.snowflake_runtime import SnowflakeFederationRuntime
from provisa.federation.sqlalchemy_runtime import SqlAlchemyFederationRuntime

_RUNTIMES = [
    BigQueryFederationRuntime,
    ClickHouseFederationRuntime,
    DatabricksFederationRuntime,
    DuckDBFederationRuntime,
    MssqlWarehouseRuntime,
    PgFederationRuntime,
    SnowflakeFederationRuntime,
    SqlAlchemyFederationRuntime,
]


@pytest.mark.parametrize("cls", _RUNTIMES, ids=lambda c: c.__name__)
def test_every_native_runtime_declares_its_connection_lock(cls: type) -> None:
    assert isinstance(cls.__dict__.get("connection_lock"), property)


@pytest.mark.parametrize(
    "cls", [c for c in _RUNTIMES if c is not SqlAlchemyFederationRuntime], ids=lambda c: c.__name__
)
def test_a_runtime_that_shares_no_connection_declares_no_lock(cls: type) -> None:
    lock = cls.connection_lock.fget(object.__new__(cls))  # type: ignore[attr-defined]
    with lock:
        pass


def test_the_sqlalchemy_runtime_declares_the_lock_run_holds() -> None:
    rt = SqlAlchemyFederationRuntime.__new__(SqlAlchemyFederationRuntime)
    rt._con_lock = threading.Lock()  # type: ignore[attr-defined]
    assert rt.connection_lock is rt._con_lock  # type: ignore[attr-defined]


def _backend(runtime: object) -> NativeEngineBackend:
    backend = NativeEngineBackend.__new__(NativeEngineBackend)
    backend.engine = SimpleNamespace(native_store="duckdb", name="duckdb")  # type: ignore[assignment]
    backend._runtime_for = lambda _state: runtime  # type: ignore[method-assign]
    backend.mv_store_broker = lambda _state: None  # type: ignore[method-assign]
    return backend


class _Runtime:
    def __init__(self) -> None:
        self.connection = MagicMock(name="dbapi_connection")

    def ensure_materialize_attached(self) -> str:
        return "mat_store"


class _LockedRuntime(_Runtime):
    def __init__(self) -> None:
        super().__init__()
        self.connection_lock = threading.Lock()


def test_isolated_sync_holds_the_declared_lock_for_the_block() -> None:
    rt = _LockedRuntime()
    with _backend(rt).isolated_sync(None):
        assert rt.connection_lock.locked()
    assert not rt.connection_lock.locked()


def test_isolated_sync_refuses_a_runtime_that_declares_no_lock() -> None:
    with pytest.raises(AttributeError, match="connection_lock"):
        with _backend(_Runtime()).isolated_sync(None):
            pytest.fail("the session ran with no lock")
