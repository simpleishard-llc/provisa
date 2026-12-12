# Copyright (c) 2026 Kenneth Stott
# Canary: 5e0c9b72-41fd-4a86-93b1-c8d27e6f0a35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""On a real server, whichever listener accepts: the audit record of a refused role names the
client's own address, a proxy's word for it is taken only from the proxy the server trusts, and
the signed-in role's request rate is held.

The clients dial from addresses of their own inside 127.0.0.0/8, so a record of the socket pair
the compiled listener puts between them and the server cannot pass for the client's."""

# Requirements: REQ-2404, REQ-2076, REQ-369

from __future__ import annotations

import http.client
import json
import os
import time

import bcrypt
import pytest
import sqlalchemy as sa

from tests.integration.worker_boot_harness import HTTP_LISTENERS, WorkerBoot, http_listener_env

pytestmark = [pytest.mark.integration]

_PASSWORD = "client-address-password"
_RPS = 3
_AGENT = "address-probe/1"


def _model() -> dict:
    hashed = bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt()).decode()
    visible = {"visible_to": ["seller"]}
    return {
        "auth": {
            "provider": "simple",
            "allow_simple_auth": True,
            "jwt_secret": "client-address-test-signing-key-0123456789",
            "default_role": "seller",
            "simple": {
                "users": [{"username": "sam", "password_hash": hashed, "roles": ["seller"]}]
            },
        },
        "domains": [{"id": "sales", "description": "orders"}],
        "tables": [
            {
                "source_id": "sales-pg",
                "domain_id": "sales",
                "schema": "public",
                "table": "orders",
                "columns": [
                    {"name": "id", "data_type": "integer", **visible},
                    {"name": "region", "data_type": "varchar", **visible},
                ],
            }
        ],
        "roles": [
            {
                "id": "seller",
                "description": "Test role.",
                "capabilities": ["query_development", "full_results"],
                "domain_access": ["sales"],
                "rate_limit": {"requests_per_second": _RPS},
            }
        ],
    }


@pytest.fixture(scope="module", params=HTTP_LISTENERS)
def server(request):
    boot = WorkerBoot(
        1,
        pg_host=os.environ.get("PG_HOST", "localhost"),
        pg_port=int(os.environ.get("PG_PORT", "5432")),
        extra_config=_model(),
        env={"PROVISA_REDIRECT_ENABLED": "false", **http_listener_env(request.param)},
    )
    boot.create_database()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        in_front = "The compiled HTTP listener accepts" in boot.log_text()
        assert in_front == (request.param == "compiled")
        yield boot
    finally:
        boot.cleanup()


def _post(boot, path: str, body: dict, *, dial_from: str, **headers: str) -> tuple[int, dict]:
    conn = http.client.HTTPConnection(
        "127.0.0.1", boot.ports["http"], timeout=120, source_address=(dial_from, 0)
    )
    try:
        sent = {"Content-Type": "application/json", "User-Agent": _AGENT, **headers}
        conn.request("POST", path, json.dumps(body), sent)
        answer = conn.getresponse()
        return answer.status, json.loads(answer.read())
    finally:
        conn.close()


@pytest.fixture(scope="module")
def signed_in(server) -> dict[str, str]:
    status, body = _post(
        server,
        "/auth/login",
        {"username": "sam", "password": _PASSWORD},
        dial_from="127.0.0.1",
    )
    assert status == 200, body
    return {"Authorization": f"Bearer {body['access_token']}"}


_READ = {"sql": "SELECT id, region FROM sales.orders ORDER BY id"}


def _refusals_on_record(boot) -> list[dict]:
    """The org's audited role refusals, oldest first (written before each is answered)."""
    engine = sa.create_engine(boot.url)
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                sa.text(
                    f'SELECT detail FROM "org_{boot.org_id}".admin_audit_log '
                    "WHERE action = 'security.role_probe' ORDER BY id"
                )
            ).scalars()
            return [json.loads(r) if isinstance(r, str) else r for r in rows]
    finally:
        engine.dispose()


def test_the_audit_record_names_the_clients_own_address(server, signed_in):
    # The server trusts 127.0.0.1 alone as a proxy (uvicorn's default, which Provisa keeps).
    for dial_from, forwarded in (
        ("127.0.0.7", {}),
        ("127.0.0.8", {"X-Forwarded-For": "203.0.113.9"}),
        ("127.0.0.1", {"X-Forwarded-For": "203.0.113.9"}),
    ):
        status, body = _post(
            server,
            "/data/sql",
            _READ,
            dial_from=dial_from,
            **{"X-Provisa-Role": "org_admin"},
            **signed_in,
            **forwarded,
        )
        assert status == 403, body
    assert [r["client"] for r in _refusals_on_record(server)] == [
        f"127.0.0.7 {_AGENT}",
        f"127.0.0.8 {_AGENT}",
        f"203.0.113.9 {_AGENT}",
    ]


def test_a_roles_request_rate_is_one_count_over_every_address(server, signed_in):
    time.sleep(1.1)  # the second before this one is another test's
    answers = [
        _post(server, "/data/sql", _READ, dial_from=f"127.0.0.{20 + i}", **signed_in)
        for i in range(_RPS * 4)
    ]
    statuses = [status for status, _ in answers]
    assert set(statuses) == {200, 429}, answers
    assert all(body["error"] == "rate_limited" for status, body in answers if status == 429)
