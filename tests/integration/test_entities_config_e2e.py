# Copyright (c) 2026 Kenneth Stott
# Canary: 2d8b6f13-95ce-4a70-8c41-e6f07b3a92d5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-03, ENTITIES ARE DECLARED IN CONFIG), on one real server.

The configuration the server boots from declares entity ``party``: its term, both domains' email
columns grounded to it as identifiers of kind ``email_address``, an alias and a negative alias, a
fuzzy threshold and a block size limit. Nobody touches the admin API to make it. At boot:

* the entity exists, with its definition, settings and aliases, and both groundings as sources;
* a refresh builds its hub: one party, linked from each domain's row with score 1;
* the golden records billing declares it adopts from party load before the hub exists, and are
  built by the refresh that first builds it.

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
_READS = ["query_development", "full_results"]


def _table(domain: str, table: str) -> dict:
    return {
        "source_id": "sales-pg",
        "domain_id": domain,
        "schema": "public",
        "table": table,
        "columns": [
            {
                "name": "id",
                "data_type": "integer",
                "visible_to": ["org_admin"],
                "is_primary_key": True,
            },
            {"name": "email", "data_type": "varchar", "visible_to": ["org_admin"]},
        ],
    }


def _golden() -> dict:
    """Billing's golden records of party, as a configuration states them."""
    return {
        "source_id": "__derived__",
        "domain_id": "billing",
        "schema": "views",
        "table": "golden_party",
        "view_sql": "SELECT h.hub_key, h.display_name FROM entities.party AS h",
        "materialize": True,
        "golden_record": {"entity": "party"},
        "columns": [
            {
                "name": "hub_key",
                "data_type": "varchar",
                "visible_to": ["org_admin"],
                "is_primary_key": True,
            },
            {"name": "display_name", "data_type": "varchar", "visible_to": ["org_admin"]},
        ],
    }


def _model() -> dict:
    hashed = bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt()).decode()
    return {
        "auth": {
            "provider": "simple",
            "allow_simple_auth": True,
            "jwt_secret": "entities-config-test-signing-key",
            "default_role": "org_admin",
            "simple": {
                "users": [{"username": "steward", "password_hash": hashed, "roles": ["org_admin"]}]
            },
        },
        "domains": [
            {"id": "crm", "description": "customers"},
            {"id": "billing", "description": "accounts"},
        ],
        "tables": [_table("crm", "cfg_customers"), _table("billing", "cfg_accounts"), _golden()],
        "glossary_terms": [
            {
                "name": "party",
                "definition": "Someone we deal with",
                "domains": ["entities"],
                # REQ-2281 (amended 2026-12-03): the entity is the term's entity block.
                "entity": {
                    "groundings": [
                        {
                            "table": table,
                            "column": "email",
                            "role": "identifier",
                            "key_space": "email_address",
                        }
                        for table in ("cfg_customers", "cfg_accounts")
                    ],
                    "aliases": [{"alias": "bobby", "canonical": "robert"}],
                    "negative_aliases": [{"alias": "applepie", "reason": "a vendor"}],
                    "fuzzy_threshold": 0.9,
                    "block_size_limit": 50,
                    "hub_size_limit": 60,
                },
            }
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
            sa.text("CREATE TABLE public.cfg_customers (id integer PRIMARY KEY, email text)")
        )
        conn.execute(sa.text("INSERT INTO public.cfg_customers VALUES (1, 'Bob@X.com')"))
        conn.execute(
            sa.text("CREATE TABLE public.cfg_accounts (id integer PRIMARY KEY, email text)")
        )
        conn.execute(sa.text("INSERT INTO public.cfg_accounts VALUES (10, 'bob@x.com')"))
    own.dispose()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _token(boot) -> str:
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
            "Authorization": f"Bearer {_token(boot)}",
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


def test_the_declared_entity_exists_at_boot_with_its_settings_and_sources(server):
    party = _steward(server, "GET", "/admin/entities/party")
    assert party["name"] == "party"
    assert party["definition"] == "Someone we deal with"
    assert (party["fuzzy_threshold"], party["block_size_limit"]) == (0.9, 50)
    assert party["hub_size_limit"] == 60
    assert {(a["alias"], a["negative"]) for a in party["aliases"]} == {
        ("bobby", False),
        ("applepie", True),
    }
    assert sorted((s["table_name"], s["column_name"], s["role"]) for s in party["sources"]) == [
        ("cfg_accounts", "email", "identifier"),
        ("cfg_customers", "email", "identifier"),
    ]


def test_a_refresh_builds_the_declared_entitys_hub(server):
    refreshed = _steward(server, "POST", "/admin/entities/party/refresh")
    assert refreshed["scan"]["state"] == "built", refreshed
    hub = _sql(server, "SELECT hub_key FROM entities.party ORDER BY hub_key")
    assert len(hub) == 1, hub


def test_the_declared_golden_records_are_built_with_the_hub(server):
    listed = _steward(server, "GET", "/admin/entities/party/golden")
    assert [(v["domain_id"], v["table_name"]) for v in listed["views"]] == [
        ("billing", "golden_party")
    ]
    hub = _sql(server, "SELECT hub_key FROM entities.party")
    assert _sql(server, "SELECT hub_key FROM billing.golden_party") == hub
