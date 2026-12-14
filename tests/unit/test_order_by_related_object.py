# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0c7b52-6f0e-4a7c-8f7d-2f1f3c9b6e84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A list ordered by a field of a related object (REQ-202, REQ-213, REQ-194): the rows come in the
order PostgreSQL gives a join written by hand. Each read runs on PostgreSQL, with and without an
index on the keys, and on DuckDB. The related object is read as its reader is served it: its row
rules and masks place the rows, never a value they hide."""

# Requirements: REQ-202, REQ-213, REQ-194, REQ-040, REQ-041

from __future__ import annotations

import json
import uuid
from typing import Any

import duckdb
import psycopg
import pytest
import sqlglot
from graphql import parse, validate

from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_rewrite import make_semantic_sql
from provisa.compiler.stage2 import GovernanceContext, governed_tree
from provisa.executor.drivers import postgresql as pgd
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler.nested_reads import mark_indexes
from provisa.transpiler.transpile import transpile, transpile_to_duckdb
from tests.unit.json_encoder.rows import serialize_rows

_TABLES = {
    "regions": [("id", "integer"), ("name", "varchar")],
    "customers": [
        ("id", "integer"),
        ("name", "varchar"),
        ("tier", "varchar"),
        ("region_id", "integer"),
    ],
    "orders": [
        ("id", "integer"),
        ("customer_id", "integer"),
        ("payer_id", "integer"),
        ("area_code", "varchar"),
        ("amount", "integer"),
    ],
    "areas": [("code", "varchar"), ("label", "varchar")],
    "referrals": [("order_id", "integer"), ("customer_id", "integer")],
    "items": [("id", "integer"), ("order_id", "integer"), ("maker_id", "integer")],
}
_IDS = {name: i for i, name in enumerate(_TABLES, 1)}
_ROWS = {
    "regions": [(1, "west"), (2, "east")],
    # dan's region is of no row, and cyd has none.
    "customers": [
        (1, "cyd", "a", None),
        (2, "ann", "b", 1),
        (3, "bob", "a", 2),
        (4, "dan", "b", 9),
    ],
    # Order 4 names no customer, and 6 one that is not there.
    "orders": [
        (1, 1, 2, "eu", 10),
        (2, 2, 3, "us", 20),
        (3, 3, 1, "eu", 20),
        (4, None, 2, "ap", 30),
        (5, 2, 4, None, 10),
        (6, 9, 1, "us", 30),
        (7, 4, 1, "eu", 10),
    ],
    # A to-one whose target repeats its key.
    "areas": [("eu", "zeta"), ("eu", "zeta"), ("us", "alpha")],
    "referrals": [(1, 3), (2, 2), (3, 1)],
    "items": [(1, 1, 1), (2, 1, 2), (3, 1, 3), (4, 2, 3), (5, 2, 2), (6, 1, None)],
}
_RELATIONSHIPS = [
    ("customers", "region_id", "regions", "id", "many-to-one", "region"),
    ("regions", "id", "customers", "region_id", "one-to-many", "customers"),
    ("orders", "customer_id", "customers", "id", "many-to-one", "customer"),
    ("orders", "payer_id", "customers", "id", "many-to-one", "payer"),
    ("orders", "area_code", "areas", "code", "many-to-one", "area"),
    ("orders", "id", "items", "order_id", "one-to-many", "items"),
    ("customers", "id", "orders", "customer_id", "one-to-many", "orders"),
    ("items", "maker_id", "customers", "id", "many-to-one", "maker"),
    ("items", "order_id", "orders", "id", "many-to-one", "order"),
]
_REFERRER = {
    "id": "referrer",
    "source_table_id": _IDS["orders"],
    "target_table_id": _IDS["customers"],
    "source_column": "id",
    "target_column": "id",
    "cardinality": "many-to-one",
    "alias": "referrer",
    "graphql_alias": "referrer",
    "via_table_id": _IDS["referrals"],
    "via_source_column": "order_id",
    "via_target_column": "customer_id",
    "via_label_source": "fixed",
}


def _model(
    source_type: str = "postgresql", *, hidden: str | None = None, convention: str | None = None
) -> tuple[Any, Any]:
    """The GraphQL schema and compilation context; ``hidden``: a customers column kept from the
    reader; ``convention``: every table's naming preset."""
    si = SchemaInput(
        tables=[
            {
                "id": _IDS[name],
                "source_id": "shop",
                "domain_id": "shop",
                "schema_name": "shop",
                "table_name": name,
                "relay_pagination": name == "orders",
                "gql_naming_convention": convention,
                "columns": [
                    {
                        "column_name": c,
                        "visible_to": [] if (name, c) == ("customers", hidden) else ["admin"],
                        "is_primary_key": c == "id",
                    }
                    for c, _ in cols
                ],
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
            for name, cols in _TABLES.items()
        ],
        relationships=[
            *(
                {
                    "id": f"{st}-{field}",
                    "source_table_id": _IDS[st],
                    "target_table_id": _IDS[tt],
                    "source_column": sc,
                    "target_column": tc,
                    "cardinality": card,
                    "alias": field,
                    "graphql_alias": field,
                }
                for st, sc, tt, tc, card, field in _RELATIONSHIPS
            ),
            _REFERRER,
        ],
        column_types={
            _IDS[t]: [ColumnMetadata(column_name=c, data_type=d, is_nullable=True) for c, d in cols]
            for t, cols in _TABLES.items()
        },
        naming_rules=[],
        role={"id": "admin", "capabilities": ["query_development"], "domain_access": ["*"]},
        domains=[{"id": "shop", "description": "Shop"}],
        source_types={"shop": source_type},
    )
    return generate_schema(si), build_context(si)


def _ddl() -> list[str]:
    made = ["CREATE SCHEMA shop"]
    for name, cols in _TABLES.items():
        made.append(f"CREATE TABLE shop.{name} ({', '.join(f'{c} {d}' for c, d in cols)})")
    return made


@pytest.fixture(scope="module")
def postgres(embedded_postgres):
    name = f"order_related_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")  # pyright: ignore[reportArgumentType]
        with psycopg.connect(embedded_postgres.dsn(), dbname=name, autocommit=True) as con:
            pgd._configure(con)
            for statement in _ddl():
                con.execute(statement)  # pyright: ignore[reportArgumentType]
            for table, rows in _ROWS.items():
                marks = ", ".join("%s" for _ in rows[0])
                with con.cursor() as cur:
                    cur.executemany(f"INSERT INTO shop.{table} VALUES ({marks})", rows)  # pyright: ignore[reportArgumentType]
            con.execute("SET search_path TO shop")
            yield con
        admin.execute(f"DROP DATABASE {name}")  # pyright: ignore[reportArgumentType]


