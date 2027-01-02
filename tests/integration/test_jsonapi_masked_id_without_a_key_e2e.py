# Copyright (c) 2027 Kenneth Stott
# Canary: 3c71d9e4-58ab-4f06-9d2c-b60e8a17f543
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""JSON:API rows whose id is masked as NULL, where no key says so: a table that declares no primary
key, and plain views over it with one and without (REQ-742, REQ-1929).

One real server and one table of two orders. ``nulled`` reads ``id`` as NULL; ``org_admin`` reads
it in clear. Everything here lands on the TEST instance: a dedicated server on its own ports and
database."""

# Requirements: REQ-742, REQ-1929, REQ-2131

from __future__ import annotations

import json
import os

import pytest

from tests.integration.test_row_filter_every_transport import _http, _ok
from tests.integration.worker_boot_harness import WorkerBoot, _config

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_ROLES = ["org_admin", "nulled"]
_TABLES = ["orders", "orders_view", "orders_keyed_view", "orders_view_again"]


def _view(name: str, body: str, *, key: bool) -> dict:
    return {
        "source_id": "__derived__",
        "domain_id": "sales",
        "schema": "views",
        "table": name,
        "view_sql": body,
        "materialize": False,
        "columns": [
            {"name": "id", "data_type": "integer", "visible_to": _ROLES, "is_primary_key": key},
            {"name": "region", "data_type": "varchar", "visible_to": _ROLES},
        ],
    }


@pytest.fixture(scope="module")
def server():
    orders = _config(_PG_HOST, _PG_PORT, "unused")["tables"][0]
    for column in orders["columns"]:
        column["visible_to"] = _ROLES
    orders["columns"][0]["masks"] = [
        {"to": ["nulled"], "mask": {"type": "constant", "value": None}},
        {"mask": None},
    ]
    over_orders = "SELECT id, region FROM sales.orders"
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "tables": [
                orders,
                _view("orders_view", over_orders, key=False),
                _view("orders_keyed_view", over_orders, key=True),
                _view("orders_view_again", "SELECT id, region FROM sales.orders_view", key=False),
            ],
            "roles": [
                {
                    "id": "nulled",
                    "description": "Test role.",
                    "capabilities": ["query_development"],
                    "domain_access": ["*"],
                }
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _rows(boot, role: str, table: str) -> dict[str, str]:
    """Each resource's region by its id."""
    data = _ok(*_http(boot, role, "GET", f"/data/jsonapi/sales/{table}"))["data"]
    assert len({d["id"] for d in data}) == len(data) == 2, data
    return {d["id"]: d["attributes"]["region"] for d in data}


@pytest.mark.parametrize("table", _TABLES)
def test_the_masked_role_gets_one_id_for_each_row_and_no_lookup(server, table):
    rows = _rows(server, "nulled", table)
    assert set(rows) == {"0", "1"}
    assert set(rows.values()) == {"east", "west"}
    for resource in ("0", "1", "null"):
        status, body = _http(server, "nulled", "GET", f"/data/jsonapi/sales/{table}/{resource}")
        assert status == 404, body
        detail = json.loads(body)["errors"][0]["detail"]
        assert "offers no single-resource lookup" in detail


@pytest.mark.parametrize("table", _TABLES)
def test_a_role_without_the_mask_is_answered_by_the_id(server, table):
    assert _rows(server, "org_admin", table) == {"1": "east", "2": "west"}
    one = _ok(*_http(server, "org_admin", "GET", f"/data/jsonapi/sales/{table}/2"))["data"]
    assert (one["id"], one["attributes"]["region"]) == ("2", "west")
