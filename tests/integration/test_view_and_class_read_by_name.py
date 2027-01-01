# Copyright (c) 2026 Kenneth Stott
# Canary: 0c9f2d17-5b48-4e6a-9d33-a1e7f4c82515
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2163, REQ-2515: a view, a Class over it and a GRAPH_TABLE over either, read on one real server.

``sales.legacy`` stores ``key`` under the name ``id``, and ``id`` under the name ``seq_no``: a name
resolved twice is another column's. Each rule withholds its row, and each value is its own column's,
through a view of that view, through the Class it is grounded in, and at an edge that ends at it."""

# Requirements: REQ-2163, REQ-2515

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

import pytest
import sqlalchemy as sa

from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_ROLES = ["owner", "class_ruled", "view_ruled", "both_ruled", "over_ruled", "reader", "key_hidden"]
_ALL = ["org_admin", *_ROLES]

_DDL = [
    "CREATE TABLE public.customers (id integer PRIMARY KEY, area text, email text, seq integer)",
    "CREATE TABLE public.sold (id integer PRIMARY KEY, customer_id integer)",
    "INSERT INTO public.customers VALUES (1, 'EU', 'a@x', 11), (2, 'US', 'b@x', 12), "
    "(3, 'EU', 'c@x', 13)",
    "INSERT INTO public.sold VALUES (100, 1), (101, 2), (102, 3)",
]
_CUSTOMERS = {"id": "integer", "area": "text", "email": "text", "seq": "integer"}


def _table(name: str, columns: dict[str, str], key: tuple[str, ...], **more) -> dict:
    aliases = more.pop("aliases", {})
    hidden = more.pop("hidden", {})
    return {
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": [
            {
                "name": column,
                "data_type": kind,
                "visible_to": [r for r in _ALL if r not in hidden.get(column, ())],
                **({"is_primary_key": True} if column in key else {}),
                **({"alias": aliases[column]} if column in aliases else {}),
            }
            for column, kind in columns.items()
        ],
        **more,
    }


def _view(name: str, sql: str, columns: dict[str, str], key: tuple[str, ...] = (), **more) -> dict:
    derived = {"source_id": "__derived__", "schema": "views", "view_sql": sql}
    return _table(name, columns, key, **derived, **more)


_TABLES = [
    _table("customers", _CUSTOMERS, ("id",), hidden={"email": ("reader",)}),
    _table("sold", {"id": "integer", "customer_id": "integer"}, ("id",)),
    _view(
        "legacy",
        "SELECT id * 1 AS key, seq * 1 AS id, id * 1 AS cno, upper(area) AS area "
        "FROM sales.customers",
        {"key": "integer", "id": "integer", "cno": "integer", "area": "text"},
        ("cno",),
        aliases={"key": "id", "id": "seq_no"},
        hidden={"key": ("key_hidden",)},
        class_term="ledger",
    ),
    _view(
        "over_legacy",
        "SELECT cno AS n, seq_no AS s FROM sales.legacy",
        {"n": "integer", "s": "integer"},
        ("n",),
    ),
    _view("every_column", "SELECT * FROM sales.customers", _CUSTOMERS, ("id",)),
    _view(
        "said_in_capitals",
        'SELECT id AS "Id", area FROM sales.customers',
        {"id": "integer", "area": "text"},
    ),
    _view(
        "registered_in_capitals",
        "SELECT id AS Id, area FROM sales.customers",
        {"Id": "integer", "area": "text"},
    ),
]


def _rule(role: str, condition: str, **on: str) -> dict:
    return {**on, "role_id": role, "filter": condition, "description": "Test rule."}


_RULES = [
    _rule("both_ruled", "cno > 0", table_id="legacy"),
    _rule("view_ruled", "cno <> 2", table_id="legacy"),
    _rule("over_ruled", "s <> 12", table_id="over_legacy"),
    _rule("reader", "area = 'EU'", table_id="customers"),
]


@pytest.fixture(scope="module")
def server():
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "tables": _TABLES,
            "glossary_terms": [
                {"name": "id", "definition": "The key.", "domains": ["sales"]},
                {"name": "ledger", "definition": "A ledger.", "domains": ["sales"]},
            ],
            "relationships": [
                {
                    "id": "legacy_of",
                    "source_table_id": "sold",
                    "target_table_id": "legacy",
                    "source_column": "customer_id",
                    "target_column": "cno",
                    "cardinality": "many-to-one",
                    "alias": "LEGACY_OF",
                }
            ],
            "roles": [
                {
                    "id": role,
                    "description": "Test role.",
                    "capabilities": ["query_development", "full_results", "glossary_read"],
                    "domain_access": ["sales"],
                }
                for role in _ROLES
            ],
            "rls_rules": _RULES,
        },
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        for ddl in _DDL:
            conn.execute(sa.text(ddl))
    engine.dispose()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        _bind_the_property(boot)
        for role in ("class_ruled", "both_ruled"):
            _rule_on_the_class(boot, role)
        yield boot
    finally:
        boot.cleanup()


def _bind_the_property(boot) -> None:
    """Have the Class give the column stored as ``id`` as its property ``id``: a rule on Classes
    names what every table of the ontology has. The Class then gives that column's values under the
    name the view has another column registered by."""
    refs = _records(boot, "org_admin", "SELECT table_name, table_id FROM ontology._term_refs")
    terms = _records(boot, "org_admin", "SELECT id, name FROM ontology._terms")
    move = {
        "table_id": next(ref["table_id"] for ref in refs if ref["table_name"] == "legacy"),
        "column_name": "id",
        "to_term_id": next(term["id"] for term in terms if term["name"] == "id"),
        "confirm_tag_loss": ["identifier"],
        "carry_tags": True,
    }
    status, text = _post(boot, "org_admin", "/admin/glossary/refs/move", move)
    assert status == 200, text


def _rule_on_the_class(boot, role: str) -> None:
    """A rule on a Class is saved once the model that has the Class is served."""
    rule = (
        'mutation { upsertRlsRule(input: {domainId: "ontology", '
        f'roleId: "{role}", filterExpr: "id <> 12", description: "Test rule."}}) '
        "{ success message } }"
    )
    status, text = _post(boot, "org_admin", "/admin/graphql", {"query": rule})
    assert status == 200 and json.loads(text)["data"]["upsertRlsRule"]["success"], text
    deadline = time.monotonic() + 60
    while len(_rows(boot, role, "SELECT id FROM ontology.ledger")) == 3:
        assert time.monotonic() < deadline, f"the rule of {role} withholds no row"
        time.sleep(1)


def _sent(boot, role: str, sql: str) -> tuple[int, str]:
    return _post(boot, role, "/data/sql", {"sql": sql})


def _post(boot, role: str, path: str, body: dict) -> tuple[int, str]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}{path}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-provisa-role": role},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


def _records(boot, role: str, sql: str) -> list[dict]:
    status, text = _sent(boot, role, sql)
    assert status == 200, text
    return json.loads(text)["data"]["sql"]


def _rows(boot, role: str, sql: str) -> list[tuple]:
    return sorted(tuple(row.values()) for row in _records(boot, role, sql))


_LEDGER = [(11, "EU"), (12, "US"), (13, "EU")]
_WITHOUT_TWO = [_LEDGER[0], _LEDGER[2]]


@pytest.mark.parametrize(
    ("role", "rows"),
    [
        ("owner", _LEDGER),
        ("class_ruled", _WITHOUT_TWO),
        ("view_ruled", _WITHOUT_TWO),
        ("both_ruled", _WITHOUT_TWO),
    ],
)
def test_a_class_gives_and_judges_the_column_its_property_is_bound_to(server, role, rows):
    assert _rows(server, role, "SELECT id, area FROM ontology.ledger") == rows
    edge = (
        "SELECT * FROM GRAPH_TABLE (provisa_graph MATCH (n IS {label})<-[IS legacy_of]-(o IS sold) "
        "COLUMNS (n.{number}, n.area)) g"
    )
    assert _rows(server, role, edge.format(label="ledger", number="id")) == rows
    held = _LEDGER if role == "class_ruled" else rows
    if role != "both_ruled":  # its rule on the view itself withholds no row
        assert _rows(server, role, edge.format(label="legacy", number="seq_no")) == held


def test_a_view_of_the_view_gives_and_judges_its_own_columns(server):
    sql = "SELECT n, s FROM sales.over_legacy"
    assert _rows(server, "owner", sql) == [(1, 11), (2, 12), (3, 13)]
    assert _rows(server, "over_ruled", sql) == [(1, 11), (3, 13)]


def test_a_star_view_is_read_without_the_base_column_a_reader_is_not_served(server):
    assert _rows(server, "reader", "SELECT id FROM sales.every_column") == [(1,), (3,)]
    assert _rows(server, "reader", "SELECT count(*) AS n FROM sales.every_column") == [(2,)]
    assert _rows(server, "reader", "SELECT * FROM sales.every_column") == [
        (1, "EU", 11),
        (3, "EU", 13),
    ]
    graph = "SELECT * FROM GRAPH_TABLE (provisa_graph MATCH (v IS every_column) COLUMNS (v.seq)) g"
    assert _rows(server, "reader", graph) == [(11,), (13,)]


@pytest.mark.parametrize("view", ["said_in_capitals", "registered_in_capitals"])
def test_a_name_registered_in_another_letter_case_refuses_no_read(server, view):
    areas = [("EU",), ("EU",), ("US",)]
    assert _rows(server, "owner", f"SELECT area FROM sales.{view}") == areas
    assert _rows(server, "owner", f"SELECT * FROM sales.{view}") == [
        (1, "EU"),
        (2, "US"),
        (3, "EU"),
    ]


def test_a_column_not_served_is_never_another_under_its_name(server):
    status, text = _sent(server, "key_hidden", "SELECT id, seq_no FROM sales.legacy")
    assert status == 400 and "id" in text
