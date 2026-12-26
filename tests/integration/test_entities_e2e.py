# Copyright (c) 2026 Kenneth Stott
# Canary: 7e09abc8-b782-4515-9ac9-a87212d93c5f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281's scenario, on one real server with auth enforced.

An Entities steward creates entity ``party`` from its term, grounded (amended 2026-12-01) to two
domains' email columns as identifiers of kind ``email_address``, whose values are ``Bob@X.com``
and ``bob@x.com``. When the party hub is built:

* the hub holds one party with a stable key;
* each domain's own link table maps its row to that key with score 1;
* a query reaches both sources through the hub with no registered relationship, by a role that
  may relate tables only along relationships;
* a role that can read only the first domain sees one reference and a count of one more;
* a link a steward excluded is shown to nobody after the next refresh;
* a domain's link table is governed by its inputs, read through SQL: a role under a row rule on
  an input table reads none of that input's links its rule excludes, and a role whose input
  column is masked reads the links' raw values masked.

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

from provisa.entities.served import GOLDEN, stored_name
from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_PASSWORD = "correct horse"
_READS = ["query_development", "full_results"]
_ROLES = ["org_admin", "crm_reader", "joiner", "ruled", "masked"]
_MASK = "*masked*"


def _table(domain: str, table: str) -> dict:
    email: dict = {"name": "email", "data_type": "varchar", "visible_to": _ROLES}
    if table == "customers":
        # REQ-2059: a reader no entry holds reads the column completely masked, so every other
        # reader is given the column unmasked by the list's last entry.
        email["masks"] = [
            {"to": ["masked"], "mask": {"type": "constant", "value": _MASK}},
            {"mask": None},
        ]
    return {
        "source_id": "sales-pg",
        "domain_id": domain,
        "schema": "public",
        "table": table,
        "columns": [
            {"name": "id", "data_type": "integer", "visible_to": _ROLES, "is_primary_key": True},
            email,
        ],
    }


def _user(name: str, roles: list[str]) -> dict:
    hashed = bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt()).decode()
    return {"username": name, "password_hash": hashed, "roles": roles}


