# Copyright (c) 2026 Kenneth Stott
# Canary: 9a6c3e1b-4d8f-4b2a-8e5c-1f7d3b9a2c46
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282's scenario, on one real server (DuckDB engine, a SQLite source, a control plane of its
own, a DuckDB-file entities store).

A product entity has the value Widget Pro (a catalog column grounded to the product term with the
name role). The body column of a sales_notes table is tagged ``natural_language:product``; its note
reads "Ordered two Widget Pro units on 2026-01-05". A policy document related to the policy domain says customer
email must be encrypted; the domain's sections table carries ``natural_language`` on its body,
applied by the system. When the scanner runs:

* a scored link from the note to the Widget Pro hub row stands in the sales domain's link table;
* the policy section links to the customers.customer_email column, with a found ontology edge;
* the date in the note produces no link;
* a reader of the sales domain who cannot read sales_notes' text sees no link from it.

REQ-2281 rules 12 and 13, on the same server: each row of the catalog's manuals table is a record of
the entity manual, whose body column is tagged too, so the manual whose text names Widget Pro has a
MENTIONS edge to its hub row, read in SQL and Cypher; and the two manuals whose names are nearly the
same are suggested as aliases of each other, and accepting one ends both suggestions.

Lands on the TEST instance only: one isolated server over a database the harness creates."""

# Requirements: REQ-2281, REQ-2282

from __future__ import annotations

import asyncio
import sqlite3
import uuid

import httpx
import pytest
import pytest_asyncio
import yaml

from provisa.reference_library import domain_tables as dt

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

_ORG = "entity_text_scan_e2e"
_ADMIN = "org_admin"
_NOTE = "Ordered two Widget Pro units on 2026-01-05."
#: REQ-2282 (amended 2026-12-27, A TEXT ENTITY IS A TERM): an organization the model would find.
_NORTHGATE = "Northgate Veterinary"
_POLICY = f"Customer email must be encrypted at rest, by order of {_NORTHGATE}."
_FIRST_BUILD_SECONDS = 180
#: REQ-2281 rule 13: a document's text, and what it says of the product.
_MANUAL = "Before first use, charge the Widget Pro fully."
#: REQ-2282: a text that holds a record's identifier, as it is filed and not as it is stored, and
#: never its name; the same digits with nothing naming them are an order number.
_MEMO = "Hold payments to CIK 0000320193 until review."
_ORDER = "Order 320193 shipped."


def _config(sqlite_path: str) -> dict:
    def col(name: str, data_type: str, readers: list[str]) -> dict:
        # Each table's id is its key, which locates an entity source's rows (REQ-2281 amended
        # 2026-12-02).
        return {
            "name": name,
            "data_type": data_type,
            "visible_to": readers,
            "is_primary_key": name == "id",
        }

    everyone = [_ADMIN, "linker"]
    return {
        "federation_engine": "duckdb",
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ADMIN}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [
            {"id": "catalog", "description": "Products"},
            {"id": "sales", "description": "Sales notes"},
            {"id": "crm", "description": "Customers"},
            {"id": "policy", "description": "Policies"},
            {"id": "finance", "description": "Issuers"},
        ],
        "sources": [{"id": "shop", "type": "sqlite", "path": sqlite_path}],
        "tables": [
            {
                "source_id": "shop",
                "table": "products",
                "schema": "default",
                "domain_id": "catalog",
                "columns": [col("id", "integer", everyone), col("name", "varchar", everyone)],
            },
            {
                "source_id": "shop",
                "table": "manuals",
                "schema": "default",
                "domain_id": "catalog",
                "columns": [
                    col("id", "integer", everyone),
                    col("name", "varchar", everyone),
                    col("body", "varchar", everyone),
                ],
            },
            {
                "source_id": "shop",
                "table": "sales_notes",
                "schema": "default",
                "domain_id": "sales",
                # The linker reads the sales domain, but not the notes' text.
                "columns": [col("id", "integer", everyone), col("body", "varchar", [_ADMIN])],
            },
            {
                "source_id": "shop",
                "table": "customers",
                "schema": "default",
                "domain_id": "crm",
                "columns": [
                    col("id", "integer", everyone),
                    col("customer_email", "varchar", everyone),
                ],
            },
            {
                "source_id": "shop",
                "table": "issuers",
                "schema": "default",
                "domain_id": "finance",
                "columns": [
                    col("id", "integer", everyone),
                    col("name", "varchar", everyone),
                    col("cik", "varchar", everyone),
                ],
            },
            {
                "source_id": "shop",
                "table": "memos",
                "schema": "default",
                "domain_id": "finance",
                "columns": [col("id", "integer", everyone), col("body", "varchar", everyone)],
            },
        ],
        "roles": [
            {
                "id": "linker",
                "description": "Reads the sales domain, not its notes' text.",
                "capabilities": ["query_development", "full_results"],
                "domain_access": ["sales"],
            }
        ],
    }


async def _send(srv, method: str, path: str, body: dict | None = None, role: str = _ADMIN) -> dict:
    async with httpx.AsyncClient(base_url=srv.base_url, timeout=srv.request_timeout + 600) as c:
        resp = await c.request(method, path, json=body, headers={"X-Provisa-Role": role})
    assert resp.status_code == 200, (
        f"{method} {path}: {resp.text}\n{srv.dump_stderr_debug()[-6000:]}"
    )
    return resp.json()


async def _admin(srv, mutation: str) -> None:
    body = await _send(
        srv,
        "POST",
        "/admin/graphql",
        {"query": "mutation { " + mutation + " { success message } }"},
    )
    assert "errors" not in body, body
    (result,) = body["data"].values()
    assert result["success"], result["message"]


def _rows(body: dict) -> list[dict]:
    rows = body.get("data") or body.get("rows") or []
    if isinstance(rows, dict):
        rows = next(iter(rows.values()))
    return rows


async def _sql(srv, sql: str, role: str = _ADMIN) -> list[dict]:
    return _rows(await _send(srv, "POST", "/data/sql", {"sql": sql}, role))


async def _table_ids(srv) -> dict[str, int]:
    body = await _send(srv, "POST", "/admin/graphql", {"query": "{ tables { id tableName } }"})
    return {t["tableName"]: int(t["id"]) for t in body["data"]["tables"]}


async def _tag(srv, tag: str, table_id: int, column: str | None = None) -> None:
    place = (
        f'objectType: "column", tableId: {table_id}, columnName: "{column}"'
        if column
        else (f'objectType: "table", tableId: {table_id}')
    )
    await _admin(srv, f'assignTag(input: {{tagId: "{tag}", {place}}})')


async def _handle(srv, **handled: str) -> dict:
    """Each type of name the statistical model detects ignored, but those ``handled``."""
    setting = await _send(srv, "GET", "/admin/entity-text/settings")
    return await _send(
        srv,
        "PUT",
        "/admin/entity-text/settings",
        {
            "types": [
                {
                    "type": t["type"],
                    "handling": handled.get(t["type"], "ignore"),
                    "resolve_against": [],
                }
                for t in setting["types"]
            ],
            "placement": "server",
            "budget": setting["budget"],
            "interval_minutes": 45,
        },
    )


async def _found_in_the_policy(srv) -> None:
    """The organization the policy names, waiting for a steward as the model's scan leaves it."""
    from provisa.entities.text import found
    from provisa.entities.text.ner import REVIEW, Proposal
    from provisa.entities.text.scope import load_targets

    at = _POLICY.index(_NORTHGATE)
    db = srv.plane.org(_ORG)
    try:
        async with db.acquire() as conn:
            [policy] = [t for t in await load_targets(conn) if t.domain_id == "policy"]
            await found.record_proposals(
                conn,
                [
                    Proposal(
                        "text_organization", _NORTHGATE, 0.9, REVIEW, (at, at + len(_NORTHGATE))
                    )
                ],
                {("text_organization", _NORTHGATE): _NORTHGATE.lower()},
                policy,
            )
    finally:
        await db.close()