@pytest.fixture(scope="module")
def duck():
    with duckdb.connect() as con:
        for statement in _ddl():
            con.execute(statement)
        for table, rows in _ROWS.items():
            marks = ", ".join("?" for _ in rows[0])
            con.executemany(f"INSERT INTO shop.{table} VALUES ({marks})", rows)
        yield con


def _compiled(model: tuple[Any, Any], query: str, **how: Any) -> Any:
    schema, ctx = model
    document = parse(query)
    refused = validate(schema, document)
    assert not refused, refused
    (root,) = compile_query(document, ctx, **how)
    return root


class _Reads:
    def __init__(self, postgres: Any, duck: Any) -> None:
        self.postgres, self._duck = postgres, duck

    def run(
        self,
        form: str,
        query: str,
        gov: GovernanceContext | None = None,
        model: tuple[Any, Any] | None = None,
        **how: Any,
    ) -> tuple[Any, list[tuple]]:
        if model is None:
            model = _model("mysql" if form == "duckdb" else "postgresql")
        root = _compiled(model, query, **how)
        sql = root.sql
        if gov is not None:
            tree = make_semantic_sql(root.statement_tree.copy(), model[1])
            sql = governed_tree(tree, gov, params=root.params).sql("postgres")
        if form == "duckdb":
            written = transpile_to_duckdb(sql, generated=True)
            return root, self._duck.execute(written, root.params).fetchall()
        keys = {(r[2], r[3]) for r in _RELATIONSHIPS} if form == "indexed" else set()
        told = mark_indexes(
            sqlglot.parse_one(sql, read="postgres"),
            {("shop", t): tuple((c,) for table, c in keys if table == t) for t in _TABLES},
        )
        written = transpile(told, "postgres", generated=True, json_build_object=True)
        if form == "indexed" and not how:
            # Each selected relationship is read per row of its parent (REQ-2404), in the same order.
            assert ("LATERAL" in written) == ('_read"' in sql), written
        cursor = psycopg.RawCursor(self.postgres)
        return root, cursor.execute(written, root.params).fetchall()

    def answer(self, form: str, query: str, *args: Any, **how: Any) -> list[dict]:
        root, rows = self.run(form, query, *args, **how)
        return serialize_rows(rows, root.columns, root.root_field, root.result_limit)["data"][
            root.root_field
        ]

    def by_hand(self, sql: str) -> list:
        return [r[0] for r in self.postgres.execute(sql).fetchall()]


