# Copyright (c) 2026 Kenneth Stott
# Canary: f1056562-93bb-4c9f-bdcc-f358871201bd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A SQL statement as the equivalent read on GraphQL and the surfaces served from it, Cypher and
SPARQL (REQ-2377): each exact, or refused naming the clause with no equivalent."""

# Requirements: REQ-2377

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

from decimal import Decimal

import pytest
import sqlglot
from sqlglot import expressions as exp

from provisa.api.data.endpoint_grpc_proxy import aggregate_graphql_text, row_read_graphql
from provisa.api.rest.generator import rest_read_graphql
from provisa.compiler import naming as _naming
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.parser import parse_query
from provisa.compiler.schema_gen import SchemaInput, build_table_path_map, generate_schema
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_to_api import (
    NoEquivalent,
    graphql_equivalents,
    graphql_query,
    grpc_request,
    jsonapi_request,
    parse_statement,
    qualify_tables,
    read_sql,
    rest_request,
)
from provisa.cypher.parser import parse_cypher
from provisa.cypher.sql_to_cypher import semantic_sql_to_cypher
from provisa.gql.label_map import CypherLabelMap
from provisa.sparql_query.export import ir_to_sparql
from provisa.sparql_query.vocabulary import Grounding, build_vocabulary
from tests.unit.label_map_stand_in import stand_in_label_map

BASE = "https://data.example.com"


def _col(name: str, data_type: str, nullable: bool = False) -> ColumnMetadata:
    return ColumnMetadata(column_name=name, data_type=data_type, is_nullable=nullable)


def _table(table_id: int, name: str, columns: list[str], aggregates: bool) -> dict:
    return {
        "id": table_id,
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema_name": "public",
        "table_name": name,
        "enable_aggregates": aggregates,
        "enable_group_by": aggregates,
        "columns": [{"column_name": c, "visible_to": ["admin"]} for c in columns],
        "write_ops": [],
        "write_returns_rows": True,
        "write_refused_forms": [],
    }


@pytest.fixture(autouse=True)
def _snake_case():
    """The convention the model's schema is built under, for each test (tests/conftest.py resets
    it after every test)."""
    _naming.configure(gql="snake")


@pytest.fixture(scope="module")
def model():
    """``sales.orders`` with aggregates and group-by served, and ``sales.notes`` without."""
    _naming.configure(gql="snake")
    si = SchemaInput(
        tables=[
            _table(1, "orders", ["id", "amount", "region", "status", "created_at"], True),
            _table(2, "notes", ["id", "body"], False),
        ],
        relationships=[],
        column_types={
            1: [
                _col("id", "integer"),
                _col("amount", "decimal(10,2)"),
                _col("region", "varchar(20)"),
                _col("status", "varchar(20)", nullable=True),
                _col("created_at", "timestamp"),
            ],
            2: [_col("id", "integer"), _col("body", "varchar(200)")],
        },
        naming_rules=[],
        role={"id": "admin", "capabilities": [], "domain_access": ["*"]},
        domains=[{"id": "sales", "description": "Sales"}],
    )
    schema = generate_schema(si)
    ctx = build_context(si)
    path_map = build_table_path_map(si)
    lm = CypherLabelMap.from_schema(ctx, domain_access=["*"])
    return SimpleNamespace(schema=schema, ctx=ctx, path_map=path_map, lm=lm)


def _read(model, sql: str):
    return read_sql(sql, model.ctx, model.path_map)


def _graphql(model, sql: str) -> str:
    text = graphql_query(_read(model, sql), model.schema, model.ctx)
    # Every query written is one the role's schema takes.
    parse_query(model.schema, text, None, ctx=model.ctx)
    return text


def _compiled(model, text: str, variables: dict | None = None):
    """The statement ``text`` compiles to, its parameters bound, and its WHERE as the set of its
    conjuncts: two reads that differ only in the order their conditions are written are one."""
    document = parse_query(model.schema, text, variables, ctx=model.ctx)
    (compiled,) = compile_query(document, model.ctx, variables)
    tree = sqlglot.parse_one(compiled.sql, read="postgres")
    for param in list(tree.find_all(exp.Parameter)):
        value = compiled.params[int(param.this.this) - 1]
        param.replace(exp.convert(str(value) if isinstance(value, Decimal) else value))
    where = tree.args.get("where")
    conjuncts: frozenset[str] = frozenset()
    if where is not None:
        cond = where.this.unnest()
        conjuncts = (
            frozenset(c.unnest().sql() for c in cond.flatten())
            if isinstance(cond, exp.And)
            else frozenset({cond.sql()})
        )
        tree.set("where", None)
    return tree.sql(dialect="postgres"), conjuncts


def _refused(model, sql: str) -> NoEquivalent:
    with pytest.raises(NoEquivalent) as caught:
        graphql_query(_read(model, sql), model.schema, model.ctx)
    return caught.value


# --- GraphQL ------------------------------------------------------------------------------------


def test_select_star_reads_every_column(model):
    assert _graphql(model, "select * from sales.orders") == (
        "{ orders { id amount region status created_at } }"
    )


def test_filter_order_limit_offset(model):
    sql = (
        "select id, amount as amt from sales.orders o where o.region = 'US' and amount > 100 "
        "order by created_at desc limit 10 offset 20"
    )
    assert _graphql(model, sql) == (
        '{ orders(where: {_and: [{region: {eq: "US"}}, {amount: {gt: "100"}}]}, '
        "order_by: [{created_at: desc}], limit: 10, offset: 20) { id amt: amount } }"
    )


def test_conditions_or_not_in_like_null_between(model):
    sql = (
        "select id from sales.orders where (region in ('US', 'EU') or status is null) "
        "and not region like 'X%' and status is not null and id between 1 and 9 "
        "and 5 < id and region ilike 'u%'"
    )
    assert _graphql(model, sql) == (
        '{ orders(where: {_and: [{_or: [{region: {in: ["US", "EU"]}}, '
        "{status: {is_null: true}}]}, "
        '{_not: {region: {like: "X%"}}}, {status: {is_null: false}}, '
        "{id: {gte: 1}}, {id: {lte: 9}}, {id: {gt: 5}}, "
        '{region: {ilike: "u%"}}]}) { id } }'
    )


def test_nulls_placement_is_kept(model):
    assert _graphql(
        model, "select id from sales.orders order by region asc nulls first, id desc nulls last"
    ) == ("{ orders(order_by: [{region: asc_nulls_first}, {id: desc_nulls_last}]) { id } }")


def test_aggregate_without_grouping(model):
    assert _graphql(
        model, "select count(*), sum(amount), max(created_at) from sales.orders where region = 'US'"
    ) == (
        '{ orders_aggregate(where: {region: {eq: "US"}}) '
        "{ aggregate { count sum { amount } max { created_at } } } }"
    )


def test_group_by_with_aggregate_order_and_limit(model):
    sql = (
        "select region, count(*), avg(amount) from sales.orders where status = 'open' "
        "group by region order by avg(amount) desc, region limit 5"
    )
    assert _graphql(model, sql) == (
        '{ orders_group_by(by: [region], where: {status: {eq: "open"}}, '
        "order_by: [{aggregate: {avg: {amount: desc}}}, {groupKey: {region: asc}}], limit: 5) "
        "{ groupKey aggregate { count avg { amount } } } }"
    )


def test_having(model):
    sql = "select region, sum(amount) from sales.orders group by region having count(*) > 3 and sum(amount) >= 10"
    assert _graphql(model, sql) == (
        '{ orders_group_by(by: [region], having: {count: {gt: 3}, sum: {amount: {gte: "10"}}}) '
        "{ groupKey aggregate { sum { amount } } } }"
    )


def test_count_of_a_non_null_column_counts_rows(model):
    assert _graphql(model, "select count(id) from sales.orders") == (
        "{ orders_aggregate { aggregate { count } } }"
    )


# --- No equivalent names the clause -------------------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "clause"),
    [
        (
            "select id, row_number() over (order by id) from sales.orders",
            "ROW_NUMBER() OVER (ORDER BY id)",
        ),
        (
            "select o.id from sales.orders o join sales.notes n on o.id = n.id",
            "JOIN sales.notes AS n ON o.id = n.id",
        ),
        ("select distinct region from sales.orders", "DISTINCT"),
        ("select count(distinct region) from sales.orders", "COUNT(DISTINCT region)"),
        ("select count(status) from sales.orders", "COUNT(status)"),
        ("select upper(region) from sales.orders", "UPPER(region)"),
        (
            "select id from sales.orders where id in (select id from sales.notes)",
            "(SELECT id FROM sales.notes)",
        ),
        ("select id from sales.orders union select id from sales.notes", "UNION"),
        ("select count(*) from sales.notes", "COUNT(*)"),
        ("select region, count(*) from sales.orders group by id", "region"),
        ("select id from sales.nowhere", "sales.nowhere"),
    ],
)
def test_no_graphql_equivalent_names_the_clause(model, sql, clause):
    assert _refused(model, sql).clause == clause


def test_aggregate_the_table_does_not_serve_says_so(model):
    refused = _refused(model, "select count(*) from sales.notes")
    assert "serves no aggregates on GraphQL" in refused.reason


def test_no_graphql_equivalent_means_none_served_from_it(model):
    tree = parse_statement("select distinct region from sales.orders")
    out = graphql_equivalents(
        tree, "select distinct region from sales.orders", model.schema, model.ctx, model.path_map
    )
    assert {s: (e.query, e.clause) for s, e in out.items()} == {
        s: (None, "DISTINCT") for s in ("graphql", "rest", "jsonapi", "grpc", "mcp")
    }


# --- REST, JSON:API, gRPC: each lowers to the same GraphQL --------------------------------------


def _surface(model):
    return SimpleNamespace(schema=model.schema, context=model.ctx, table_path_map=model.path_map)


def _rest_compiled(model, request: str):
    url = urlsplit(request.removeprefix("GET "))
    _, _, _, domain, table = url.path.split("/")
    params = dict(parse_qsl(url.query))
    read = rest_read_graphql(
        _surface(model),
        domain,
        table,
        params,
        limit=int(params["limit"]) if "limit" in params else None,
        offset=int(params["offset"]) if "offset" in params else None,
        fields=params.get("fields"),
        as_of=None,
        as_recorded=None,
    )
    return _compiled(model, read.gql_query, dict(read.variables.values))


@pytest.mark.parametrize(
    "sql",
    [
        "select id, amount from sales.orders where region = 'US' and amount > 100 order by created_at desc limit 10 offset 20",
        "select region, count(*) from sales.orders where status = 'open' group by region order by region limit 3",
        "select sum(amount), avg(amount) from sales.orders where region = 'EU'",
    ],
)
def test_rest_lowers_to_the_same_statement(model, sql):
    read = _read(model, sql)
    request = rest_request(read, model.schema, model.ctx)
    assert request.startswith("GET /data/rest/sales/orders?")
    assert _rest_compiled(model, request) == _compiled(
        model, graphql_query(read, model.schema, model.ctx)
    )


def test_rest_request_text(model):
    read = _read(
        model, "select id, region from sales.orders where region = 'US' order by id desc limit 5"
    )
    request = rest_request(read, model.schema, model.ctx)
    assert dict(parse_qsl(urlsplit(request.removeprefix("GET ")).query)) == {
        "filter": '[{"field": "region", "comparator": "eq", "value": "US"}]',
        "orderBy": '[{"field": "id", "direction": "desc"}]',
        "fields": "id,region",
        "limit": "5",
    }


@pytest.mark.parametrize(
    ("sql", "clause", "why"),
    [
        (
            "select id from sales.orders where region = 'US' or id = 1",
            "region = 'US' OR id = 1",
            "no OR",
        ),
        (
            "select id from sales.orders order by id desc nulls last",
            "id DESC NULLS LAST",
            "ascending or descending",
        ),
        (
            "select region, count(*) from sales.orders group by region order by count(*)",
            "COUNT(*)",
            "by its keys",
        ),
        (
            "select sum(amount), max(created_at) from sales.orders",
            "SUM(amount), MAX(created_at)",
            "every column",
        ),
        ("select id as k from sales.orders", "k", "as served"),
        (
            "select region, count(*) from sales.orders group by region having count(*) > 1",
            "HAVING COUNT(*) > 1",
            "has none",
        ),
    ],
)
def test_rest_refusals_name_the_clause(model, sql, clause, why):
    with pytest.raises(NoEquivalent) as caught:
        rest_request(_read(model, sql), model.schema, model.ctx)
    assert caught.value.clause == clause
    assert why in caught.value.reason


def test_jsonapi_request(model):
    read = _read(
        model,
        "select id, region from sales.orders where amount >= 10 and region in ('US','EU') order by region, id desc limit 20 offset 40",
    )
    assert jsonapi_request(read, model.schema, model.ctx) == (
        "/data/jsonapi/sales/orders?filter[amount][gte]=10&filter[region][in]=US,EU"
        "&sort=region,-id&fields[orders]=id,region&page[size]=20&page[number]=3"
    )


@pytest.mark.parametrize(
    ("sql", "clause"),
    [
        ("select id from sales.orders limit 0", "LIMIT 0"),
        ("select id from sales.orders limit 10 offset 5", "OFFSET 5"),
        ("select id from sales.orders offset 5", "OFFSET 5"),
        ("select id from sales.orders limit 5000 offset 10", "OFFSET 10"),
        ("select sum(amount) from sales.orders", "SUM(amount)"),
    ],
)
def test_jsonapi_refusals_name_the_clause(model, sql, clause):
    with pytest.raises(NoEquivalent) as caught:
        jsonapi_request(_read(model, sql), model.schema, model.ctx)
    assert caught.value.clause == clause


@pytest.mark.parametrize(
    ("tail", "page", "first"),
    [
        ("", "page[size]=1000", (1000, None, True)),
        (" offset 2000", "page[size]=1000&page[number]=3", (1000, None, True)),
        (" limit 1001", "page[size]=1000", (1000, 1001, True)),
        (" limit 5000 offset 1000", "page[size]=1000&page[number]=2", (1000, 5000, True)),
        (" limit 1000", "page[size]=1000", None),
        (" limit 10 offset 20", "page[size]=10&page[number]=3", None),
    ],
)
def test_jsonapi_reads_the_first_page_of_more_rows_than_it_holds(model, tail, page, first):
    """REQ-2377 (amended 2026-12-31): no LIMIT, or one over a page, is its first page."""
    from provisa.compiler.sql_to_api import jsonapi_first_page

    read = _read(model, f"select id from sales.orders{tail}")
    request = jsonapi_request(read, model.schema, model.ctx)
    assert request == f"/data/jsonapi/sales/orders?fields[orders]=id&{page}"
    held = jsonapi_first_page(read)
    assert (held and (held.rows, held.limit, held.linked)) == first


@pytest.mark.parametrize(
    ("sql", "clause"),
    [
        ("select 1", None),
        ("delete from sales.orders", None),
        ("select id from sales.orders; select id from sales.orders", None),
        ("select from where", None),
        ("select id from sales.orders intersect select id from sales.notes", "INTERSECT"),
        ("select id, count(*) from sales.orders group by region", "id"),
        ("select *, count(*) from sales.orders group by region", "*"),
        ("select count(*) from sales.orders group by region", "region"),
        ("select region, count(*) from sales.orders group by region having region = 'US'", None),
    ],
)
def test_a_refusal_quotes_only_what_the_statement_says(model, sql, clause):
    """REQ-2377 (amended 2026-12-31): what the statement lacks is said in words."""
    refused = _refused(model, sql)
    if clause is not None:
        assert refused.clause == clause
    if refused.clause is None:
        assert refused.reason[0].isupper()
    else:
        assert refused.clause.lower() in sql.lower()


def test_jsonapi_groups_past_the_first_page_have_no_link(model):
    from provisa.compiler.sql_to_api import FirstPage, jsonapi_first_page

    read = _read(model, "select region, count(*) from sales.orders group by region")
    assert jsonapi_request(read, model.schema, model.ctx) == (
        "/data/jsonapi/sales/orders?aggregate=count&groupBy=region&page[size]=1000&page[number]=1"
    )
    assert jsonapi_first_page(read) == FirstPage(1000, None, False)


def test_jsonapi_counts_per_group(model):
    read = _read(
        model,
        "select region, count(*) from sales.orders group by region order by region desc limit 10",
    )
    assert jsonapi_request(read, model.schema, model.ctx) == (
        "/data/jsonapi/sales/orders?sort=-region&aggregate=count&groupBy=region&page[size]=10"
    )


def test_grpc_row_read_lowers_to_the_same_statement(model):
    read = _read(model, "select id, region from sales.orders where region = 'US' limit 7 offset 2")
    call = grpc_request(read, model.schema, model.ctx)
    assert (call.root_field, call.variant) == ("orders", "")
    assert call.body == {
        "filter": {"region": "US"},
        "read_mask": {"paths": ["id", "region"]},
        "limit": 7,
        "offset": 2,
    }
    text, values, _mask = row_read_graphql(
        model.ctx, model.schema, "Orders", call.body["limit"], call.body, "admin"
    )
    assert _compiled(model, text, values) == _compiled(
        model, graphql_query(read, model.schema, model.ctx)
    )


def test_grpc_group_by_lowers_to_the_same_statement(model):
    read = _read(
        model,
        "select region, count(*) from sales.orders where status = 'open' group by region order by count(*) desc limit 3",
    )
    call = grpc_request(read, model.schema, model.ctx)
    assert (call.root_field, call.variant) == ("orders", "GroupBy")
    assert call.body == {
        "filter": {"status": "open"},
        "by": ["region"],
        "funcs": ["count"],
        "order_by": [{"func": "count", "direction": "desc"}],
        "limit": 3,
    }
    text = aggregate_graphql_text(
        model.ctx, "OrdersGroupBy", call.body, "admin", schema=model.schema
    )
    assert _compiled(model, text) == _compiled(model, graphql_query(read, model.schema, model.ctx))


@pytest.mark.parametrize(
    ("sql", "clause"),
    [
        ("select id from sales.orders where amount > 1", "amount > 1"),
        ("select id from sales.orders order by id", "ORDER BY id"),
        ("select count(*) from sales.orders where region = 'US'", "WHERE region = 'US'"),
        ("select id from sales.orders limit 0", "LIMIT 0"),
    ],
)
def test_grpc_refusals_name_the_clause(model, sql, clause):
    with pytest.raises(NoEquivalent) as caught:
        grpc_request(_read(model, sql), model.schema, model.ctx)
    assert caught.value.clause == clause


def test_mcp_runs_the_statement_as_written(model):
    sql = "select id from sales.orders limit 3"
    out = graphql_equivalents(parse_statement(sql), sql, model.schema, model.ctx, model.path_map)
    assert out["mcp"].query == {"tool": "run_sql", "arguments": {"sql": sql}}


# --- Joins --------------------------------------------------------------------------------------


_JOIN_TABLES = {
    # table: (id, domain, its columns with their types, its rows)
    "employees": (
        1,
        "shelter",
        {"id": "integer", "name": "varchar", "dept": "varchar"},
        [(1, "Ann", "cats"), (2, "Bob", None), (3, "Cy", "dogs")],
    ),
    "assignments": (
        2,
        "shelter",
        {"id": "integer", "employee_id": "integer", "breed_name": "varchar", "status": "varchar"},
        [
            (10, 1, "Persian", "open"),
            (11, 1, "Beagle", "done"),
            (12, 2, "Beagle", None),
            (13, None, "Persian", "open"),
            (14, 2, "Unknown", "open"),
            (15, 3, None, "done"),
            # Its employee is no row of employees.
            (16, 99, "Persian", "open"),
        ],
    ),
    "breeds": (
        3,
        "shelter",
        {"name": "varchar", "species": "varchar"},
        [("Persian", "cat"), ("Beagle", "dog"), ("Manx", None)],
    ),
    "pets": (
        4,
        "pet_store",
        {"id": "integer", "name": "varchar", "breed_name": "varchar", "parent_id": "integer"},
        [
            (1, "Rex", "Beagle", None),
            (2, "Tom", "Persian", 1),
            (3, "Ivy", "Beagle", 1),
            (4, "Zed", None, 2),
        ],
    ),
    "vets": (5, "pet_store", {"id": "integer", "name": "varchar"}, [(1, "Vic"), (2, "Val")]),
    "visits": (
        6,
        "pet_store",
        {"pet_id": "integer", "vet_id": "integer", "kind": "varchar"},
        [
            (1, 1, "checkup"),
            (1, 2, "checkup"),
            (1, 1, "checkup"),  # the pet's second by that vet
            (1, 9, "checkup"),  # by no vet of vets
            (2, 1, "surgery"),
            (3, 1, "checkup"),
        ],
    ),
    # It shares the name of its key, and of no other column, with pets.
    "care": (
        7,
        "pet_store",
        {"breed_name": "varchar", "food": "varchar"},
        [("Beagle", "meat"), ("Manx", "fish")],
    ),
}


def _relationship(name: str, source: str, target: str, to_many: bool = False, **more) -> dict:
    """The relationship ``name`` of ``table.column`` to ``table.column``, a field of that name."""
    (s_table, s_col), (t_table, t_col) = source.split("."), target.split(".")
    return {
        "id": name,
        "source_table_id": _JOIN_TABLES[s_table][0],
        "source_column": s_col,
        "target_table_id": _JOIN_TABLES[t_table][0],
        "target_column": t_col,
        "cardinality": "one-to-many" if to_many else "many-to-one",
        "graphql_alias": name,
        **more,
    }


def _joined_model(*more: dict):
    """The demo's shapes: an assignment's employee (a field of the assignment alone), a breed's
    assignments and an assignment's breed, a breed's pets, a pet's parent, and the vets who saw a
    pet, through its visits; and the relationships ``more``."""
    _naming.configure(gql="snake")
    tables = [
        {
            **_table(table_id, name, list(columns), True),
            "domain_id": domain,
            "schema_name": domain,
        }
        for name, (table_id, domain, columns, _rows) in _JOIN_TABLES.items()
    ]
    si = SchemaInput(
        tables=tables,
        relationships=[
            _relationship("employee", "assignments.employee_id", "employees.id"),
            _relationship("breed", "assignments.breed_name", "breeds.name"),
            _relationship("assignments", "breeds.name", "assignments.breed_name", True),
            _relationship("pets", "breeds.name", "pets.breed_name", True),
            _relationship("parent", "pets.parent_id", "pets.id"),
            _relationship("care", "pets.breed_name", "care.breed_name"),
            _relationship(
                "checked_by",
                "pets.id",
                "vets.id",
                True,
                via_table_id=_JOIN_TABLES["visits"][0],
                via_source_column="pet_id",
                via_target_column="vet_id",
                via_type_column="kind",
                via_type_value="checkup",
                via_label_source="fixed",
                alias="CHECKED_BY",
            ),
            *more,
        ],
        column_types={
            table_id: [_col(c, t, nullable=c != "id") for c, t in columns.items()]
            for table_id, _domain, columns, _rows in _JOIN_TABLES.values()
        },
        naming_rules=[],
        role={"id": "admin", "capabilities": [], "domain_access": ["*"]},
        domains=[
            {"id": "shelter", "description": "Shelter"},
            {"id": "pet_store", "description": "Pet store"},
        ],
    )
    ctx = build_context(si)
    return SimpleNamespace(
        schema=generate_schema(si), ctx=ctx, path_map=build_table_path_map(si), lm=None
    )


@pytest.fixture(scope="module")
def joined():
    return _joined_model()


@pytest.fixture(scope="module")
def store():
    """The tables of ``joined``, holding their rows."""
    import duckdb

    con = duckdb.connect()
    # DuckDB has no JSON_ARRAYAGG; the engine writes its spelling (duckdb_backend.lower_physical).
    con.execute("CREATE MACRO json_arrayagg(x) AS to_json(list(x))")
    for name, (_id, domain, columns, rows) in _JOIN_TABLES.items():
        con.execute(f"CREATE SCHEMA IF NOT EXISTS {domain}")
        con.execute(
            f"CREATE TABLE {domain}.{name} ({', '.join(f'{c} {t}' for c, t in columns.items())})"
        )
        con.executemany(
            f"INSERT INTO {domain}.{name} VALUES ({', '.join('?' for _ in columns)})", rows
        )
    yield con
    con.close()


def _flat(value: object, selection, prefix: tuple[str, ...] = ()) -> list[dict]:
    """The flat rows the selected ``value`` states: an object's fields beside each row of its
    lists; a relationship with no related row, a row of nulls."""
    rows: list[dict] = [{}]
    for node in selection.selections:
        key = node.alias.value if node.alias else node.name.value
        held = value[key] if isinstance(value, dict) else None
        if node.selection_set is None:
            if key != "__typename":
                rows = [{**r, (*prefix, key): held} for r in rows]
            continue
        related = held if isinstance(held, list) and held else [held or None]
        below = [f for v in related for f in _flat(v, node.selection_set, (*prefix, key))]
        rows = [{**r, **f} for r in rows for f in below]
    return rows


def _graphql_rows(model, store, text: str) -> list[dict]:
    """The rows ``text`` answers over ``store``, flat."""
    import json

    from provisa.transpiler.transpile import transpile

    document = parse_query(model.schema, text, None, ctx=model.ctx)
    (compiled,) = compile_query(document, model.ctx, None)
    (root,) = document.definitions[0].selection_set.selections
    statement = transpile(compiled.sql, "duckdb", generated=True)
    out: list[dict] = []
    for answered in store.execute(statement, compiled.params or None).fetchall():
        row = {
            c.field_name: json.loads(v) if c.is_agg and isinstance(v, str) else v
            for c, v in zip(compiled.columns, answered, strict=True)
        }
        out.extend(_flat(row, root.selection_set))
    return out


#: Each statement, and the GraphQL it is.
_JOINS = {
    # The reported statement.
    "many_to_one": (
        "select a.id, a.status, e.name as employee_name from shelter.assignments a "
        "join shelter.employees e on a.employee_id = e.id",
        "{ assignments(where: {employee: {}}) { id status employee { employee_name: name } } }",
    ),
    "reversed_on": (
        "select a.id, e.name from shelter.assignments a "
        "join shelter.employees e on e.id = a.employee_id",
        "{ assignments(where: {employee: {}}) { id employee { name } } }",
    ),
    "left_keeps_every_row": (
        "select a.id, e.name from shelter.assignments a "
        "left join shelter.employees e on a.employee_id = e.id",
        "{ assignments { id employee { name } } }",
    ),
    "one_to_many": (
        "select b.name, p.id, p.name as pet from shelter.breeds b "
        "join pet_store.pets p on b.name = p.breed_name where p.id > 1 "
        "order by b.name, p.name desc",
        "{ breeds(where: {pets: {id: {gt: 1}}}, order_by: [{name: asc}]) { name "
        "pets(where: {id: {gt: 1}}, order_by: [{name: desc}]) { id pet: name } } }",
    ),
    "left_one_to_many": (
        "select b.name, p.id from shelter.breeds b "
        "left join pet_store.pets p on b.name = p.breed_name",
        "{ breeds { name pets { id } } }",
    ),
    "left_one_to_many_on_condition": (
        "select b.name, p.id from shelter.breeds b "
        "left join pet_store.pets p on b.name = p.breed_name and p.id > 2",
        "{ breeds { name pets(where: {id: {gt: 2}}) { id } } }",
    ),
    "two_joins_along_a_path": (
        "select b.species, a.id, e.name from shelter.breeds b "
        "join shelter.assignments a on a.breed_name = b.name "
        "join shelter.employees e on a.employee_id = e.id where e.dept = 'cats'",
        '{ breeds(where: {assignments: {employee: {dept: {eq: "cats"}}}}) { species '
        'assignments(where: {employee: {dept: {eq: "cats"}}}) { id employee { name } } } }',
    ),
    "two_joins_of_one_table": (
        "select a.id, e.name, b.species from shelter.assignments a "
        "join shelter.employees e on a.employee_id = e.id "
        "left join shelter.breeds b on a.breed_name = b.name",
        "{ assignments(where: {employee: {}}) { id employee { name } breed { species } } }",
    ),
    "conditions_on_one_related_row": (
        "select b.name, a.id from shelter.breeds b "
        "join shelter.assignments a on a.breed_name = b.name "
        "where a.status = 'open' and a.employee_id = 1 and b.species = 'cat'",
        '{ breeds(where: {_and: [{species: {eq: "cat"}}, {assignments: {_and: '
        '[{status: {eq: "open"}}, {employee_id: {eq: 1}}]}}]}) { name assignments(where: '
        '{_and: [{status: {eq: "open"}}, {employee_id: {eq: 1}}]}) { id } } }',
    ),
    "not_is_of_the_related_row": (
        "select a.id from shelter.assignments a "
        "join shelter.employees e on a.employee_id = e.id where not e.dept = 'cats'",
        '{ assignments(where: {employee: {_not: {dept: {eq: "cats"}}}}) { id } }',
    ),
    "a_condition_drops_a_left_joins_unmatched_rows": (
        "select a.id, e.name from shelter.assignments a "
        "left join shelter.employees e on a.employee_id = e.id where e.dept = 'cats'",
        '{ assignments(where: {employee: {dept: {eq: "cats"}}}) { id employee { name } } }',
    ),
    "left_join_with_no_match": (
        "select b.name from shelter.breeds b "
        "left join shelter.assignments a on a.breed_name = b.name where a.id is null",
        "{ breeds(where: {_or: [{_not: {assignments: {}}}, {assignments: {id: {is_null: true}}}]"
        "}) { name assignments(where: {id: {is_null: true}}) { __typename } } }",
    ),
    "left_join_of_a_null_column": (
        "select a.id, e.name from shelter.assignments a "
        "left join shelter.employees e on a.employee_id = e.id where e.dept is null",
        "{ assignments(where: {_or: [{_not: {employee: {}}}, {employee: {dept: "
        "{is_null: true}}}]}) { id employee { name } } }",
    ),
    "an_inner_join_past_a_left_one": (
        "select b.name, a.id, e.name as employee from shelter.breeds b "
        "left join shelter.assignments a on a.breed_name = b.name "
        "join shelter.employees e on e.id = a.employee_id",
        "{ breeds(where: {assignments: {employee: {}}}) { name "
        "assignments(where: {employee: {}}) { id employee { employee: name } } } }",
    ),
    "rows_repeat_for_each_related_row": (
        "select b.name from shelter.breeds b join pet_store.pets p on b.name = p.breed_name",
        "{ breeds(where: {pets: {}}) { name pets { __typename } } }",
    ),
    "a_table_joined_to_itself": (
        "select child.name, parent.name as parent_name from pet_store.pets child "
        "join pet_store.pets parent on child.parent_id = parent.id where child.id > 2",
        "{ pets(where: {_and: [{id: {gt: 2}}, {parent: {}}]}) "
        "{ name parent { parent_name: name } } }",
    ),
    "a_relationship_joined_twice": (
        "select a.id, e.name, f.dept from shelter.assignments a "
        "join shelter.employees e on a.employee_id = e.id "
        "join shelter.employees f on a.employee_id = f.id",
        "{ assignments(where: {_and: [{employee: {}}, {employee: {}}]}) "
        "{ id employee { name } f: employee { dept } } }",
    ),
    "a_field_of_the_joined_table_alone": (
        "select e.name, a.id from shelter.employees e "
        "join shelter.assignments a on a.employee_id = e.id where e.id < 3",
        "{ assignments(where: {employee: {id: {lt: 3}}}) { id employee { name } } }",
    ),
    "a_right_join": (
        "select a.id, e.name from shelter.employees e "
        "right join shelter.assignments a on a.employee_id = e.id",
        "{ assignments { id employee { name } } }",
    ),
    "two_lists_of_one_table": (
        "select p.id, a.id as assignment from shelter.breeds b "
        "join pet_store.pets p on p.breed_name = b.name "
        "join shelter.assignments a on a.breed_name = b.name",
        "{ breeds(where: {_and: [{pets: {}}, {assignments: {}}]}) "
        "{ pets { id } assignments { assignment: id } } }",
    ),
    "a_junction": (
        "select p.name, v.name as vet from pet_store.pets p "
        "join pet_store.visits s on s.pet_id = p.id and s.kind = 'checkup' "
        "join pet_store.vets v on v.id = s.vet_id",
        "{ pets(where: {checked_by: {}}) { name checked_by { vet: name } } }",
    ),
    "a_comma_join": (
        "select a.id, e.name from shelter.assignments a, shelter.employees e "
        "where a.employee_id = e.id and e.dept = 'cats'",
        '{ assignments(where: {employee: {dept: {eq: "cats"}}}) { id employee { name } } }',
    ),
    "a_comma_list_joined_to_a_later_table": (
        "select e.name, b.species, a.id from shelter.employees e, shelter.breeds b, "
        "shelter.assignments a where a.employee_id = e.id and b.name = a.breed_name",
        "{ breeds(where: {assignments: {employee: {}}}) { species "
        "assignments(where: {employee: {}}) { id employee { name } } } }",
    ),
    "a_comma_item_with_a_join_of_its_own": (
        "select a.id, p.name, c.food from shelter.assignments a, shelter.breeds b "
        "right join pet_store.pets p on p.breed_name = b.name "
        "left join pet_store.care c on c.breed_name = p.breed_name "
        "where a.breed_name = b.name",
        "{ assignments(where: {breed: {pets: {}}}) { id breed { pets { name care { food } } } } }",
    ),
    "a_cross_join": (
        "select a.id, e.name from shelter.assignments a cross join shelter.employees e "
        "where e.id = a.employee_id",
        "{ assignments(where: {employee: {}}) { id employee { name } } }",
    ),
    "a_natural_join": (
        "select p.id, breed_name, c.food from pet_store.pets p natural join pet_store.care c",
        "{ pets(where: {care: {}}) { id breed_name care { food } } }",
    ),
    "a_natural_left_join": (
        "select * from pet_store.pets p natural left join pet_store.care c",
        "{ pets { id name breed_name parent_id care { food } } }",
    ),
    "a_join_within_parentheses": (
        "select b.species, a.id, e.name from shelter.breeds b join (shelter.assignments a "
        "join shelter.employees e on a.employee_id = e.id) on a.breed_name = b.name",
        "{ breeds(where: {assignments: {employee: {}}}) { species "
        "assignments(where: {employee: {}}) { id employee { name } } } }",
    ),
    "parentheses_first": (
        "select a.id, e.name, b.species from (shelter.assignments a "
        "join shelter.employees e on a.employee_id = e.id) "
        "left join shelter.breeds b on a.breed_name = b.name",
        "{ assignments(where: {employee: {}}) { id employee { name } breed { species } } }",
    ),
    # Each breed is kept; an assignment with no employee is no row of it.
    "a_left_join_of_a_join_within_parentheses": (
        "select b.name, a.id, e.name as employee from shelter.breeds b "
        "left join (shelter.assignments a join shelter.employees e on a.employee_id = e.id) "
        "on a.breed_name = b.name",
        "{ breeds { name assignments(where: {employee: {}}) { id employee { employee: name } } } }",
    ),
    "a_left_joined_group_with_no_match": (
        "select b.name from shelter.breeds b left join (shelter.assignments a "
        "join shelter.employees e on a.employee_id = e.id and e.dept = 'cats') "
        "on a.breed_name = b.name where a.id is null",
        '{ breeds(where: {_or: [{_not: {assignments: {employee: {dept: {eq: "cats"}}}}}, '
        '{assignments: {_and: [{id: {is_null: true}}, {employee: {dept: {eq: "cats"}}}]}}]}) '
        "{ name assignments(where: {_and: [{id: {is_null: true}}, "
        '{employee: {dept: {eq: "cats"}}}]}) { __typename } } }',
    ),
    "a_right_join_that_is_not_first": (
        "select b.name, a.id, e.name as employee from shelter.assignments a "
        "join shelter.employees e on a.employee_id = e.id "
        "right join shelter.breeds b on a.breed_name = b.name",
        "{ breeds { name assignments(where: {employee: {}}) { id employee { employee: name } } } }",
    ),
    "a_condition_of_two_tables": (
        "select a.id, e.name from shelter.assignments a "
        "join shelter.employees e on a.employee_id = e.id where a.status = 'done' or e.id = 2",
        '{ assignments(where: {_and: [{_or: [{status: {eq: "done"}}, '
        "{employee: {id: {eq: 2}}}]}, {employee: {}}]}) { id employee { name } } }",
    ),
    # Of an employee with no dept, or an assignment with no employee, neither is TRUE.
    "a_condition_of_two_tables_negated": (
        "select a.id, e.name from shelter.assignments a "
        "left join shelter.employees e on a.employee_id = e.id "
        "where not (a.status = 'open' and e.dept = 'cats')",
        '{ assignments(where: {_or: [{_not: {status: {eq: "open"}}}, '
        '{employee: {_not: {dept: {eq: "cats"}}}}]}) { id employee { name } } }',
    ),
    "a_condition_of_two_tables_met_by_no_row": (
        "select a.id, e.name from shelter.assignments a "
        "left join shelter.employees e on a.employee_id = e.id "
        "where a.status = 'done' or e.dept is null",
        '{ assignments(where: {_or: [{status: {eq: "done"}}, {_or: [{_not: {employee: {}}}, '
        "{employee: {dept: {is_null: true}}}]}]}) { id employee { name } } }",
    ),
    "a_condition_of_a_list_and_its_row": (
        "select b.name, a.id from shelter.breeds b "
        "join shelter.assignments a on a.breed_name = b.name "
        "join shelter.employees e on a.employee_id = e.id where a.status = 'done' or e.id = 2",
        '{ breeds(where: {assignments: {_and: [{_or: [{status: {eq: "done"}}, '
        "{employee: {id: {eq: 2}}}]}, {employee: {}}]}}) { name "
        'assignments(where: {_and: [{_or: [{status: {eq: "done"}}, {employee: {id: {eq: 2}}}]}, '
        "{employee: {}}]}) { id } } }",
    ),
    # A breed is one row of each of its assignments, and not the other way.
    "a_condition_of_the_many_side_and_the_one": (
        "select b.species, a.id from shelter.breeds b join shelter.assignments a "
        "on a.breed_name = b.name where b.species = 'cat' or a.id = 11",
        '{ assignments(where: {_and: [{_or: [{breed: {species: {eq: "cat"}}}, '
        "{id: {eq: 11}}]}, {breed: {}}]}) { id breed { species } } }",
    ),
    # The WHERE drops the unmatched employees, so the join is an inner one.
    "a_left_join_a_condition_makes_inner": (
        "select e.name, a.id from shelter.employees e "
        "left join shelter.assignments a on a.employee_id = e.id where a.status = 'open'",
        '{ assignments(where: {_and: [{status: {eq: "open"}}, {employee: {}}]}) '
        "{ id employee { name } } }",
    ),
    "a_left_joined_junction": (
        "select p.name, v.name as vet from pet_store.pets p left join (pet_store.visits s "
        "join pet_store.vets v on v.id = s.vet_id) on s.pet_id = p.id and s.kind = 'checkup'",
        "{ pets { name checked_by { vet: name } } }",
    ),
    "a_junction_right_joined": (
        "select p.name, v.name as vet from pet_store.visits s "
        "join pet_store.vets v on v.id = s.vet_id and s.kind = 'checkup' "
        "right join pet_store.pets p on s.pet_id = p.id",
        "{ pets { name checked_by { vet: name } } }",
    ),
    "a_junction_left_joined_then_joined": (
        "select p.name, v.name as vet from pet_store.pets p "
        "left join pet_store.visits s on s.pet_id = p.id and s.kind = 'checkup' "
        "join pet_store.vets v on v.id = s.vet_id",
        "{ pets(where: {checked_by: {}}) { name checked_by { vet: name } } }",
    ),
    "star": (
        "select * from shelter.assignments a join shelter.employees e on a.employee_id = e.id",
        "{ assignments(where: {employee: {}}) { id employee_id breed_name status "
        "employee { id name dept } } }",
    ),
}


@pytest.mark.parametrize("name", _JOINS)
def test_a_join_along_an_approved_relationship(joined, name):
    sql, graphql = _JOINS[name]
    assert _graphql(joined, sql) == graphql


@pytest.mark.parametrize("name", _JOINS)
def test_a_joins_graphql_answers_the_statements_rows(joined, store, name):
    """Both run over one store: the nested answer, flat, is the statement's rows, each as often."""
    sql, _ = _JOINS[name]

    def counted(rows) -> list[str]:
        return sorted(repr(sorted(map(repr, row))) for row in rows)

    stated = store.execute(sql).fetchall()
    assert stated
    answered = [tuple(r.values()) for r in _graphql_rows(joined, store, _graphql(joined, sql))]
    assert counted(answered) == counted(stated)


