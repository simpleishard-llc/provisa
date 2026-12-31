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
* the registered relationship ``customers.sub`` -> ``customers.id``, hierarchical (REQ-2371),
  states ``SUBSIDIARY_OF`` edges from party to itself with no term edge (REQ-2281, amended
  2026-12-23), and resolves its end through the customer row its key locates;
* Google ``SUBSIDIARY_OF`` Alphabet is walked starting from the GLEIF side: from Google's LEI,
  through its link to its hub row, along the CRM domain's edge to Alphabet's hub row, and through
  its link to Alphabet's LEI, at the product of the scores;
* the hub reaches its sources (amended 2026-12-20): from each hub row a field per source table
  follows the same links back to its rows, on GraphQL, Cypher, SPARQL, REST and JSON:API, and a
  reader of the CRM alone is served the customers and not GLEIF's records.

Lands on the TEST instance only: one real server over a database the harness creates."""

# Requirements: REQ-2281, REQ-2372

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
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
#: crm_reader reads the CRM and the Entities domain, not the GLEIF reference domain.
_ROLES = ["org_admin", "crm_reader"]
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
    reader = bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt()).decode()
    return {
        # GraphQL names carry their domain, as every shipped configuration has them.
        "naming": {"convention": "snake", "domain_prefix": True},
        "auth": {
            "provider": "simple",
            "allow_simple_auth": True,
            "jwt_secret": "entity-party-scenario-test-signing-key",
            "default_role": "org_admin",
            "simple": {
                "users": [
                    {"username": "steward", "password_hash": hashed, "roles": ["org_admin"]},
                    {"username": "carla", "password_hash": reader, "roles": ["crm_reader"]},
                ]
            },
        },
        "roles": [
            {
                "description": "Reads the CRM and the Entities domain, not GLEIF's records.",
                "id": "crm_reader",
                "capabilities": ["query_development", "full_results", "glossary_read"],
                "domain_access": ["crm", "entities"],
            }
        ],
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
                "alias": "subsidiary_of",
                "relation_kind": "hierarchical",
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
        # SPARQL's IRIs start with the deployment's public address (the vocabulary refuses
        # without one).
        env={"PROVISA_REDIRECT_ENABLED": "false", "PROVISA_PUBLIC_URL": "http://party.test"},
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


def _said(boot, call: str, exc: urllib.error.HTTPError) -> str:
    """What the server answered ``call``; for a failure of its own, with the traceback it logged,
    which its answer leaves out."""
    said = f"{call}: {exc.code} {exc.read().decode()}"
    if exc.code >= 500:
        said += boot.log_text().rpartition("Traceback (most recent call last)")[2][-6000:]
    return said


def _login(boot, user: str = "steward") -> str:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}/auth/login",
        data=json.dumps({"username": user, "password": _PASSWORD}).encode(),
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
        raise AssertionError(_said(boot, f"{method} {path}", exc)) from exc


def _sql(boot, statement: str) -> list[dict]:
    return _steward(boot, "POST", "/data/sql", {"sql": statement})["data"]["sql"]


@pytest.fixture(scope="module")
def party(server):
    """Entity party, made from its term with its three groundings' roles confirmed and GLEIF's
    legal name canonical; the customers' sub relationship, hierarchical,
    SUBSIDIARY_OF; hubs and edges built."""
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
    # Each source column is a key (gleif.lei) or an identifier (the names) of its table and
    # follows its table's Class term, never moved by hand (REQ-2141, amended 2026-12-07). Each
    # Class is made a kind of party, so kind_of_closure(party) reaches their refs.
    all_terms = _steward(server, "GET", "/admin/glossary/terms")
    for class_name in ("customer", "gleif"):
        [cls] = [t for t in all_terms if t["name"] == class_name]
        _steward(
            server,
            "POST",
            f"/admin/glossary/terms/{cls['id']}/edges",
            {"to_term_id": term["id"], "rel_type": "KIND_OF"},
        )
    listed = _steward(server, "GET", f"/admin/entities/terms/{term['id']}/groundings")
    # The Classes' refs: each table's key and name, and the customers' sub, a foreign key.
    assert listed["entity"] is None, listed
    assert sorted((g["table_name"], g["column_name"]) for g in listed["groundings"]) == [
        ("customers", "id"),
        ("customers", "name"),
        ("customers", "sub"),
        ("gleif", "legal_name"),
        ("gleif", "lei"),
    ], listed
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
    assert _steward(server, "POST", "/admin/entity-graph/refresh")["scan"]["state"] == "built"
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
        "SELECT hub_key, role, key_space, value, source_ref, reference "
        "FROM entities.party__values ORDER BY hub_key, role, key_space, value, source_ref",
    )
    alphabet = hub["ALPHABET INC"]["hub_key"]
    # REQ-2281 (amended 2026-12-14): a value is seen by who reads the column it came from, so a
    # name two columns hold is a value of each.
    assert [
        (v["role"], v["key_space"], v["value"], v["source_ref"], v["reference"])
        for v in values
        if v["hub_key"] == alphabet
    ] == [
        ("identifier", "lei", _ALPHABET_LEI, "gleif.lei", True),
        ("name", None, "alphabet", "customers.name", False),
        ("name", None, "alphabet", "gleif.legal_name", False),
        # REQ-2281 (amended 2026-12-28): each source table, once per column linked.
        ("source", None, "customers", "customers.name", False),
        ("source", None, "gleif", "gleif.legal_name", False),
        ("source", None, "gleif", "gleif.lei", False),
    ]
    # A key column is never a value of the hub.
    assert {v["role"] for v in values} == {"identifier", "name", "source"}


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


def test_a_domain_adopts_the_partys_records_as_golden_records(party):
    """REQ-2281 (amended 2026-12-03): the materialized view holds one row per resolved party and
    is itself the evidence of the choice: the entity, who made it, when and its refresh."""
    made = _steward(
        party,
        "POST",
        "/admin/entities/party/golden",
        {"domain_id": "crm", "table_name": "golden_party", "refresh_interval": 900},
    )
    related = made.pop("relationships")
    # REQ-2516: the steward may materialize it, so it is made and no request stands in its place.
    assert made == {
        "entity": "party",
        "domain_id": "crm",
        "table_name": "golden_party",
        "request": None,
    }
    # REQ-2281 (amended 2026-12-25): the relationships made with it, there as the request returns.
    assert {(r["source"], r["name"], r["target"]) for r in related} == {
        ("customers", "IS_GOLDEN_PARTY", "golden_party"),
        ("gleif", "IS_GOLDEN_PARTY", "golden_party"),
        ("golden_party", "GOLDEN_PARTY_HAS_CUSTOMER", "customers"),
        ("golden_party", "GOLDEN_PARTY_HAS_GLEIF", "gleif"),
        ("party", "HAS_GOLDEN_PARTY", "golden_party"),
        ("golden_party", "GOLDEN_PARTY_OF", "party"),
    }
    rows = _sql(
        party, "SELECT display_name, aliases, lei FROM crm.golden_party ORDER BY display_name"
    )
    assert [(r["display_name"], r["aliases"], r["lei"]) for r in rows] == [
        ("ALPHABET INC", "alphabet", _ALPHABET_LEI),
        ("GOOGLE LLC", "google", _GOOGLE_LEI),
    ]
    (view,) = _steward(party, "GET", "/admin/entities/party/golden")["views"]
    assert (view["domain_id"], view["table_name"], view["refresh_interval"]) == (
        "crm",
        "golden_party",
        900,
    )
    assert view["made_by"] and view["made_at"]
    assert {r["id"] for r in view["relationships"]} == {r["id"] for r in related}
    # A name already taken is refused, never replaced.
    with pytest.raises(AssertionError, match="golden_name_taken"):
        _steward(
            party,
            "POST",
            "/admin/entities/party/golden",
            {"domain_id": "crm", "table_name": "golden_party", "refresh_interval": 900},
        )


# -- THE HUB REACHES ITS SOURCES (REQ-2281, amended 2026-12-20) ----------------------------------

_READERS = {"steward": "org_admin", "carla": "crm_reader"}


def _read(
    boot,
    user: str,
    method: str,
    path: str,
    data: bytes | None = None,
    content_type: str = "application/json",
    accept: str = "application/sparql-results+json, application/json",
) -> dict:
    """``user``'s answer to a data request, under the user's role."""
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}{path}",
        data=data,
        headers={
            "Content-Type": content_type,
            "Accept": accept,
            "Authorization": f"Bearer {_login(boot, user)}",
            "X-Provisa-Role": _READERS[user],
        },
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        raise AssertionError(_said(boot, f"{method} {path}", exc)) from exc


def _graphql(boot, user: str, query: str) -> dict:
    out = _read(boot, user, "POST", "/data/graphql", json.dumps({"query": query}).encode())
    assert not out.get("errors"), out
    return out["data"]


def _of(kind: dict) -> str:
    while kind.get("ofType"):
        kind = kind["ofType"]
    return kind["name"]


def _hub_fields(boot, user: str) -> tuple[str, dict[str, str]]:
    """The hub's root field and its list fields to the source tables, by the source table each
    reaches (told by its columns: customers' ``sub``, gleif's ``legal_name``), as ``user`` is
    served them."""
    shape = "{ name type { kind name ofType { kind name ofType { kind name ofType { name } } } } }"
    root = _graphql(boot, user, "{ __schema { queryType { fields " + shape + " } } }")
    [hub] = [
        f for f in root["__schema"]["queryType"]["fields"] if f["name"].split("__")[-1] == "party"
    ]
    fields = _graphql(boot, user, f'{{ __type(name: "{_of(hub["type"])}") {{ fields {shape} }} }}')
    reached: dict[str, str] = {}
    for f in fields["__type"]["fields"]:
        kind = f["type"] if f["type"]["kind"] != "NON_NULL" else f["type"]["ofType"]
        if kind["kind"] != "LIST":
            continue
        target = _graphql(
            boot, user, f'{{ __type(name: "{_of(f["type"])}") {{ fields {{ name }} }} }}'
        )
        columns = {c["name"] for c in target["__type"]["fields"]}
        for table, column in (("customers", "sub"), ("gleif", "legal_name")):
            if column in columns:
                reached[table] = f["name"]
    return hub["name"], reached


def _reverse_fields(boot, user: str) -> tuple[str, str, str]:
    """The hub's root field and its fields to customers and to gleif."""
    hub, reached = _hub_fields(boot, user)
    return hub, reached["customers"], reached["gleif"]