async def _add_policy(srv) -> int:
    from provisa.reference_library import store

    db = srv.plane.org(_ORG)
    try:
        async with db.acquire() as conn:
            return await store.insert_document(
                conn,
                title="data protection policy",
                source="https://example.com/policy",
                source_kind=store.URL,
                media_type="text/markdown",
                content_sha256="c" * 64,
                status=store.KEPT,
                added_by=_ADMIN,
                domains=["policy"],
                passages=[
                    store.StoredPassage(ordinal=0, section="Encryption", page=None, text=_POLICY)
                ],
            )
    finally:
        await db.close()


async def _sections_built(srv, document: int) -> None:
    from provisa.compiler.naming import library_table_alias

    sql = f"SELECT document_id FROM policy.{library_table_alias(dt.SECTIONS, 'policy')}"
    deadline = asyncio.get_running_loop().time() + _FIRST_BUILD_SECONDS
    last = ""
    while True:
        async with httpx.AsyncClient(base_url=srv.base_url, timeout=120.0) as c:
            resp = await c.post("/data/sql", json={"sql": sql}, headers={"X-Provisa-Role": _ADMIN})
        last = resp.text
        if resp.status_code == 200 and document in {r["document_id"] for r in _rows(resp.json())}:
            return
        assert asyncio.get_running_loop().time() < deadline, (
            f"{sql} never answered with document {document}: {last}\n{srv.dump_stderr_debug()[-6000:]}"
        )
        await asyncio.sleep(2)


