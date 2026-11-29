# Copyright (c) 2026 Kenneth Stott
# Canary: 6f1d0b3a-8c2e-4d57-a9b4-3e7c5f2a1d68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1160, REQ-2116: a statement's lineage puts each transform on the edge that applies it.

The starthere demo's pet_store.users and pet_store.inquiries are both tables of the
inquiries-sqlite source (demo/named/starthere/config.yaml). A statement that projects users.name
twice, once as is and once through UPPER, has two edges from users.name: the plain one carries no
transform, the one into name_upper carries UPPER. Each base column's native hop is the sqlite
source's own table.
"""

from __future__ import annotations

from types import SimpleNamespace

from provisa.api.admin.lineage_router import statement_graph
from provisa.lineage.native import native_address, native_table, served

SQL = (
    "SELECT users.name, UPPER(users.name) AS name_upper, COUNT(inquiries.id) AS inquiry_count "
    'FROM "pet_store"."inquiries" JOIN "pet_store"."users" ON inquiries.user_id = users.id '
    "GROUP BY users.name"
)

_SQLITE = SimpleNamespace(
    id="inquiries-sqlite", type="sqlite", path="files/inquiries.sqlite", federation_hints={}
)


def _native(table: str, columns: list[str]):
    row = {
        "source_id": "inquiries-sqlite",
        "domain_id": "pet_store",
        "schema_name": "default",
        "table_name": table,
        "columns": [
            {"column_name": c, "alias": None, "path": None, "native_filter_type": None}
            for c in columns
        ],
    }
    address = native_address("sqlite", row, _SQLITE)
    return native_table(
        f"pet_store.{table}", _SQLITE, row, address, served(False, None, None, None)
    )


def _graph() -> dict:
    natives = [
        _native("users", ["id", "name"]),
        _native("inquiries", ["id", "user_id"]),
    ]
    return statement_graph(
        SQL,
        {},
        relations=["pet_store.users", "pet_store.inquiries"],
        natives=natives,
    ).to_dict()


def _named_ops(edge: dict) -> list[str]:
    return [o["name"] for o in edge["ops"] if o["kind"] not in ("identity", "constant")]


def test_upper_is_on_the_edge_into_name_upper_and_name_is_a_pass_through() -> None:
    edges = {(e["source"], e["target"]): e for e in _graph()["edges"]}
    assert _named_ops(edges[("pet_store.users.name", "name_upper")]) == ["UPPER"]
    assert _named_ops(edges[("pet_store.users.name", "name")]) == []
    assert _named_ops(edges[("pet_store.inquiries.id", "inquiry_count")]) == ["COUNT"]


def test_users_name_is_read_from_the_inquiries_sqlite_users_table() -> None:
    graph = _graph()
    nodes = {n["id"]: n for n in graph["nodes"]}
    feeds = [e["source"] for e in graph["edges"] if e["target"] == "pet_store.users.name"]
    assert len(feeds) == 1
    native = nodes[feeds[0]]
    assert (native["kind"], native["source_id"], native["source_table"], native["column"]) == (
        "native",
        "inquiries-sqlite",
        "users",
        "name",
    )
