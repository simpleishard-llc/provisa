# Copyright (c) 2026 Kenneth Stott
# Canary: 0f6c2d1e-5a3b-4e8f-9c7d-2b1a4e6f8d90
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2116: lineage reaches below the registered table to the source itself.

Each source column gains one native node beneath it: the raw field as its source reads it, with
the source and, where the source has them, the schema and table it is read from, and the renaming
on the way. The node shows whenever its registered column does; the box's detail (address, how
the table is served) is source configuration, shown only to a user with source registration.
Nothing secret is copied.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from provisa.api.admin import lineage_router
from provisa.api.admin.lineage_router import _role_seeds, lineage_graph_for
from provisa.lineage.native import (
    native_address,
    native_table,
    natives_payload,
    served,
    sql_column_name,
    with_native_hop,
)
from provisa.lineage.graph import LineageGraph, Node

CUSTOMERS = {
    "source_id": "crm",
    "domain_id": "sales",
    "schema_name": "openapi",
    "table_name": "customers",
    "columns": [
        {"column_name": "id", "alias": None, "path": None, "native_filter_type": None},
        {"column_name": "postalCode", "alias": None, "path": None, "native_filter_type": None},
        {"column_name": "_nf_limit", "alias": None, "path": None, "native_filter_type": "int"},
    ],
}
ENDPOINT = {
    "method": "GET",
    "path": "/v2/customers",
    "default_params": {"region": "eu", "api_key": "${secret:CRM_KEY}"},
    "response_root": "data.items",
}


def _source(type_: str = "openapi", **kw) -> SimpleNamespace:
    return SimpleNamespace(
        id=kw.pop("id", "crm"),
        type=type_,
        path=kw.pop("path", None),
        federation_hints=kw.pop("federation_hints", {}),
        mapping=kw.pop("mapping", {}),
    )


def _customers_native(**served_kw):
    address = native_address("openapi", CUSTOMERS, _source(), endpoint=ENDPOINT)
    return native_table(
        "sales.customers",
        _source(federation_hints={"brand": "stripe", "client_secret": "s3cr3t"}),
        CUSTOMERS,
        address,
        served(**served_kw) if served_kw else served(False, None, None, None),
    )


def test_an_openapi_table_is_read_from_its_operation_and_row_location() -> None:
    native = _customers_native()
    assert native.address == (
        ("operation", "GET /v2/customers"),
        ("parameters", "api_key, region=eu"),
        ("rows", "data.items"),
    )
    # The raw field is the API's own name; the registered column its SQL name.
    fields = {f.raw: (f.column, f.rename) for f in native.fields}
    assert fields == {"id": ("id", None), "postalCode": ("postal_code", "naming")}


def test_a_native_node_names_its_source_object() -> None:
    pets = {
        "source_id": "pg",
        "schema_name": "public",
        "table_name": "pets",
        "columns": [{"column_name": "id", "alias": None, "path": None, "native_filter_type": None}],
    }
    address = native_address("postgresql", pets, _source("postgresql", id="pg"))
    native = native_table(
        "pet_store.pets",
        _source("postgresql", id="pg"),
        pets,
        address,
        served(False, None, None, None),
    )
    graph = LineageGraph()
    graph.add_node(
        Node(id="pet_store.pets.id", column="id", relation="pet_store.pets", kind="source")
    )
    with_native_hop(graph, [native])
    node = next(n for n in graph.to_dict()["nodes"] if n["kind"] == "native")
    assert (node["source_id"], node["source_schema"], node["source_table"], node["column"]) == (
        "pg",
        "public",
        "pets",
        "id",
    )
    # Every other node keeps the shape it had.
    assert "source_id" not in next(n for n in graph.to_dict()["nodes"] if n["kind"] == "source")


def test_a_source_without_a_schema_or_table_names_none() -> None:
    graph = LineageGraph()
    graph.add_node(
        Node(
            id="sales.customers.postal_code",
            column="postal_code",
            relation="sales.customers",
            kind="source",
        )
    )
    with_native_hop(graph, [_customers_native()])
    node = next(n for n in graph.to_dict()["nodes"] if n["kind"] == "native")
    assert (node["source_id"], node["source_schema"], node["source_table"]) == ("crm", None, None)


@pytest.mark.parametrize(
    ("stype", "table", "expected"),
    [
        ("mongodb", {"schema_name": "shop", "table_name": "orders"}, ("shop", "orders")),
        ("elasticsearch", {"schema_name": "x", "table_name": "logs"}, (None, "logs")),
        ("python", {"schema_name": "x", "table_name": "forecast"}, (None, None)),
        ("snowflake", {"schema_name": "RAW", "table_name": "PETS"}, ("RAW", "PETS")),
    ],
)
def test_each_kind_of_source_names_its_schema_and_table(stype, table, expected) -> None:
    table = {**table, "columns": []}
    address = native_address(stype, table, _source(stype))
    native = native_table("d.t", _source(stype), table, address, served(False, None, None, None))
    assert (native.source_schema, native.source_table) == expected


