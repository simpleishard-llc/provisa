# Copyright (c) 2026 Kenneth Stott
# Canary: 208eeac8-3de6-4e14-87a0-0cb4c464f47b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The realcustomers demo's setup client (setup.yaml; scripts/run_demo_setup.py runs it against the
server the setup is run on): the customer and document entities, made as an Entities steward makes
them on the Entities page.

config.yaml declares the sources, tables, relationships and terms; an entity is not declared there.
Each table's key and name columns ground its Class term as the tables load (customers on customer,
documents on document, and billing.accounts.customer_id, which names a customer, on customer too).
This client checks each column grounds the entity's term, confirms each grounding's role, makes the
entity and builds it:

  customer  crm.customers.customer_name its name; billing.accounts.customer_id an attribute, so an
            account is a source row, one row with its CRM record through the identity
            relationship IS_CUSTOMER
  document  support.documents.title its name

A row is located by its table's key, and an integer key column (crm.customers.customer_id,
support.documents.document_id) is never a grounding (REQ-2281 amended 2026-12-02: there is no
surrogate role).

Environment: PROVISA_URL (the server, from run_demo_setup.py).
"""

from __future__ import annotations

import os
import sys

import httpx

URL = os.environ["PROVISA_URL"]
ADMIN = {"X-Provisa-Role": "org_admin"}

#: Each entity's groundings: the column, its role, and an attribute's name and survivorship rule.
ENTITIES: dict[str, list[dict[str, str]]] = {
    "customer": [
        {"domain": "crm", "table": "customers", "column": "customer_name", "role": "name"},
        {
            "domain": "billing",
            "table": "accounts",
            "column": "customer_id",
            "role": "attribute",
            "key_space": "customer_id",
            "survivorship": "most_complete",
        },
    ],
    "document": [
        {"domain": "support", "table": "documents", "column": "title", "role": "name"},
    ],
}


def _ok(response: httpx.Response, what: str) -> dict | list:
    if response.status_code != 200:
        raise SystemExit(f"{what}: HTTP {response.status_code}: {response.text}")
    return response.json()


def _tables(client: httpx.Client) -> dict[tuple[str, str], int]:
    out = _ok(
        client.post("/admin/graphql", json={"query": "{ tables { id domainId tableName } }"}),
        "tables",
    )
    if "errors" in out:
        raise SystemExit(f"tables: {out['errors']}")
    return {(t["domainId"], t["tableName"]): t["id"] for t in out["data"]["tables"]}


def _term_id(client: httpx.Client, name: str) -> int:
    terms = _ok(client.get("/admin/glossary/terms", params={"q": name}), f"term {name}")
    [term] = [t for t in terms if t["name"] == name]
    return term["id"]


def _grounds(client: httpx.Client, table_id: int, column: str, term_id: int) -> None:
    """The column's ref is on the entity's term: the table load put it there."""
    held = _ok(
        client.get("/admin/glossary/ref", params={"table_id": table_id, "column_name": column}),
        f"term of {table_id}.{column}",
    )
    if held["id"] != term_id:
        raise SystemExit(f"{table_id}.{column} grounds {held['name']!r}, not the entity's term")


def build(client: httpx.Client, entity: str, tables: dict[tuple[str, str], int]) -> None:
    term_id = _term_id(client, entity)
    sources = []
    for g in ENTITIES[entity]:
        table_id = tables[(g["domain"], g["table"])]
        _grounds(client, table_id, g["column"], term_id)
        sources.append(
            {
                "table_id": table_id,
                "column_name": g["column"],
                "role": g["role"],
                "key_space": g.get("key_space"),
                "survivorship": g.get("survivorship"),
            }
        )
    made = _ok(
        client.post("/admin/entities", json={"term_id": term_id, "sources": sources}),
        f"entity {entity}",
    )
    if made != {"name": entity}:
        raise SystemExit(f"entity {entity}: {made}")
    built = _ok(client.post(f"/admin/entities/{entity}/refresh"), f"refresh {entity}")
    if built["scan"]["state"] != "built":
        raise SystemExit(f"refresh {entity}: {built}")
    print(f"entity {entity}: built", flush=True)


def main() -> int:
    with httpx.Client(base_url=URL, headers=ADMIN, timeout=600) as client:
        tables = _tables(client)
        for entity in ENTITIES:
            build(client, entity, tables)
    return 0


if __name__ == "__main__":
    sys.exit(main())
