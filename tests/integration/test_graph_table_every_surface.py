# Copyright (c) 2026 Kenneth Stott
# Canary: 726a632d-69f6-4f92-9d5e-76ee18d4a563
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2515: a GRAPH_TABLE is read over every surface SQL is, by the rights of whoever sends it: HTTP,
pgwire in the simple and the extended protocol with a bound value, Flight SQL, and in a view and a
materialized view, each beside the same joins written by hand.

One real server over a PostgreSQL source: customers, products and the purchases between them.
``reader`` reads the customers of one region, and no column ``email``."""

# Requirements: REQ-2515

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

import pytest
import sqlalchemy as sa

from tests.helpers import served_build
from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_ALL = ["org_admin", "owner", "reader"]

_DDL = [
    "CREATE TABLE public.customers (id integer PRIMARY KEY, name text, area text, email text)",
    "CREATE TABLE public.products (id integer PRIMARY KEY, name text)",
    "CREATE TABLE public.purchases (customer_id integer, product_id integer, qty integer, "
    "PRIMARY KEY (customer_id, product_id))",
    "INSERT INTO public.customers VALUES (1, 'Ada', 'EU', 'a@x'), (2, 'Bo', 'US', 'b@x'), "
    "(3, 'Cy', 'EU', 'c@x')",
    "INSERT INTO public.products VALUES (7, 'tea'), (8, 'jam')",
    "INSERT INTO public.purchases VALUES (1, 7, 2), (1, 8, 1), (2, 7, 4), (3, 7, 3)",
]

_GRAPH = (
    "SELECT * FROM GRAPH_TABLE (provisa_graph MATCH (c IS customers)-[p IS bought]->(x IS products)"
    "{where} COLUMNS (c.name, x.name AS product, p.qty)) AS g ORDER BY name, product"
)
_BY_HAND = (
    "SELECT c.name, x.name AS product, p.qty FROM sales.customers c "
    "JOIN sales.purchases p ON p.customer_id = c.id JOIN sales.products x ON p.product_id = x.id"
    "{where} ORDER BY name, product"
)
_WHERE = " WHERE p.qty >= {0}"
_OWNER = [
    {"name": "Ada", "product": "jam", "qty": 1},
    {"name": "Ada", "product": "tea", "qty": 2},
    {"name": "Bo", "product": "tea", "qty": 4},
    {"name": "Cy", "product": "tea", "qty": 3},
]
_ROWS = {"owner": _OWNER, "reader": [r for r in _OWNER if r["name"] != "Bo"]}


def _table(name: str, columns: dict[str, str], key: tuple[str, ...]) -> dict:
    return {
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": [
            {
                "name": column,
                "data_type": kind,
                "visible_to": ["org_admin", "owner"] if column == "email" else _ALL,
                **({"is_primary_key": True} if column in key else {}),
            }
            for column, kind in columns.items()
        ],
    }


@pytest.fixture(scope="module")
def server():
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "tables": [
                _table(
                    "customers",
                    {"id": "integer", "name": "text", "area": "text", "email": "text"},
                    ("id",),
                ),
                _table("products", {"id": "integer", "name": "text"}, ("id",)),
                _table(
                    "purchases",
                    {"customer_id": "integer", "product_id": "integer", "qty": "integer"},
                    ("customer_id", "product_id"),
                ),
            ],
            "relationships": [
                {
                    "id": "bought",
                    "source_table_id": "customers",
                    "target_table_id": "products",
                    "source_column": "id",
                    "target_column": "id",
                    "cardinality": "one-to-many",
                    "alias": "BOUGHT",
                    "via_table": "purchases",
                    "via_source_column": "customer_id",
                    "via_target_column": "product_id",
                    "via_label_source": "fixed",
                }
            ],
            "roles": [
                {
                    "id": role,
                    "description": "Test role.",
                    "capabilities": ["query_development", "full_results"],
                    "domain_access": ["sales"],
                }
                for role in ("owner", "reader")
            ],
            "rls_rules": [
                {
                    "table_id": "customers",
                    "role_id": "reader",
                    "filter": "area = 'EU'",
                    "description": "Test rule.",
                }
            ],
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
        yield boot
    finally:
        boot.cleanup()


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


def _http(boot, role: str, sql: str) -> list[dict]:
    status, text = _post(boot, role, "/data/sql", {"sql": sql})
    assert status == 200, text
    return json.loads(text)["data"]["sql"]


def _pgwire(boot, role: str, sql: str, *bound, **how) -> list[dict]:
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(
        host="127.0.0.1",
        port=boot.ports["pgwire"],
        user=role,
        password="provisa",
        dbname="provisa",
        connect_timeout=30,
        autocommit=True,
        row_factory=dict_row,
        cursor_factory=how.pop("cursors", psycopg.Cursor),
    ) as conn:
        return [dict(r) for r in conn.execute(sql, bound or None, **how).fetchall()]


def _flight_sql(boot, role: str, sql: str) -> list[dict]:
    import adbc_driver_flightsql.dbapi as flight_sql

    with (
        flight_sql.connect(
            f"grpc://127.0.0.1:{boot.ports['flight']}",
            db_kwargs={"adbc.flight.sql.rpc.call_header.x-provisa-role": role},
            autocommit=True,
        ) as conn,
        conn.cursor() as cursor,
    ):
        cursor.execute(sql)
        return cursor.fetch_arrow_table().to_pylist()


_SURFACES = {"http": _http, "pgwire": _pgwire, "flight sql": _flight_sql}


@pytest.mark.parametrize("role", _ROWS)
@pytest.mark.parametrize("surface", _SURFACES)
def test_each_surface_answers_the_rows_of_the_joins_by_hand(server, surface, role):
    read = _SURFACES[surface]
    assert read(server, role, _GRAPH.format(where="")) == _ROWS[role]
    assert read(server, role, _BY_HAND.format(where="")) == _ROWS[role]


@pytest.mark.parametrize("role", _ROWS)
def test_the_extended_protocol_binds_a_value_in_the_pattern(server, role):
    import psycopg

    for least in (1, 3):
        expected = [r for r in _ROWS[role] if r["qty"] >= least]
        for prepare in (False, True):
            bound = _GRAPH.format(where=_WHERE.format("$1"))
            assert (
                _pgwire(server, role, bound, least, prepare=prepare, cursors=psycopg.RawCursor)
                == expected
            )


def test_a_bound_value_is_bound_once_where_the_pattern_matches_two_ways(server):
    import psycopg

    said = (
        "SELECT * FROM GRAPH_TABLE (provisa_graph MATCH (n IS customers|products WHERE n.id >= $1) "
        "COLUMNS (n.id, n.name)) AS g ORDER BY id"
    )
    for least, ids in ((3, [3, 7, 8]), (8, [8])):
        rows = _pgwire(server, "owner", said, least, cursors=psycopg.RawCursor)
        assert [r["id"] for r in rows] == ids


def test_the_extended_protocol_is_given_the_same_refusal(server):
    import psycopg

    said = (
        "SELECT * FROM GRAPH_TABLE (provisa_graph MATCH (c IS customers WHERE c.id = $1)"
        "-[]->{1,2}(d) COLUMNS (c.id))"
    )
    with pytest.raises(psycopg.errors.FeatureNotSupported, match="GRAPH_TABLE: .*quantifier"):
        _pgwire(server, "owner", said, 1, cursors=psycopg.RawCursor)


@pytest.mark.parametrize("surface", _SURFACES)
def test_what_the_role_may_not_read_is_refused_by_name_on_each(server, surface):
    read = _SURFACES[surface]
    said = "SELECT * FROM GRAPH_TABLE (provisa_graph MATCH (c IS customers) COLUMNS (c.email))"
    assert len(read(server, "owner", said)) == 3
    with pytest.raises(Exception, match="c has no property email"):
        read(server, "reader", said)
    with pytest.raises(Exception, match="GRAPH_TABLE: .*quantifier"):
        read(
            server,
            "owner",
            "SELECT * FROM GRAPH_TABLE (provisa_graph MATCH (c IS customers)-[]->{1,2}(d) "
            "COLUMNS (c.id))",
        )


# ---- a declared graph -----------------------------------------------------------------------------

_DECLARED = """
CREATE PROPERTY GRAPH sales.{name}
  VERTEX TABLES (
    customers LABEL customer PROPERTIES (id, name, email),
    products LABEL product PROPERTIES (id, name AS title)
  )
  EDGE TABLES (
    purchases SOURCE customers DESTINATION products
      LABEL bought PROPERTIES (qty, qty * 2 AS twice)
  )
