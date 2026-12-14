# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 7d3e51c8-04ab-4f9e-8c26-b1907ad4e35f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The approval hook is asked for the tables and sources each org's environment flags (REQ-204,
REQ-247), on a started multi-tenant server.

The deployment's org flags nothing. Org ``acme`` is given a configuration of its own flagging a
table and a source, and its environment ``branch`` one flagging another table. The policy, a
webhook this test serves, denies whatever it is asked, so a covered read is refused and every other
returns the source's rows."""

# Requirements: REQ-203, REQ-204, REQ-247

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
import yaml

from tests.integration import tenancy_e2e_support as tenancy

pytestmark = [pytest.mark.integration]

_ORG = "acme"
_ENV = "branch"
_ROLE = "org_admin"
#: table -> its source in acme.
_TABLES = {"orders": "sales-pg", "notes": "sales-pg", "visits": "web-pg"}
_ROWS = {1, 2}


class _Policy:
    def __init__(self) -> None:
        self.asked: list[dict] = []
        policy = self

        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 -- http.server's name
                policy.asked.append(
                    json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                )
                answer = json.dumps({"approved": False, "reason": "not under this policy"}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, format, *args) -> None:  # noqa: A002 -- the base method's name
                pass

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._httpd.server_address[1]}/evaluate"

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


class _Deployment:
    def __init__(self, boot, policy: _Policy) -> None:
        self.boot = boot
        self.policy = policy
        operator = tenancy.operator_token(boot)
        founder_id = tenancy.register(boot, operator, "founder", "founder@hq.test")
        tenancy.register(boot, operator, "carol", "carol@acme.test")
        self.founder = tenancy.sign_in(boot, "founder")
        tenancy.claim_platform_admin(boot, self.founder)
        self.carol = tenancy.sign_in(boot, "carol")
        status, made = tenancy.call(
            boot,
            "POST",
            "/admin/orgs/",
            token=self.carol,
            body={"id": _ORG, "name": "Acme", "include_demo": False},
        )
        assert status == 200, tenancy.said(boot, "create the org", status, made)
        deadline = time.monotonic() + 300
        while True:
            status, record = tenancy.call(
                boot, "GET", f"/admin/orgs/{_ORG}/status", token=self.carol
            )
            assert status == 200, tenancy.said(boot, "org status", status, record)
            if record["provisioning_state"] != "provisioning":
                break
            assert time.monotonic() < deadline, record
            time.sleep(1)
        assert record["provisioning_state"] == "ready", record
        # A configuration is applied by a platform administrator, in an org they belong to.
        status, text = self.http(
            "POST",
            f"/admin/orgs/{_ORG}/admins/{founder_id}",
            token=self.carol,
            org=_ORG,
            body={},
            role=_ROLE,
        )
        assert status == 200, tenancy.said(boot, "grant org_admin", status, text)

    def http(
        self, method: str, path: str, *, token: str, org: str, body: Any, env=None, role=None
    ) -> tuple[int, str]:
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "X-Org-Provisa": org,
        }
        if env is not None:
            headers["X-Provisa-Env"] = env
        if role is not None:
            headers["X-Provisa-Role"] = role
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.boot.ports['http']}{path}",
            data=raw,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()

    def configure(self, flagged: set[str], env: str | None = None) -> None:
        """Acme's configuration, applied to its environment ``env``: the deployment's file with
        acme's own model, ``flagged`` naming its flagged tables and sources."""
        config = yaml.safe_load((Path(self.boot.data_dir) / "provisa.yaml").read_text())
        sales = next(s for s in config["sources"] if s["id"] == "sales-pg")
        config["sources"] = [
            {**sales, "id": source, "approval_hook": source in flagged}
            for source in ("sales-pg", "web-pg")
        ]
        config["tables"] = [
            {
                "source_id": source,
                "domain_id": "sales",
                "schema": "public",
                "table": table,
                "approval_hook": table in flagged,
                "columns": [{"name": "id", "data_type": "integer", "visible_to": [_ROLE]}],
            }
            for table, source in _TABLES.items()
        ]
        config["auth"]["approval_hook"] = {
            "type": "webhook",
            "url": self.policy.url,
            "timeout_ms": 5000,
            "fallback": "deny",
        }
        status, text = self.http(
            "PUT",
            "/admin/config",
            token=self.founder,
            org=_ORG,
            body=yaml.safe_dump(config).encode(),
            env=env,
            role="platform_admin",
        )
        said = tenancy.said(self.boot, "apply the configuration", status, text)
        assert status == 200 and json.loads(text)["success"] is True, said

    def branch(self) -> None:
        status, text = self.http(
            "POST",
            f"/admin/orgs/{_ORG}/environments",
            token=self.carol,
            org=_ORG,
            body={"name": _ENV, "data_mode": "inherit"},
        )
        assert status == 200, tenancy.said(self.boot, "create the environment", status, text)

    def refused(self, read, *, org: str = _ORG, env: str | None = None, tables=_TABLES) -> set:
        """The tables whose read the policy was asked for and refused; every other one's rows are
        the source's, and the policy was not asked."""
        token = self.carol if org == _ORG else self.founder
        out = set()
        for table in tables:
            self.policy.asked.clear()
            rows = read(self, table, token, org, env)
            if self.policy.asked:
                assert rows is None, (table, rows)
                out.add(table)
            else:
                assert rows == _ROWS, (table, rows)
        return out


