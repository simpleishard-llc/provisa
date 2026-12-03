# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8a1c56-2d9e-4b70-a1e4-9c6d2b8f0e17
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-03, ALIASES FROM A COLUMN), on one real server with auth enforced.

A CRM table ``alias_companies(cname, aka, akas)``: ``cname`` a name, ``aka`` an alias column split on
``;``, ``akas`` an alias column of arrays of text. An orders table ``alias_orders(buyer)`` in another
domain names buyers as people write them. When the hub is built on the serving engine:
* a buyer written as an alias -- a piece of ``aka`` (trimmed, empty pieces dropped) or an element
  of ``akas`` -- is one hub row with the company whose row holds the alias;
* an alias two companies' rows hold resolves to neither: its buyer is a hub row of its own, and
  the alias is listed for a steward with both names.

Lands on the TEST instance only: one real server over a database the harness creates."""

# Requirements: REQ-2281

from __future__ import annotations

import json
import os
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
_ROLES = ["org_admin"]


def _table(domain: str, table: str, columns: list[tuple[str, str]]) -> dict:
    # Each table's key locates its rows (REQ-2281 amended 2026-12-02).
    return {
        "source_id": "sales-pg",
        "domain_id": domain,
        "schema": "public",
        "table": table,
        "columns": [
            {"name": "id", "data_type": "integer", "visible_to": _ROLES, "is_primary_key": True},
            *({"name": name, "data_type": kind, "visible_to": _ROLES} for name, kind in columns),
        ],
    }


def _model() -> dict:
    hashed = bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt()).decode()
    return {
        "naming": {"convention": "snake"},
        "auth": {
            "provider": "simple",
            "allow_simple_auth": True,
            "jwt_secret": "entity-column-aliases-scenario-signing-key",
            "default_role": "org_admin",
            "simple": {
                "users": [{"username": "steward", "password_hash": hashed, "roles": ["org_admin"]}]
            },
        },
        "domains": [
            {"id": "crm", "description": "Customers"},
            {"id": "sales", "description": "Orders"},
        ],
        "tables": [
            _table(
                "crm",
                "alias_companies",
                [("cname", "varchar"), ("aka", "varchar"), ("akas", "text[]")],
            ),
            _table("sales", "alias_orders", [("buyer", "varchar")]),
        ],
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
        conn.execute(
            sa.text(
                "CREATE TABLE public.alias_companies "
                "(id integer PRIMARY KEY, cname text, aka text, akas text[])"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO public.alias_companies VALUES "
                "(1, 'International Business Machines', ' IBM ;Big Blue;; ', ARRAY['Armonk']), "
                "(2, 'Acme Industries', 'ACME', NULL), (3, 'Acme Labs', 'ACME', NULL)"
            )
        )
        conn.execute(
            sa.text("CREATE TABLE public.alias_orders (id integer PRIMARY KEY, buyer text)")
        )
        conn.execute(
            sa.text(
                "INSERT INTO public.alias_orders VALUES "
                "(1, 'IBM'), (2, 'Big Blue'), (3, 'Armonk'), (4, 'Acme')"
            )
        )
    own.dispose()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _login(boot) -> str:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}/auth/login",
        data=json.dumps({"username": "steward", "password": _PASSWORD}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read())["access_token"]


def _steward(boot, method: str, path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {_login(boot)}",
            "X-Provisa-Role": "org_admin",
        },
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        raise AssertionError(f"{method} {path}: {exc.code} {exc.read().decode()}") from exc


def _sql(boot, statement: str) -> list[dict]:
    return _steward(boot, "POST", "/data/sql", {"sql": statement})["data"]["sql"]


@pytest.fixture(scope="module")
def party(server):
    """Entity party, made from its term with its four groundings' roles confirmed, and built."""
    term = _steward(
        server,
        "POST",
        "/admin/glossary/terms",
        {"name": "party", "definition": "Someone we deal with", "domains": ["entities"]},
    )
    graphql = _steward(server, "POST", "/admin/graphql", {"query": "{ tables { id tableName } }"})
    tables = {t["tableName"]: t["id"] for t in graphql["data"]["tables"]}
    sources = [
        {"table_id": tables["alias_companies"], "column_name": "cname", "role": "name"},
        {
            "table_id": tables["alias_companies"],
            "column_name": "aka",
            "role": "alias",
            "separator": ";",
        },
        {"table_id": tables["alias_companies"], "column_name": "akas", "role": "alias"},
        {"table_id": tables["alias_orders"], "column_name": "buyer", "role": "name"},
    ]
    for source in sources:
        moved = _steward(
            server,
            "POST",
            "/admin/glossary/refs/move",
            {
                "table_id": source["table_id"],
                "column_name": source["column_name"],
                "to_term_id": term["id"],
            },
        )
        assert moved["ok"] is True and "requested" not in moved, moved
    listed = _steward(server, "GET", f"/admin/entities/terms/{term['id']}/groundings")
    by_column = {g["column_name"]: g for g in listed["groundings"]}
    assert by_column["akas"]["text_array"] is True, by_column["akas"]
    assert by_column["aka"]["text_array"] is False, by_column["aka"]
    created = _steward(
        server, "POST", "/admin/entities", {"term_id": term["id"], "sources": sources}
    )
    assert created == {"name": "party"}
    assert _steward(server, "POST", "/admin/entities/party/refresh")["scan"]["state"] == "built"
    return server


def _links(boot, domain: str) -> dict[str, str]:
    rows = _sql(
        boot,
        f"SELECT raw_value, hub_key FROM {domain}.{domain}_entity_links "
        "WHERE entity = 'party' AND role = 'name'",
    )
    return {r["raw_value"]: r["hub_key"] for r in rows}


def test_a_buyer_written_as_a_column_alias_is_the_company_holding_it(party):
    companies, orders = _links(party, "crm"), _links(party, "sales")
    ibm = companies["International Business Machines"]
    # A piece of the separated text, trimmed, and an element of the array.
    assert orders["IBM"] == ibm
    assert orders["Big Blue"] == ibm
    assert orders["Armonk"] == ibm


def test_an_alias_two_companies_hold_resolves_to_neither_and_is_listed(party):
    companies, orders = _links(party, "crm"), _links(party, "sales")
    assert orders["Acme"] not in {companies["Acme Industries"], companies["Acme Labs"]}
    listed = _steward(party, "GET", "/admin/entities/alias-conflicts")
    assert listed["hidden_count"] == 0
    assert sorted(
        (c["alias"], c["canonical"], c["table_name"], c["column_name"]) for c in listed["conflicts"]
    ) == [
        ("acme", "acme industries", "alias_companies", "aka"),
        ("acme", "acme labs", "alias_companies", "aka"),
    ]