@pytest.mark.parametrize(
    ("sql", "graphql"),
    [
        (
            "select b.species, p.name from shelter.breeds b "
            "join pet_store.pets p on b.name = p.breed_name order by b.species, p.name",
            "{ breeds(where: {pets: {}}, order_by: [{species: asc}]) "
            "{ species pets(order_by: [{name: asc}]) { name } } }",
        ),
        (
            # One employee per assignment: the limit counts the assignments, ordered by theirs.
            "select e.name, a.id from shelter.employees e join shelter.assignments a "
            "on a.employee_id = e.id order by e.name desc, a.id limit 2 offset 1",
            "{ assignments(where: {employee: {}}, order_by: [{employee: {name: desc}}, "
            "{id: asc}], limit: 2, offset: 1) { id employee { name } } }",
        ),
        (
            # The limit counts the joined rows, one per assignment: a breed's list of them has
            # no such limit, an assignment's breed has.
            "select a.id, b.species from shelter.breeds b join shelter.assignments a "
            "on a.breed_name = b.name order by a.id limit 3",
            "{ assignments(where: {breed: {}}, order_by: [{id: asc}], limit: 3) "
            "{ id breed { species } } }",
        ),
    ],
    ids=["within_each_list", "by_a_related_row", "limit_of_joined_rows"],
)
def test_a_joins_order_and_page(joined, store, sql, graphql):
    assert _graphql(joined, sql) == graphql
    rows = [sorted(map(repr, r.values())) for r in _graphql_rows(joined, store, graphql)]
    assert rows == [sorted(map(repr, r)) for r in store.execute(sql).fetchall()]


