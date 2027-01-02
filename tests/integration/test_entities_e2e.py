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
  column is masked reads the links' raw values masked;
* each domain's rows reach the other's of the same party along a generated relationship (amended
  2026-12-20), read by whoever reads both domains; a reader of one gets its own rows, no error
  and no name of the other's.

Lands on the TEST instance only: one real server over a database the harness creates."""

# Requirements: REQ-2281

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

import bcrypt
import psycopg
import pytest
import sqlalchemy as sa
from neo4j import GraphDatabase

from provisa.entities.served import GOLDEN, stored_name
from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_PASSWORD = "correct horse"
_READS = ["query_development", "full_results"]
_ROLES = [
    "org_admin",
    "crm_reader",
    "crm_alone",
    "crm_entities",
    "billing_reader",
    "both_reader",
    "joiner",
    "ruled",
    "masked",
]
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
                    _user("cora", ["crm_alone"]),
                    _user("cleo", ["crm_entities"]),
                    _user("beth", ["both_reader"]),
                    _user("tom", ["crm_reader", "billing_reader"]),
                    _user("bill", ["billing_reader"]),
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
                "description": "Reads the crm domain alone, and not the Entities domain.",
                "id": "crm_alone",
                "capabilities": [*_READS, "catalog_read"],
                "domain_access": ["crm"],
            },
            {
                "description": "Reads the crm and Entities domains, and the catalog.",
                "id": "crm_entities",
                # The apoc.meta commands are granted to viewer, which these inherit (REQ-2168).
                "parents": ["developer", "data_writer"],
                "capabilities": [*_READS, "catalog_read"],
                "domain_access": ["crm", "entities"],
            },
            {
                "description": "Reads the billing domain.",
                "id": "billing_reader",
                "capabilities": [*_READS, "catalog_read"],
                "domain_access": ["billing"],
            },
            {
                "description": "Reads the crm and billing domains, and not the Entities domain.",
                "id": "both_reader",
                "capabilities": _READS,
                "domain_access": ["crm", "billing"],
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


def _pgwire(boot, user: str, role: str) -> psycopg.Connection:
    """A connection of ``user`` acting as ``role``; one naming no role acts as the default."""
    return psycopg.connect(
        host="127.0.0.1",
        port=boot.ports["pgwire"],
        user=user,
        password=_PASSWORD,
        dbname="provisa",
        options=f"-c provisa.role={role}",
        autocommit=True,
        connect_timeout=30,
    )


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
        # Amended 2026-12-20: each domain's table to the other's, both ways.
        "entity-cross:party:crm.customers:billing.accounts",
        "entity-cross:party:billing.accounts:crm.customers",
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


def _graphql(boot, user: str, role: str, query: str) -> dict:
    out = _call(boot, user, role, "POST", "/data/graphql", {"query": query})
    assert not out.get("errors"), out
    return out["data"]


def _cypher(boot, user: str, role: str, query: str) -> dict:
    return _call(boot, user, role, "POST", "/data/cypher", {"query": query})


def _root(boot, user: str, role: str, table: str) -> tuple[str, dict[str, str]]:
    """The query field serving ``table`` to ``role``, and its row type's fields with their types."""
    kind = "name type { name ofType { name ofType { name ofType { name } } } }"
    schema = _graphql(boot, user, role, "{ __schema { queryType { fields { %s } } } }" % kind)

    def named(t: dict) -> str:
        while t["name"] is None:
            t = t["ofType"]
        return t["name"]

    [(field, row_type)] = [
        (f["name"], named(f["type"]))
        for f in schema["__schema"]["queryType"]["fields"]
        if f["name"].lower().split("__")[-1] == table
    ]
    found = _graphql(
        boot, user, role, '{ __type(name: "%s") { fields { %s } } }' % (row_type, kind)
    )
    return field, {f["name"]: named(f["type"]) for f in found["__type"]["fields"]}