def test_the_view_reading_postal_code_reaches_the_raw_field() -> None:
    sql = "SELECT postal_code FROM sales.report"
    views = [("sales.report", "SELECT c.postal_code FROM sales.customers c")]
    out = lineage_graph_for(
        sql, {}, views=views, natives=[_customers_native()], relations=["sales.customers"]
    )
    native_id = "native:sales.customers.postalCode"
    nodes = {n["id"]: n for n in out["nodes"]}
    assert nodes[native_id]["kind"] == "native"
    assert nodes[native_id]["column"] == "postalCode"
    edge = next(e for e in out["edges"] if e["source"] == native_id)
    assert edge["target"] == "sales.customers.postal_code"
    assert edge["ops"] == [{"name": "naming", "kind": "rename", "args": []}]
    box = out["natives"]["native:sales.customers"]
    assert box["source"] == "crm" and box["type"] == "openapi"
    assert box["served"] == {"mode": "virtual"}


def test_without_source_registration_the_graph_starts_at_the_table() -> None:
    sql = "SELECT c.postal_code FROM sales.customers c"
    out = lineage_graph_for(sql, {}, natives=[], relations=["sales.customers"])
    assert all(n["kind"] != "native" for n in out["nodes"])
    assert out["natives"] == {}


def test_the_box_detail_is_withheld_from_a_user_without_source_registration(monkeypatch) -> None:
    monkeypatch.setattr(lineage_router, "has_capability_request", lambda request, cap: False)
    graph = LineageGraph()
    graph.add_node(
        Node(
            id="sales.customers.postal_code",
            column="postal_code",
            relation="sales.customers",
            kind="source",
        )
    )
    with_native_hop(graph, [_customers_native()])
    assert lineage_router._natives_for(object(), graph, [_customers_native()]) == {}
    monkeypatch.setattr(lineage_router, "has_capability_request", lambda request, cap: True)
    assert set(lineage_router._natives_for(object(), graph, [_customers_native()])) == {
        "native:sales.customers"
    }


def test_credentials_and_secret_references_are_never_copied() -> None:
    box = _customers_native().to_dict()
    assert box["hints"] == {"brand": "stripe"}
    flat = repr(box)
    assert "s3cr3t" not in flat and "CRM_KEY" not in flat and "${" not in flat
    files = native_address(
        "csv",
        {"schema_name": "main", "table_name": "t", "file_glob": None},
        _source("csv", path="https://user:pw@files.example.com/a.csv?sig=abc"),
    )
    assert files == (("path", "https://files.example.com/a.csv"),)


def test_a_replica_says_its_freshness_and_last_load() -> None:
    loaded = datetime(2026, 10, 20, 9, 0, tzinfo=timezone.utc)
    due = datetime(2026, 10, 20, 10, 0, tzinfo=timezone.utc)
    assert served(True, 3600, loaded, due) == {
        "mode": "replica",
        "cache_ttl": 3600,
        "last_load": "2026-10-20T09:00:00+00:00",
        "next_load": "2026-10-20T10:00:00+00:00",
    }


@pytest.mark.parametrize(
    ("stype", "table", "kw", "expected"),
    [
        (
            "mongodb",
            {"schema_name": "shop", "table_name": "orders"},
            {},
            (("database", "shop"), ("collection", "orders")),
        ),
        ("elasticsearch", {"schema_name": "x", "table_name": "logs"}, {}, (("index", "logs"),)),
        (
            "kafka",
            {"schema_name": "x", "table_name": "clicks"},
            {"topic": "web.clicks"},
            (("topic", "web.clicks"),),
        ),
        ("python", {"schema_name": "x", "table_name": "forecast"}, {}, (("function", "forecast"),)),
        (
            "parquet",
            {"schema_name": "main", "table_name": "s", "file_glob": "*.parquet"},
            {},
            (("path", "/data/supplies"), ("files", "*.parquet")),
        ),
        (
            "graphql_remote",
            {"schema_name": "graphql", "table_name": "issues"},
            {
                "graphql": {
                    "field_name": "issues",
                    # As graphql_remote.mapper writes it: each argument's name and GraphQL type.
                    "required_args": [
                        {"name": "owner", "gql_type": "String!"},
                        {"name": "repo", "gql_type": "String!"},
                    ],
                    "rows_path": "nodes",
                }
            },
            (("field", "issues"), ("arguments", "owner, repo"), ("rows", "nodes")),
        ),
        (
            "postgresql",
            {"schema_name": "public", "table_name": "pets"},
            {},
            (("table", "public.pets"),),
        ),
    ],
)
def test_each_kind_of_source_names_its_own_address(stype, table, kw, expected) -> None:
    assert native_address(stype, table, _source(stype, path="/data/supplies"), **kw) == expected


