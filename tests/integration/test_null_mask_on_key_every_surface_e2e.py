# Copyright (c) 2026 Kenneth Stott
# Canary: e68a9cd6-b50e-4461-964e-0a9340443248
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A NULL mask on a NOT NULL column is accepted, and every protocol that states whether a column is
nullable tells the readers it masks that it is (REQ-742, REQ-091, REQ-2131).

One real server, one table of two orders whose key ``id`` is NOT NULL:

* ``org_admin`` -- reads it in clear, and is told NOT NULL;
* ``from_file`` -- masked as NULL by the config file the server starts from;
* ``from_form`` -- in clear until a save over the admin API masks it as NULL.

Everything here lands on the TEST instance: a dedicated server on its own ports and database."""

# Requirements: REQ-742, REQ-091, REQ-2131

from __future__ import annotations

import json
import os
import xml.etree.ElementTree as ET

import pytest

from tests.integration.test_row_filter_every_transport import _http, _ok
from tests.integration.worker_boot_harness import WorkerBoot, _config, asked_again
from tests.openapi_rows import admits_null
from tests.unit.table_version import VERSIONS_QUERY, version_in

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_EDM = "{http://docs.oasis-open.org/odata/ns/edm}"
_NEW_ROLES = ["from_file", "from_form"]
_ROLES = ["org_admin", *_NEW_ROLES]


def _is_orders(type_name: str) -> bool:
    """Whether a GraphQL or OData type is the row of sales.orders, named with its domain."""
    return type_name.lower() == "s__orders"


def _graphql(boot, role: str) -> bool:
    answer = _ok(*_http(boot, role, "GET", "/data/introspection"))
    types = answer.get("data", answer)["__schema"]["types"]
    (orders,) = [t for t in types if _is_orders(t["name"])]
    (key,) = [f for f in orders["fields"] if f["name"] == "id"]
    return key["type"]["kind"] != "NON_NULL"


def _rest(boot, role: str) -> bool:
    spec = _ok(*_http(boot, role, "GET", "/data/rest/openapi.json?domains=sales"))
    return admits_null(spec, ("id", "region"))["id"]


def _jsonapi(boot, role: str) -> bool:
    spec = _ok(*_http(boot, role, "GET", "/data/jsonapi/openapi.json?domains=sales"))
    return admits_null(spec, ("id", "region"))["id"]


def _odata(boot, role: str) -> bool:
    status, body = _http(boot, role, "GET", "/data/odata/$metadata")
    assert status == 200, body
    entities = ET.fromstring(body).iter(f"{_EDM}EntityType")
    (orders,) = [e for e in entities if _is_orders(e.get("Name") or "")]
    (key,) = [p for p in orders.iter(f"{_EDM}Property") if p.get("Name") == "id"]
    return key.get("Nullable") != "false"


def _pgwire(boot, role: str) -> bool:
    import psycopg

    with psycopg.connect(
        host="127.0.0.1",
        port=boot.ports["pgwire"],
        user=role,
        password="provisa",
        dbname="provisa",
        autocommit=True,
        connect_timeout=30,
    ) as conn:
        [(listed,)] = conn.execute(
            "SELECT is_nullable FROM information_schema.columns "
            "WHERE table_schema = 'sales' AND table_name = 'orders' AND column_name = 'id'"
        ).fetchall()
        [(not_null,)] = conn.execute(
            "SELECT a.attnotnull FROM pg_catalog.pg_attribute a "
            "JOIN pg_catalog.pg_class c ON c.oid = a.attrelid "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'sales' AND c.relname = 'orders' AND a.attname = 'id'"
        ).fetchall()
    assert (listed == "YES") is not not_null, (listed, not_null)
    return listed == "YES"


def _flight_sql(boot, role: str) -> bool:
    import adbc_driver_flightsql.dbapi as flight_sql

    with flight_sql.connect(
        f"grpc://127.0.0.1:{boot.ports['flight']}",
        db_kwargs={"adbc.flight.sql.rpc.call_header.x-provisa-role": role},
    ) as conn:
        schema = conn.adbc_get_table_schema("orders", db_schema_filter="sales")
    return schema.field("id").nullable


_SURFACES = {
    "graphql": _graphql,
    "rest": _rest,
    "jsonapi": _jsonapi,
    "odata": _odata,
    "pgwire": _pgwire,
    "flight_sql": _flight_sql,
}


def _ids(boot, role: str) -> list:
    query = {"query": "{ s__orders { id region } }"}
    out = _ok(*asked_again(lambda: _http(boot, role, "POST", "/data/graphql", query)))
    assert "errors" not in out, out
    rows = out["data"]["s__orders"]
    assert {r["region"] for r in rows} == {"east", "west"}, rows
    return [r["id"] for r in rows]


def _admin(boot, query: str) -> dict:
    out = _ok(*_http(boot, "org_admin", "POST", "/admin/graphql", {"query": query}))
    assert "errors" not in out, out
    return out


def _mask_for(boot, roles: list[str]) -> None:
    version = version_in(_admin(boot, VERSIONS_QUERY), "sales-pg", "orders")
    visible = json.dumps(_ROLES)
    out = _admin(
        boot,
        'mutation { updateTable(input: {sourceId: "sales-pg", domainId: "sales", '
        f'version: {version}, schemaName: "public", tableName: "orders", columns: ['
        f'{{name: "id", visibleTo: {visible}, dataType: "integer", isPrimaryKey: true, masks: ['
        f'{{to: {json.dumps(roles)}, mask: {{type: "constant", value: null}}}}, {{}}]}}, '
        f'{{name: "region", visibleTo: {visible}, dataType: "varchar"}}]}}) '
        "{ success message } }",
    )
    assert out["data"]["updateTable"]["success"], out


@pytest.fixture(scope="module")
def server():
    base = _config(_PG_HOST, _PG_PORT, "unused")
    orders = base["tables"][0]
    for column in orders["columns"]:
        column["visible_to"] = _ROLES
    orders["columns"][0] |= {
        "is_primary_key": True,
        "masks": [
            {"to": ["from_file"], "mask": {"type": "constant", "value": None}},
            {"mask": None},
        ],
    }
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "tables": [orders],
            "roles": [
                {
                    "id": r,
                    "description": "Test role.",
                    "capabilities": ["query_development"],
                    "domain_access": ["*"],
                }
                for r in _NEW_ROLES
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


@pytest.mark.parametrize("surface", list(_SURFACES))
def test_a_null_mask_of_the_file_makes_the_key_nullable_to_its_readers(server, surface):
    nullable = _SURFACES[surface]
    assert _ids(server, "from_file") == [None, None]
    assert sorted(_ids(server, "org_admin")) == [1, 2]
    assert nullable(server, "from_file") is True
    assert nullable(server, "org_admin") is False


@pytest.mark.parametrize("surface", list(_SURFACES))
def test_a_null_mask_saved_over_the_admin_api_makes_the_key_nullable_to_its_readers(
    server, surface
):
    nullable = _SURFACES[surface]
    assert nullable(server, "from_form") is False
    _mask_for(server, _NEW_ROLES)
    try:
        assert _ids(server, "from_form") == [None, None]
        assert nullable(server, "from_form") is True
        assert nullable(server, "org_admin") is False
    finally:
        _mask_for(server, ["from_file"])
    assert sorted(_ids(server, "from_form")) == [1, 2]
