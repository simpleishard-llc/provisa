# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 029cb08b-8b44-458c-9dda-306ddbc1dfbe
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: a relationship whose declared one side repeats values, on a real server (REQ-1652, amended
2026-11-06).

The ``test`` instance: an isolated server (DuckDB engine, its own control plane) over a SQLite
source. ``customers.code`` is no key of its table: two of its codes are on more than one row.
``orders`` references it many-to-one, ``customers`` holds the same link one-to-many, and ``orders``
references ``customers.id``, which repeats nothing. The checks run through the governed pipeline:
the admin reads how many values repeat, on the relationship and in Context Health, and no value; a
role that reads ``code`` masked is told the side was not checked, and its reads still answer.
"""

# Requirements: REQ-1652, REQ-2371

from __future__ import annotations

import sqlite3

import httpx
import pytest
import yaml

pytestmark = [pytest.mark.integration, pytest.mark.local_platform]

_ADMIN = "org_admin"
_CLERK = "clerk"


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer

    home = tmp_path_factory.mktemp("relationship_repeats")
    crm = sqlite3.connect(home / "crm.sqlite")
    crm.execute("CREATE TABLE customers (id INTEGER PRIMARY KEY, code TEXT)")
    crm.executemany(
        "INSERT INTO customers VALUES (?, ?)",
        [(1, "K-77"), (2, "K-77"), (3, "K-88"), (4, "K-88"), (5, "K-99"), (6, None), (7, None)],
    )
    crm.execute(
        "CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER, customer_code TEXT)"
    )
    crm.executemany("INSERT INTO orders VALUES (?, ?, ?)", [(1, 1, "K-77"), (2, 3, "K-88")])
    crm.commit()
    crm.close()
    readers = [_ADMIN, _CLERK]

    def column(name: str, data_type: str, **more) -> dict:
        return {"name": name, "data_type": data_type, "visible_to": readers, **more}

    def table(name: str, columns: list[dict]) -> dict:
        return {
            "source_id": "crm-db",
            "domain_id": "crm",
            "schema": "main",
            "table": name,
            "columns": columns,
        }

    def related(name: str, field: str, source: str, target: str, cardinality: str) -> dict:
        source_table, source_column = source.split(".")
        target_table, target_column = target.split(".")
        return {
            "id": name,
            "source_table_id": source_table,
            "source_column": source_column,
            "target_table_id": target_table,
            "target_column": target_column,
            "cardinality": cardinality,
            "relation_kind": "related",
            "alias": name.upper().replace("-", "_"),
            "graphql_alias": field,
        }

    config = {
        "auth": {"provider": "none"},
        "naming": {"domain_prefix": False, "rules": []},
        "domains": [{"id": "crm", "description": "CRM"}],
        "roles": [
            {
                "id": _CLERK,
                "description": "Clerk",
                "capabilities": ["query_development", "table_registration"],
                "domain_access": ["crm"],
            }
        ],
        "sources": [{"id": "crm-db", "type": "sqlite", "path": str(home / "crm.sqlite")}],
        "tables": [
            table(
                "customers",
                [
                    column("id", "integer", is_primary_key=True),
                    column(
                        "code",
                        "varchar",
                        masks=[
                            {"to": [_ADMIN], "mask": None},
                            {"to": None, "mask": {"type": "constant", "value": "***"}},
                        ],
                    ),
                ],
            ),
            table(
                "orders",
                [
                    column("id", "integer", is_primary_key=True),
                    column("customer_id", "integer"),
                    column("customer_code", "varchar"),
                ],
            ),
        ],
        "relationships": [
            related(
                "order-code", "byCode", "orders.customer_code", "customers.code", "many-to-one"
            ),
            related(
                "code-orders", "codeOrders", "customers.code", "orders.customer_code", "one-to-many"
            ),
            related("order-customer", "buyer", "orders.customer_id", "customers.id", "many-to-one"),
        ],
    }
    path = home / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    srv = IsolatedServer(
        "relationship_repeats", engine="duckdb", config=str(path), control_plane="own"
    )
    srv.start(timeout=240)
    try:
        yield srv
    finally:
        srv.stop_process()


def _get(srv, path: str, role: str) -> tuple[dict, str]:
    resp = httpx.get(f"{srv.base_url}{path}", headers={"X-Provisa-Role": role}, timeout=120)
    assert resp.status_code == 200, resp.text
    return resp.json(), resp.text


def test_a_relationship_says_how_many_values_its_one_side_repeats(server):
    def read(name: str) -> dict:
        return _get(server, f"/admin/relationships/{name}/repeats", _ADMIN)[0]

    # Two codes are each on two rows; the two rows with none repeat nothing.
    assert read("order-code") == {"repeats": [{"end": "target", "count": 2}], "unread": 0}
    assert read("code-orders") == {"repeats": [{"end": "source", "count": 2}], "unread": 0}
    assert read("order-customer") == {"repeats": [], "unread": 0}


def test_context_health_lists_each_such_relationship_and_no_value(server):
    found, text = _get(server, "/admin/relationships/suspicious", _ADMIN)
    listed = {
        f["relationships"][0]: (f["count"], f["sample"])
        for f in found["suspicious"]
        if f["check"] == "one_side_repeats"
    }
    assert listed == {"order-code": (2, []), "code-orders": (2, [])}
    assert found["unread"] == 0
    assert "K-77" not in text


def test_a_reader_of_the_masked_column_is_told_it_was_not_checked(server):
    read, _text = _get(server, "/admin/relationships/order-code/repeats", _CLERK)
    assert read == {"repeats": [], "unread": 1}
    found, _text = _get(server, "/admin/relationships/suspicious", _CLERK)
    assert [f for f in found["suspicious"] if f["check"] == "one_side_repeats"] == []
    assert found["unread"] == 2