@pytest.fixture
def reads(postgres, duck):
    return _Reads(postgres, duck)


def _listed(value: Any) -> list[dict]:
    return json.loads(value) if isinstance(value, str) else value


_FORMS = pytest.mark.parametrize("form", ["postgresql", "indexed", "duckdb"])
_PAGES = pytest.mark.parametrize(
    ("page", "paged"),
    [("", ""), (", limit: 3", " LIMIT 3"), (", limit: 3, offset: 2", " LIMIT 3 OFFSET 2")],
)

_JOINED = (
    "shop.orders o LEFT JOIN shop.customers c ON c.id = o.customer_id"
    " LEFT JOIN shop.regions r ON r.id = c.region_id"
    " LEFT JOIN shop.customers p ON p.id = o.payer_id"
    " LEFT JOIN (SELECT DISTINCT * FROM shop.areas) a ON a.code = o.area_code"
    " LEFT JOIN shop.referrals f ON f.order_id = o.id"
    " LEFT JOIN shop.customers w ON w.id = f.customer_id"
)
# (the order_by of orders, the ORDER BY a person writes for it over _JOINED).
_ORDERS = pytest.mark.parametrize(
    ("order_by", "order"),
    [
        ("[{customer: {name: asc}}, {id: asc}]", "c.name, o.id"),
        ("[{customer: {name: desc}}, {id: desc}]", "c.name DESC, o.id DESC"),
        ("[{customer: {name: desc_nulls_last}}, {id: asc}]", "c.name DESC NULLS LAST, o.id"),
        ("[{amount: desc}, {customer: {name: asc}}, {id: asc}]", "o.amount DESC, c.name, o.id"),
        # Two fields of one related object, about another term.
        (
            "[{customer: {tier: asc}}, {amount: asc}, {customer: {name: desc}}, {id: asc}]",
            "c.tier, o.amount, c.name DESC, o.id",
        ),
        ("[{customer: {tier: desc, name: asc}}, {id: asc}]", "c.tier DESC, c.name, o.id"),
        # Two relationships with one table.
        ("[{payer: {name: asc}}, {customer: {name: asc}}, {id: asc}]", "p.name, c.name, o.id"),
        # An object related to the related one, which may be missing at either step.
        ("[{customer: {region: {name: asc}}}, {id: asc}]", "r.name, o.id"),
        (
            "[{customer: {region: {name: desc}, name: desc}}, {id: asc}]",
            "r.name DESC, c.name DESC, o.id",
        ),
        # A target holding its key twice gives one value and repeats no row.
        ("[{area: {label: asc}}, {id: asc}]", "a.label, o.id"),
        # Reached through a junction.
        ("[{referrer: {name: asc}}, {id: asc}]", "w.name, o.id"),
    ],
)


@_FORMS
@_PAGES
@_ORDERS
@pytest.mark.parametrize(
    "selected", ["id", "id customer { name }", "id items { id }"], ids=["plain", "to-one", "list"]
)
def test_a_list_comes_in_the_order_of_the_related_object(
    reads, form, order_by, order, page, paged, selected
):
    kept = reads.by_hand(f"SELECT o.id FROM {_JOINED} ORDER BY {order}{paged}")
    got = reads.answer(form, f"{{ orders(order_by: {order_by}{page}) {{ {selected} }} }}")
    assert [o["id"] for o in got] == kept


@_FORMS
def test_a_where_is_held_beside_the_order(reads, form):
    got = reads.answer(
        form,
        '{ orders(where: {amount: {gte: 20}, customer: {tier: {in: ["a", "b"]}}},'
        " order_by: [{customer: {name: asc}}], limit: 5) { id } }",
    )
    assert [o["id"] for o in got] == [2, 3]


@_FORMS
@_PAGES
@pytest.mark.parametrize(
    ("order_by", "order"),
    [
        ("[{maker: {name: asc}}, {id: asc}]", "c.name, i.id"),
        ("[{maker: {name: desc_nulls_last}}]", "c.name DESC NULLS LAST"),
        ("[{maker: {region: {name: asc}}}, {id: desc}]", "r.name, i.id DESC"),
    ],
)
@pytest.mark.parametrize("selected", ["id", "id order { amount }", "id maker { orders { id } }"])
def test_a_nested_list_comes_in_the_order_of_the_related_object(
    reads, form, order_by, order, page, paged, selected
):
    got = reads.answer(
        form,
        f"{{ orders(order_by: [{{id: asc}}]) {{ id items(order_by: {order_by}{page})"
        f" {{ {selected} }} }} }}",
    )
    assert [o["id"] for o in got] == [1, 2, 3, 4, 5, 6, 7]
    for o in got:
        assert [i["id"] for i in _listed(o["items"])] == reads.by_hand(
            "SELECT i.id FROM shop.items i LEFT JOIN shop.customers c ON c.id = i.maker_id"
            f" LEFT JOIN shop.regions r ON r.id = c.region_id WHERE i.order_id = {o['id']}"
            f" ORDER BY {order}{paged}"
        )