def _model() -> dict:
    return {
        "auth": {
            "provider": "simple",
            "allow_simple_auth": True,
            "jwt_secret": "entities-scenario-test-signing-key",
            "default_role": "crm_reader",
            "simple": {
                "users": [
                    _user("steward", ["org_admin"]),
                    _user("carla", ["crm_reader"]),
                    _user("jo", ["joiner"]),
                    _user("rita", ["ruled"]),
                    _user("mo", ["masked"]),
                ]
            },
        },
        "domains": [
            {"id": "crm", "description": "customers"},
            {"id": "billing", "description": "accounts"},
        ],
        "tables": [_table("crm", "customers"), _table("billing", "accounts")],
        "roles": [
            {
                "description": "Reads the crm domain and the Entities domain.",
                "id": "crm_reader",
                "capabilities": [*_READS, "glossary_read"],
                "domain_access": ["crm", "entities"],
            },
            {
                "description": "Reads every domain; relates tables only along relationships.",
                "id": "joiner",
                "capabilities": _READS,
                "domain_access": ["*"],
            },
            {
                "description": "Reads every domain; no customer with id 1.",
                "id": "ruled",
                "capabilities": _READS,
                "domain_access": ["*"],
            },
            {
                "description": "Reads every domain; customer emails masked.",
                "id": "masked",
                "capabilities": _READS,
                "domain_access": ["*"],
            },
        ],
        "rls_rules": [
            {
                "description": "No customer with id 1.",
                "table_id": "customers",
                "role_id": "ruled",
                "filter": "id <> 1",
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
        conn.execute(sa.text("CREATE TABLE public.customers (id integer PRIMARY KEY, email text)"))
        conn.execute(sa.text("INSERT INTO public.customers VALUES (1, 'Bob@X.com')"))
        conn.execute(sa.text("CREATE TABLE public.accounts (id integer PRIMARY KEY, email text)"))
        conn.execute(sa.text("INSERT INTO public.accounts VALUES (10, 'bob@x.com')"))
    own.dispose()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _login(boot, user: str) -> str:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}/auth/login",
        data=json.dumps({"username": user, "password": _PASSWORD}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read())["access_token"]


def _call(boot, user: str, role: str, method: str, path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {_login(boot, user)}",
            "X-Provisa-Role": role,
        },
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        raise AssertionError(f"{method} {path}: {exc.code} {exc.read().decode()}") from exc


def _steward(boot, method: str, path: str, body: dict | None = None) -> dict:
    return _call(boot, "steward", "org_admin", method, path, body)


def _admin_graphql(boot, query: str) -> dict:
    out = _steward(boot, "POST", "/admin/graphql", {"query": query})
    assert "errors" not in out, out
    return out["data"]


def _sql(boot, user: str, role: str, statement: str) -> list[dict]:
    return _call(boot, user, role, "POST", "/data/sql", {"sql": statement})["data"]["sql"]


@pytest.fixture(scope="module")
def party(server):
    """Entity party, created by the Entities steward from its term, which both domains' email
    columns are grounded to as identifiers, and built by a refresh."""
    term = _steward(
        server,
        "POST",
        "/admin/glossary/terms",
        {"name": "party", "definition": "Someone we deal with", "domains": ["entities"]},
    )
    tables = {
        t["tableName"]: t["id"]
        for t in _admin_graphql(server, "{ tables { id tableName } }")["tables"]
    }
    for table in ("customers", "accounts"):
        moved = _steward(
            server,
            "POST",
            "/admin/glossary/refs/move",
            {"table_id": tables[table], "column_name": "email", "to_term_id": term["id"]},
        )
        assert moved["ok"] is True and "requested" not in moved, moved
    created = _steward(
        server,
        "POST",
        "/admin/entities",
        {
            "term_id": term["id"],
            "sources": [
                {
                    "table_id": tables[table],
                    "column_name": "email",
                    "role": "identifier",
                    "key_space": "email_address",
                }
                for table in ("customers", "accounts")
            ],
        },
    )
    assert created == {"name": "party"}
    refreshed = _steward(server, "POST", "/admin/entities/party/refresh")
    assert refreshed["scan"]["state"] == "built", refreshed
    return server


def _hub(boot) -> list[dict]:
    return _sql(
        boot,
        "steward",
        "org_admin",
        "SELECT hub_key, display_reason, retired FROM entities.party ORDER BY hub_key",
    )


def _link_rows(boot, domain: str) -> list[dict]:
    return _sql(
        boot,
        "steward",
        "org_admin",
        f"SELECT source_table, raw_value, hub_key, score FROM {domain}.{domain}_entity_links "
        "WHERE entity = 'party' ORDER BY raw_value",
    )


def test_the_hub_holds_one_party_with_a_stable_key(party):
    hub = _hub(party)
    assert len(hub) == 1, hub
    assert hub[0]["retired"] is False
    # No name grounding links to it, so it has no display name, and says so; its identifier is
    # kept normalized in the hub's values.
    assert hub[0]["display_reason"] == "no_name"
    values = _sql(
        party,
        "steward",
        "org_admin",
        "SELECT hub_key, key_space, value FROM entities.party__values WHERE role = 'identifier'",
    )
    assert [(v["hub_key"], v["key_space"], v["value"]) for v in values] == [
        (hub[0]["hub_key"], "email_address", "bob@x.com")
    ]
    _steward(party, "POST", "/admin/entities/party/refresh")
    assert _hub(party)[0]["hub_key"] == hub[0]["hub_key"]


def test_each_domains_link_table_maps_its_row_to_that_key_with_score_one(party):
    key = _hub(party)[0]["hub_key"]
    assert [
        (r["source_table"], r["raw_value"], r["hub_key"], r["score"])
        for r in _link_rows(party, "crm")
    ] == [("customers", "Bob@X.com", key, 1.0)]
    assert [
        (r["source_table"], r["raw_value"], r["hub_key"], r["score"])
        for r in _link_rows(party, "billing")
    ] == [("accounts", "bob@x.com", key, 1.0)]


def test_a_query_reaches_both_sources_through_the_hub_with_no_registered_relationship(party):
    # The server registers its own ontology edges; the scenario's claim is about its tables.
    listed = [
        r
        for r in _admin_graphql(
            party, "{ relationships { id sourceTableName targetTableName generated } }"
        )["relationships"]
        if {r["sourceTableName"], r["targetTableName"]} & {"customers", "accounts"}
    ]
    # The entity's own relationships are listed as generated: each source to the hub and back,
    # and (REQ-2281, amended 2026-12-25, THE GOLDEN RECORD IS SERVED) each source to the
    # entity's served golden record and back.
    golden = stored_name(GOLDEN, "party")
    assert {r["id"] for r in listed if r["generated"]} == {
        "entity:party:customers",
        "entity-source:party:crm:customers",
        "entity:party:accounts",
        "entity-source:party:billing:accounts",
        f"entity-golden:party:{golden}:crm:customers",
        f"entity-golden-source:party:{golden}:crm:customers",
        f"entity-golden:party:{golden}:billing:accounts",
        f"entity-golden-source:party:{golden}:billing:accounts",
    }, listed
    registered = [r for r in listed if not r["generated"]]
    assert registered == [], registered
    rows = _sql(
        party,
        "jo",
        "joiner",
        "SELECT c.id AS customer, a.id AS account "
        "FROM crm.customers c "
        "JOIN crm.crm_entity_links lc ON lc.raw_value = c.email "
        "AND lc.source_ref = 'customers.email' "
        "JOIN entities.party h ON h.hub_key = lc.hub_key "
        "JOIN billing.billing_entity_links lb ON lb.hub_key = h.hub_key "
        "AND lb.source_ref = 'accounts.email' "
        "JOIN billing.accounts a ON a.email = lb.raw_value",
    )
    assert [(r["customer"], r["account"]) for r in rows] == [(1, 10)]


def test_a_reader_of_one_domain_sees_one_reference_and_a_count_of_one_more(party):
    seen = _call(party, "carla", "crm_reader", "GET", "/admin/entities/party/references")
    assert list(seen["references"]) == ["crm"], seen
    [link] = seen["references"]["crm"]["customers"]["email"]
    assert (link["raw_value"], link["score"]) == ("Bob@X.com", 1.0)
    assert seen["hidden_count"] == 1


def test_an_excluded_link_is_shown_to_nobody_after_the_next_refresh(party):
    key = _hub(party)[0]["hub_key"]
    _steward(
        party,
        "POST",
        "/admin/entities/party/exclusions",
        {
            "hub_key": key,
            "domain_id": "billing",
            "table_name": "accounts",
            "column_name": "email",
            "raw_value": "bob@x.com",
            "reason": "another Bob",
        },
    )
    refreshed = _steward(party, "POST", "/admin/entities/party/refresh")
    # The refresh built the hub (its scan says when), whose links the exclusion withholds.
    assert refreshed["scan"]["state"] == "built", refreshed
    assert _link_rows(party, "billing") == [], refreshed
    seen = _steward(party, "GET", "/admin/entities/party/references")
    assert list(seen["references"]) == ["crm"], seen
    assert seen["hidden_count"] == 0
    seen = _call(party, "carla", "crm_reader", "GET", "/admin/entities/party/references")
    assert seen["hidden_count"] == 0


def _links_as(boot, user: str, role: str, domain: str) -> list[tuple[str, str]]:
    rows = _sql(
        boot,
        user,
        role,
        f"SELECT source_ref, raw_value FROM {domain}.{domain}_entity_links "
        "WHERE entity = 'party' AND score = 1 ORDER BY source_ref",
    )
    return [(r["source_ref"], r["raw_value"]) for r in rows]


def test_a_row_rule_on_an_input_table_governs_its_links_read_through_sql(party):
    # The rule excludes the one customer, so the link drawn from it; billing's input has no rule.
    assert _links_as(party, "rita", "ruled", "crm") == []
    assert _links_as(party, "jo", "joiner", "crm") == [("customers.email", "Bob@X.com")]


def test_a_mask_on_an_input_column_masks_its_links_read_through_sql(party):
    assert _links_as(party, "mo", "masked", "crm") == [("customers.email", _MASK)]
    assert _links_as(party, "jo", "joiner", "crm") == [("customers.email", "Bob@X.com")]
