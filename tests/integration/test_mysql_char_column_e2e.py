# Copyright (c) 2026 Kenneth Stott
# Canary: a71c5d28-0e4f-4b93-8d6a-52f9c3e1b70d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A MySQL CHAR(n) column is read back whole (REQ-1961): a table of a real MySQL, registered
through the admin API with the types its source states, is read over HTTP and pgwire, which
describes each column as character(n). The table has a sized decimal: pgwire describes a result by
its registered types where one of them needs it, and a CHAR registered with no length was then
character(1), its value cut to one character."""

# Requirements: REQ-1961

from __future__ import annotations

import os
from collections.abc import Iterator
from decimal import Decimal

import httpx
import psycopg
import pytest
import sqlalchemy as sa
import yaml

from tests.integration.isolated_server import IsolatedServer

pytestmark = [pytest.mark.integration, pytest.mark.requires_mysql]

_ROLE = "org_admin"
_TABLE = "char_orders"
_UUID = "0f8fad5b-d9cb-469f-a165-70867728950e"
_SQL = f"SELECT id, currency, price FROM shop.{_TABLE}"
_CONFIG = {
    "federation_engine": "duckdb",
    "auth": {
        "provider": "none",
        "assignments_source": "provisa",
        "default_assignments": [{"domain_id": "*", "role_id": _ROLE}],
    },
    "naming": {"domain_prefix": False, "rules": []},
    "cache": {"enabled": False},
    "domains": [{"id": "shop", "description": "Shop"}],
    "roles": [],
    "sources": [],
    "tables": [],
}


def _admin(srv: IsolatedServer, mutation: str) -> None:
    response = httpx.post(
        f"{srv.base_url}/admin/graphql",
        json={"query": "mutation { " + mutation + " { success message } }"},
        headers={"X-Provisa-Role": _ROLE},
        timeout=srv.request_timeout + 10,
    )
    assert response.status_code == 200, response.text
    assert "errors" not in response.json(), response.text
    (result,) = response.json()["data"].values()
    assert result["success"], result["message"]


@pytest.fixture
def server(tmp_path) -> Iterator[IsolatedServer]:
    port = int(os.environ["MYSQL_PORT"])
    source = sa.create_engine(
        f"mysql+pymysql://root:provisa@127.0.0.1:{port}/provisa", isolation_level="AUTOCOMMIT"
    )
    with source.connect() as conn:
        conn.execute(sa.text(f"DROP TABLE IF EXISTS {_TABLE}"))
        conn.execute(
            sa.text(
                f"CREATE TABLE {_TABLE} "
                "(id CHAR(36) PRIMARY KEY, currency CHAR(3), price DECIMAL(10,2))"
            )
        )
        conn.execute(sa.text(f"INSERT INTO {_TABLE} VALUES ('{_UUID}', 'USD', 12.50)"))
    source.dispose()
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(_CONFIG))
    srv = IsolatedServer(
        "mysql_char_column",
        engine="duckdb",
        config=str(path),
        control_plane="own",
        materialize_store_url=f"duckdb:///{tmp_path / 'store.duckdb'}",
        enable_pgwire=True,
    )
    try:
        srv.start()
        _admin(
            srv,
            'createSource(input: {id: "src", type: "mysql", host: "127.0.0.1", '
            f'port: {port}, database: "provisa", username: "root", password: "provisa"}})',
        )
        # REQ-1907: DuckDB reads a MySQL table from its replica, which needs a TTL.
        _admin(srv, 'updateSourceCache(sourceId: "src", cacheEnabled: true, cacheTtl: 3600)')
        # No dataType: each column is typed from what the source states.
        _admin(
            srv,
            'registerTable(input: {sourceId: "src", domainId: "shop", schemaName: "provisa", '
            f'tableName: "{_TABLE}", columns: ['
            f'{{name: "id", visibleTo: ["{_ROLE}"], isPrimaryKey: true}}, '
            f'{{name: "currency", visibleTo: ["{_ROLE}"]}}, '
            f'{{name: "price", visibleTo: ["{_ROLE}"]}}]}})',
        )
        yield srv
    finally:
        srv.stop_process()


def test_a_char_column_is_read_back_whole(server: IsolatedServer) -> None:
    over_http = httpx.post(
        f"{server.base_url}/data/sql",
        json={"sql": _SQL},
        headers={"X-Provisa-Role": _ROLE},
        timeout=server.request_timeout + 30,
    )
    assert over_http.status_code == 200, over_http.text
    with psycopg.connect(
        host="127.0.0.1",
        port=server.pgwire_port,
        dbname="provisa",
        user=_ROLE,
        password="provisa",
    ) as conn:
        cursor = conn.execute(_SQL)
        described = [(c.name, c.type_code) for c in cursor.description or []]
        modifiers = [cursor.pgresult.fmod(i) for i in range(2)] if cursor.pgresult else []
        over_pgwire = cursor.fetchall()
    (http_row,) = over_http.json()["data"]["sql"]
    assert (http_row["id"], http_row["currency"]) == (_UUID, "USD")
    assert over_pgwire == [(_UUID, "USD", Decimal("12.50"))]
    # Registered with its length: character(36) and character(3).
    assert described[:2] == [("id", 1042), ("currency", 1042)]
    assert modifiers == [40, 7]