async def _links_built(srv, domain: str) -> None:
    """REQ-2281 (amended 2026-12-01): a link view's first build runs detached from the schema
    build that registered it, and a read of its stored rows before that build is recorded is
    refused (REQ-1920) -- the scanner may have written its mentions there first. Wait for the
    build; any other answer fails at once."""
    sql = f"SELECT entity FROM {domain}.{domain}_entity_links"
    deadline = asyncio.get_running_loop().time() + _FIRST_BUILD_SECONDS
    while True:
        async with httpx.AsyncClient(base_url=srv.base_url, timeout=120.0) as c:
            resp = await c.post("/data/sql", json={"sql": sql}, headers={"X-Provisa-Role": _ADMIN})
        if resp.status_code == 200:
            return
        assert "their build has no completion time" in resp.text, (
            f"{sql}: {resp.text}\n{srv.dump_stderr_debug()[-6000:]}"
        )
        assert asyncio.get_running_loop().time() < deadline, (
            f"{sql} was never built: {resp.text}\n{srv.dump_stderr_debug()[-6000:]}"
        )
        await asyncio.sleep(2)


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def scanned(tmp_path_factory):
    """The server, with the product entity built, both texts tagged and the scanner run."""
    from tests.integration.isolated_server import IsolatedServer

    work = tmp_path_factory.mktemp("entity_text_scan")
    db = work / "shop.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE products (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO products VALUES (1, 'Widget Pro')")
        conn.execute("CREATE TABLE manuals (id INTEGER PRIMARY KEY, name TEXT, body TEXT)")
        conn.executemany(
            "INSERT INTO manuals VALUES (?, ?, ?)",
            [
                (1, "Charging handbook", _MANUAL),
                (2, "Charging handbooks", "Keep away from water."),
            ],
        )
        conn.execute("CREATE TABLE sales_notes (id INTEGER PRIMARY KEY, body TEXT)")
        conn.execute("INSERT INTO sales_notes VALUES (1, ?)", (_NOTE,))
        conn.execute("CREATE TABLE issuers (id INTEGER PRIMARY KEY, name TEXT, cik TEXT)")
        conn.execute("INSERT INTO issuers VALUES (1, 'Orchard Holdings', '320193')")
        conn.execute("CREATE TABLE memos (id INTEGER PRIMARY KEY, body TEXT)")
        conn.executemany("INSERT INTO memos VALUES (?, ?)", [(1, _MEMO), (2, _ORDER)])
        conn.execute("CREATE TABLE customers (id INTEGER PRIMARY KEY, customer_email TEXT)")
        conn.execute("INSERT INTO customers VALUES (1, 'ann@example.com')")
    config = work / "entity_text_scan.yaml"
    config.write_text(yaml.safe_dump(_config(str(db))))
    srv = IsolatedServer(
        _ORG,
        engine="duckdb",
        config=str(config),
        control_plane="own",
        materialize_store_url=f"duckdb:///{work / 'store.duckdb'}",
    )
    srv.start(timeout=240)
    try:
        ids = await _table_ids(srv)
        # REQ-2281 (amended 2026-12-01): an entity is made from a term with a name or identifier
        # grounding. The catalog's name column is a name, an identifier of its table, so it is
        # grounded to the products' Class term, product, and follows it, never moved by hand
        # (REQ-2141, amended 2026-12-07); its name role is confirmed as the entity is made.
        terms = {t["name"]: t["id"] for t in await _send(srv, "GET", "/admin/glossary/terms")}
        cik = {"column_name": "cik", "role": "identifier", "key_space": "cik"}
        for name, table, rules, more, identifiers in (
            ("product", "products", {}, [], {}),
            ("manual", "manuals", {"fuzzy_threshold": 0.8}, [], {}),
            ("issuer", "issuers", {}, [cik], {"identifier": {"cik": ["digits_only"]}}),
        ):
            created = await _send(
                srv,
                "POST",
                "/admin/entities",
                {
                    "term_id": terms[name],
                    "sources": [
                        {"table_id": ids[table], **s}
                        for s in ({"column_name": "name", "role": "name"}, *more)
                    ],
                    "normalization": {"name": ["trim", "lowercase"], **identifiers},
                    **rules,
                },
            )
            assert created == {"name": name}, created
            refreshed = await _send(srv, "POST", f"/admin/entities/{name}/refresh")
            assert refreshed["scan"]["state"] == "built", refreshed
        document = await _add_policy(srv)
        await _send(
            srv,
            "PATCH",
            f"/admin/reference-library/documents/{document}",
            {"domains": ["policy", "crm"]},
        )
        await _sections_built(srv, document)
        ids = await _table_ids(srv)
        await _tag(srv, "natural_language:product", ids["sales_notes"], "body")
        await _tag(srv, "natural_language:product", ids["manuals"], "body")
        await _tag(srv, "natural_language:issuer", ids["memos"], "body")
        # REQ-2282 (amended 2026-12-02): organization, person, place and product add by default,
        # which runs the statistical model; this scenario is the phrase matching, so every type is
        # ignored and no model is loaded (the types' handling is covered with the model stubbed,
        # tests/unit/test_entity_text_builtin.py).
        saved = await _handle(srv)
        assert {t["handling"] for t in saved["types"]} == {"ignore"}, saved
        # How often it runs is taken at once, and listed beside the org's triggers.
        assert saved["interval_minutes"] == 45, saved
        answer = await _send(
            srv,
            "POST",
            "/admin/graphql",
            {"query": "{ scheduledTasks { kind everyMinutes nextRunAt } }"},
        )
        [scan] = [t for t in answer["data"]["scheduledTasks"] if t["kind"] == "text_scan"]
        assert scan["everyMinutes"] == 45 and scan["nextRunAt"] is not None, scan
        status = await _send(srv, "POST", "/admin/entity-text/scan", {})
        assert status["items"] and all(i["current"] for i in status["items"]), status
        for domain in ("sales", "policy", "crm", "finance"):
            await _links_built(srv, domain)
        yield srv, ids
    finally:
        srv.stop_process()


