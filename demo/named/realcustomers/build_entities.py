# Copyright (c) 2026 Kenneth Stott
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

config.yaml declares the sources, tables, relationships and terms. A column's term and an entity are
not declared there, so this client grounds each column to its entity's term (the glossary's move of
a column to a term), confirms each grounding's role, makes the entity and builds it:

  customer  crm.customers.customer_id and billing.accounts.customer_id surrogates, one row through
            the identity relationship IS_CUSTOMER; crm.customers.customer_name and
            billing.accounts.account_name names
  document  support.documents.document_id a surrogate; support.documents.title its name

Environment: PROVISA_URL (the server, from run_demo_setup.py).
"""

from __future__ import annotations

import os
import sys

import httpx

URL = os.environ["PROVISA_URL"]
ADMIN = {"X-Provisa-Role": "org_admin"}

#: Each entity's groundings: (domain, table, column, role).
ENTITIES: dict[str, list[tuple[str, str, str, str]]] = {
    "customer": [
        ("crm", "customers", "customer_id", "surrogate"),
        ("crm", "customers", "customer_name", "name"),
        ("billing", "accounts", "customer_id", "surrogate"),
        ("billing", "accounts", "account_name", "name"),
    ],
    "document": [
        ("support", "documents", "document_id", "surrogate"),
        ("support", "documents", "title", "name"),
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


def _ground(client: httpx.Client, table_id: int, column: str, term_id: int) -> None:
    """The column's ref moved to the term, unless it is the term's already (a key column's term is
    derived from its name: customer_id reaches customer)."""
    held = _ok(
        client.get("/admin/glossary/ref", params={"table_id": table_id, "column_name": column}),
        f"term of {table_id}.{column}",
    )
    if held["id"] == term_id:
        return
    moved = _ok(
        client.post(
            "/admin/glossary/refs/move",
            json={"table_id": table_id, "column_name": column, "to_term_id": term_id},
        ),
        f"move {table_id}.{column}",
    )
    if moved.get("ok") is not True or "requested" in moved:
        raise SystemExit(f"move {table_id}.{column}: {moved}")


def build(client: httpx.Client, entity: str, tables: dict[tuple[str, str], int]) -> None:
    term_id = _term_id(client, entity)
    sources = []
    for domain, table, column, role in ENTITIES[entity]:
        table_id = tables[(domain, table)]
        _ground(client, table_id, column, term_id)
        sources.append({"table_id": table_id, "column_name": column, "role": role})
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