@_FORMS
def test_a_list_at_each_level_has_its_own_order(reads, form):
    got = reads.answer(
        form,
        "{ customers(order_by: [{region: {name: asc}}, {id: asc}]) { id"
        " orders(order_by: [{payer: {name: asc}}, {id: asc}]) { id"
        " items(order_by: [{maker: {name: asc}}], limit: 2) { id } } } }",
    )
    assert [c["id"] for c in got] == [3, 2, 1, 4]
    orders = {c["id"]: _listed(c["orders"]) for c in got}
    assert {c: [o["id"] for o in held] for c, held in orders.items()} == {
        1: [1],
        2: [2, 5],
        3: [3],
        4: [7],
    }
    assert [i["id"] for i in _listed(orders[1][0]["items"])] == [2, 3]


@_FORMS
@_PAGES
def test_rows_answered_flat_come_in_the_order_of_the_related_objects(reads, form, page, paged):
    _, rows = reads.run(
        form,
        f"{{ orders(order_by: [{{customer: {{name: asc}}}}, {{id: asc}}]{page}) {{ id"
        " items(order_by: [{maker: {name: asc}}], limit: 2) { id } } }",
        flat=True,
    )
    kept = reads.by_hand(f"SELECT o.id FROM {_JOINED} ORDER BY c.name, o.id{paged}")
    held = {1: [2, 3], 2: [5, 4]}
    assert [tuple(r[:2]) for r in rows] == [(o, i) for o in kept for i in held.get(o, [None])]


# --- distinct_on ---------------------------------------------------------------------------


@_FORMS
@_PAGES
@pytest.mark.parametrize("selected", ["id", "id customer { name }", "id items { id }"])
def test_a_distinct_on_keeps_the_first_row_of_such_an_order(reads, form, page, paged, selected):
    kept = reads.by_hand(
        f"SELECT DISTINCT ON (o.amount) o.id FROM {_JOINED}"
        f" ORDER BY o.amount, c.name DESC NULLS LAST, o.id{paged}"
    )
    got = reads.answer(
        form,
        "{ orders(distinct_on: [amount],"
        f" order_by: [{{amount: asc}}, {{customer: {{name: desc_nulls_last}}}}]{page})"
        f" {{ {selected} }} }}",
    )
    assert [o["id"] for o in got] == kept


@_FORMS
@_PAGES
def test_a_nested_distinct_on_keeps_the_first_row_of_such_an_order(reads, form, page, paged):
    got = reads.answer(
        form,
        "{ customers(order_by: [{id: asc}]) { id orders(distinct_on: [amount],"
        f" order_by: [{{amount: asc}}, {{payer: {{name: desc}}}}]{page}) {{ id }} }} }}",
    )
    for c in got:
        assert [o["id"] for o in _listed(c["orders"])] == reads.by_hand(
            f"SELECT DISTINCT ON (o.amount) o.id FROM {_JOINED} WHERE o.customer_id = {c['id']}"
            f" ORDER BY o.amount, p.name DESC, o.id{paged}"
        )


@pytest.mark.parametrize("source_type", ["postgresql", "mysql"])
def test_a_related_field_leading_a_distinct_on_is_refused(source_type):
    with pytest.raises(ValueError, match="distinct_on columns must be the first columns"):
        _compiled(
            _model(source_type),
            "{ orders(distinct_on: [amount], order_by: [{customer: {name: asc}}, {amount: asc}])"
            " { id } }",
        )


# --- Governance ----------------------------------------------------------------------------


def _gov(*, rule: str | None = None, masked: bool = False) -> GovernanceContext:
    gov = GovernanceContext()
    gov.table_map = {n: i for t, i in _IDS.items() for n in (t, f"shop.{t}")}
    gov.all_columns = {_IDS[t]: list(cols) for t, cols in _TABLES.items()}
    gov.limit_ceiling = 10_000
    if rule is not None:
        gov.rls_rules = {_IDS["customers"]: rule}
    if masked:
        mask = MaskingRule(mask_type=MaskType.constant, value="***")
        gov.masking_rules = {(_IDS["customers"], "name"): (mask, "varchar")}
    return gov