@pytest.mark.parametrize(
    ("join", "graphql"),
    [
        (
            "join",
            "{ assignments(where: {same_breed: {}}) { breed_name same_breed { name } } }",
        ),
        ("left join", "{ assignments { breed_name same_breed { name } } }"),
    ],
)
def test_using_joins_on_the_column_named(store, join, graphql):
    """The column named is one, the first table's: unqualified, it is no column of two tables."""
    model = _joined_model(
        _relationship("same_breed", "assignments.breed_name", "pets.breed_name", True)
    )
    sql = f"select breed_name, p.name from shelter.assignments a {join} pet_store.pets p using (breed_name)"
    assert _graphql(model, sql) == graphql
    answered = [tuple(r.values()) for r in _graphql_rows(model, store, graphql)]
    assert sorted(map(repr, answered)) == sorted(map(repr, store.execute(sql).fetchall()))


def test_a_bare_order_key_is_the_column_selected_under_its_name(joined):
    sql = (
        "select a.id, e.name from shelter.assignments a "
        "join shelter.employees e on a.employee_id = e.id order by id"
    )
    assert _graphql(joined, sql) == (
        "{ assignments(where: {employee: {}}, order_by: [{id: asc}]) { id employee { name } } }"
    )
    both = _refused(joined, sql.replace("e.name", "e.id"))
    assert (both.clause, both.reason) == ("id", "is a column of more than one of the tables")