def test_graphql_reaches_each_sources_rows_from_the_hub(party):
    hub, customers, gleif = _reverse_fields(party, "steward")
    rows = _graphql(
        party, "steward", f"{{ {hub} {{ display_name {customers} {{ name }} {gleif} {{ lei }} }} }}"
    )[hub]
    by_name = {r["display_name"]: r for r in rows}
    assert {n: [c["name"] for c in r[customers]] for n, r in by_name.items()} == {
        "ALPHABET INC": ["Alphabet Inc."],
        "GOOGLE LLC": ["Google LLC"],
    }
    assert {n: [g["lei"] for g in r[gleif]] for n, r in by_name.items()} == {
        "ALPHABET INC": [_ALPHABET_LEI],
        "GOOGLE LLC": [_GOOGLE_LEI],
    }


def test_cypher_walks_from_the_hub_to_each_source(party):
    out = _read(
        party,
        "steward",
        "POST",
        "/data/cypher",
        json.dumps(
            {
                "query": "MATCH (h:Entities:Party)-[:HAS_CUSTOMER]->(c) "
                "RETURN h.display_name AS hub, c.name AS name ORDER BY hub"
            }
        ).encode(),
    )
    assert [(r["hub"], r["name"]) for r in out["rows"]] == [
        ("ALPHABET INC", "Alphabet Inc."),
        ("GOOGLE LLC", "Google LLC"),
    ]
    out = _read(
        party,
        "steward",
        "POST",
        "/data/cypher",
        json.dumps(
            {
                "query": "MATCH (h:Entities:Party)-[:HAS_GLEIF]->(g) "
                "RETURN h.display_name AS hub, g.lei AS lei ORDER BY hub"
            }
        ).encode(),
    )
    assert [(r["hub"], r["lei"]) for r in out["rows"]] == [
        ("ALPHABET INC", _ALPHABET_LEI),
        ("GOOGLE LLC", _GOOGLE_LEI),
    ]


