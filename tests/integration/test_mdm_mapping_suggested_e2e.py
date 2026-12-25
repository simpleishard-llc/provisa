# Copyright (c) 2026 Kenneth Stott
# Canary: 91c4e7b3-0d5f-4a26-8b71-f3a86c2e5d09
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2371 (amended 2026-12-24, DISCOVERY SUGGESTS THE VIEW INTO THE CANONICAL MDM TABLE), on one
real server: an external MDM's crosswalk table registered beside two tables of companies is found
by a discovery run, its suggested view is counted, accepted and marked in one save, and the entity's
next build joins two records whose names share nothing, by it alone. Purchases beside it get no
suggestion, and SQL that reads a table nobody registered is refused.

Lands on the TEST instance only: one real server over a database the harness creates."""

# Requirements: REQ-2371, REQ-2281

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

import bcrypt
import pytest
import sqlalchemy as sa

from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_PASSWORD = "correct horse"
_DOMAIN = "sales"
#: Each company as the CRM and as the service desk call it. The last pair is one company by the
#: MDM's word alone.
_COMPANIES = [
    ("Acme", "Acme"),
    ("Globex", "Globex"),
    ("Initech", "Initech"),
    ("Umbrella", "Umbrella"),
    ("Vandelay", "Kramerica"),
]
#: Beside the `orders` table WorkerBoot.create_database makes in the same schema.
_TABLES = {
    "accounts": (("id", "bigint"), ("name", "varchar")),
    "desk_customers": (("code", "varchar"), ("name", "varchar")),
    "customer_xref": (("golden_id", "varchar"), ("system", "varchar"), ("system_key", "varchar")),
    "purchases": (("order_no", "bigint"), ("account_id", "bigint"), ("desk_code", "varchar")),
}


def _model() -> dict:
    hashed = bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt()).decode()
    return {
        "naming": {"convention": "snake"},
        "auth": {
            "provider": "simple",
            "allow_simple_auth": True,
            "jwt_secret": "mdm-mapping-scenario-test-signing-key",
            "default_role": "org_admin",
            "simple": {
                "users": [{"username": "steward", "password_hash": hashed, "roles": ["org_admin"]}]
            },
        },
        "domains": [{"id": _DOMAIN, "description": "Sales"}],
        "tables": [
            {
                "source_id": "sales-pg",
                "domain_id": _DOMAIN,
                "schema": "public",
                "table": table,
                **({"class_term": "company"} if table in ("accounts", "desk_customers") else {}),
                "columns": [
                    {
                        "name": name,
                        "data_type": kind,
                        "visible_to": ["org_admin"],
                        "is_primary_key": i == 0 and table != "customer_xref",
                    }
                    for i, (name, kind) in enumerate(columns)
                ],
            }
            for table, columns in _TABLES.items()
        ],
        "glossary_terms": [
            {
                "name": "company",
                "approve": True,
                "definition": "A company we sell to.",
                "domains": [_DOMAIN],
                "entity": {
                    "groundings": [
                        {"table": "accounts", "column": "name", "role": "name"},
                        {"table": "desk_customers", "column": "name", "role": "name"},
                    ],
                    "canonical": [{"table": "accounts", "column": "name"}],
                },
            }
        ],
        "relationships": [],
    }


@pytest.fixture(scope="module")
def server():
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config=_model(),
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    own = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
    with own.connect() as conn:
        for table, columns in _TABLES.items():
            types = ", ".join(f"{n} {'text' if t == 'varchar' else t}" for n, t in columns)
            conn.execute(sa.text(f"CREATE TABLE public.{table} ({types})"))
        for i, (crm, desk) in enumerate(_COMPANIES):
            row = {"i": 501 + i, "c": f"C-{i:03d}", "crm": crm, "desk": desk, "g": f"G{i}"}
            for insert in (
                "INSERT INTO public.accounts VALUES (:i, :crm)",
                "INSERT INTO public.desk_customers VALUES (:c, :desk)",
                "INSERT INTO public.customer_xref VALUES (:g, 'crm', lpad(:i, 8, '0'))",
                "INSERT INTO public.customer_xref VALUES (:g, 'desk', :c)",
                "INSERT INTO public.customer_xref VALUES (:g, 'jira', 'project ' || :g)",
            ):
                bound = {k: str(v) if "lpad" in insert else v for k, v in row.items()}
                used = {k: v for k, v in bound.items() if f":{k}" in insert}
                conn.execute(sa.text(insert), used)
        for n in range(20):
            conn.execute(
                sa.text("INSERT INTO public.purchases VALUES (:n, :a, :d)"),
                {"n": 9000 + n, "a": 501 + n % 5, "d": f"C-{(n * 3) % 5:03d}"},
            )
    own.dispose()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _call(boot, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    base = f"http://127.0.0.1:{boot.ports['http']}"
    login = urllib.request.Request(
        f"{base}/auth/login",
        data=json.dumps({"username": "steward", "password": _PASSWORD}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(login, timeout=60) as resp:
        token = json.loads(resp.read())["access_token"]
    req = urllib.request.Request(
        f"{base}{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "X-Provisa-Role": "org_admin",
        },
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def _ok(boot, method: str, path: str, body: dict | None = None) -> dict:
    status, answer = _call(boot, method, path, body)
    assert status == 200, (method, path, status, answer)
    return answer


def _hub(boot) -> list[str]:
    """The companies in service after a build. Of two hub rows that become one, the other stays in
    the hub, retired."""
    assert _ok(boot, "POST", "/admin/entities/company/refresh")["scan"]["state"] == "built"
    in_service = "SELECT hub_key FROM entities.company WHERE NOT retired"
    rows = _ok(boot, "POST", "/data/sql", {"sql": in_service})
    return [r["hub_key"] for r in rows["data"]["sql"]]


def _suggestions(boot) -> list[dict]:
    scope = {
        "kinds": ["foreign_keys"],
        "source_domains": [_DOMAIN],
        "threshold": 0.7,
        "samples_per_column": 5,
        "sample_size": 10_000,
        "contained_at": 0.95,
        "shared_ceiling": 0.6,
    }
    run = _ok(boot, "POST", "/admin/discover/runs", scope)["run"]
    deadline = time.monotonic() + 180
    while run["status"] == "running":
        assert time.monotonic() < deadline, run
        time.sleep(1)
        run = _ok(boot, "GET", f"/admin/discover/runs/{run['id']}")["run"]
    assert run["status"] == "done", run
    return _ok(boot, "GET", f"/admin/discover/runs/{run['id']}/mdm-mappings")["suggestions"]


def test_a_suggested_mapping_is_counted_accepted_and_read_by_the_next_build(server):
    assert len(_hub(server)) == len(_COMPANIES) + 1  # the last company is two

    # The purchases name both tables' keys too, and are not suggested.
    [found] = _suggestions(server)
    assert found["table"] == f"{_DOMAIN}.customer_xref"
    assert found["mapping"]["entity"] == "company"
    assert found["mapping"]["master"] == "golden_id"
    assert [(p["where"], [o["table"] for o in p["options"]]) for p in found["places"]] == [
        ([["system", "crm"]], [f"{_DOMAIN}.accounts"]),
        ([["system", "desk"]], [f"{_DOMAIN}.desk_customers"]),
    ]
    assert found["places"][0]["example"] == "00000501"
    assert found["places"][0]["options"][0]["reads"] == [["id", "501"]]
    counted = found["preview"]
    assert [(x["table"], x["rows"], x["found"]) for x in counted["lines"]] == [
        ("accounts", 5, 5),
        ("desk_customers", 5, 5),
    ]
    assert [(u["location"], u["rows"]) for u in counted["uncovered"]] == [("jira", 5)]

    # The SQL shown is what is counted: read again as it stands, and as a person edits it.
    path = "/admin/discover/mdm-mappings"
    asked = {"entity": "company", "sql": found["sql"]}
    assert _ok(server, "POST", f"{path}/preview", asked)["preview"] == counted
    shown = _ok(server, "POST", f"{path}/sql", found["mapping"])
    assert shown == {"sql": found["sql"], "preview": counted}
    status, refused = _call(
        server,
        "POST",
        f"{path}/preview",
        {"entity": "company", "sql": "SELECT * FROM sales.nobody_registered"},
    )
    assert (status, refused["code"]) == (400, "discovery.mdm_sql_refused"), refused

    created = _ok(
        server,
        "POST",
        path,
        {"name": found["name"], "domain_id": found["domain_id"], "sql": found["sql"]},
    )
    assert (created["name"], created["status"]) == (found["name"], "created")
    listed = _ok(
        server, "POST", "/admin/graphql", {"query": "{ tables { tableName mdmMapping } }"}
    )["data"]["tables"]
    assert [t["tableName"] for t in listed if t["mdmMapping"]] == [found["name"]]

    assert len(_hub(server)) == len(_COMPANIES)
    # A table a marked view already translates is not suggested again.
    assert _suggestions(server) == []
