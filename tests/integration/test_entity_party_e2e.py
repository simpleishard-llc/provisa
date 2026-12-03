# Copyright (c) 2026 Kenneth Stott
# Canary: 3e8b51c7-6a2d-4f90-b1e4-9d07c5a2f863
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-01), a party entity on one real server with auth enforced: its
sources are its term's groundings, each with a role.

* a CRM table ``customers(id, name, sub)``: ``id`` its primary key, which locates its rows and is
  no grounding (amended 2026-12-02: there is no surrogate role), ``name`` a name, ``sub`` a
  foreign key to ``customers.id`` that is grounded to nothing;
* a GLEIF-shaped table ``gleif(lei, legal_name)`` keyed by ``lei``: ``lei`` an identifier of kind
  ``lei``, ``legal_name`` a name and the entity's canonical source.

When the hub and edges are built:

* each CRM customer and its GLEIF record are one hub row, the CRM's linked by its name at a lower
  score than the GLEIF record's identifier;
* the hub row's display name is the canonical source's, with that reason, and its reference
  identifier the GLEIF LEI; no key column is a value of the hub;
* the registered relationship ``customers.sub`` -> ``customers.id``, an association (amended
  2026-12-01: edges follow from the relationship kind, REQ-2371) whose one type relates a party
  to itself, waits in the entity relationship review for its direction; accepted as
  ``SUBSIDIARY_OF``, it resolves its end through the customer row its key locates;
* Google ``SUBSIDIARY_OF`` Alphabet is walked starting from the GLEIF side: from Google's LEI,
  through its link to its hub row, along the CRM domain's edge to Alphabet's hub row, and through
  its link to Alphabet's LEI, at the product of the scores.