@pytest.mark.parametrize(
    ("user", "role"),
    [("beth", "both_reader"), ("jo", "joiner"), ("tom", "crm_reader,billing_reader")],
)
def test_a_reader_of_both_domains_follows_a_row_to_the_same_partys_in_the_other(party, user, role):
    customers, fields = _root(party, user, role, "customers")
    assert "partyAccounts" in fields, fields
    accounts, _ = _root(party, user, role, "accounts")
    assert _graphql(party, user, role, "{ %s { id partyAccounts { id email } } }" % customers) == {
        customers: [{"id": 1, "partyAccounts": [{"id": 10, "email": "bob@x.com"}]}]
    }
    assert _graphql(party, user, role, "{ %s { id partyCustomers { id } } }" % accounts) == {
        accounts: [{"id": 10, "partyCustomers": [{"id": 1}]}]
    }
    found = _cypher(
        party,
        user,
        role,
        "MATCH (c)-[:PARTY_HAS_ACCOUNT]->(a) RETURN c.id AS customer, a.id AS account",
    )
    assert found["rows"] == [{"customer": 1, "account": 10}], found


# Each one-domain reader: its table and its row, the field and type leading to the other domain, and
# the names it is never told. The key map is a table of billing, so its reader reaches the domain.
_ONE_DOMAIN = pytest.mark.parametrize(
    ("user", "role", "table", "row", "field", "hop", "hidden"),
    [
        (
            "carla",
            "crm_reader",
            "customers",
            1,
            "partyAccounts",
            "PARTY_HAS_ACCOUNT",
            ("billing", "accounts", "entity_pairs", "entitypairs"),
        ),
        (
            "bill",
            "billing_reader",
            "accounts",
            10,
            "partyCustomers",
            "PARTY_HAS_CUSTOMER",
            ("crm", "customers", "entity_pairs", "entitypairs"),
        ),
    ],
)


def _told(answer, hidden: tuple[str, ...]) -> list[str]:
    said = json.dumps(answer).lower()
    return [w for w in hidden if w in said]


def _answer(boot, user: str, role: str, path: str, body: dict) -> tuple[int, str]:
    """The status and the text of an answer, a refusal's included."""
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}{path}",
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {_login(boot, user)}",
            "X-Provisa-Role": role,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


@_ONE_DOMAIN
def test_a_reader_of_one_domain_is_answered_the_field_as_one_nobody_made(
    party, user, role, table, row, field, hop, hidden
):
    root, fields = _root(party, user, role, table)
    assert field not in fields
    query = "{ %s { id %s { id } } }" % (root, field)
    status, said = _answer(party, user, role, "/data/graphql", {"query": query})
    guess = query.replace(field, "partyNosuch")
    guessed_status, guessed = _answer(party, user, role, "/data/graphql", {"query": guess})
    answer, made_up = json.loads(said.replace(field, "partyNosuch")), json.loads(guessed)
    # How long each took is its own.
    for out in (answer, made_up):
        del out["extensions"]["timings"]
    assert (status, answer) == (guessed_status, made_up)
    assert "Cannot query field" in said, said
    schema = _graphql(party, user, role, "{ __schema { types { name fields { name } } } }")
    assert _told(schema, (table,)) == [table]
    assert _told(schema, hidden) == []


@_ONE_DOMAIN
@pytest.mark.parametrize(
    "statement",
    [
        "MATCH (here)-[:{hop}]->(there) RETURN there",
        "OPTIONAL MATCH (here)-[:{hop}]->(there) RETURN there.id AS there",
        "MATCH (here)-[:SAME_ENTITY_AS]-(there) RETURN there",
    ],
)
def test_a_reader_of_one_domain_is_answered_the_type_as_one_nobody_made(
    party, user, role, table, row, field, hop, hidden, statement
):
    def nobody_made(text: str) -> str:
        return text.replace(hop, "PARTY_HAS_NOSUCH").replace("SAME_ENTITY_AS", "PARTY_HAS_NOSUCH")

    def refusal(query: str) -> tuple[int, dict, str]:
        """The refusal, and apart from it the types it offers: those nearest the name written."""
        status, said = _answer(party, user, role, "/data/cypher", {"query": query})
        out = json.loads(said)
        offered = out["params"].pop("suggestions")
        out["detail"] = out["detail"].replace(offered, "")
        return status, out, offered

    query = statement.format(hop=hop)
    status, said, offered = refusal(query)
    assert (status, said["code"]) == (400, "cypher.unknown_relationship_type"), said
    guessed_status, guessed, _ = refusal(nobody_made(query))
    assert (status, json.loads(nobody_made(json.dumps(said)))) == (guessed_status, guessed)
    assert hop not in offered and "SAME_ENTITY_AS" not in offered, offered