async def _links(srv, domain: str, role: str = _ADMIN) -> list[dict]:
    return await _sql(
        srv,
        "SELECT entity, hub_key, source_ref, raw_value, norm_value, score "
        f"FROM {domain}.{domain}_entity_links "
        "WHERE entity LIKE 'text:%' ORDER BY entity, hub_key",
        role,
    )


async def test_widget_pro_in_a_sales_note_is_a_scored_link_to_its_hub_row(scanned):
    srv, _ids = scanned
    [link] = await _links(srv, "sales")
    # REQ-2394: the scan and the build give the hub row one key, a random one.
    [key] = [r["hub_key"] for r in await _sql(srv, "SELECT hub_key FROM entities.product")]
    assert uuid.UUID(key).version == 4
    assert link == {
        "entity": "text:entity:product",
        "hub_key": key,
        "source_ref": "sales_notes.body",
        "raw_value": _NOTE,
        "norm_value": "widget pro",
        "score": 1.0,
    }


async def test_an_identifier_in_a_memo_links_to_the_record_holding_it(scanned):
    srv, _ids = scanned
    [issuer] = await _sql(srv, "SELECT hub_key FROM entities.issuer")
    links = await _links(srv, "finance")
    assert [(r["entity"], r["hub_key"], r["raw_value"], r["norm_value"]) for r in links] == [
        ("text:entity:issuer", issuer["hub_key"], _MEMO, "0000320193")
    ]