def _sparql_edges(boot, user: str) -> dict[str, str]:
    vocabulary = _read(boot, user, "GET", "/data/sparql/vocabulary")
    return {e["type"]: e["iri"] for e in vocabulary["edges"]}


def test_sparql_follows_the_hubs_edge_to_each_source(party):
    edges = _sparql_edges(party, "steward")
    for edge in ("HAS_CUSTOMER", "HAS_GLEIF"):
        query = f"SELECT ?h ?s WHERE {{ ?h <{edges[edge]}> ?s }}"
        out = _read(
            party,
            "steward",
            "POST",
            "/data/sparql",
            urllib.parse.urlencode({"query": query}).encode(),
            "application/x-www-form-urlencoded",
        )
        # One source row for each of the two hub rows.
        bindings = out["results"]["bindings"]
        assert len(bindings) == 2, (edge, bindings)
        assert len({b["h"]["value"] for b in bindings}) == 2, (edge, bindings)


def test_rest_and_jsonapi_read_each_sources_rows_from_the_hub(party):
    _, customers, gleif = _reverse_fields(party, "steward")
    rest = _read(
        party,
        "steward",
        "GET",
        f"/data/rest/entities/party?fields=display_name,{customers}.name,{gleif}.lei",
    )["data"]
    assert {
        r["display_name"]: ([c["name"] for c in r[customers]], [g["lei"] for g in r[gleif]])
        for r in rest
    } == {
        "ALPHABET INC": (["Alphabet Inc."], [_ALPHABET_LEI]),
        "GOOGLE LLC": (["Google LLC"], [_GOOGLE_LEI]),
    }
    document = _read(
        party,
        "steward",
        "GET",
        f"/data/jsonapi/entities/party?include={customers},{gleif}",
        accept="application/vnd.api+json",
    )
    assert len(document["data"]) == 2
    for row in document["data"]:
        assert len(row["relationships"][customers]["data"]) == 1, row
        assert len(row["relationships"][gleif]["data"]) == 1, row
    assert len(document["included"]) == 4, document["included"]