_AGGREGATES_OVER_A_JOIN = {
    # A LEFT join along a to-one neither drops nor repeats an assignment.
    "count": (
        "select count(*) from shelter.assignments a "
        "left join shelter.employees e on a.employee_id = e.id where a.status = 'open'",
        '{ assignments_aggregate(where: {status: {eq: "open"}}) { aggregate { count } } }',
    ),
    "group_by": (
        "select a.status, count(*), max(a.id) from shelter.assignments a "
        "left join shelter.employees e on a.employee_id = e.id "
        "left join shelter.breeds b on a.breed_name = b.name "
        "group by a.status having count(*) > 1 order by count(*) desc, a.status limit 5",
        "{ assignments_group_by(by: [status], having: {count: {gt: 1}}, order_by: "
        "[{aggregate: {count: desc}}, {groupKey: {status: asc}}], limit: 5) "
        "{ groupKey aggregate { count max { id } } } }",
    ),
    "a_right_join": (
        "select count(*) from shelter.employees e "
        "right join shelter.assignments a on a.employee_id = e.id",
        "{ assignments_aggregate { aggregate { count } } }",
    ),
    # A least and a greatest are the same of repeated rows.
    "repeated_rows": (
        "select min(b.name), max(b.name) from shelter.breeds b "
        "left join pet_store.pets p on p.breed_name = b.name",
        "{ breeds_aggregate { aggregate { min { name } max { name } } } }",
    ),
}


