# Copyright (c) 2026 Kenneth Stott
# Canary: 8f2c6a15-3e9b-4d70-b1a4-5c7d0e2f9a63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a source created through the admin API can be replicated and read.

A source created through the admin API keeps its password as its operator entered it: a value,
or a reference they typed. Building its replica resolves that field, under the org the source
belongs to, at the point the build runs — the build is not always reached through a path that
already bound the org's vault, which a ``${secret:...}`` reference needs. (The read once
answered 500: "Cannot resolve ${secret:…}: no organization is bound to this context".)

A real server per engine (pg and DuckDB) over the test's own source Postgres: the source and its
table are created through ``/admin/graphql``, read live, set to replicate through the admin API,
and read again — from the replica.
"""

# Requirements: REQ-1695, REQ-826

from __future__ import annotations

import tempfile
from pathlib import Path

import httpx
import pytest
import yaml


from tests.integration.test_pg_engine_landing_never_writes_source_e2e import (
    _ROLE,
    _ROWS,
    _SourceAndEngine,
)

from tests import source_login

pytestmark = [pytest.mark.integration]

pytest.importorskip("duckdb")

_ID_AMOUNT = [{"id": i, "amount": amount} for i, amount, _note in _ROWS]


def _config(engine: str) -> dict:
    return {
        "federation_engine": engine,
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ROLE}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "shop", "description": "Shop"}],
        # org_admin is the reserved administrative role (REQ-1349): every org has it and a
        # config file may not declare it.
        "roles": [],
        "sources": [],
        "tables": [],
    }


@pytest.fixture
def databases():
    pg = _SourceAndEngine()
    pg.start()
    try:
        yield pg
    finally:
        pg.stop()


def _server(pg: _SourceAndEngine, engine: str, workdir: str):
    from tests.integration.isolated_server import IsolatedServer

    path = Path(workdir) / "config.yaml"
    path.write_text(yaml.safe_dump(_config(engine)))
    if engine == "pg":
        control_plane = pg.url(pg.engine_port, "provisa", "+psycopg")
        return IsolatedServer(
            "api_source_replication_pg",
            engine="pg",
            config=str(path),
            control_plane="postgres",
            env={
                "PLATFORM_DATABASE_URL": control_plane,
                "TENANT_DATABASE_URL": control_plane,
                "PROVISA_MATERIALIZE_URL": pg.url(pg.engine_port, "provisa"),
                "PROVISA_REDIS_EMBEDDED": "1",
            },
        )
    return IsolatedServer(
        "api_source_replication_duckdb",
        engine="duckdb",
        config=str(path),
        control_plane="own",
        materialize_store_url=f"duckdb:///{Path(workdir) / 'materialize.duckdb'}",
    )


def _admin(srv, mutation: str) -> dict:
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
    return result


def _read(srv) -> httpx.Response:
    return httpx.post(
        f"{srv.base_url}/data/graphql",
        json={"query": "{ orders { id amount } }"},
        headers={"X-Provisa-Role": _ROLE},
        timeout=srv.request_timeout + 10,
    )


#: What the password field holds, and the organisation secret (if any) its operator created
#: for it beforehand: the value itself; a reference to a secret the operator named; and a
#: reference in the form a save left before credentials were kept as typed, its secret still in
#: the vault. To the resolver the last two are the same thing: a reference in a field.
_PASSWORD_FIELDS = [
    pytest.param(source_login.password(), None, id="a-value"),
    pytest.param("${secret:my_shop_password}", "my_shop_password", id="the-operators-own-secret"),
    pytest.param("${secret:source_src_password}", "source_src_password", id="saved-the-former-way"),
]


def _create_secret(srv, name: str, value: str) -> None:
    """The operator's own act, on the one route where a secret is created."""
    response = httpx.put(
        f"{srv.base_url}/admin/orgs/{srv.org_id}/secrets/{name}",
        json={"value": value},
        headers={"X-Provisa-Role": _ROLE},
        timeout=srv.request_timeout + 10,
    )
    assert response.status_code == 200, response.text


def _secret_names(srv) -> list[str]:
    response = httpx.get(
        f"{srv.base_url}/admin/orgs/{srv.org_id}/secrets",
        headers={"X-Provisa-Role": _ROLE},
        timeout=srv.request_timeout + 10,
    )
    assert response.status_code == 200, response.text
    return sorted(secret["name"] for secret in response.json()["secrets"])


@pytest.mark.parametrize("engine", ["pg", "duckdb"])
@pytest.mark.parametrize(("typed", "secret"), _PASSWORD_FIELDS)
def test_a_source_created_through_the_admin_api_is_replicated_and_read(
    databases, engine, typed, secret
):
    pg = databases
    with tempfile.TemporaryDirectory() as workdir:
        srv = _server(pg, engine, workdir)
        try:
            srv.start()
            if secret is not None:
                _create_secret(srv, secret, source_login.password())
            _admin(
                srv,
                'createSource(input: {id: "src", type: "postgresql", host: "127.0.0.1", '
                f'port: {pg.source_port}, database: "shop", username: "{source_login.USER}", '
                f'password: "{typed}"}})',
            )
            # Saving the source put nothing in the vault and took nothing out of it.
            assert _secret_names(srv) == ([] if secret is None else [secret])
            _admin(
                srv,
                'registerTable(input: {sourceId: "src", domainId: "shop", schemaName: "public", '
                'tableName: "orders", columns: ['
                '{name: "id", visibleTo: ["org_admin"], dataType: "integer", isPrimaryKey: true}, '
                '{name: "amount", visibleTo: ["org_admin"], dataType: "double"}]})',
            )
            # REQ-1921: registered through the admin, it starts as draft; released, it is read.
            live = _read(srv)
            assert live.status_code == 200, live.text
            assert sorted(live.json()["data"]["orders"], key=lambda r: r["id"]) == _ID_AMOUNT

            # REQ-1907: a replicated table on the ttl change signal needs its landing TTL.
            _admin(srv, 'updateSourceCache(sourceId: "src", cacheEnabled: true, cacheTtl: 3600)')
            _admin(srv, 'updateSourceReplicate(sourceId: "src", replicate: 0)')
            replicated = _read(srv)
            assert replicated.status_code == 200, replicated.text
            assert (
                sorted(replicated.json()["data"]["orders"], key=lambda r: r["id"]) == _ID_AMOUNT
            ), srv.dump_stderr_debug()[-6000:]

            # The read is the replica's: a later change in the source is not seen.
            pg.update_source("UPDATE orders SET amount = 999 WHERE id = 1")
            again = _read(srv)
            assert again.status_code == 200, again.text
            assert sorted(again.json()["data"]["orders"], key=lambda r: r["id"]) == _ID_AMOUNT, (
                srv.dump_stderr_debug()[-6000:]
            )
            # The replica was built by the runner, which no request's vault binding reaches:
            # the field was resolved in the source's own organisation, and the vault is as the
            # operator left it.
            assert _secret_names(srv) == ([] if secret is None else [secret])
        finally:
            srv.stop_process()
