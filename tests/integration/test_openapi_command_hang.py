# Copyright (c) 2026 Kenneth Stott
# Canary: f3a1b2c4-d5e6-7f8a-9b0c-1d2e3f4a5b6c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Regression: GET /data/rest/meta/commands/provisa.list_schemas hangs forever.

Swagger UI's Execute on that route spun with no response.  The first
investigation reproduced the route in-process (no hang there); the full
per-request thread machinery exposed the problem.

The route calls list_schemas_command → catalog_commands.list_schemas →
tools._catalog → _build_catalog_tables_async, which opens state.model_db.acquire()
and calls conn.fetch() four times.  Each fetch() goes through _cancellable(),
which (after b6db7770bf) calls exec_driver_sql('SET LOCAL search_path...')
BEFORE the cancel_on_deadline context.  When that call blocks — or when the
resulting transaction-state interaction causes the acquire() finally block to
block — the front loop's future is never resolved.

This test hits the route through a REAL uvicorn server with the full
middleware stack (RequestThreadMiddleware, per-request connection loops) and
asserts a response arrives within a short client timeout.  It fails (hangs
until timeout) before the fix and passes after."""

# Requirements: REQ-828, REQ-1929

from __future__ import annotations

import json
import os

import httpx
import pytest

from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))

# A client timeout well below the 30-second pool wait and the 60-second request
# timeout: a healthy route answers in well under a second; a hanging one does not
# answer at all.
_CLIENT_TIMEOUT = 15.0


@pytest.fixture(scope="module")
def server():
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
    )
    boot.create_database()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _get(boot: WorkerBoot, path: str, *, role: str = "org_admin") -> httpx.Response:
    return httpx.get(
        f"http://127.0.0.1:{boot.ports['http']}{path}",
        headers={"X-Provisa-Role": role},
        timeout=_CLIENT_TIMEOUT,
    )


def test_list_schemas_returns_without_hanging(server):
    """GET /data/rest/meta/commands/provisa.list_schemas must respond, not hang.

    Without the fix, the request thread's acquire() finally block calls
    _session_statement(sc, 'RESET search_path') while the connection is still
    considered in_transaction() by SQLAlchemy (exec_driver_sql in _cancellable
    opened an autobegin that _commit_if_autocommit committed at the DBAPI level
    but SA did not track as committed), so _alone(sc) returns False, and
    sc.execute(text('RESET search_path')) + sc.commit() runs — but the execute
    triggers SA autobegin AGAIN, leaving the connection in an unexpected state
    that causes the NEXT checkout on the same pooled connection to deadlock
    waiting for a lock SA's pool already holds."""
    resp = _get(server, "/data/rest/meta/commands/provisa.list_schemas")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert "data" in data


def test_list_schemas_with_swagger_filter_param_does_not_hang(server):
    """The Swagger UI serialises filter and orderBy as JSON strings in the query.

    Sending those params (even though provisa.list_schemas declares no filterable
    columns) must not hang; the server should return 200 or a named error, never
    silence."""
    # Swagger UI sends empty arrays when the user clicks Execute with no values filled in.
    resp = httpx.get(
        f"http://127.0.0.1:{server.ports['http']}/data/rest/meta/commands/provisa.list_schemas",
        params={"filter": json.dumps([]), "orderBy": json.dumps([])},
        headers={"X-Provisa-Role": "org_admin"},
        timeout=_CLIENT_TIMEOUT,
    )
    # Either a valid response or a named error (400) — never a hang.
    assert resp.status_code in (200, 400), resp.text