@pytest.mark.parametrize("name", _AGGREGATES_OVER_A_JOIN)
def test_an_aggregate_over_a_join_that_keeps_each_row_once(joined, store, name):
    from provisa.transpiler.transpile import transpile

    sql, graphql = _AGGREGATES_OVER_A_JOIN[name]
    assert _graphql(joined, sql) == graphql
    document = parse_query(joined.schema, graphql, None, ctx=joined.ctx)
    (compiled,) = compile_query(document, joined.ctx, None)
    statement = transpile(compiled.sql, "duckdb", generated=True)
    stated = store.execute(sql).fetchall()
    assert stated
    assert store.execute(statement, compiled.params or None).fetchall() == stated


def test_a_natural_join_joins_every_shared_column(joined):
    """An assignment and an employee share id, which is not the key they are related by."""
    refused = _refused(
        joined, "select a.status from shelter.assignments a natural join shelter.employees e"
    )
    assert refused.clause == "NATURAL JOIN shelter.employees AS e"
    assert "no approved relationship" in refused.reason


def test_a_junction_related_itself_is_read_by_its_own_relationships(store):
    """A junction's own columns, and a visit by no vet of vets, where its two joins are each an
    approved relationship."""
    model = _joined_model(
        _relationship("visits", "pets.id", "visits.pet_id", True),
        _relationship("vet", "visits.vet_id", "vets.id"),
    )
    sql = (
        "select p.name, s.kind, v.name as vet from pet_store.pets p "
        "left join pet_store.visits s on s.pet_id = p.id left join pet_store.vets v "
        "on v.id = s.vet_id"
    )
    graphql = "{ pets { name visits { kind vet { vet: name } } } }"
    assert _graphql(model, sql) == graphql
    answered = [tuple(r.values()) for r in _graphql_rows(model, store, graphql)]
    assert sorted(map(repr, answered)) == sorted(map(repr, store.execute(sql).fetchall()))


_CHECKUPS = (
    "select p.name, v.name as vet from pet_store.pets p join pet_store.visits s "
    "on s.pet_id = p.id and s.kind = 'checkup' join pet_store.vets v on v.id = s.vet_id"
)
_EVERY_VISIT = {
    "via_table_id": _JOIN_TABLES["visits"][0],
    "via_label_source": "fixed",
}