_GOVERNED = pytest.mark.parametrize(
    ("query", "walk"),
    [
        ("{{ orders(order_by: [{{customer: {{name: asc}}}}, {{id: asc}}]{0}) {{ id }} }}", "root"),
        (
            "{{ orders(order_by: [{{customer: {{name: asc}}}}, {{id: asc}}]{0})"
            " {{ id items {{ id }} }} }}",
            "root",
        ),
        (
            "{{ orders(where: {{id: {{eq: 1}}}}) {{ items(order_by: [{{maker: {{name: asc}}}},"
            " {{id: asc}}]{0}) {{ id }} }} }}",
            "nested",
        ),
    ],
    ids=["root", "root-beside-a-list", "nested"],
)


def _placed(reads: _Reads, form: str, query: str, page: str, walk: str, gov: Any) -> list[int]:
    got = reads.answer(form, query.format(page), gov)
    return [r["id"] for r in (got if walk == "root" else _listed(got[0]["items"]))]


@_FORMS
@_GOVERNED
def test_a_related_row_withheld_by_a_rule_places_a_row_as_none_does(reads, form, query, walk):
    """ann (customer 2) is withheld: her orders sort among those of no customer."""
    gov = _gov(rule="name <> 'ann'")
    whole = [3, 1, 7, 2, 4, 5, 6] if walk == "root" else [3, 1, 2, 6]
    assert _placed(reads, form, query, "", walk, gov) == whole
    gov = _gov(rule="name <> 'ann'")
    assert _placed(reads, form, query, ", limit: 2, offset: 1", walk, gov) == whole[1:3]


@_FORMS
@_GOVERNED
def test_a_masked_related_field_places_rows_by_its_mask(reads, form, query, walk):
    """Every name reads alike, so the next term orders the rows that have one."""
    whole = [1, 2, 3, 5, 7, 4, 6] if walk == "root" else [1, 2, 3, 6]
    assert _placed(reads, form, query, "", walk, _gov(masked=True)) == whole
    paged = _placed(reads, form, query, ", limit: 2, offset: 1", walk, _gov(masked=True))
    assert paged == whole[1:3]


def test_a_field_the_reader_is_not_served_is_none_to_order_by():
    schema, _ = _model(hidden="tier")
    errors = validate(schema, parse("{ orders(order_by: [{customer: {tier: asc}}]) { id } }"))
    assert [e.message.split(".")[0] for e in errors] == [
        "Field 'tier' is not defined by type 'CustomersOrderBy'"
    ]


def test_the_statement_names_the_tables_it_orders_by():
    """The router, the operator's floor and the replicas are judged by the tables read."""
    root = _compiled(_model(), "{ orders(order_by: [{customer: {region: {name: asc}}}]) { id } }")
    assert root.table_ids == {_IDS["orders"], _IDS["customers"], _IDS["regions"]}


# --- The schema ----------------------------------------------------------------------------


def test_the_order_by_names_a_relationship_as_its_field_is_named():
    """Hasura's form: the relationship's own name, so two with one table are told apart."""
    schema, ctx = _model()
    fields = schema.type_map["OrdersOrderBy"].fields  # pyright: ignore[reportAttributeAccessIssue]
    to_one = {
        f for (t, f), j in ctx.joins.items() if t == "Orders" and j.cardinality != "one-to-many"
    }
    assert to_one == {"customer", "payer", "area", "referrer"}
    columns = {"id", "customerId", "payerId", "areaCode", "amount"}
    assert set(fields) == columns | to_one


@_FORMS
@pytest.mark.parametrize(
    ("convention", "query"),
    [
        (
            "hasura-default",
            "{ shop_orders(order_by: [{customer: {name: desc}}, {id: asc}], limit: 3) { id } }",
        ),
        (
            "hasura_graphql_default",
            "{ shopOrders(orderBy: [{customer: {name: DESC}}, {id: ASC}], limit: 3) { id } }",
        ),
    ],
)
def test_a_hasura_preset_table_is_ordered_by_hasuras_form(reads, form, convention, query):
    model = _model("mysql" if form == "duckdb" else "postgresql", convention=convention)
    kept = reads.by_hand(f"SELECT o.id FROM {_JOINED} ORDER BY c.name DESC, o.id LIMIT 3")
    assert [o["id"] for o in reads.answer(form, query, model=model)] == kept


def test_a_connection_refuses_the_order_by_name():
    """A cursor holds values of the rows' own columns."""
    with pytest.raises(ValueError, match="order_by cannot order these rows by 'customer'"):
        _compiled(
            _model(),
            "{ orders_connection(first: 2, order_by: [{customer: {name: asc}}])"
            " { edges { node { id } } } }",
        )
