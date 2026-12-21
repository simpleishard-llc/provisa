# Copyright (c) 2026 Kenneth Stott
# Canary: 6f3a9d28-1b7e-4c50-8d42-a9e05c7b3f61
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-03, AN ENTITY MAY BE KEYED BY ITS AUTHORITATIVE SOURCE), the
acceptance scenario on one real server with auth enforced: the pet store's inquiry, which has no
name, made a keyed entity as the Make-entity dialog makes it.

* the pet store's ``inquiries(id, pet_id, inquiry_type, message)`` table is keyed by ``id``, which
  is grounded to the table's Class term, ``inquiry`` (REQ-2141);
* the term's groundings offer ``id`` as its table's key, and the entity is made with ``id`` as its
  authoritative key, ``kind`` keyed, and no name or identifier grounding;
* a refresh builds one hub row per inquiry, each linked from its key with score 1, two inquiries of
  the same type and message staying apart;
* the hub is served: SQL reads it, and Cypher matches its rows under the entity's label,
  ``Inquiry``;
* the inquiries table is related to the hub through its key, so Cypher walks from each inquiry row
  to its own hub row under ``IS_INQUIRY``, as a resolved entity's sources reach their hub, and
  the hub's values table reaches it under ``VALUE_OF``, so no values row walks ``IS_INQUIRY``;
* a confirmed RELATED_TO term edge from ``inquiry`` to a resolved entity's term (``animal``, the
  pets by name), stated by the relationship ``inquiries.pet_id -> pets.id``, yields one entity edge
  per inquiry, from its hub row to its pet's, which Cypher walks under the term edge's alias.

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
_DOMAIN = "petstore"


def _columns(columns: tuple[tuple[str, str], ...]) -> list[dict]:
    return [
        {
            "name": name,
            "data_type": kind,
            "visible_to": ["org_admin"],
            "is_primary_key": name == "id",
        }
        for name, kind in columns
    ]