def test_a_junctions_type_is_read_from_every_root(joined, store):
    """The vet's own relationship is of every visit: the checkups are not nested by it, though the
    order is a vet's."""
    sql = f"{_CHECKUPS} order by v.name, p.name"
    seen = _relationship(
        "seen",
        "vets.id",
        "pets.id",
        True,
        **_EVERY_VISIT,
        via_source_column="vet_id",
        via_target_column="pet_id",
        alias="SEEN",
    )
    model = _joined_model(seen)
    assert _refused(model, sql).clause == "p.name"
    every = sql.replace(" and s.kind = 'checkup'", "")
    graphql = (
        "{ vets(where: {seen: {}}, order_by: [{name: asc}]) "
        "{ vet: name seen(order_by: [{name: asc}]) { name } } }"
    )
    assert _graphql(model, every) == graphql
    rows = [sorted(map(repr, r.values())) for r in _graphql_rows(model, store, graphql)]
    assert rows == [sorted(map(repr, r)) for r in store.execute(every).fetchall()]


def test_a_junctions_type_tells_its_relationships_apart(store):
    model = _joined_model(
        _relationship(
            "visited",
            "pets.id",
            "vets.id",
            True,
            **_EVERY_VISIT,
            via_source_column="pet_id",
            via_target_column="vet_id",
            alias="VISITED",
        )
    )
    for sql, field in (
        (_CHECKUPS, "checked_by"),
        (_CHECKUPS.replace(" and s.kind = 'checkup'", ""), "visited"),
    ):
        graphql = f"{{ pets(where: {{{field}: {{}}}}) {{ name {field} {{ vet: name }} }} }}"
        assert _graphql(model, sql) == graphql
        answered = [tuple(r.values()) for r in _graphql_rows(model, store, graphql)]
        assert sorted(answered) == sorted(store.execute(sql).fetchall())


def test_a_long_condition_of_two_tables_converts(joined):
    said = " or ".join(f"a.id = {i} or e.id = {i}" for i in range(40))
    text = _graphql(
        joined,
        "select a.id from shelter.assignments a left join shelter.employees e "
        f"on a.employee_id = e.id where {said}",
    )
    assert text.count("{employee: {id: {eq: ") == 40


@pytest.mark.parametrize("request_of", [rest_request, jsonapi_request, grpc_request])
@pytest.mark.parametrize("where", ["a.status = 'done' or e.id = 2", "not (a.id = 1 or e.id = 2)"])
def test_a_surface_refuses_a_condition_of_two_tables(joined, request_of, where):
    sql = (
        "select a.id from shelter.assignments a left join shelter.employees e "
        f"on a.employee_id = e.id where {where} limit 5"
    )
    with pytest.raises(NoEquivalent):
        request_of(_read(joined, sql), joined.schema, joined.ctx)


def test_using_a_column_no_relationship_joins_is_refused(joined):
    refused = _refused(
        joined, "select a.id from shelter.assignments a join pet_store.pets p using (breed_name)"
    )
    assert refused.clause == "JOIN pet_store.pets AS p USING (breed_name)"
    assert "no approved relationship" in refused.reason


@pytest.mark.parametrize(
    ("sql", "clause", "why"),
    [
        (
            "select a.id from shelter.assignments a join shelter.employees e on a.id = e.id",
            "JOIN shelter.employees AS e ON a.id = e.id",
            "no approved relationship",
        ),
        (
            # The ends of a junction-backed relationship are not joined to each other.
            "select p.id from pet_store.pets p join pet_store.vets v on p.id = v.id",
            "JOIN pet_store.vets AS v ON p.id = v.id",
            "no approved relationship",
        ),
        (
            # Every kind of visit: the relationship is of its checkups.
            "select p.id from pet_store.pets p join pet_store.visits s on s.pet_id = p.id "
            "join pet_store.vets v on v.id = s.vet_id",
            "JOIN pet_store.visits AS s ON s.pet_id = p.id",
            "no approved relationship",
        ),
        (
            "select e.name, a.id from shelter.employees e "
            "left join shelter.assignments a on a.employee_id = e.id",
            "LEFT JOIN shelter.assignments AS a ON a.employee_id = e.id",
            "a field of a only; register the inverse relationship, from shelter.employees AS e",
        ),
        (
            "select b.name, p.id from shelter.breeds b "
            "left join pet_store.pets p on b.name = p.breed_name limit 5",
            "LIMIT 5",
            "counts the joined rows",
        ),
        (
            "select a.id from shelter.assignments a full join shelter.employees e "
            "on a.employee_id = e.id",
            "FULL JOIN shelter.employees AS e ON a.employee_id = e.id",
            "use a LEFT JOIN",
        ),
        (
            "select a.id from shelter.assignments a, shelter.employees e where a.id = 1",
            ", shelter.employees AS e",
            "join them in ON or WHERE",
        ),
        (
            "select a.id from shelter.assignments a cross join shelter.employees e",
            "CROSS JOIN shelter.employees AS e",
            "join them in ON or WHERE",
        ),
        (
            "select a.id from shelter.assignments a, shelter.employees e where a.id = e.id",
            "a.id = e.id",
            "no approved relationship",
        ),
        (
            "select a.id from shelter.assignments a, shelter.employees e, shelter.breeds b "
            "where a.employee_id = e.id and a.breed_name = b.name and b.name = e.name",
            "b.name = e.name",
            "leave out the condition",
        ),
        (
            "select j.id from (shelter.assignments a join shelter.employees e "
            "on a.employee_id = e.id) as j",
            "(shelter.assignments AS a JOIN shelter.employees AS e ON a.employee_id = e.id) AS j",
            "name its tables instead",
        ),
        (
            # A breed's own condition says which of its list's rows are read.
            "select b.name, p.id from shelter.breeds b join pet_store.pets p "
            "on b.name = p.breed_name where b.species = 'cat' or p.id = 1",
            "b.species = 'cat' OR p.id = 1",
            "register the inverse",
        ),
        (
            "select a.id from shelter.assignments a join shelter.employees e "
            "on a.employee_id = e.id where a.status < e.dept",
            "a.status < e.dept",
            "with a literal value",
        ),
        (
            # A breed's own name is answered of it, whether or not the group matches.
            "select a.id, b.species from shelter.assignments a left join (shelter.breeds b "
            "join pet_store.pets p on p.breed_name = b.name) on a.breed_name = b.name",
            "LEFT JOIN (shelter.breeds AS b JOIN pet_store.pets AS p ON p.breed_name = b.name) "
            "ON a.breed_name = b.name",
            "state the condition in WHERE",
        ),
        (
            "select a.id from shelter.assignments a left join shelter.employees e "
            "on a.employee_id = e.id and e.dept = 'cats' order by e.name",
            "e.name",
            "state the condition in WHERE",
        ),
        (
            "select p.name, s.vet_id from pet_store.pets p join pet_store.visits s "
            "on s.pet_id = p.id and s.kind = 'checkup' join pet_store.vets v on v.id = s.vet_id",
            "s.vet_id",
            "register the relationships to and from the junction",
        ),
        (
            f"{_CHECKUPS} limit 5",
            "LIMIT 5",
            "counts the joined rows",
        ),
        (
            "select e.name, a.id from shelter.assignments a "
            "right join shelter.employees e on a.employee_id = e.id",
            "RIGHT JOIN shelter.employees AS e ON a.employee_id = e.id",
            "register the inverse relationship, from shelter.employees AS e",
        ),
        (
            # The visit by no vet of vets is a row of the statement's.
            "select p.name, v.name as vet from pet_store.pets p left join pet_store.visits s "
            "on s.pet_id = p.id and s.kind = 'checkup' left join pet_store.vets v "
            "on v.id = s.vet_id",
            "LEFT JOIN pet_store.vets AS v ON v.id = s.vet_id",
            "RIGHT JOIN the table whose rows are all wanted",
        ),
        (
            "select a.breed_name, count(*) from shelter.assignments a join shelter.breeds b "
            "on a.breed_name = b.name group by a.breed_name",
            "COUNT(*)",
            "where takes no relationship",
        ),
        (
            "select count(*) from shelter.breeds b left join pet_store.pets p "
            "on p.breed_name = b.name",
            "COUNT(*)",
            "repeats a row",
        ),
        (
            "select e.dept, count(*) from shelter.assignments a left join shelter.employees e "
            "on a.employee_id = e.id group by e.dept",
            "e.dept",
            "registered view",
        ),
        (
            "select a.id, e.name from shelter.assignments a left join shelter.employees e "
            "on a.employee_id = e.id and e.dept = 'cats'",
            "LEFT JOIN shelter.employees AS e ON a.employee_id = e.id AND e.dept = 'cats'",
            "takes no condition",
        ),
        (
            "select count(*) from shelter.assignments a join shelter.employees e "
            "on a.employee_id = e.id",
            "COUNT(*)",
            "over joined rows",
        ),
        (
            "select id from shelter.assignments a join shelter.employees e on a.employee_id = e.id",
            "id",
            "more than one",
        ),
    ],
)
def test_a_join_with_no_graphql_equivalent_names_the_clause(joined, sql, clause, why):
    refused = _refused(joined, sql)
    assert refused.clause == clause
    assert why in refused.reason


_LEFT_JOIN = (
    "select a.id, e.name, e.dept from shelter.assignments a "
    "left join shelter.employees e on a.employee_id = e.id where a.id > 10 limit 5"
)


def test_rest_reads_a_left_joins_columns(joined):
    read = _read(joined, _LEFT_JOIN)
    request = rest_request(read, joined.schema, joined.ctx)
    assert dict(parse_qsl(urlsplit(request).query))["fields"] == "id,employee.name,employee.dept"
    assert _rest_compiled(joined, request) == _compiled(
        joined, graphql_query(read, joined.schema, joined.ctx)
    )