@_ONE_DOMAIN
def test_no_catalog_lists_a_reader_of_one_domain_the_other(
    party, user, role, table, row, field, hop, hidden
):
    _, tables = _listed(party, user, role)
    assert table in {name for _, name in tables}
    assert _told(sorted(tables), hidden) == []


@pytest.mark.parametrize(
    ("user", "role", "table", "hidden"),
    [
        ("cora", "crm_alone", "customers", ("billing", "accounts", "entity_pairs")),
        ("bill", "billing_reader", "accounts", ("crm", "customers", "entity_pairs")),
        # It reads the hub as well, whose relationships lead to both domains' tables.
        ("cleo", "crm_entities", "customers", ("billing", "accounts", "entity_pairs")),
    ],
)
def test_the_catalog_in_sql_describes_a_reader_of_one_domain_nothing_of_the_other(
    party, user, role, table, hidden
):
    """Nor through the hub: no user made its relationships, so they describe nobody a table
    (REQ-1132)."""
    rows = _sql(
        party, user, role, "SELECT table_name, alias, domain_id FROM meta.registered_tables"
    )
    assert table in {r["table_name"] for r in rows}
    assert _told(rows, hidden) == []
    names = _sql(party, user, role, "SELECT object_id, surface, name FROM meta.model_names")
    assert _told(names, hidden) == []
    assert "SAME_ENTITY_AS" not in {n["name"] for n in names}
    with _pgwire(party, user, role) as conn:
        listed = conn.execute(
            "SELECT table_schema, table_name FROM information_schema.tables"
        ).fetchall()
        classes = conn.execute(
            "SELECT n.nspname, c.relname FROM pg_catalog.pg_class c "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace"
        ).fetchall()
    for told in (listed, classes):
        assert table in {name for _, name in told}
        assert _told([list(row) for row in told], hidden) == []


_LABELS = ["CALL db.labels()", "CALL db.relationshipTypes()", "CALL db.propertyKeys()"]
_APOC = ["CALL apoc.meta.data()", "CALL apoc.meta.schema()"]


@pytest.mark.parametrize(
    ("user", "role", "statements", "hidden"),
    [
        ("cora", "crm_alone", _LABELS, ("billing", "account", "entity_pairs", "entitypairs")),
        ("bill", "billing_reader", _LABELS, ("crm", "customer", "entity_pairs", "entitypairs")),
        # It reads the hub as well, whose relationships lead to both domains' tables.
        (
            "cleo",
            "crm_entities",
            [*_LABELS, *_APOC],
            ("billing", "account", "entity_pairs", "entitypairs"),
        ),
    ],
)
def test_the_cypher_schema_calls_name_a_reader_of_one_domain_nothing_of_the_other(
    party, user, role, statements, hidden
):
    """Over HTTP and Bolt."""
    with GraphDatabase.driver(
        f"bolt://127.0.0.1:{party.ports['bolt']}", auth=(user, _PASSWORD)
    ) as driver:
        for statement in statements:
            status, said = _answer(party, user, role, "/data/cypher", {"query": statement})
            assert status == 200, said
            with driver.session(database=f"provisa_{role}") as session:
                answered = [repr(r.data()) for r in session.run(statement)]
            assert answered
            assert _told([said, answered], hidden) == [], (statement, said, answered)


def test_derived_tags_name_a_reader_of_one_domain_nothing_of_the_other(party):
    for user, role, hidden in (
        ("cora", "crm_alone", ("billing", "accounts", "entity_pairs")),
        ("bill", "billing_reader", ("crm", "customers", "entity_pairs")),
    ):
        tagged = _sql(party, user, role, "SELECT table_name, domain_id FROM meta.derived_tags")
        assert _told(tagged, hidden) == []


