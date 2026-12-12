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
        ("select id as k from sales.orders", "AS k", "as served"),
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
        ("select id from sales.orders", "LIMIT"),
        ("select id from sales.orders limit 10 offset 5", "OFFSET 5"),
        ("select id from sales.orders limit 5000", "LIMIT 5000"),
        ("select sum(amount) from sales.orders", "SUM(amount)"),
    ],
)
def test_jsonapi_refusals_name_the_clause(model, sql, clause):
    with pytest.raises(NoEquivalent) as caught:
        jsonapi_request(_read(model, sql), model.schema, model.ctx)
    assert caught.value.clause == clause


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
    text = aggregate_graphql_text(model.ctx, "OrdersGroupBy", call.body, "admin")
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


@pytest.fixture
async def convert(monkeypatch, model):
    """The served app, its acting role served ``model``."""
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
    stand_in_label_map(monkeypatch, lambda _ctx, _role, _state: model.lm)
    types = {("Orders", "id"): "INTEGER", ("Orders", "region"): "VARCHAR"}

    async def vocabulary(_state, _role, _ctx, lm):
        return build_vocabulary(lm, BASE, types, Grounding())

    monkeypatch.setattr("provisa.api.rest.sparql_router.vocabulary_for", vocabulary)
    transport = ASGITransport(app=create_app(), raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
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
    }
    assert body["rest"]["query"].startswith("GET /data/rest/sales/orders?")
    assert body["jsonapi"]["query"].startswith("/data/jsonapi/sales/orders?")
    assert body["grpc"]["clause"] == "ORDER BY id"
    assert body["mcp"]["query"]["tool"] == "run_sql"
    assert body["cypher"]["query"].startswith("MATCH (a:Orders)")
    assert "SELECT" in body["sparql"]["query"]


async def test_endpoint_names_the_clause_with_no_equivalent(convert):
    body = await _convert(convert, "select distinct region from sales.orders")
    assert body["graphql"] == {
        "query": None,
        "clause": "DISTINCT",
        "reason": "a root field reads every row",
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
    assert body["graphql"]["clause"] == "FROM metrics"
    assert "nope" in body["graphql"]["reason"]
