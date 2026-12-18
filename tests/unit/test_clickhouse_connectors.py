# Copyright (c) 2026 Kenneth Stott
# Canary: 1a9c4e07-3b52-4d68-9f14-6c2b0e5a7d31
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-909: ClickHouse federation connectors — identity, capability, and the attach DDL /
engine-clause each source type produces. Pure logic; no live ClickHouse."""

from __future__ import annotations

import pytest

from tests.helpers import attaching
from provisa.core.models import Source, SourceType
from provisa.federation.clickhouse_connectors import (
    ClickHouseCsvConnector,
    ClickHouseMongoConnector,
    ClickHouseMysqlConnector,
    ClickHouseParquetConnector,
    ClickHousePostgresConnector,
    ClickHouseSqliteConnector,
)
from provisa.federation.connector_base import Mechanism
from provisa.federation.engine import build_clickhouse_engine
from provisa.federation.runtime import EngineCapability, EngineRuntime


def _src(sid: str, type_: SourceType, *, catalog: str | None = None, **kw):
    """The source as the engine attaches it, named after its catalog (the boot org's: its id)."""
    fields = {"host": "h", "port": 9000, "database": "db", "username": "u", "password": "p", **kw}
    return attaching(Source(id=sid, type=type_, **fields), catalog or sid)


# ---- identity ----------------------------------------------------------------


def test_all_clickhouse_connectors_read_in_place_on_the_clickhouse_engine():
    # Relational DATABASE-engine links ATTACH live; file/lake table engines SCAN in place. Both read
    # in place — nothing lands (REQ-951).
    for c in (
        ClickHousePostgresConnector(),
        ClickHouseMysqlConnector(),
        ClickHouseMongoConnector(),
    ):
        assert c.engine == "clickhouse"
        assert c.mechanism is Mechanism.ATTACH_RW
    for c in (ClickHouseCsvConnector(), ClickHouseParquetConnector()):
        assert c.engine == "clickhouse"
        assert c.mechanism is Mechanism.SCAN
        assert c.reads_in_place is True


# ---- relational DATABASE engine (auto-import) --------------------------------


def test_postgres_database_engine_ddl_and_local_schema():
    d = ClickHousePostgresConnector().details(
        _src("shop", SourceType.postgresql, host="pg", port=5432, database="inventory")
    )
    ddl = d["attach_ddl"][0]
    assert "ENGINE=PostgreSQL('pg:5432', 'inventory', 'u', 'p', 'public')" in ddl
    assert 'CREATE DATABASE IF NOT EXISTS "ch_shop"' in ddl
    assert d["local_schema"] == "ch_shop"
    # REQ-1266/1529: another org's database carries its catalog name — its org.
    other = ClickHousePostgresConnector().details(
        _src("shop", SourceType.postgresql, catalog="org_beta__shop", host="pg", port=5432)
    )
    assert other["local_schema"] == "ch_org_beta__shop"
    assert 'CREATE DATABASE IF NOT EXISTS "ch_org_beta__shop"' in other["attach_ddl"][0]


def test_postgres_remote_schema_override_rides_on_federation_hints():
    d = ClickHousePostgresConnector().details(
        _src("shop", SourceType.postgresql, federation_hints={"schema": "sales"})
    )
    assert "'sales')" in d["attach_ddl"][0]


def test_mysql_database_engine_ddl():
    d = ClickHouseMysqlConnector().details(
        _src("inv", SourceType.mysql, host="my", port=3306, database="stock")
    )
    ddl = d["attach_ddl"][0]
    assert "ENGINE=MySQL('my:3306', 'stock', 'u', 'p')" in ddl
    assert d["local_schema"] == "ch_inv"


def test_sqlite_database_engine_ddl_from_path():  # REQ-1178
    d = ClickHouseSqliteConnector().details(_src("app", SourceType.sqlite, path="/data/app.db"))
    assert d["attach_ddl"] == [
        "CREATE DATABASE IF NOT EXISTS \"ch_app\" ENGINE=SQLite('/data/app.db')"
    ]
    assert d["local_schema"] == "ch_app"
    assert ClickHouseSqliteConnector().mechanism is Mechanism.ATTACH_RW


def test_sqlite_without_path_fails_loud():  # REQ-1178
    with pytest.raises(ValueError, match="no path"):
        ClickHouseSqliteConnector().details(_src("app", SourceType.sqlite))


# ---- per-table TABLE engine (mongo needs columns; files infer) ---------------


def test_mongo_engine_clause_carries_table_placeholder_and_requires_columns():
    d = ClickHouseMongoConnector().details(
        _src("docs", SourceType.mongodb, host="mongo", port=27017, database="app")
    )
    assert d["requires_columns"] is True
    assert d["engine_clause"] == "MongoDB('mongo:27017', 'app', '{table}', 'u', 'p')"


def test_csv_local_path_uses_file_engine():
    d = ClickHouseCsvConnector().details(_src("c", SourceType.csv, path="/data/x.csv"))
    assert d == {
        "engine_clause": "File('CSVWithNames', '/data/x.csv')",
        "infer": True,
        "validate": True,  # external attach is probed at attach time (REQ-987 parity)
    }


def test_parquet_s3_path_uses_s3_engine_public_bucket():
    d = ClickHouseParquetConnector().details(
        _src("p", SourceType.parquet, path="s3://bucket/x.parquet")
    )
    assert d["engine_clause"] == "S3('s3://bucket/x.parquet', 'Parquet')"


def test_parquet_s3_private_bucket_binds_credentials_from_hints():
    d = ClickHouseParquetConnector().details(
        _src(
            "p",
            SourceType.parquet,
            path="s3://bucket/x.parquet",
            federation_hints={"aws_key": "AK", "aws_secret": "SK"},
        )
    )
    assert d["engine_clause"] == "S3('s3://bucket/x.parquet', 'AK', 'SK', 'Parquet')"


def test_parquet_http_path_uses_url_engine():
    d = ClickHouseParquetConnector().details(
        _src("p", SourceType.parquet, path="https://host/x.parquet")
    )
    assert d["engine_clause"] == "URL('https://host/x.parquet', 'Parquet')"


# ---- capability --------------------------------------------------------------


def test_capabilities_relational_writable_parquet_pushdown_csv_neither():
    assert ClickHousePostgresConnector().capability().write is True
    assert ClickHouseMysqlConnector().capability().write is True
    assert ClickHouseParquetConnector().capability().predicate_pushdown is True
    assert ClickHouseCsvConnector().capability().predicate_pushdown is False


# ---- engine wiring -----------------------------------------------------------


def test_engine_reaches_the_five_source_types_and_is_clickhouse_native():
    eng = build_clickhouse_engine()
    assert eng.name == "clickhouse"
    assert eng.native_store == "clickhouse"
    for t in ("postgresql", "mysql", "sqlite", "mongodb", "csv", "parquet"):
        assert eng.reachable(t)


def test_engine_advertises_rows_and_arrow_transports():
    from types import SimpleNamespace

    rt = EngineRuntime(build_clickhouse_engine(), SimpleNamespace(trino_conn=None))
    assert rt.supports(EngineCapability.ROWS)
    assert rt.supports(EngineCapability.ARROW)


# ---- backend selection (REQ-912) ---------------------------------------------


def test_from_url_selects_embedded_for_chdb_scheme():
    from provisa.federation.clickhouse_runtime import _EmbeddedBackend
    from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime as RT

    rt = RT.from_url("chdb://")
    assert isinstance(rt._backend, _EmbeddedBackend)
    rt.close()


def test_from_url_selects_server_for_clickhouse_scheme(monkeypatch):
    # Don't touch a real server: stub the connect client so construction stays offline.
    import clickhouse_connect

    class _Stub:
        server_settings: dict = {}

        def command(self, sql, parameters=None):
            return None

        def query(self, sql, parameters=None, **kw):
            raise AssertionError("not called")

        def close(self):
            return None

    monkeypatch.setattr(clickhouse_connect, "get_client", lambda **kw: _Stub())
    from provisa.federation.clickhouse_runtime import _ServerBackend
    from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime as RT

    rt = RT.from_url("clickhouse://user:pw@ch-host:8123/db")
    assert isinstance(rt._backend, _ServerBackend)
    rt.close()


def test_from_url_selects_native_for_clickhouse_native_scheme(monkeypatch):
    # Stub the native Client so construction never opens a TCP connection.
    import clickhouse_driver
    from clickhouse_driver.connection import Connection

    class _Stub:
        def __init__(self, **kw):
            self.kw = kw
            # The connection the real Client holds, unconnected, and those it rotates to.
            self.connection = Connection(kw["host"], kw["port"])
            self.connections: list[Connection] = []

        def execute(self, sql, params=None, **kw):
            return None

        def disconnect(self):
            return None

    monkeypatch.setattr(clickhouse_driver, "Client", _Stub)
    from provisa.federation.clickhouse_runtime import _NativeBackend
    from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime as RT

    rt = RT.from_url("clickhouse+native://user:pw@ch-host:9000/db")
    assert isinstance(rt._backend, _NativeBackend)
    assert rt._backend._client.kw["port"] == 9000
    rt.close()


def test_from_url_rejects_unknown_scheme():
    from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime as RT

    with pytest.raises(ValueError, match="clickhouse\\+native"):
        RT.from_url("postgresql://x")


if __name__ == "__main__":
    pytest.main([__file__, "-q"])


def test_the_server_client_names_no_session(monkeypatch):
    """A ClickHouse session admits one statement at a time, and clickhouse-connect gives a client
    one session for everything it sends unless told not to. The runtime's one client serves every
    request, so it names none (test_region_org_delete in suite run 37874425906: "Session ... is
    locked by a concurrent client")."""
    import clickhouse_connect

    from provisa.federation.clickhouse_runtime import _ServerBackend

    asked: list[dict] = []

    class _Client:
        server_settings: dict = {}

        def command(self, *_a, **_k):
            return None

        def close(self):
            return None

    def _get_client(**kwargs):
        asked.append(kwargs)
        return _Client()

    monkeypatch.setattr(clickhouse_connect, "get_client", _get_client)
    backend = _ServerBackend(host="ch", port=8123, username="default", password="")
    backend._kill("some-query")  # noqa: SLF001 -- the cancel's own short-lived client

    assert len(asked) == 2
    for kwargs in asked:
        assert kwargs["autogenerate_session_id"] is False
        assert "session_id" not in kwargs