@pytest.mark.parametrize(
    ("user", "role", "named", "made_up"),
    [
        ("cora", "crm_alone", "billing.accounts", "billing.nosuch"),
        ("bill", "billing_reader", "crm.customers", "crm.nosuch"),
    ],
)
@pytest.mark.parametrize(
    "statement",
    [
        "SELECT * FROM {}",
        "SELECT t.id FROM {} AS t WHERE t.id = 1",
        "SELECT count(*) FROM {}",
        "INSERT INTO {} (id) VALUES (1)",
    ],
)
def test_sql_answers_the_other_domains_table_as_one_nobody_made(
    party, user, role, named, made_up, statement
):
    """REQ-2153: outside its domain the table does not exist, and the refusal does not tell it."""
    status, said = _answer(party, user, role, "/data/sql", {"sql": statement.format(named)})
    guessed = _answer(party, user, role, "/data/sql", {"sql": statement.format(made_up)})
    assert "V006" in said, said
    assert (status, said.replace(named, made_up)) == guessed


def test_the_catalog_in_sql_names_a_reader_of_both_domains_the_relationships_between_them(party):
    names = _sql(party, "tom", "crm_reader,billing_reader", "SELECT name FROM meta.model_names")
    assert {"partyAccounts", "PARTY_HAS_ACCOUNT", "partyCustomers", "SAME_ENTITY_AS"} <= {
        n["name"] for n in names
    }


def _listed(boot, user: str, role: str) -> tuple[set[str], set[tuple[str, str]]]:
    """The domains the admin lists for ``role``, and its tables, each by its domain and alias."""
    query = "{ domains { id } tables { domainId tableName alias } }"
    out = _call(boot, user, role, "POST", "/admin/graphql", {"query": query})
    assert "errors" not in out, out
    return (
        {d["id"] for d in out["data"]["domains"]},
        {(t["domainId"], t["alias"] or t["tableName"]) for t in out["data"]["tables"]},
    )


def test_the_admin_lists_the_key_map_and_no_entities_domain_to_a_reader_of_both(party):
    key_map = ("billing", "billing__crm__entity_pairs")
    domains, tables = _listed(party, "beth", "both_reader")
    assert key_map in tables
    # Its reader holds no right in the Entities domain, and is not listed it.
    assert "entities" not in domains


def test_a_row_rule_holds_along_the_cross_domain_relationship(party):
    # The one customer is withheld from this role, and with it the way from the account to it.
    accounts, _ = _root(party, "rita", "ruled", "accounts")
    assert _graphql(party, "rita", "ruled", "{ %s { id partyCustomers { id } } }" % accounts) == {
        accounts: [{"id": 10, "partyCustomers": []}]
    }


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


def test_a_masked_key_relates_no_two_parties_across_the_domains(party):
    """Masked, every customer's email reads alike: a second party must not be reached by it."""
    own = sa.create_engine(party.url, isolation_level="AUTOCOMMIT")
    with own.connect() as conn:
        conn.execute(sa.text("INSERT INTO public.customers VALUES (2, 'Eve@X.com')"))
        conn.execute(sa.text("INSERT INTO public.accounts VALUES (20, 'eve@x.com')"))
    own.dispose()
    _steward(party, "POST", "/admin/entities/party/refresh")

    def reached(user: str, role: str) -> dict[int, list[int]]:
        accounts, _ = _root(party, user, role, "accounts")
        read = _graphql(party, user, role, "{ %s { id partyCustomers { id } } }" % accounts)
        return {
            a["id"]: sorted(c["id"] for c in a.get("partyCustomers") or []) for a in read[accounts]
        }

    # Account 10's own link is excluded by now (test_an_excluded_link_...).
    assert reached("jo", "joiner") == {10: [], 20: [2]}
    # The key map is by values this role is masked, so it is served none: left out, with no error.
    assert reached("mo", "masked") == {10: [], 20: []}