def test_jsonapi_includes_a_left_joins_resource(joined):
    assert jsonapi_request(_read(joined, _LEFT_JOIN), joined.schema, joined.ctx) == (
        "/data/jsonapi/shelter/assignments?filter[id][gt]=10&include=employee"
        "&fields[assignments]=id&fields[employee]=name,dept&page[size]=5"
    )


def test_grpc_masks_a_left_joins_columns(joined):
    read = _read(joined, _LEFT_JOIN.replace("a.id > 10", "a.id = 10"))
    call = grpc_request(read, joined.schema, joined.ctx)
    assert call.body["read_mask"] == {"paths": ["id", "employee.name", "employee.dept"]}
    text, values, _mask = row_read_graphql(
        joined.ctx, joined.schema, "Assignments", call.body["limit"], call.body, "admin"
    )
    assert _compiled(joined, text, values) == _compiled(
        joined, graphql_query(read, joined.schema, joined.ctx)
    )


@pytest.mark.parametrize("request_of", [rest_request, jsonapi_request, grpc_request])
def test_a_surface_that_filters_by_no_related_row_refuses_an_inner_join(joined, request_of):
    sql = _LEFT_JOIN.replace("left join", "join").replace("a.id > 10", "a.id = 10")
    with pytest.raises(NoEquivalent) as caught:
        request_of(_read(joined, sql), joined.schema, joined.ctx)
    assert caught.value.clause == "JOIN shelter.employees AS e ON a.employee_id = e.id"
    assert "with a related row or not" in caught.value.reason


# --- A metric's expansion names its tables bare -------------------------------------------------


def test_bare_table_names_are_qualified(model):
    tree = parse_statement(
        "SELECT SUM(orders.amount) AS value FROM orders WHERE orders.region = 'US'"
    )
    qualify_tables(tree, model.ctx, model.path_map)
    out = graphql_equivalents(
        tree, "SELECT value FROM metrics.revenue", model.schema, model.ctx, model.path_map
    )
    assert out["graphql"].query == (
        '{ orders_aggregate(where: {region: {eq: "US"}}) { aggregate { sum { amount } } } }'
    )


# --- Cypher and SPARQL --------------------------------------------------------------------------


def _cypher(model, sql: str) -> str | None:
    tree = parse_statement(sql)
    qualify_tables(tree, model.ctx, model.path_map)
    return semantic_sql_to_cypher(tree.sql(dialect="postgres"), model.lm, model.ctx)


def test_cypher_reads_each_column_through_its_node(model):
    assert _cypher(
        model,
        "select region, count(*), sum(amount) from sales.orders group by region order by sum(amount) desc limit 5",
    ) == (
        "MATCH (a:Orders)\nRETURN a.region, COUNT(*), SUM(a.amount)\nORDER BY SUM(a.amount) DESC\nLIMIT 5"
    )


def test_cypher_has_no_form_for_having(model):
    assert (
        _cypher(
            model, "select region, count(*) from sales.orders group by region having count(*) > 3"
        )
        is None
    )


@pytest.mark.parametrize(
    "name",
    [
        "a_natural_join",
        "a_natural_left_join",
        "a_join_within_parentheses",
        "a_left_join_of_a_join_within_parentheses",
        "a_right_join",
        "a_right_join_that_is_not_first",
        "parentheses_first",
    ],
)
def test_cypher_has_no_form_for_a_join_it_has_no_pattern_for(joined, name):
    """None, not a MATCH without the join: its RETURN read a variable nothing bound."""
    lm = CypherLabelMap.from_schema(joined.ctx, domain_access=["*"])
    assert semantic_sql_to_cypher(_JOINS[name][0], lm, joined.ctx) is None


def test_sparql_from_the_cypher(model):
    cypher = _cypher(
        model, "select id, region from sales.orders where region = 'US' order by id limit 5"
    )
    assert cypher is not None
    types = {("Orders", "id"): "INTEGER", ("Orders", "region"): "VARCHAR"}
    vocab = build_vocabulary(model.lm, BASE, types, Grounding())
    sparql = ir_to_sparql(parse_cypher(cypher), vocab, model.lm)
    assert "FILTER" in sparql and "LIMIT 5" in sparql and "ORDER BY" in sparql


@pytest.fixture
def demo():
    """The default demo's ``shelter.animal_breeds`` and ``pet_store.pets`` joined by BREED_INFO
    (config/provisa.yaml), under its naming: ``domain_prefix`` on, so a node's type name is not
    the label a statement names it by."""
    _naming.configure()  # the deployment's default convention, as the demo runs
    tables = [
        {
            **_table(1, "animal_breeds", ["id", "name", "species"], False),
            "domain_id": "shelter",
            "source_id": "graphql-demo",
        },
        {
            **_table(2, "pets", ["id", "name", "breed_name"], False),
            "domain_id": "pet_store",
            "source_id": "petstore-pg",
        },
    ]
    rels = [
        {
            "id": "pets-to-shelter-breed",
            "source_table_id": 2,
            "target_table_id": 1,
            "source_column": "breed_name",
            "target_column": "name",
            "cardinality": "many-to-one",
            "alias": "BREED_INFO",
        },
        {
            "id": "shelter-breed-to-pets",
            "source_table_id": 1,
            "target_table_id": 2,
            "source_column": "name",
            "target_column": "breed_name",
            "cardinality": "one-to-many",
            "alias": "PETS_OF_BREED",
        },
    ]
    si = SchemaInput(
        tables=tables,
        relationships=rels,
        column_types={
            1: [_col("id", "integer"), _col("name", "varchar"), _col("species", "varchar")],
            2: [_col("id", "integer"), _col("name", "varchar"), _col("breed_name", "varchar")],
        },
        naming_rules=[],
        role={"id": "admin", "capabilities": [], "domain_access": ["*"]},
        domains=[
            {"id": "shelter", "description": "Shelter"},
            {"id": "pet_store", "description": "Pet store"},
        ],
        domain_prefix=True,
    )
    ctx = build_context(si)
    return SimpleNamespace(
        ctx=ctx,
        path_map=build_table_path_map(si),
        lm=CypherLabelMap.from_schema(ctx, domain_access=["*"]),
    )


def test_sparql_of_a_join_names_each_node_by_its_class(demo):
    """The SQL explorer's Convert to API on a join of the demo's two domains: the Cypher names
    each node by its served label (AnimalBreeds), and the SPARQL types each by its class and joins
    them by the relationship's predicate."""
    from provisa.sparql_query.vocabulary import column_types_of

    cypher = _cypher(
        demo,
        'SELECT * FROM "shelter"."animal_breeds" AS s JOIN "pet_store"."pets" AS t '
        "ON s.name = t.breed_name LIMIT 25",
    )
    assert cypher is not None
    assert ":AnimalBreeds" in cypher
    vocab = build_vocabulary(demo.lm, BASE, column_types_of(demo.lm, demo.ctx), Grounding())
    sparql = ir_to_sparql(parse_cypher(cypher), vocab, demo.lm)
    assert f"{BASE}/vocab/shelter/" in sparql and f"{BASE}/vocab/pet_store/" in sparql
    assert "rel:" in sparql and "LIMIT 25" in sparql


# --- POST /data/sql/convert ---------------------------------------------------------------------