async def test_the_date_in_the_note_produces_no_link(scanned):
    srv, _ids = scanned
    assert [r["norm_value"] for r in await _links(srv, "sales")] == ["widget pro"]


async def test_a_policy_section_mentioning_customer_email_links_to_the_column(scanned):
    srv, ids = scanned
    key = f"{ids['customers']}.customer_email"
    links = [r for r in await _links(srv, "policy") if r["entity"] == "text:schema"]
    assert [(r["hub_key"], r["norm_value"], r["raw_value"]) for r in links] == [
        (key, "customer email", _POLICY)
    ]
    edges = (await _send(srv, "GET", "/admin/entity-text/edges"))["edges"]
    found = [e for e in edges if e["source_domain"] == "policy" and e["target_key"] == key]
    assert [(e["target_kind"], e["curation_state"], e["mentions"]) for e in found] == [
        ("column", "found", 1)
    ]


async def test_a_reader_who_cannot_read_the_notes_sees_no_link_from_them(scanned):
    srv, _ids = scanned
    assert await _links(srv, "sales", role="linker") == []
    assert len(await _links(srv, "sales")) == 1


async def test_a_manual_naming_widget_pro_has_a_mentions_edge_to_its_hub_row(scanned):
    # REQ-2281 rule 13: the edge carries the mention's span, spelling and score.
    srv, _ids = scanned
    edges = await _sql(
        srv,
        "SELECT from_key, type, to_key, origin, span, spelling, score, source_ref "
        "FROM catalog.catalog_entity_edges",
    )
    [manual] = await _sql(
        srv, "SELECT hub_key FROM entities.manual WHERE display_name = 'Charging handbook'"
    )
    [product] = await _sql(srv, "SELECT hub_key FROM entities.product")
    at = _MANUAL.index("Widget Pro")
    assert edges == [
        {
            "from_key": manual["hub_key"],
            "type": "MENTIONS",
            "to_key": product["hub_key"],
            "origin": "found",
            "span": f"{at}-{at + len('Widget Pro')}",
            "spelling": "Widget Pro",
            "score": 1.0,
            "source_ref": edges[0]["source_ref"],
        }
    ]
    walked = await _send(
        srv,
        "POST",
        "/data/cypher",
        {
            "query": "MATCH (m:Manual)-[:MENTIONS]->(p:Product) "
            "RETURN m.displayName AS manual, p.displayName AS product",
            "variables": {},
        },
    )
    assert [(r["manual"], r["product"]) for r in _rows(walked)] == [
        ("Charging handbook", "Widget Pro")
    ]