def test_a_field_path_and_an_alias_are_renames() -> None:
    table = {
        "columns": [
            {
                "column_name": "zip",
                "alias": None,
                "path": "address.zip",
                "native_filter_type": None,
            },
            {"column_name": "nm", "alias": "name", "path": None, "native_filter_type": None},
        ]
    }
    native = native_table("s.t", _source("mongodb"), table, (), served(False, None, None, None))
    assert [(f.raw, f.column, f.rename) for f in native.fields] == [
        ("address.zip", "zip", "path"),
        ("nm", "name", "alias"),
    ]


def test_a_statement_names_a_base_table_by_its_bare_name() -> None:
    graph = LineageGraph()
    graph.add_node(
        Node(id="customers.postal_code", column="postal_code", relation="customers", kind="source")
    )
    with_native_hop(graph, [_customers_native()])
    assert "native:sales.customers.postalCode" in graph.nodes


def test_a_registered_column_is_named_as_a_view_reads_it() -> None:
    row = {
        "domain_id": "sales",
        "table_id": 1,
        "table_name": "customers",
        "column_name": "postalCode",
        "alias": None,
    }
    seeds, _ = _role_seeds([row], None, set())
    assert seeds == {"sales.customers.postal_code"}
    assert sql_column_name({"column_name": "x", "alias": "y"}) == "y"


def _sqlite_native(table_name: str) -> object:
    table = {
        "source_id": "inquiries-sqlite",
        "schema_name": "default",
        "table_name": table_name,
        "columns": [{"column_name": "id", "alias": None, "path": None, "native_filter_type": None}],
    }
    source = _source("sqlite", id="inquiries-sqlite")
    address = native_address("sqlite", table, source)
    return native_table(
        f"pet_store.{table_name}", source, table, address, served(False, None, None, None)
    )


def test_each_table_of_one_source_is_its_own_box_titled_by_source_and_table() -> None:
    natives = [_sqlite_native("users"), _sqlite_native("inquiries")]
    graph = LineageGraph()
    for name in ("users", "inquiries"):
        graph.add_node(
            Node(
                id=f"pet_store.{name}.id", column="id", relation=f"pet_store.{name}", kind="source"
            )
        )
    with_native_hop(graph, natives)
    boxes = natives_payload(graph, natives)
    assert {rel: box["title"] for rel, box in boxes.items()} == {
        "native:pet_store.users": "inquiries-sqlite · users",
        "native:pet_store.inquiries": "inquiries-sqlite · inquiries",
    }
    # Each native field lands in the table it is read from, not in its sibling's.
    edges = {(e.source, e.target) for e in graph.edges}
    assert ("native:pet_store.users.id", "pet_store.users.id") in edges
    assert ("native:pet_store.inquiries.id", "pet_store.inquiries.id") in edges


def test_an_openapi_box_is_titled_by_its_operation() -> None:
    assert _customers_native().to_dict()["title"] == "crm · GET /v2/customers"


@pytest.mark.parametrize(
    ("stype", "table", "kw", "expected"),
    [
        ("mongodb", {"schema_name": "shop", "table_name": "orders"}, {}, "src · orders"),
        ("elasticsearch", {"schema_name": "x", "table_name": "logs"}, {}, "src · logs"),
        (
            "kafka",
            {"schema_name": "x", "table_name": "c"},
            {"topic": "web.clicks"},
            "src · web.clicks",
        ),
        ("python", {"schema_name": "x", "table_name": "forecast"}, {}, "src · forecast"),
        (
            "parquet",
            {"schema_name": "main", "table_name": "s", "file_glob": "*.parquet"},
            {},
            "src · *.parquet",
        ),
        (
            "csv",
            {"schema_name": "main", "table_name": "s", "file_glob": None},
            {},
            "src · /data/a.csv",
        ),
        (
            "graphql_remote",
            {"schema_name": "graphql", "table_name": "issues"},
            {"graphql": {"field_name": "issues"}},
            "src · issues",
        ),
        ("postgresql", {"schema_name": "public", "table_name": "pets"}, {}, "src · pets"),
    ],
)
def test_each_kind_of_box_is_titled_by_its_source_and_native_name(
    stype, table, kw, expected
) -> None:
    table = {**table, "columns": []}
    source = _source(stype, id="src", path="/data/a.csv")
    address = native_address(stype, table, source, **kw)
    native = native_table("d.t", source, table, address, served(False, None, None, None))
    assert native.to_dict()["title"] == expected


def test_a_logs_box_is_titled_by_the_glob_its_mapping_names() -> None:
    table = {"schema_name": "main", "table_name": "system", "columns": []}
    source = _source("logs", id="syslog", mapping={"glob": "/var/log/system.log*"})
    address = native_address("logs", table, source)
    assert address == (("files", "/var/log/system.log*"),)
    native = native_table("ops.system", source, table, address, served(False, None, None, None))
    assert native.to_dict()["title"] == "syslog · /var/log/system.log*"