@asynccontextmanager
async def serving(monkeypatch, model, types: dict[tuple[str, str], str]):
    """A client of the served app, its acting role served ``model``, whose vocabulary types its
    properties ``types``."""
    import provisa.api.app as app_mod
    from httpx import ASGITransport, AsyncClient

    from provisa.api.app import create_app
    from provisa.core.config_loader import parse_config_dict
    from provisa.core.models import Metric

    monkeypatch.setattr(app_mod.state, "auth_config", None)
    monkeypatch.setattr(
        app_mod.state,
        "config",
        parse_config_dict({"sources": [], "domains": [], "tables": [], "roles": []}),
    )
    monkeypatch.setattr(app_mod.state, "roles", {"org_admin": {"id": "org_admin"}})
    monkeypatch.setattr(
        app_mod.state,
        "tables",
        [
            {
                "id": 1,
                "table_name": "orders",
                "columns": [{"column_name": "amount"}, {"column_name": "region"}],
            }
        ],
        raising=False,
    )
    monkeypatch.setattr(
        app_mod.state,
        "metrics",
        {"revenue": Metric(name="revenue", expression="SUM(orders.amount)")},
        raising=False,
    )
    monkeypatch.setattr(app_mod.state, "relationships", [], raising=False)
    surface = SimpleNamespace(schema=model.schema, context=model.ctx, table_path_map=model.path_map)
    monkeypatch.setattr(
        "provisa.api.data.endpoint_convert.role_surface",
        lambda _state, role: surface if role == "org_admin" else None,
    )
    stand_in_label_map(monkeypatch, lambda *_a: model.lm)

    async def vocabulary(_state, _role, _ctx, lm):
        return build_vocabulary(lm, BASE, types, Grounding())

    monkeypatch.setattr("provisa.api.rest.sparql_router.vocabulary_for", vocabulary)
    transport = ASGITransport(app=create_app(), raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def convert(monkeypatch, model):
    types = {("Orders", "id"): "INTEGER", ("Orders", "region"): "VARCHAR"}
    async with serving(monkeypatch, model, types) as client:
        yield client


async def _convert(client, sql: str) -> dict:
    response = await client.post("/data/sql/convert", json={"sql": sql, "role": "org_admin"})
    assert response.status_code == 200, response.text
    return response.json()


async def test_endpoint_answers_every_surface(convert):
    body = await _convert(
        convert, "select id, region from sales.orders where region = 'US' order by id limit 5"
    )
    assert set(body) == {"graphql", "rest", "jsonapi", "grpc", "mcp", "cypher", "sparql"}
    assert body["graphql"] == {
        "query": '{ orders(where: {region: {eq: "US"}}, order_by: [{id: asc}], limit: 5) '
        "{ id region } }",
        "clause": None,
        "reason": None,
        "missing": [],
    }
    assert body["rest"]["query"].startswith("GET /data/rest/sales/orders?")
    assert body["jsonapi"]["query"].startswith("/data/jsonapi/sales/orders?")
    assert body["grpc"]["clause"] == "ORDER BY id"
    assert body["mcp"]["query"]["tool"] == "run_sql"
    assert body["cypher"]["query"].startswith("MATCH (a:Orders)")
    assert "SELECT" in body["sparql"]["query"]


async def test_endpoint_says_a_jsonapi_request_is_the_first_page(convert):
    body = await _convert(convert, "select id from sales.orders")
    assert body["jsonapi"] == {
        "query": "/data/jsonapi/sales/orders?fields[orders]=id&page[size]=1000",
        "clause": None,
        "reason": None,
        "first_page": {"rows": 1000, "limit": None, "linked": True},
    }
    body = await _convert(convert, "select id from sales.orders limit 5000")
    assert body["jsonapi"]["first_page"] == {"rows": 1000, "limit": 5000, "linked": True}
    body = await _convert(convert, "select id from sales.orders limit 5")
    assert body["jsonapi"]["first_page"] is None
    body = await _convert(convert, "select sum(amount), max(created_at) from sales.orders")
    assert body["jsonapi"]["first_page"] is None


async def test_endpoint_names_the_clause_with_no_equivalent(convert):
    body = await _convert(convert, "select distinct region from sales.orders")
    assert body["graphql"] == {
        "query": None,
        "clause": "DISTINCT",
        "reason": "a root field reads every row",
        "missing": [],
    }
    assert body["rest"]["clause"] == "DISTINCT"


async def test_endpoint_having_has_no_cypher_or_sparql(convert):
    body = await _convert(
        convert, "select region, count(*) from sales.orders group by region having count(*) > 1"
    )
    assert body["graphql"]["query"] is not None
    assert body["cypher"]["clause"] == "HAVING COUNT(*) > 1"
    assert body["sparql"] == body["cypher"]


async def test_endpoint_converts_a_metric_read(convert):
    body = await _convert(convert, "SELECT value FROM metrics.revenue")
    assert body["graphql"]["query"] == "{ orders_aggregate { aggregate { sum { amount } } } }"
    assert body["mcp"]["query"]["arguments"]["sql"] == "SELECT value FROM metrics.revenue"


async def test_endpoint_unknown_metric_is_named(convert):
    body = await _convert(convert, "SELECT value FROM metrics.nope")
    assert body["graphql"]["clause"] is None
    assert "nope" in body["graphql"]["reason"]


# --- Provisa's own GraphQL-shape SQL ------------------------------------------------------------


def _shown(model, text: str, *, flat: bool) -> str:
    """The statement the GraphQL page opens ``text`` in SQL as (api/admin/dev_queries.py): the
    compiled statement before governance, its tables semantic, its values the provisa-params
    directive; shaped, or plain where ``flat``."""
    from provisa.compiler.params import render_with_params, with_params
    from provisa.compiler.sql_rewrite import make_semantic_sql
    from provisa.core.domain_policy import without_key_marks

    document = parse_query(model.schema, text, None, ctx=model.ctx)
    (compiled,) = compile_query(document, model.ctx, None, flat=flat, row_ids=False)
    tree = make_semantic_sql(with_params(compiled.statement_copy(), compiled.params), model.ctx)
    return without_key_marks(render_with_params(tree))


def _converted(model, sql: str) -> dict:
    tree = parse_statement(sql)
    qualify_tables(tree, model.ctx, model.path_map)
    return graphql_equivalents(tree, sql, model.schema, model.ctx, model.path_map)


@pytest.fixture
def shelter():
    """The default demo's shape (2026-12-26 screenshot): its tables named with their domain's
    prefix (``s__assignments``), its fields camelCase, an assignment's to-one ``breed``."""
    _naming.configure(gql="apollo_graphql")
    tables = [
        {
            **_table(1, "assignments", [], True),
            "domain_id": "s",
            "schema_name": "shelter",
            "columns": [
                {"column_name": c, "visible_to": ["admin"]}
                for c in ("id", "employee_id", "breed_name", "role", "start_date", "end_date")
            ],
        },
        {
            **_table(2, "breeds", [], True),
            "domain_id": "s",
            "schema_name": "shelter",
            "columns": [
                {"column_name": c, "visible_to": ["admin"]}
                for c in ("name", "care_level", "description")
            ],
        },
    ]
    si = SchemaInput(
        tables=tables,
        relationships=[
            {
                "id": "breed",
                "source_table_id": 1,
                "source_column": "breed_name",
                "target_table_id": 2,
                "target_column": "name",
                "cardinality": "many-to-one",
                "graphql_alias": "breed",
            }
        ],
        column_types={
            1: [
                _col("id", "integer"),
                _col("employee_id", "integer", nullable=True),
                _col("breed_name", "varchar(40)", nullable=True),
                _col("role", "varchar(40)", nullable=True),
                _col("start_date", "date", nullable=True),
                _col("end_date", "date", nullable=True),
            ],
            2: [
                _col("name", "varchar(40)"),
                _col("care_level", "varchar(20)", nullable=True),
                _col("description", "varchar(200)", nullable=True),
            ],
        },
        naming_rules=[],
        role={"id": "admin", "capabilities": [], "domain_access": ["*"]},
        domains=[{"id": "s", "description": "Shelter"}],
        domain_prefix=True,
    )
    ctx = build_context(si)
    return SimpleNamespace(
        schema=generate_schema(si),
        ctx=ctx,
        path_map=build_table_path_map(si),
        lm=CypherLabelMap.from_schema(ctx, domain_access=["*"]),
    )


#: The maintainer's query (2026-12-26 screenshot): the demo's assignments and their breed.
_ASSIGNMENTS_WITH_BREED = (
    "{ s__assignments(limit: 25) { id employeeId breedName role startDate endDate "
    "breed { careLevel description name } } }"
)


@pytest.mark.parametrize("flat", [False, True], ids=["shaped", "plain"])
def test_the_graphql_pages_sql_converts_back(shelter, flat):
    sql = _shown(shelter, _ASSIGNMENTS_WITH_BREED, flat=flat)
    if not flat:
        assert "ROW_NUMBER() OVER" in sql  # the head-of-key read a to-one field compiles to
    out = _converted(shelter, sql)
    assert out["graphql"].query == _ASSIGNMENTS_WITH_BREED
    assert out["rest"].query is not None
    assert out["mcp"].query == {"tool": "run_sql", "arguments": {"sql": sql}}


@pytest.mark.parametrize("flat", [False, True], ids=["shaped", "plain"])
async def test_endpoint_answers_every_surface_for_the_graphql_pages_sql(monkeypatch, shelter, flat):
    sql = _shown(shelter, _ASSIGNMENTS_WITH_BREED, flat=flat)
    types = {
        ("S__Assignments", c): "VARCHAR"
        for c in ("id", "employee_id", "breed_name", "role", "start_date", "end_date")
    } | {("S__Breeds", c): "VARCHAR" for c in ("name", "care_level", "description")}
    async with serving(monkeypatch, shelter, types) as client:
        body = await _convert(client, sql)
    assert body["graphql"]["query"] == _ASSIGNMENTS_WITH_BREED
    for surface in ("rest", "jsonapi", "grpc", "mcp", "cypher"):
        assert body[surface]["query"] is not None, (surface, body[surface])
    assert "-[:IS_BREED]->" in body["cypher"]["query"]
    if not flat:
        # The shaped answer nests the breed as an object, which a SPARQL row cannot hold.
        assert body["sparql"]["clause"] is None
        assert "A nested object (a map) has no SPARQL form here" in body["sparql"]["reason"]


def test_an_edited_statement_is_read_as_written(shelter):
    """A statement edited away from the shape Provisa writes is read clause by clause, and
    refused by the clause with no form (here the head-of-key read's window)."""
    sql = _shown(shelter, _ASSIGNMENTS_WITH_BREED, flat=False).replace(
        'PARTITION BY "t1"."name"', 'PARTITION BY "t1"."care_level"'
    )
    out = _converted(shelter, sql)
    assert out["graphql"].query is None
    assert out["graphql"].reason == "a window function has no form"


def test_a_typed_value_written_by_hand_is_refused(model):
    """A CAST converts only where the statement is Provisa's own: written by hand, a type can say
    other rows than GraphQL's text of the value."""
    out = _converted(
        model, "select id from sales.orders where created_at > cast('2026-01-01 23:00' as date)"
    )
    assert out["graphql"].query is None
    assert out["graphql"].clause == "CAST('2026-01-01 23:00' AS DATE)"


def test_plain_sql_drops_what_its_compile_restates(joined):
    """The plain statement orders a root's rows by its own columns and caps a LATERAL list's
    rows by the relationship's default: an order_by that is that order, and a limit that is
    that default, compile to the same statement, so the query read back leaves them out."""
    asked = "{ assignments(order_by: [{id: asc}]) { id breed { name } } }"
    sql = _shown(joined, asked, flat=True)
    assert _converted(joined, sql)["graphql"].query == "{ assignments { id breed { name } } }"