def _graphql(at: _Deployment, table: str, token: str, org: str, env: str | None) -> set | None:
    status, text = at.http(
        "POST",
        "/data/graphql",
        token=token,
        org=org,
        env=env,
        role=_ROLE,
        body={"query": f"{{ s__{table} {{ id }} }}"},
    )
    if "not under this policy" in text:
        return None
    assert status == 200, tenancy.said(at.boot, f"read {table}", status, text)
    answer = json.loads(text)
    assert "errors" not in answer, tenancy.said(at.boot, f"read {table}", status, text)
    return {r["id"] for r in answer["data"][f"s__{table}"]}


_READS = {"graphql": _graphql}
#: What serves an environment other than production.
_ENV_READS = ("graphql",)


@pytest.fixture(scope="module")
def deployment():
    policy = _Policy()
    boot = tenancy.boot_server()
    try:
        engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            for table in ("notes", "visits"):
                conn.execute(sa.text(f"CREATE TABLE public.{table} (id integer PRIMARY KEY)"))
                conn.execute(sa.text(f"INSERT INTO public.{table} VALUES (1), (2)"))
        engine.dispose()
        made = _Deployment(boot, policy)
        made.configure({"orders", "web-pg"})
        made.branch()
        made.configure({"notes"}, env=_ENV)
        yield made
    finally:
        boot.cleanup()
        policy.close()


@pytest.mark.parametrize("read", list(_READS))
def test_an_orgs_own_flagged_table_and_source_are_asked_for(deployment, read):
    assert deployment.refused(_READS[read]) == {"orders", "visits"}


@pytest.mark.parametrize("read", list(_READS))
def test_another_orgs_unflagged_table_of_the_same_name_is_not(deployment, read):
    org = deployment.boot.org_id
    assert deployment.refused(_READS[read], org=org, tables=("orders",)) == set()


@pytest.mark.parametrize("read", _ENV_READS)
def test_an_environment_is_asked_for_by_its_own_flags(deployment, read):
    assert deployment.refused(_READS[read], env=_ENV) == {"notes"}


@pytest.mark.parametrize("read", list(_READS))
def test_a_changed_flag_is_in_force_when_its_configuration_is_applied(deployment, read):
    deployment.configure({"notes"})
    try:
        assert deployment.refused(_READS[read]) == {"notes"}
    finally:
        deployment.configure({"orders", "web-pg"})
    assert deployment.refused(_READS[read]) == {"orders", "visits"}
