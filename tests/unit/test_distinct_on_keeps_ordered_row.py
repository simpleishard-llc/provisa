# Copyright (c) 2026 Kenneth Stott
# Canary: 0b6f3f0a-5c1e-4f0e-9a1d-6f2d7c84e5b1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A list's distinct_on keeps the first row of each value in the order asked for, whichever source
holds the table (REQ-213, REQ-2251). What it keeps is what PostgreSQL keeps of a DISTINCT ON
written by hand: each read runs on PostgreSQL in the source's own DISTINCT ON, and on DuckDB with
the rows numbered, as a source with no DISTINCT ON is read. Rows the order ties are told apart by
the table's key, so both forms keep the same one."""

# Requirements: REQ-213, REQ-2251, REQ-654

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
from provisa.transpiler.transpile import transpile, transpile_to_duckdb
from tests.unit.json_encoder.rows import serialize_rows

_TABLES = {
    "customers": [("id", "integer"), ("name", "varchar")],
    "orders": [
        ("id", "integer"),
        ("customer_id", "integer"),
        ("region", "varchar"),
        ("status", "varchar"),
        ("amount", "integer"),
    ],
}
_IDS = {"customers": 1, "orders": 2}
_ROWS = {
    "customers": [(1, "ann"), (2, "bob"), (3, "cyd")],
    # Written out of the order of their ids, so a form that takes the first it meets is seen.
    "orders": [
        (2, 1, "eu", "new", 20),
        (1, 1, "eu", "done", 10),
        (4, 2, "us", "new", None),
        (3, 1, "us", "done", 10),
        (6, 2, None, "new", 5),
        (5, 2, "us", "new", 30),
        (8, 1, "eu", None, 20),
        (7, 2, None, "done", 5),
        (9, 1, "ap", "new", 1),
    ],
}