"""
_OF_DECLARED = (
    "SELECT * FROM GRAPH_TABLE (sales.{name} MATCH (c IS customer)-[p IS bought]->(x IS product) "
    "COLUMNS (c.name, x.title AS product, p.qty)) AS g ORDER BY name, product"
)


def _pgwire_change(boot, role: str, sql: str, **how) -> str:
    """Run a statement that answers no rows; its command tag."""
    import psycopg

    with psycopg.connect(
        host="127.0.0.1",
        port=boot.ports["pgwire"],
        user=role,
        password="provisa",
        dbname="provisa",
        connect_timeout=30,
        autocommit=True,
    ) as conn:
        cursor = conn.execute(sql, **how)
        assert cursor.description is None
        return cursor.statusmessage


@pytest.mark.parametrize("surface", ["http", "pgwire", "pgwire, prepared", "flight sql"])
def test_a_graph_is_declared_read_by_each_role_and_dropped_on_each(server, surface):
    name = "g_" + surface.replace(" ", "_").replace(",", "")
    prepared = surface == "pgwire, prepared"
    read = _pgwire if prepared else _SURFACES[surface]

    def change(role: str, sql: str) -> None:
        if not surface.startswith("pgwire"):
            assert read(server, role, sql) == []
            return
        tag = _pgwire_change(server, role, sql, prepare=prepared)
        assert tag == " ".join(sql.split()[:3])

    change("org_admin", _DECLARED.format(name=name))
    said = _OF_DECLARED.format(name=name)
    for role, rows in _ROWS.items():
        for where in _SURFACES.values():
            assert where(server, role, said) == rows
    hidden = f"SELECT * FROM GRAPH_TABLE (sales.{name} MATCH (c IS customer) COLUMNS (c.email))"
    assert len(read(server, "owner", hidden)) == 3
    with pytest.raises(Exception, match="email"):
        read(server, "reader", hidden)
    # A deployment with no sign-in, as this one is, asks no right of an HTTP or a Flight caller
    # (admin.capabilities.no_rights_asked); a pgwire caller is the role it signs in as.
    asked = (
        f"DROP PROPERTY GRAPH sales.{name}",
        _DECLARED.replace(", email", "").format(name="other"),
    )
    for refused in asked if surface.startswith("pgwire") else ():
        with pytest.raises(Exception, match="not dropped|not created"):
            change("reader", refused)
    with pytest.raises(Exception, match="already"):
        change("org_admin", _DECLARED.format(name=name))
    change("org_admin", f"DROP PROPERTY GRAPH sales.{name}")
    with pytest.raises(Exception, match="no property graph"):
        read(server, "owner", said)


def test_a_view_over_a_declared_graph_outlives_it(server):
    _pgwire_change(server, "org_admin", _DECLARED.format(name="viewed"))
    made = _view(server, "of_graph", _OF_DECLARED.format(name="viewed"), stored=False)
    assert made["success"], made
    _pgwire_change(server, "org_admin", "DROP PROPERTY GRAPH sales.viewed")
    for role, rows in _ROWS.items():
        assert _http(server, role, "SELECT * FROM of_graph ORDER BY name, product") == rows


def _admin(boot, mutation: str) -> dict:
    status, text = _post(
        boot,
        "org_admin",
        "/admin/graphql",
        {"query": f"mutation {{ {mutation} {{ success message }} }}"},
    )
    assert status == 200, text
    answer = json.loads(text)
    assert not answer.get("errors"), text
    (result,) = answer["data"].values()
    return result


def _view(boot, name: str, sql: str, *, stored: bool) -> dict:
    readers = json.dumps(_ALL)
    columns = ", ".join(
        f'{{name: "{column}", dataType: "{kind}", visibleTo: {readers}}}'
        for column, kind in (("name", "text"), ("product", "text"), ("qty", "integer"))
    )
    return _admin(
        boot,
        f'registerTable(input: {{sourceId: "__derived__", domainId: "sales", schemaName: "views", '
        f'tableName: "{name}", alias: "{name}", viewSql: {json.dumps(sql)}, '
        f"{'materialize: true, mvRefreshInterval: 3600, ' if stored else ''}columns: [{columns}]}})",
    )


@pytest.mark.parametrize("stored", [False, True], ids=["view", "materialized view"])
def test_a_view_holds_one_and_answers_as_the_view_of_its_joins(server, stored):
    kind = "kept" if stored else "read"
    statements = {f"{kind}_graph": _GRAPH, f"{kind}_joins": _BY_HAND}
    for name, sql in statements.items():
        body = sql.format(where="").removesuffix(" ORDER BY name, product")
        saved = _view(server, name, body, stored=stored)
        assert saved["success"], saved
        if stored:
            base = f"http://127.0.0.1:{server.ports['http']}"
            built = _admin(server, f'refreshMv(mvId: "{served_build(base, name)}")')
            assert built["success"], built
    for role in _ROWS:
        answers = []
        for name in statements:
            sql = f"SELECT name, product, qty FROM sales.{name} ORDER BY name, product"
            deadline = time.monotonic() + 120
            while True:
                status, text = _post(server, role, "/data/sql", {"sql": sql})
                if status == 200 or time.monotonic() > deadline:
                    break
                time.sleep(1)
            assert status == 200, text
            answers.append(json.loads(text)["data"]["sql"])
        assert answers[0] == answers[1]
        if role == "owner":
            assert answers[0] == _ROWS["owner"]


def test_a_view_that_names_what_the_graph_has_not_is_not_saved(server):
    refused = _view(
        server,
        "wrong",
        "SELECT * FROM GRAPH_TABLE (provisa_graph MATCH (c IS nope) COLUMNS (c.id)) AS g",
        stored=False,
    )
    assert not refused["success"] and "nope" in refused["message"]


def test_a_graph_over_a_join_no_relationship_makes_registers_it(server):
    """The model is built again with the relationship, and every read of it still answers."""
    _pgwire_change(
        server,
        "org_admin",
        "CREATE PROPERTY GRAPH sales.numbered VERTEX TABLES (customers, products) EDGE TABLES ("
        "purchases KEY (customer_id, product_id) SOURCE KEY (qty) REFERENCES customers (id) "
        "DESTINATION products)",
    )
    by_hand = (
        "SELECT c.name, x.name AS product FROM sales.purchases p JOIN sales.customers c "
        "ON p.qty = c.id JOIN sales.products x ON p.product_id = x.id ORDER BY name, product"
    )
    said = (
        "SELECT * FROM GRAPH_TABLE (sales.numbered MATCH (c IS customers)-[IS purchases]->"
        "(x IS products) COLUMNS (c.name, x.name AS product)) AS g ORDER BY name, product"
    )
    assert _http(server, "owner", said) == [
        {"name": "Ada", "product": "jam"},
        {"name": "Bo", "product": "tea"},
        {"name": "Cy", "product": "tea"},
    ]
    for role in _ROWS:
        assert _http(server, role, said) == _http(server, role, by_hand)
    _pgwire_change(server, "org_admin", "DROP PROPERTY GRAPH sales.numbered")
