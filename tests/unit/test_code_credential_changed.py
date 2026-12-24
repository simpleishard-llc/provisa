# Copyright (c) 2026 Kenneth Stott
# Canary: 4b1f7c92-6e0d-4a58-9c37-d2a85e6f1b04
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2267, REQ-1914: an OpenAPI source whose credential is changed to another account's answers
with that account's rows, on every server, within the TTL of what the account before read.

The credential is a reference the source's mapping declares, never part of its code: the code, and
so its content hash, is the same for both accounts. Each read here is a real one: the source's
sidecar over PostgreSQL, its code in its worker, an API that answers each bearer token with its own
rows, and the fetch cache between them."""

# Requirements: REQ-2267, REQ-1914

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import psycopg
import pytest

# Imported before `planes` patches the current org: the app keeps the function it imports.
from provisa.api import app
from provisa.cache.store import RedisCacheStore
from provisa.codesource import pgwire_sidecar, services, source as code_source
from provisa.codesource.worker import pool
from provisa.federation import pgwire_replica
from tests.unit.test_builtin_code_each_server import _ORG, _SOURCE, _Plane, _Server, planes  # noqa: F401
from tests.unit.test_code_pgwire_sidecar import BOUNDS

pytestmark = pytest.mark.unit

_ROWS = {"Bearer token-a": [{"id": 1}], "Bearer token-b": [{"id": 2}]}


@pytest.fixture
def accounts(tmp_path, monkeypatch):
    """The API: the rows of the account whose token is sent, and who each call was made as."""
    calls: list[str] = []

    class _Api(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002 -- quiet; the base's own signature
            return

        def do_GET(self):  # noqa: N802 -- the handler's own name
            who = self.headers["Authorization"]
            calls.append(who)
            data = json.dumps(_ROWS[who]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    row = {"type": "object", "properties": {"id": {"type": "integer"}}}
    answer = {"application/json": {"schema": {"type": "array", "items": row}}}
    spec = tmp_path / "orders.json"
    spec.write_text(
        json.dumps(
            {
                "openapi": "3.0.0",
                "info": {"title": "Orders", "version": "1"},
                "servers": [{"url": f"http://127.0.0.1:{server.server_address[1]}"}],
                "paths": {
                    "/orders": {
                        "get": {
                            "operationId": "listOrders",
                            "responses": {"200": {"description": "ok", "content": answer}},
                        }
                    }
                },
            }
        )
    )
    monkeypatch.setenv("ACCOUNT_A", "token-a")
    monkeypatch.setenv("ACCOUNT_B", "token-b")
    yield SimpleNamespace(spec=str(spec), calls=calls)
    server.shutdown()
    server.server_close()


@pytest.fixture
def plane(planes, accounts, monkeypatch):  # noqa: F811 -- the imported fixture
    from provisa.core.redis_factory import make_redis

    make_redis(None, decode_responses=False).client().flushall()
    monkeypatch.setattr(
        app,
        "state",
        SimpleNamespace(
            source_cache={_SOURCE: {"cache_ttl": 300}},
            tables=[{"id": 1, "source_id": _SOURCE, "table_name": "list_orders", "cache_ttl": 300}],
            response_cache_store=RedisCacheStore(None),  # the one store the servers share
            model_stamp=1,
            multitenancy=False,
        ),
    )
    monkeypatch.setattr(services, "_resolve", _from_the_environment)
    monkeypatch.setattr(services, "_audit", _not_audited)
    monkeypatch.setattr(pgwire_sidecar, "_bounds", lambda: BOUNDS)
    monkeypatch.setattr(pgwire_replica, "_ENDPOINT_ALLOCATOR", pgwire_replica.PortAllocator())
    yield _called_with(planes("openapi", accounts.spec), "ACCOUNT_A")
    pgwire_sidecar.stop_all_sidecars()
    pool.stop_source(_SOURCE)


async def _from_the_environment(_grant, _name: str, reference: str) -> str:
    """A declared secret's value, with no control plane holding a vault to open for it."""
    return os.environ[reference.removeprefix("${env:").removesuffix("}")]


async def _not_audited(_grant, _name: str, _outcome: str) -> None:
    """No control plane holds the org's trail here."""


def _called_with(plane: _Plane, variable: str) -> _Plane:
    plane.declared = {"auth": {"type": "bearer", "token": f"${{env:{variable}}}"}}
    return plane


def _read(server: _Server) -> list[tuple]:
    """The source's rows as an engine's attach on ``server`` reads them now."""
    prepared = server.connector.dev_source(_SOURCE).prepared
    at = pgwire_sidecar.ensure_sidecar(prepared, "openapi")
    dsn = f"host={at.host} port={at.port} dbname=code user=provisa sslmode=disable"
    with psycopg.connect(dsn, autocommit=True, options="-c provisa.schemas=s") as conn:
        found = conn.execute(
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_name ILIKE '%orders%'"
        ).fetchall()
        assert len(found) == 1, found
        return conn.execute(f'SELECT id FROM "{found[0][0]}"."{found[0][1]}"').fetchall()


async def test_a_saved_credential_never_reads_the_rows_kept_of_the_account_before(plane, accounts):
    server = _Server(plane, "a")
    await server.apply()
    assert await server.build()
    assert _read(server) == [(1,)] and _read(server) == [(1,)]
    assert accounts.calls == ["Bearer token-a"]  # the second read was the cache's
    code = plane.hash

    _called_with(plane, "ACCOUNT_B")
    code_source.forget(_SOURCE)  # what a save does first (_code_source_registration)
    await server.apply()
    assert plane.hash == code  # the same code: the hash does not tell the accounts apart
    assert await server.build()
    assert _read(server) == [(2,)]
    assert accounts.calls == ["Bearer token-a", "Bearer token-b"]


async def test_a_read_between_a_save_and_its_build_does_not_keep_the_old_credential(
    plane, accounts
):
    """Until the schema build names the source again, an attach starts the sidecar of the source as
    it was named before."""
    server = _Server(plane, "a")
    await server.apply()
    assert await server.build()
    _called_with(plane, "ACCOUNT_B")
    code_source.forget(_SOURCE)
    await server.apply()
    assert _read(server) == [(1,)]
    assert await server.build()
    assert _read(server) == [(2,)]


async def test_a_server_that_did_not_save_the_credential_reads_as_the_new_account(plane, accounts):
    """It learns of the change by its next schema build alone."""
    server, saving = _Server(plane, "b"), _Server(plane, "a")
    await server.apply()
    assert await server.build()
    assert _read(server) == [(1,)]
    code = plane.hash

    _called_with(plane, "ACCOUNT_B")
    await saving.apply()
    assert plane.hash == code
    assert await server.build()
    assert _read(server) == [(2,)]
    assert accounts.calls == ["Bearer token-a", "Bearer token-b"]