def _model() -> dict:
    hashed = bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt()).decode()
    return {
        "naming": {"convention": "snake"},
        "auth": {
            "provider": "simple",
            "allow_simple_auth": True,
            "jwt_secret": "entity-keyed-scenario-test-signing-key",
            "default_role": "org_admin",
            "simple": {
                "users": [{"username": "steward", "password_hash": hashed, "roles": ["org_admin"]}]
            },
        },
        "domains": [{"id": _DOMAIN, "description": "The pet store"}],
        "tables": [
            {
                "source_id": "sales-pg",
                "domain_id": _DOMAIN,
                "schema": "public",
                "table": "inquiries",
                "columns": _columns(
                    (
                        ("id", "bigint"),
                        ("pet_id", "bigint"),
                        ("inquiry_type", "varchar"),
                        ("message", "varchar"),
                    )
                ),
            },
            {
                "source_id": "sales-pg",
                "domain_id": _DOMAIN,
                "schema": "public",
                "table": "pets",
                "columns": _columns((("id", "bigint"), ("name", "varchar"))),
            },
        ],
        "relationships": [
            {
                "id": "inquiry-pet",
                "source_table_id": "inquiries",
                "target_table_id": "pets",
                "source_column": "pet_id",
                "target_column": "id",
                "cardinality": "many-to-one",
                "alias": "about_pet",
                "relation_kind": "related",
                "relation_kind_confirmed": True,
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
                "CREATE TABLE public.inquiries (id bigint PRIMARY KEY, pet_id bigint, "
                "inquiry_type text, message text)"
            )
        )
        conn.execute(sa.text("CREATE TABLE public.pets (id bigint PRIMARY KEY, name text)"))
        conn.execute(sa.text("INSERT INTO public.pets VALUES (10, 'Biscuit'), (11, 'Mochi')"))
        conn.execute(
            sa.text(
                "INSERT INTO public.inquiries VALUES "
                "(1, 10, 'adoption', 'Is she still available?'), "
                "(2, 11, 'adoption', 'Is she still available?'), "
                "(3, 10, 'price', 'How much?')"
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
def inquiry(server):
    """The inquiry entity, made from the inquiries table's Class term with its key confirmed as
    the authoritative key, as the Make-entity dialog sends it; its hub built."""
    [term] = [t for t in _steward(server, "GET", "/admin/glossary/terms") if t["name"] == "inquiry"]
    listed = _steward(server, "GET", f"/admin/entities/terms/{term['id']}/groundings")
    [key] = [g for g in listed["groundings"] if g["column_name"] == "id"]
    # The dialog offers the table's key the authoritative key: an integer key column.
    assert (key["table_name"], key["key"], key["integer"]) == ("inquiries", True, True), key
    created = _steward(
        server,
        "POST",
        "/admin/entities",
        {
            "term_id": term["id"],
            "kind": "keyed",
            "sources": [
                {
                    "table_id": key["table_id"],
                    "column_name": "id",
                    "role": "key",
                    "key_space": None,
                    "survivorship": None,
                    "separator": None,
                }
            ],
        },
    )
    assert created == {"name": "inquiry"}
    assert _steward(server, "POST", "/admin/entities/inquiry/refresh")["scan"]["state"] == "built"
    return server


def test_the_entity_is_keyed_by_its_authoritative_source(inquiry):
    entity = _steward(inquiry, "GET", "/admin/entities/inquiry")
    assert entity["kind"] == "keyed"
    # REQ-2281 (amended 2026-12-07, ATTRIBUTES FROM THE TERM): the Class's other columns are the
    # entity's attributes, after its key.
    assert [(s["table_name"], s["column_name"], s["role"]) for s in entity["sources"]] == [
        ("inquiries", "id", "key"),
        ("inquiries", "inquiry_type", "attribute"),
        ("inquiries", "message", "attribute"),
    ]
    assert [c["column_name"] for c in entity["canonical"]] == ["id"]


def test_each_inquiry_is_one_hub_row_linked_from_its_key(inquiry):
    hub = _sql(inquiry, "SELECT hub_key, display_reason FROM entities.inquiry ORDER BY hub_key")
    # Inquiries 1 and 2 share their type and message, yet each is its own record.
    assert len(hub) == 3, hub
    links = _sql(
        inquiry,
        f"SELECT raw_value, hub_key, score, match FROM {_DOMAIN}.{_DOMAIN}_entity_links "
        "WHERE entity = 'inquiry' ORDER BY raw_value",
    )
    assert [(r["raw_value"], r["score"], r["match"]) for r in links] == [
        ("1", 1.0, "exact"),
        ("2", 1.0, "exact"),
        ("3", 1.0, "exact"),
    ]
    assert sorted(r["hub_key"] for r in links) == [r["hub_key"] for r in hub]


def test_cypher_matches_the_inquiries_under_the_entity_label(inquiry):
    body = _steward(
        inquiry,
        "POST",
        "/data/cypher",
        {"query": "MATCH (i:Inquiry) RETURN i.hub_key AS hub_key ORDER BY hub_key"},
    )
    hub = _sql(inquiry, "SELECT hub_key FROM entities.inquiry ORDER BY hub_key")
    assert [r["hub_key"] for r in body["rows"]] == [r["hub_key"] for r in hub]


def _cypher(boot, query: str) -> list[dict]:
    return _steward(boot, "POST", "/data/cypher", {"query": query})["rows"]


def _hub_of_key(boot) -> dict[str, str]:
    """Each inquiry's hub row, by its key, as its links hold it."""
    links = _sql(
        boot,
        f"SELECT raw_value, hub_key FROM {_DOMAIN}.{_DOMAIN}_entity_links WHERE entity = 'inquiry'",
    )
    return {r["raw_value"]: r["hub_key"] for r in links}


def test_cypher_walks_from_each_inquiry_to_its_own_hub_row(inquiry):
    # REQ-2281 (amended 2026-12-03): the authoritative table is related to the hub through its
    # key, as a resolved entity's sources are through their names and identifiers. The walk names
    # no source label: the hub's values table reaches the hub under VALUE_OF, never IS_INQUIRY.
    rows = _cypher(
        inquiry,
        "MATCH (q)-[:IS_INQUIRY]->(i:Inquiry) RETURN q.id AS id, i.hub_key AS hub_key ORDER BY id",
    )
    hub = _hub_of_key(inquiry)
    assert [(str(r["id"]), r["hub_key"]) for r in rows] == [
        ("1", hub["1"]),
        ("2", hub["2"]),
        ("3", hub["3"]),
    ]


def test_the_hub_reaches_each_inquiry_back_through_its_integer_key(inquiry):
    # REQ-2281 (amended 2026-12-20, THE HUB REACHES ITS SOURCES): the reverse walk joins the link's
    # text raw_value to the bigint key, cast as the forward walk's join is (REQ-1586).
    rows = _cypher(
        inquiry,
        "MATCH (i:Inquiry)-[:HAS_INQUIRY]->(q) RETURN i.hub_key AS hub_key, q.id AS id ORDER BY id",
    )
    hub = _hub_of_key(inquiry)
    assert [(str(r["id"]), r["hub_key"]) for r in rows] == [
        ("1", hub["1"]),
        ("2", hub["2"]),
        ("3", hub["3"]),
    ]


def test_the_values_table_reaches_the_hub_under_value_of(inquiry):
    # REQ-2281: each values row walks to its own hub row under VALUE_OF, a type no source table
    # reaches the hub under.
    rows = _cypher(
        inquiry,
        "MATCH (v)-[:VALUE_OF]->(i:Inquiry) RETURN v.hub_key AS v_key, i.hub_key AS hub_key",
    )
    assert rows
    assert all(r["v_key"] == r["hub_key"] for r in rows), rows
    assert {r["hub_key"] for r in rows} <= set(_hub_of_key(inquiry).values())


@pytest.fixture(scope="module")
def connected(inquiry):
    """A resolved entity, animal, fed by the pets' names; the steward's confirmed RELATED_TO term
    edge from inquiry to animal, aliased ABOUT, over the related relationship inquiries.pet_id ->
    pets.id; hubs and edges built."""
    animal = _steward(
        inquiry,
        "POST",
        "/admin/glossary/terms",
        {"name": "animal", "definition": "A pet, by its name", "domains": ["entities"]},
    )
    terms = {t["name"]: t["id"] for t in _steward(inquiry, "GET", "/admin/glossary/terms")}
    listed = _steward(inquiry, "POST", "/admin/graphql", {"query": "{ tables { id tableName } }"})
    assert "errors" not in listed, listed
    [pets] = [t["id"] for t in listed["data"]["tables"] if t["tableName"] == "pets"]
    # pets.name is a name, an identifier of its table: it follows the pets' Class term, pet, and
    # is never moved by hand (REQ-2141, amended 2026-12-07). The Class is made a kind of animal,
    # so the animal entity's groundings reach it.
    _steward(
        inquiry,
        "POST",
        f"/admin/glossary/terms/{terms['pet']}/edges",
        {"to_term_id": animal["id"], "rel_type": "KIND_OF"},
    )
    created = _steward(
        inquiry,
        "POST",
        "/admin/entities",
        {
            "term_id": animal["id"],
            "sources": [{"table_id": pets, "column_name": "name", "role": "name"}],
        },
    )
    assert created == {"name": "animal"}
    _steward(
        inquiry,
        "POST",
        f"/admin/glossary/terms/{terms['inquiry']}/edges",
        {"to_term_id": animal["id"], "rel_type": "RELATED_TO", "alias": "ABOUT"},
    )
    assert _steward(inquiry, "POST", "/admin/entities/animal/refresh")["scan"]["state"] == "built"
    assert _steward(inquiry, "POST", "/admin/entity-graph/refresh")["scan"]["state"] == "built"
    return inquiry


def test_a_confirmed_term_edge_from_the_keyed_entity_yields_its_entity_edges(connected):
    # REQ-2281 rules 2 and 3: the keyed entity's authoritative rows state edges under the
    # confirmed term edge exactly as a resolved entity's rows do: each inquiry's hub row to the
    # hub row of the pet its pet_id locates.
    inquiries = _hub_of_key(connected)
    animals = {
        r["display_name"]: r["hub_key"]
        for r in _sql(connected, "SELECT hub_key, display_name FROM entities.animal")
    }
    edges = _sql(
        connected,
        f"SELECT from_key, type, to_key, origin, source_table FROM {_DOMAIN}.{_DOMAIN}_entity_edges",
    )
    assert sorted((r["from_key"], r["type"], r["to_key"]) for r in edges) == sorted(
        [
            (inquiries["1"], "ABOUT", animals["Biscuit"]),
            (inquiries["2"], "ABOUT", animals["Mochi"]),
            (inquiries["3"], "ABOUT", animals["Biscuit"]),
        ]
    )
    assert {(r["origin"], r["source_table"]) for r in edges} == {("declared", "inquiries")}
    rows = _cypher(
        connected,
        "MATCH (i:Inquiry)-[:ABOUT]->(a:Animal) RETURN i.hub_key AS inquiry, "
        "a.display_name AS animal ORDER BY animal, inquiry",
    )
    assert sorted((r["inquiry"], r["animal"]) for r in rows) == sorted(
        [
            (inquiries["1"], "Biscuit"),
            (inquiries["2"], "Mochi"),
            (inquiries["3"], "Biscuit"),
        ]
    )