def _reached_names(rows: list[dict], field: str) -> list[str]:
    """The names of the rows ``field`` reaches from each hub row, all together."""
    return sorted(r["name"] for row in rows for r in row[field])


def test_a_reader_of_the_crm_alone_reaches_the_customers_and_not_gleif(party):
    # REQ-2426: a source the reader cannot read is left out, and the query from the hub runs.
    hub, reached = _hub_fields(party, "carla")
    assert set(reached) == {"customers"}, reached
    customers = reached["customers"]
    # REQ-2281 (amended 2026-12-23): each party's name is GLEIF's, so its hub row is served
    # without it, with the customers it reaches.
    query = f"{{ {hub} {{ display_name {customers} {{ name }} }} }}"
    seen, whole = _graphql(party, "carla", query)[hub], _graphql(party, "steward", query)[hub]
    assert [r["display_name"] for r in seen] == [None, None]
    assert _reached_names(seen, customers) == _reached_names(whole, customers) != []
    assert {r["display_name"] for r in whole} == {
        "ALPHABET INC",
        "GOOGLE LLC",
    }
    edges = _sparql_edges(party, "carla")
    assert "HAS_CUSTOMER" in edges
    assert "HAS_GLEIF" not in edges


# -- THE GOLDEN RECORD IS SERVED (REQ-2281, amended 2026-12-25) ----------------------------------

_TO_GOLDEN = (
    "SELECT c.name, j.rung, g.display_name, g.lei FROM crm.customers AS c "
    "JOIN crm.crm_entity_links AS j ON c.name = j.raw_value AND j.source_ref = 'customers.name' "
    "LEFT JOIN entities.party__golden AS g ON j.hub_key = g.hub_key "
    "LEFT JOIN entities.party AS h ON j.hub_key = h.hub_key ORDER BY c.name"
)


def test_a_customer_reaches_its_golden_record_in_sql(party):
    rows = _sql(party, _TO_GOLDEN)
    assert [(r["name"], r["display_name"], r["lei"]) for r in rows] == [
        ("Alphabet Inc.", "ALPHABET INC", _ALPHABET_LEI),
        ("Google LLC", "GOOGLE LLC", _GOOGLE_LEI),
    ]
    assert all(r["rung"] for r in rows)