Lands on the TEST instance only: one real server over a database the harness creates."""

# Requirements: REQ-2281, REQ-2372

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

import bcrypt
import pytest
import sqlalchemy as sa

from provisa.entities.weights import DECLARED_M
from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_PASSWORD = "correct horse"
_ROLES = ["org_admin"]
_ALPHABET_LEI = "5493006MHB84DD0ZWV18"
_GOOGLE_LEI = "7ZW8QJWVPR4P1J1KQY45"
#: A CRM link reached by an equal normalized name scores m / (m + u) (REQ-2372): each name is held
#: by 2 of the 4 name rows (u = 0.5), and no two rows share an identifier, so m is the declared one.
_NAME_SCORE = DECLARED_M / (DECLARED_M + 0.5)


def _table(domain: str, table: str, columns: list[tuple[str, str]]) -> dict:
    return {
        "source_id": "sales-pg",
        "domain_id": domain,
        "schema": "public",
        "table": table,
        "columns": [
            {
                "name": name,
                "data_type": kind,
                "visible_to": _ROLES,
                # Each table's key locates its rows (REQ-2281 amended 2026-12-02).
                "is_primary_key": (table, name) in {("customers", "id"), ("gleif", "lei")},
            }
            for name, kind in columns
        ],
    }


def _model() -> dict:
    hashed = bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt()).decode()
    return {
        "naming": {"convention": "snake"},
        "auth": {
            "provider": "simple",
            "allow_simple_auth": True,
            "jwt_secret": "entity-party-scenario-test-signing-key",
            "default_role": "org_admin",
            "simple": {
                "users": [{"username": "steward", "password_hash": hashed, "roles": ["org_admin"]}]
            },
        },
        "domains": [
            {"id": "crm", "description": "Customers"},
            {"id": "ref", "description": "GLEIF reference data"},
        ],
        "tables": [
            _table(
                "crm", "customers", [("id", "integer"), ("name", "varchar"), ("sub", "integer")]
            ),
            _table("ref", "gleif", [("lei", "varchar"), ("legal_name", "varchar")]),
        ],
        "relationships": [
            {
                "id": "customers-sub",
                "source_table_id": "customers",
                "target_table_id": "customers",
                "source_column": "sub",
                "target_column": "id",
                "cardinality": "many-to-one",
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
            sa.text(
                "CREATE TABLE public.customers (id integer PRIMARY KEY, name text, sub integer)"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO public.customers VALUES (1, 'Alphabet Inc.', NULL), "
                "(2, 'Google LLC', 1)"
            )
        )
        conn.execute(sa.text("CREATE TABLE public.gleif (lei text PRIMARY KEY, legal_name text)"))
        conn.execute(
            sa.text(
                f"INSERT INTO public.gleif VALUES ('{_ALPHABET_LEI}', 'ALPHABET INC'), "
                f"('{_GOOGLE_LEI}', 'GOOGLE LLC')"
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
    """Entity party, made from its term with its three groundings' roles confirmed and GLEIF's
    legal name canonical; type SUBSIDIARY_OF on the list; the customers' sub relationship
    declared to state it; hubs and edges built."""
    term = _steward(
        server,
        "POST",
        "/admin/glossary/terms",
        {"name": "party", "definition": "Someone we deal with", "domains": ["entities"]},
    )
    graphql = _steward(server, "POST", "/admin/graphql", {"query": "{ tables { id tableName } }"})
    tables = {t["tableName"]: t["id"] for t in graphql["data"]["tables"]}
    sources = [
        {"table_id": tables["customers"], "column_name": "name", "role": "name"},
        {
            "table_id": tables["gleif"],
            "column_name": "lei",
            "role": "identifier",
            "key_space": "lei",
        },
        {"table_id": tables["gleif"], "column_name": "legal_name", "role": "name"},
    ]
    # gleif.lei is a key column: refs/move is blocked (REQ-2141, KeyColumnDerived).
    # Move only the non-key columns to the party term.
    for source in sources:
        if source["table_id"] == tables["gleif"] and source["column_name"] == "lei":
            continue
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
    # gleif.lei sits on the gleif class term (auto-derived, REQ-2141).  Add a KIND_OF edge so
    # kind_of_closure(party) reaches gleif's class term and includes gleif.lei as a grounding.
    all_terms = _steward(server, "GET", "/admin/glossary/terms")
    [gleif_class] = [t for t in all_terms if t["name"] == "gleif"]
    _steward(
        server,
        "POST",
        f"/admin/glossary/terms/{gleif_class['id']}/edges",
        {"to_term_id": term["id"], "rel_type": "KIND_OF"},
    )
    listed = _steward(server, "GET", f"/admin/entities/terms/{term['id']}/groundings")
    assert listed["entity"] is None and len(listed["groundings"]) == 3, listed
    created = _steward(
        server, "POST", "/admin/entities", {"term_id": term["id"], "sources": sources}
    )
    assert created == {"name": "party"}
    _steward(
        server,
        "PATCH",
        "/admin/entities/party",
        {"canonical": [{"table_id": tables["gleif"], "column_name": "legal_name"}]},
    )
    assert _steward(server, "POST", "/admin/entities/party/refresh")["scan"]["state"] == "built"
    assert _steward(
        server,
        "POST",
        "/admin/entity-graph/types",
        {
            "name": "SUBSIDIARY_OF",
            "from_entity": "party",
            "to_entity": "party",
            "inverse_name": "PARENT_COMPANY_OF",
        },
    ) == {"name": "SUBSIDIARY_OF"}
    review = _steward(server, "GET", "/admin/entity-graph/review")
    [waiting] = [i for i in review["items"] if i["relationship_id"] == "customers-sub"]
    assert waiting["options"] == ["SUBSIDIARY_OF", "PARENT_COMPANY_OF"], waiting
    accepted = _steward(
        server,
        "POST",
        "/admin/entity-graph/review/accept",
        {"choices": {"customers-sub": "SUBSIDIARY_OF"}},
    )
    assert accepted["scan"]["state"] == "built", accepted
    return server


def _hub(boot) -> dict[str, dict]:
    rows = _sql(
        boot,
        "SELECT hub_key, display_name, display_source, display_reason FROM entities.party",
    )
    return {r["display_name"]: r for r in rows}


def test_each_customer_and_its_gleif_record_are_one_hub_row(party):
    hub = _hub(party)
    assert set(hub) == {"ALPHABET INC", "GOOGLE LLC"}, hub
    links = _sql(
        party,
        "SELECT source_ref, raw_value, hub_key, score, match FROM crm.crm_entity_links "
        "WHERE entity = 'party' ORDER BY source_ref, raw_value",
    )
    alphabet, google = hub["ALPHABET INC"]["hub_key"], hub["GOOGLE LLC"]["hub_key"]
    # The CRM rows are reached by their names: a lower score than an identifier.
    assert [
        (r["source_ref"], r["raw_value"], r["hub_key"], r["score"], r["match"]) for r in links
    ] == [
        ("customers.name", "Alphabet Inc.", alphabet, _NAME_SCORE, "name"),
        ("customers.name", "Google LLC", google, _NAME_SCORE, "name"),
    ]
    gleif = _sql(
        party,
        "SELECT raw_value, score FROM ref.ref_entity_links "
        "WHERE entity = 'party' AND source_ref = 'gleif.lei' ORDER BY raw_value",
    )
    assert [(r["raw_value"], r["score"]) for r in gleif] == [
        (_ALPHABET_LEI, 1.0),
        (_GOOGLE_LEI, 1.0),
    ]


def test_the_display_name_and_reference_identifier_are_the_canonical_sources(party):
    hub = _hub(party)
    for row in hub.values():
        assert (row["display_source"], row["display_reason"]) == ("gleif.legal_name", "canonical")
    values = _sql(
        party,
        "SELECT hub_key, role, key_space, value, reference FROM entities.party__values "
        "ORDER BY hub_key, role, key_space, value",
    )
    alphabet = hub["ALPHABET INC"]["hub_key"]
    assert [
        (v["role"], v["key_space"], v["value"], v["reference"])
        for v in values
        if v["hub_key"] == alphabet
    ] == [("identifier", "lei", _ALPHABET_LEI, True), ("name", None, "alphabet", False)]
    # A key column is never a value of the hub.
    assert {v["role"] for v in values} == {"identifier", "name"}


def test_the_sub_foreign_key_resolves_through_the_row_its_key_locates(party):
    hub = _hub(party)
    edges = _sql(
        party,
        "SELECT from_key, type, to_key, score, source_ref FROM crm.crm_entity_edges "
        "WHERE origin = 'declared'",
    )
    assert [(e["from_key"], e["type"], e["to_key"]) for e in edges] == [
        (hub["GOOGLE LLC"]["hub_key"], "SUBSIDIARY_OF", hub["ALPHABET INC"]["hub_key"])
    ]
    # Both ends were resolved through name links: the edge scores their product.
    assert edges[0]["score"] == pytest.approx(_NAME_SCORE * _NAME_SCORE)


def test_google_subsidiary_of_alphabet_is_walked_from_the_gleif_side(party):
    rows = _sql(
        party,
        "SELECT p.lei AS parent, p.legal_name AS parent_name, "
        "l.score * e.score * lp.score AS confidence "
        "FROM ref.gleif g "
        "JOIN ref.ref_entity_links l ON l.source_ref = 'gleif.lei' AND l.raw_value = g.lei "
        # A walk crosses domains through the hub (REQ-2281): the link reaches a hub row, the
        # CRM domain's edge joins two hub rows, and the parent's hub row reaches its GLEIF link.
        "JOIN entities.party h ON h.hub_key = l.hub_key "
        "JOIN crm.crm_entity_edges e ON e.from_key = h.hub_key AND e.type = 'SUBSIDIARY_OF' "
        "JOIN entities.party hp ON hp.hub_key = e.to_key "
        "JOIN ref.ref_entity_links lp ON lp.hub_key = hp.hub_key AND lp.source_ref = 'gleif.lei' "
        "JOIN ref.gleif p ON p.lei = lp.raw_value "
        f"WHERE g.lei = '{_GOOGLE_LEI}'",
    )
    assert [(r["parent"], r["parent_name"]) for r in rows] == [(_ALPHABET_LEI, "ALPHABET INC")]
    assert rows[0]["confidence"] == pytest.approx(_NAME_SCORE * _NAME_SCORE)