async def test_near_names_are_reviewed_as_aliases_and_a_decision_ends_the_suggestion(scanned):
    # REQ-2281 rule 12: nothing is applied until a steward decides.
    srv, _ids = scanned

    async def suggested() -> dict[str, dict]:
        review = await _send(srv, "GET", "/admin/entity-alias-review")
        return {s["alias"]: s for s in review["suggestions"] if s["entity"] == "manual"}

    # Tagging the manuals' text redefined their domain's link view and so the hub that reads it
    # (``mv.view_read.defined_through``), and the hub is built again detached from the schema build
    # (``views.first_builds``). Whether that build runs now or is done, the links stand whole: it
    # puts them in place in one step, scored candidates included.
    found = await suggested()
    assert set(found) == {"Charging handbook", "Charging handbooks"}
    one = found["Charging handbooks"]
    assert [o["canonical"] for o in one["options"]] == ["Charging handbook"]
    assert 0 < one["score"] < 1
    assert [(s["kind"], s["table_name"], s["column_name"]) for s in one["seen"]] == [
        ("fuzzy", "manuals", "name")
    ]
    assert (await _send(srv, "GET", "/admin/entities/manual"))["aliases"] == []
    item = {"entity": "manual", "alias": "Charging handbooks", "canonical": "Charging handbook"}
    assert await _send(srv, "POST", "/admin/entity-alias-review/accept", {"items": [item]}) == {
        "accepted": 1
    }
    # The alias is decided, and what it stands for is no alias of it.
    assert await suggested() == {}
    [alias] = (await _send(srv, "GET", "/admin/entities/manual"))["aliases"]
    assert (alias["alias"], alias["negative"]) == ("Charging handbooks", False)


async def test_the_first_name_approved_makes_a_term_and_an_entity_holding_it(scanned):
    # REQ-2282 (amended 2026-12-27, A TEXT ENTITY IS A TERM), REQ-2281 (ONE KIND OF ENTITY).
    srv, _ids = scanned
    await _found_in_the_policy(srv)
    listed = (await _send(srv, "GET", "/admin/entities"))["entities"]
    assert "organization" not in {e["name"] for e in listed}
    await _handle(srv, organization="review")
    decided = {
        "items": [{"entity": "text_organization", "norm_value": _NORTHGATE.lower()}],
        "decision": "keep",
    }
    assert await _send(srv, "POST", "/admin/entity-text/found-values/decide", decided) == {
        "decided": 1
    }
    await _handle(srv)

    listed = (await _send(srv, "GET", "/admin/entities"))["entities"]
    [entity] = [e for e in listed if e["name"] == "organization"]
    assert (entity["text_type"], entity["definition_generated"]) == ("organization", True)
    term = await _send(srv, "GET", f"/admin/glossary/terms/{entity['term_id']}")
    assert (term["entity"], term["domains"], term["is_abstract"]) == ("organization", ["*"], True)
    # The Ontology page's list and its search hold it, grounded by the names found in text.
    for path in ("/admin/glossary/terms", "/admin/glossary/terms?q=organiz"):
        [shown] = [t for t in await _send(srv, "GET", path) if t["id"] == entity["term_id"]]
        assert (shown["name"], shown["grounding"]) == ("organization", "grounded")

    refreshed = await _send(srv, "POST", "/admin/entities/organization/refresh")
    assert refreshed["scan"]["state"] == "built", refreshed
    rows = await _sql(srv, "SELECT hub_key, display_name FROM entities.organization")
    assert [r["display_name"] for r in rows] == [_NORTHGATE]

    # The name is searched for in prose from then on, and its record says where it was found.
    status = await _send(srv, "POST", "/admin/entity-text/scan", {})
    assert status["items"] and all(i["current"] for i in status["items"]), status
    key = rows[0]["hub_key"]
    record = await _send(srv, "GET", f"/admin/entities/organization/record?key={key}")
    # The policy belongs to two domains, and each owns a sections table holding its text.
    assert sorted((m["domain_id"], m["text"]) for m in record["mentions"]) == [
        ("crm", _POLICY),
        ("policy", _POLICY),
    ]