def test_cypher_follows_the_golden_records_relationships(party):
    # A label is the part of a name after its domain's prefix (naming.table_cypher_label), so
    # entities__party__golden is PartyGolden.
    for walk in (
        "(c:Crm:Customers)-[:IS_PARTY_GOLDEN]->(g:Entities:PartyGolden)",
        "(g:Entities:PartyGolden)-[:PARTY_GOLDEN_HAS_CUSTOMER]->(c:Crm:Customers)",
    ):
        query = f"MATCH {walk} RETURN g.display_name AS golden, c.name AS name"
        out = _read(party, "steward", "POST", "/data/cypher", json.dumps({"query": query}).encode())
        assert sorted((r["golden"], r["name"]) for r in out["rows"]) == [
            ("ALPHABET INC", "Alphabet Inc."),
            ("GOOGLE LLC", "Google LLC"),
        ]


def test_sparql_follows_the_golden_records_relationships(party):
    edges = _sparql_edges(party, "steward")
    for edge in ("HAS_PARTY_GOLDEN", "PARTY_GOLDEN_OF", "PARTY_GOLDEN_HAS_GLEIF"):
        out = _read(
            party,
            "steward",
            "POST",
            "/data/sparql",
            urllib.parse.urlencode(
                {"query": f"SELECT ?a ?b WHERE {{ ?a <{edges[edge]}> ?b }}"}
            ).encode(),
            "application/x-www-form-urlencoded",
        )
        assert len(out["results"]["bindings"]) == 2, edge


def test_graphql_follows_the_golden_record_from_the_hub(party):
    hub, _customers, _gleif = _reverse_fields(party, "steward")
    rows = _graphql(party, "steward", f"{{ {hub} {{ party_golden {{ display_name lei }} }} }}")[hub]
    assert {(r["party_golden"]["display_name"], r["party_golden"]["lei"]) for r in rows} == {
        ("ALPHABET INC", _ALPHABET_LEI),
        ("GOOGLE LLC", _GOOGLE_LEI),
    }


def test_a_reader_of_the_crm_alone_reads_no_gleif_value_through_the_golden_record(party):
    query = "MATCH (g:Entities:PartyGolden) RETURN g.display_name AS golden, g.aliases AS aliases"
    out = _read(party, "carla", "POST", "/data/cypher", json.dumps({"query": query}).encode())
    # Each party's name and LEI are GLEIF's; the names crm.customers states are the reader's.
    assert [r["golden"] for r in out["rows"]] == [None, None]
    assert sorted(r["aliases"] for r in out["rows"]) == ["alphabet", "google"]
    edges = _sparql_edges(party, "carla")
    assert "IS_PARTY_GOLDEN" in edges
    assert "PARTY_GOLDEN_HAS_GLEIF" not in edges


# -- A VIEW NAMED AS ITS ENTITY'S HUB IS (last: every test above reads the edges without it) -----


def test_a_domain_adopts_the_records_under_the_entitys_own_name(party):
    """``entities.party`` holds the name in its own domain only. The view reads that hub, not
    itself, and its relationships are named for its domain, apart from the hub's."""
    made = _steward(
        party,
        "POST",
        "/admin/entities/party/golden",
        {"domain_id": "crm", "table_name": "party", "refresh_interval": 900},
    )
    assert {(r["source"], r["name"], r["target"]) for r in made["relationships"]} == {
        ("customers", "IS_CRM_PARTY", "party"),
        ("gleif", "IS_CRM_PARTY", "party"),
        ("party", "CRM_PARTY_HAS_CUSTOMER", "customers"),
        ("party", "CRM_PARTY_HAS_GLEIF", "gleif"),
        ("party", "HAS_CRM_PARTY", "party"),
        ("party", "CRM_PARTY_OF", "party"),
    }
    rows = _sql(party, "SELECT display_name, lei FROM crm.party ORDER BY display_name")
    assert [(r["display_name"], r["lei"]) for r in rows] == [
        ("ALPHABET INC", _ALPHABET_LEI),
        ("GOOGLE LLC", _GOOGLE_LEI),
    ]
    assert len(_hub(party)) == 2