def _model(source_type: str, *, computed: bool = False) -> tuple[Any, Any]:
    columns = {t: list(cols) for t, cols in _TABLES.items()}
    if computed:
        columns["orders"].append(("owed", "integer"))
    si = SchemaInput(
        tables=[
            {
                "id": _IDS[name],
                "source_id": "shop",
                "domain_id": "shop",
                "schema_name": "shop",
                "table_name": name,
                "enable_aggregates": True,
                "enable_group_by": True,
                "columns": [
                    {"column_name": c, "visible_to": ["admin"], "is_primary_key": c == "id"}
                    for c, _ in cols
                ],
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
            for name, cols in columns.items()
        ],
        relationships=[
            {
                "id": field,
                "source_table_id": _IDS[st],
                "target_table_id": _IDS[tt],
                "source_column": sc,
                "target_column": tc,
                "cardinality": card,
                "alias": field,
                "graphql_alias": field,
            }
            for st, sc, tt, tc, card, field in [
                ("customers", "id", "orders", "customer_id", "one-to-many", "orders"),
                ("orders", "customer_id", "customers", "id", "many-to-one", "customer"),
            ]
        ],
        column_types={
            _IDS[t]: [ColumnMetadata(column_name=c, data_type=d, is_nullable=True) for c, d in cols]
            for t, cols in columns.items()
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
    name = f"distinct_on_{uuid.uuid4().hex[:8]}"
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
    """A query's answer from each form: the source's DISTINCT ON, and the numbered rows."""

    def __init__(self, postgres: Any, duck: Any) -> None:
        self.postgres, self._duck = postgres, duck

    def run(self, form: str, query: str, gov: GovernanceContext | None = None, **how: Any) -> tuple:
        model = _model("postgresql" if form == "native" else "mysql", computed=gov is not None)
        root = _compiled(model, query, **how)
        sql = root.sql
        if gov is not None:
            tree = make_semantic_sql(root.statement_tree.copy(), model[1])
            sql = governed_tree(tree, gov, params=root.params).sql("postgres")
        if form == "native":
            cursor = psycopg.RawCursor(self.postgres)
            written = transpile(sql, "postgres", generated=True, json_build_object=True)
            return root, cursor.execute(written, root.params).fetchall()
        assert not sql.startswith("SELECT DISTINCT ON")
        written = transpile_to_duckdb(sql, generated=True)
        return root, self._duck.execute(written, root.params).fetchall()

    def answer(self, form: str, query: str, gov: GovernanceContext | None = None) -> list[dict]:
        root, rows = self.run(form, query, gov)
        return serialize_rows(rows, root.columns, root.root_field, root.result_limit)["data"][
            root.root_field
        ]

    def by_hand(self, sql: str) -> list:
        return [r[0] for r in self.postgres.execute(sql).fetchall()]


@pytest.fixture
def reads(postgres, duck):
    return _Reads(postgres, duck)


_FORMS = pytest.mark.parametrize("form", ["native", "numbered"])

# (the arguments, the DISTINCT ON a person writes for them). The key ends each one's order.
_ASKED = [
    ("distinct_on: [region], order_by: [{region: asc}, {id: desc}]", "(region)", "region, id DESC"),
    ("distinct_on: [region], order_by: [{region: desc}, {id: asc}]", "(region)", "region DESC, id"),
    (
        "distinct_on: [region], order_by: [{region: asc}, {amount: desc}, {id: asc}]",
        "(region)",
        "region, amount DESC, id",
    ),
    (
        "distinct_on: [region], "
        "order_by: [{region: desc_nulls_last}, {amount: desc_nulls_last}, {id: desc}]",
        "(region)",
        "region DESC NULLS LAST, amount DESC NULLS LAST, id DESC",
    ),
    (
        "distinct_on: [region], "
        "order_by: [{region: asc_nulls_first}, {amount: asc_nulls_first}, {id: desc}]",
        "(region)",
        "region NULLS FIRST, amount NULLS FIRST, id DESC",
    ),
    # Rows the order ties, and no order at all: the key tells them apart.
    (
        "distinct_on: [region], order_by: [{region: asc}, {amount: desc}]",
        "(region)",
        "region, amount DESC, id",
    ),
    ("distinct_on: [region], order_by: [{region: desc}]", "(region)", "region DESC, id"),
    ("distinct_on: [region]", "(region)", "region, id"),
    # Two columns, the order leading with them in either order or with one of them.
    (
        "distinct_on: [region, status], order_by: [{status: desc}, {region: asc}, {id: desc}]",
        "(region, status)",
        "status DESC, region, id DESC",
    ),
    (
        "distinct_on: [region, status], order_by: [{status: desc}]",
        "(region, status)",
        "status DESC, region, id",
    ),
    (
        "distinct_on: [region, status], order_by: [{region: asc}, {region: desc}, {status: asc}]",
        "(region, status)",
        "region, status, id",
    ),
]
_PAGES = [("", ""), (", limit: 2", " LIMIT 2"), (", limit: 2, offset: 1", " LIMIT 2 OFFSET 1")]


@_FORMS
@pytest.mark.parametrize(("page", "paged"), _PAGES)
@pytest.mark.parametrize(("args", "on", "order"), _ASKED)
def test_a_list_keeps_the_rows_postgresql_keeps(reads, form, args, on, order, page, paged):
    kept = reads.by_hand(
        f"SELECT DISTINCT ON {on} id FROM shop.orders WHERE id < 9 ORDER BY {order}{paged}"
    )
    where = "where: {id: {lt: 9}}"
    got = reads.answer(form, f"{{ orders({args}, {where}{page}) {{ id }} }}")
    assert [o["id"] for o in got] == kept


@_FORMS
def test_the_reported_read(reads, form):
    got = reads.answer(
        form,
        "{ orders(where: {id: {lt: 5}}, distinct_on: [region],"
        " order_by: [{region: asc}, {id: desc}]) { id } }",
    )
    assert [o["id"] for o in got] == [2, 4]


@_FORMS
@pytest.mark.parametrize(("page", "paged"), _PAGES)
@pytest.mark.parametrize(
    "selected",
    [
        "id customer { name }",  # a to-one, read as one value of the row
        "number: id customer { orders(order_by: [{id: asc}]) { id } }",
        "amount id",
    ],
)
def test_a_list_keeps_the_same_rows_whatever_it_selects(reads, form, selected, page, paged):
    """The order and the distinct columns are the table's, selected or not."""
    kept = reads.by_hand(
        "SELECT DISTINCT ON (region) id FROM shop.orders ORDER BY region, amount DESC, id" + paged
    )
    got = reads.answer(
        form,
        "{ orders(distinct_on: [region], order_by: [{region: asc}, {amount: desc}]"
        f"{page}) {{ {selected} }} }}",
    )
    assert [o["number" if "number" in o else "id"] for o in got] == kept
    for order in got:
        if "customer" in order and "name" in order["customer"]:
            (held,) = [o for o in _ROWS["orders"] if o[0] == order["id"]]
            assert order["customer"] == {"name": dict(_ROWS["customers"])[held[1]]}


@_FORMS
def test_a_field_renamed_as_another_column_does_not_order_the_rows(reads, form):
    """``id`` and ``region`` of the order are the table's, not the answer's of those names."""
    kept = reads.by_hand(
        "SELECT DISTINCT ON (o.region) o.id FROM shop.orders o ORDER BY o.region, o.id DESC"
    )
    got = reads.answer(
        form,
        "{ orders(distinct_on: [region], order_by: [{region: asc}, {id: desc}])"
        " { id: amount region: status number: id } }",
    )
    assert [o["number"] for o in got] == kept


@_FORMS
def test_a_where_on_a_relationship_is_held_before_the_rows_are_chosen(reads, form):
    kept = reads.by_hand(
        "SELECT DISTINCT ON (region) o.id FROM shop.orders o JOIN shop.customers c"
        " ON c.id = o.customer_id WHERE c.name = 'ann' ORDER BY region, o.id DESC"
    )
    got = reads.answer(
        form,
        '{ orders(where: {customer: {name: {eq: "ann"}}}, distinct_on: [region],'
        " order_by: [{region: asc}, {id: desc}]) { id } }",
    )
    assert [o["id"] for o in got] == kept


@_FORMS
def test_a_list_beside_a_relationship_read_row_by_row(reads, form):
    """Flat rows: the orders are chosen, then each is joined to its customer's orders."""
    root, rows = reads.run(
        form,
        "{ orders(distinct_on: [region], order_by: [{region: asc}, {amount: desc}], limit: 2)"
        " { id customer { orders(distinct_on: [status], order_by: [{status: asc}]) { id } } } }",
        flat=True,
    )
    assert "LATERAL" in root.sql
    kept = reads.by_hand(
        "SELECT DISTINCT ON (region) id FROM shop.orders ORDER BY region, amount DESC, id LIMIT 2"
    )
    of_ann = reads.by_hand(
        "SELECT DISTINCT ON (status) id FROM shop.orders WHERE customer_id = 1 ORDER BY status, id"
    )
    assert list(dict.fromkeys(r[0] for r in rows)) == kept
    assert [sorted(r[-1] for r in rows if r[0] == i) for i in kept] == [sorted(of_ann)] * 2


@_FORMS
@pytest.mark.parametrize(("page", "paged"), _PAGES)
@pytest.mark.parametrize(("args", "on", "order"), _ASKED)
def test_a_relationship_keeps_the_rows_postgresql_keeps(reads, form, args, on, order, page, paged):
    got = reads.answer(
        form,
        f"{{ customers(order_by: [{{id: asc}}]) {{ id orders({args}{page}) {{ id }} }} }}",
    )
    assert [c["id"] for c in got] == [1, 2, 3]
    for customer in got:
        listed = customer["orders"]
        held = json.loads(listed) if isinstance(listed, str) else listed
        assert [o["id"] for o in held] == reads.by_hand(
            f"SELECT DISTINCT ON {on} id FROM shop.orders WHERE customer_id = {customer['id']}"
            f" ORDER BY {order}{paged}"
        )


@_FORMS
@pytest.mark.parametrize(("page", "paged"), _PAGES)
@pytest.mark.parametrize(
    ("args", "order"),
    [
        ("order_by: [{groupKey: {region: desc}}, {aggregate: {count: desc}}]", "1 DESC, 3 DESC, 2"),
        ("order_by: [{groupKey: {region: asc}}]", "1, 2"),
        ("order_by: []", "1, 2"),
    ],
)
def test_a_group_by_keeps_the_groups_postgresql_keeps(reads, form, args, order, page, paged):
    reads.postgres.execute("SET search_path TO shop")
    kept = reads.postgres.execute(
        "SELECT DISTINCT ON (region) region, status, count(*) FROM shop.orders"  # pyright: ignore[reportArgumentType]
        f" GROUP BY region, status ORDER BY {order}{paged}"
    ).fetchall()
    got = reads.answer(
        form,
        f"{{ ordersGroupBy(by: [region, status], distinct_on: [region], {args}{page})"
        " { groupKey aggregate { count } } }",
    )
    assert [(*g["groupKey"].values(), g["aggregate"]["count"]) for g in got] == kept


def _gov() -> GovernanceContext:
    """``status`` is masked, every row's the same; ``owed`` is computed; order 5 is withheld."""
    gov = GovernanceContext()
    gov.table_map = {n: i for t, i in _IDS.items() for n in (t, f"shop.{t}")}
    gov.all_columns = {_IDS[t]: list(cols) for t, cols in _TABLES.items()}
    gov.limit_ceiling = 10_000
    gov.rls_rules = {_IDS["orders"]: "id <> 5"}
    mask = MaskingRule(mask_type=MaskType.constant, value="***")
    gov.masking_rules = {(_IDS["orders"], "status"): (mask, "varchar")}
    gov.computed_columns = {
        _IDS["orders"]: [("owed", sqlglot.parse_one("100 - amount", read="postgres"))]
    }
    return gov


@_FORMS
@pytest.mark.parametrize(
    ("args", "on", "order"),
    [
        # By the mask, which ties every row: never by the value it hides.
        (
            "distinct_on: [region], order_by: [{region: asc}, {status: asc}]",
            "region",
            "region, id",
        ),
        ("distinct_on: [status], order_by: [{status: asc}, {id: desc}]", "'x'::text", "1, id DESC"),
        (
            "distinct_on: [region], order_by: [{region: asc}, {owed: desc}, {id: desc}]",
            "region",
            "region, 100 - amount DESC, id DESC",
        ),
        ("distinct_on: [owed], order_by: [{owed: asc}]", "100 - amount", "100 - amount, id"),
    ],
)
def test_a_masked_or_computed_column_orders_by_what_the_role_reads(reads, form, args, on, order):
    if on.startswith("'x'"):
        kept = reads.by_hand("SELECT id FROM shop.orders WHERE id <> 5 ORDER BY id DESC LIMIT 1")
    else:
        kept = reads.by_hand(
            f"SELECT DISTINCT ON ({on}) id FROM shop.orders WHERE id <> 5 ORDER BY {order}"
        )
    got = reads.answer(form, f"{{ orders({args}) {{ id status owed }} }}", _gov())
    assert [o["id"] for o in got] == kept
    assert {o["status"] for o in got} == {"***"}


@pytest.mark.parametrize("source_type", ["postgresql", "mysql"])
@pytest.mark.parametrize("flat", [False, True], ids=["nested", "flat"])
@pytest.mark.parametrize(
    ("on", "order", "by_hand"),
    [
        ("region", "[{id: desc}]", "id DESC"),
        ("region", "[{id: desc}, {region: asc}]", "id DESC, region"),
        ("region, status", "[{region: asc}, {id: asc}, {status: asc}]", "region, id, status"),
    ],
)
@pytest.mark.parametrize(
    "query",
    [
        "{{ orders(distinct_on: [{0}], order_by: {1}) {{ id }} }}",
        "{{ customers {{ id orders(distinct_on: [{0}], order_by: {1}) {{ id }} }} }}",
    ],
    ids=["root", "relationship"],
)
def test_distinct_columns_that_do_not_lead_the_order_are_refused(
    reads, query, on, order, by_hand, flat, source_type
):
    with pytest.raises(psycopg.errors.InvalidColumnReference, match="must match initial ORDER BY"):
        reads.by_hand(f"SELECT DISTINCT ON ({on}) id FROM shop.orders ORDER BY {by_hand}")
    with pytest.raises(ValueError, match="distinct_on columns must be the first columns"):
        _compiled(_model(source_type), query.format(on, order), flat=flat)
