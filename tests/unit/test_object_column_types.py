# Copyright (c) 2026 Kenneth Stott
# Canary: 270aa17e-625e-4e31-999c-661b31bd5db2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An object column's type is what its own table serves the role, and its value is the JSON it holds
(REQ-1408, REQ-1929).

``employees.contact`` and ``pets.contact`` share a name, and a role may be hidden a field of one and
not of the other: each is read by its own table's grants in all six languages, inside a nested
object too. A remote source registers a list of objects as it does an object, so a group's nodes
answer the selected fields of each item of a list. A column that declares fields and is no JSON is
served as the scalar it is."""

# Requirements: REQ-1408, REQ-1929

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
import sqlglot.expressions as exp

from provisa.compiler import naming as _naming
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.parser import GraphQLValidationError, parse_query
from provisa.compiler.schema_gen import generate_schema
from provisa.compiler.sql_gen import compile_query
from provisa.executor.json_encoders import graphql_field, result_batches
from provisa.executor.result import QueryResult
from provisa.nl import executor
from provisa.transpiler.transpile import transpile, transpile_to_duckdb
from tests.unit import test_nl_object_column_every_language as one_table
from tests.unit.test_nl_object_column_every_language import _ROLE, _column, _schema_input

state = one_table.state  # the fixture, over this module's ``surface``


def _field(name: str, hidden: bool = False, **more: Any) -> dict:
    return {"name": name, "type": "string", "visible_to": ["hr"] if hidden else [], **more}


def _fields(*, home_hidden: bool = False, pin_hidden: bool = False) -> list[dict]:
    inside = [_field("street"), _field("pin", pin_hidden)]
    return [
        _field("phone"),
        _field("home", home_hidden),
        _field("addr", type="object", fields=inside),
    ]


_SHOWN = _fields()
_HOME_HIDDEN = _fields(home_hidden=True)
_PIN_HIDDEN = _fields(pin_hidden=True)

#: What the role is served of each table's ``contact``, by the fields declared of it.
_SERVED = {
    "shown": (_SHOWN, "phone home addr { street pin }"),
    "home hidden": (_HOME_HIDDEN, "phone addr { street pin }"),
    "pin hidden": (_PIN_HIDDEN, "phone home addr { street }"),
}
_BOTH_WAYS = [
    ("home hidden", "shown"),
    ("shown", "home hidden"),
    ("pin hidden", "shown"),
    ("shown", "pin hidden"),
    ("home hidden", "pin hidden"),
]


def _contact(table: str) -> dict:
    return {
        "phone": f"{table}-phone",
        "home": f"{table}-home",
        "addr": {"street": f"{table}-street", "pin": f"{table}-pin"},
    }


def _granted(table: str, served: str) -> dict:
    """``table``'s contact as the role is served it."""
    contact = _contact(table)
    if served == "home hidden":
        del contact["home"]
    if served == "pin hidden":
        del contact["addr"]["pin"]
    return contact


def _two_tables(employees: str, pets: str):
    si = _schema_input()
    si.tables[0]["columns"][2] = _column("contact", object_fields=_SERVED[employees][0])
    si.tables[1]["columns"].append(_column("contact", object_fields=_SERVED[pets][0]))
    si.column_types[2].append(ColumnMetadata("contact", "jsonb", True))
    return si


def _surface(si) -> SimpleNamespace:
    return SimpleNamespace(schema=generate_schema(si), context=build_context(si))


@pytest.fixture(autouse=True)
def names():
    _naming.configure(gql="apollo_graphql", sql="snake")
    yield
    _naming.configure()


@pytest.fixture(params=_BOTH_WAYS, ids=lambda p: f"employees {p[0]}, pets {p[1]}")
def served(request):
    return dict(zip(("employees", "pets"), request.param, strict=True))


@pytest.fixture()
def surface(served):
    return _surface(_two_tables(**served))


def _both_on_duckdb(sql: str, params: list) -> QueryResult:
    con = duckdb.connect()
    con.execute("CREATE SCHEMA public")
    con.execute("CREATE TABLE public.employees (id INTEGER, department VARCHAR, contact JSON)")
    con.execute(
        "CREATE TABLE public.pets (id INTEGER, species VARCHAR, employee_id INTEGER, contact JSON)"
    )
    con.execute("INSERT INTO public.employees VALUES (1, 'care', ?)", [_said("employees")])
    con.execute("INSERT INTO public.pets VALUES (7, 'cat', 1, ?)", [_said("pets")])
    cursor = con.execute(transpile_to_duckdb(sql, generated=False), params)
    columns = [d[0] for d in cursor.description]
    return QueryResult(rows=cursor.fetchall(), column_names=columns)


def _said(table: str) -> str:
    return json.dumps(_contact(table))


@pytest.fixture()
def both(state, monkeypatch):
    async def _execute(plan, _state):
        return _both_on_duckdb(plan.sql, plan.exec_params)

    monkeypatch.setattr("provisa.pgwire._pipeline._execute_plan", _execute)
    return state


# -- two tables' object columns of one name --------------------------------------------------------


@pytest.mark.parametrize("table", ["employees", "pets"])
async def test_each_table_answers_the_fields_it_grants(both, served, table):
    """Nothing the role is granted is lost, and nothing it is hidden is answered."""
    inside = _SERVED[served[table]][1]
    paths = {
        "shown": "contact.phone,contact.home,contact.addr.street,contact.addr.pin",
        "home hidden": "contact.phone,contact.addr.street,contact.addr.pin",
        "pin hidden": "contact.phone,contact.home,contact.addr.street",
    }[served[table]]
    requests = {
        "graphql": f"{{ {table} {{ id contact {{ {inside} }} }} }}",
        "grpc": f"Query{table.capitalize()}",
        "jsonapi": f"/data/jsonapi/shelter/{table}",
        "openapi": f"GET /data/rest/shelter/{table}?fields=id,{paths}",
    }
    answers = {
        language: await executor.execute(query, language, _ROLE, both, deliver=None)
        for language, query in requests.items()
    }
    found = {
        "graphql": answers["graphql"]["data"][table][0]["contact"],
        "grpc": answers["grpc"]["rows"][0]["contact"],
        "jsonapi": answers["jsonapi"]["data"][0]["attributes"]["contact"],
        "openapi": answers["openapi"]["data"][0]["contact"],
    }
    assert found == dict.fromkeys(requests, _granted(table, served[table]))


@pytest.mark.parametrize("table", ["employees", "pets"])
async def test_each_table_refuses_the_field_it_hides(both, surface, served, table):
    hidden = {
        "home hidden": ("home", "contact.home"),
        "pin hidden": ("addr { pin }", "contact.addr.pin"),
    }
    if served[table] == "shown":
        found = parse_query(
            surface.schema,
            f"{{ {table} {{ contact {{ home addr {{ pin }} }} }} }}",
            ctx=surface.context,
        )
        assert found is not None
        return
    selected, path = hidden[served[table]]
    with pytest.raises(GraphQLValidationError):
        parse_query(
            surface.schema, f"{{ {table} {{ contact {{ {selected} }} }} }}", ctx=surface.context
        )
    for language, query in (
        ("grpc", f"Query{table.capitalize()}(read_mask=[id, {path}])"),
        ("openapi", f"GET /data/rest/shelter/{table}?fields=id,{path}"),
    ):
        with pytest.raises(Exception, match=path.replace(".", r"\.")):
            await executor.execute(query, language, _ROLE, both, deliver=None)


@pytest.mark.parametrize("table", ["employees", "pets"])
def test_each_tables_sql_and_cypher_answer_the_fields_it_grants(both, surface, served, table):
    from provisa.api.admin.dev_queries import _compile_cypher_for_result
    from provisa.compiler.sql_rewrite import make_semantic_sql
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.assembler import assemble_rows
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.gql.label_map import CypherLabelMap
    from provisa.gql.translator import cypher_to_sql
    from tests.sql_text import rewrite_semantic_to_physical

    ctx, granted = surface.context, _granted(table, served[table])
    document = parse_query(
        surface.schema, f"{{ {table} {{ id contact {{ {_SERVED[served[table]][1]} }} }} }}", ctx=ctx
    )
    (compiled,) = compile_query(document, ctx, {})
    answer = _both_on_duckdb(compiled.sql, list(compiled.params))
    leaves = [v for v in granted.values() if isinstance(v, str)] + list(granted["addr"].values())
    assert sorted(answer.rows[0][1:]) == sorted(leaves)

    cypher, refused = _compile_cypher_for_result(
        ctx, both, both.roles[_ROLE], document, {}, False, False, 0
    )
    assert refused is None and cypher is not None
    labels = CypherLabelMap.from_schema(ctx, domain_access=["*"], all_tables=None)
    tree, _params, variables = cypher_to_sql(parse_cypher(cypher), labels, {})
    tree = make_semantic_sql(apply_graph_rewrites(tree, variables, labels), ctx)
    read = _both_on_duckdb(rewrite_semantic_to_physical(tree.sql(dialect="postgres"), ctx), [])
    rows = [dict(zip(read.column_names, row, strict=True)) for row in read.rows]
    assert assemble_rows(rows, variables)[0]["contact"] == granted


def test_a_type_of_other_fields_is_named_for_its_table(surface, served):
    """The first keeps the column's name, as every type of the name does where the fields agree."""
    types = surface.schema.type_map
    assert surface.schema.get_type("Employees").fields["contact"].type is types["ContactObject"]
    assert surface.schema.get_type("Pets").fields["contact"].type is types["Pets_ContactObject"]


def test_columns_served_the_same_fields_share_the_type():
    si = _two_tables("home hidden", "home hidden")
    schema = generate_schema(si)
    contact = schema.get_type("ContactObject")
    assert schema.get_type("Employees").fields["contact"].type is contact
    assert schema.get_type("Pets").fields["contact"].type is contact
    assert not [name for name in schema.type_map if name.startswith("Pets_")]


def test_two_objects_of_one_name_inside_one_table_are_told_apart():
    si = _schema_input()
    si.tables[0]["columns"][2] = _column("contact", object_fields=_PIN_HIDDEN)
    si.tables[0]["columns"].append(_column("office", object_fields=_SHOWN))
    si.column_types[1].append(ColumnMetadata("office", "jsonb", True))
    fields = generate_schema(si).get_type("Employees").fields
    assert sorted(fields["contact"].type.fields["addr"].type.fields) == ["street"]
    assert sorted(fields["office"].type.fields["addr"].type.fields) == ["pin", "street"]


# -- a list of objects in a group's nodes ------------------------------------------------------------

_LISTED = (
    "{ employeesGroupBy(by: [department]) { groupKey nodes"
    " { id contact { phone age ok pay addr { street } } } } }"
)
_TYPED = [
    *_SHOWN,
    _field("age", type="integer"),
    _field("ok", type="boolean"),
    _field("pay", type="number"),
]
_ITEMS = [
    {
        "phone": 'a "b" \u00e9',
        "home": "1 Elm St",
        "age": 5,
        "ok": True,
        "pay": 1.5,
        "addr": {"street": "Elm", "pin": "9"},
    },
    {"phone": None, "home": "2 Elm St", "ok": False},
]
#: A number and a boolean are ones, and a field the item has not is null.
_READ = [
    {"phone": 'a "b" \u00e9', "age": 5, "ok": True, "pay": 1.5, "addr": {"street": "Elm"}},
    {"phone": None, "age": None, "ok": False, "pay": None, "addr": None},
]
_VALUES = [
    pytest.param(_ITEMS, _READ, id="two items"),
    pytest.param([], [], id="an empty list"),
    pytest.param([_ITEMS[0], None], [_READ[0], None], id="an absent item"),
    pytest.param(_ITEMS[0], _READ[0], id="one object"),
    pytest.param(None, None, id="no value"),
]


def test_a_json_null_in_a_groups_nodes_is_null():
    compiled = _listed_statement()
    con = duckdb.connect()
    con.execute("CREATE SCHEMA public")
    con.execute("CREATE TABLE public.employees (id INTEGER, department VARCHAR, contact JSON)")
    con.execute("INSERT INTO public.employees VALUES (1, 'care', 'null')")
    cursor = con.execute(transpile_to_duckdb(compiled.sql, generated=True), list(compiled.params))
    columns = [d[0] for d in cursor.description]
    assert _nodes(QueryResult(cursor.fetchall(), columns), compiled) == [None]


def _listed_statement() -> Any:
    si = _schema_input()
    si.tables[0]["columns"][2] = _column("contact", object_fields=_TYPED)
    surface = _surface(si)
    document = parse_query(surface.schema, _LISTED, {}, ctx=surface.context)
    (compiled,) = compile_query(document, surface.context, {})
    return compiled


def _nodes(result: QueryResult, compiled: Any) -> list:
    (group,) = json.loads(graphql_field(result_batches(result), compiled.columns).body)
    return [node["contact"] for node in group["nodes"]]


@pytest.mark.parametrize("held,read", _VALUES)
def test_a_groups_nodes_answer_the_selected_fields_of_each_item(held, read):
    compiled = _listed_statement()
    con = duckdb.connect()
    con.execute("CREATE SCHEMA public")
    con.execute("CREATE TABLE public.employees (id INTEGER, department VARCHAR, contact JSON)")
    said = None if held is None else json.dumps(held)
    con.execute("INSERT INTO public.employees VALUES (1, 'care', ?)", [said])
    cursor = con.execute(transpile_to_duckdb(compiled.sql, generated=True), list(compiled.params))
    columns = [d[0] for d in cursor.description]
    assert _nodes(QueryResult(cursor.fetchall(), columns), compiled) == [read]


@pytest.mark.parametrize("held,read", _VALUES)
def test_a_groups_nodes_answer_each_item_on_clickhouse(held, read):
    from chdb import session

    compiled = _listed_statement()
    server = session.Session()
    server.query("CREATE DATABASE IF NOT EXISTS public")
    server.query(
        "CREATE TABLE public.employees (id Int32, department String, contact Nullable(String))"
        " ENGINE = Memory"
    )
    said = "NULL" if held is None else exp.Literal.string(json.dumps(held)).sql("clickhouse")
    server.query(f"INSERT INTO public.employees VALUES (1, 'care', {said})")
    sql = transpile(compiled.sql, "clickhouse", generated=True)
    (row,) = json.loads(str(server.query(sql, "JSONCompact")))["data"]
    names = [c.column for c in compiled.columns]
    server.close()
    assert _nodes(QueryResult([tuple(row)], names), compiled) == [read]


@pytest.mark.parametrize("dialect", ["mysql", "sqlite", "snowflake", "bigquery", "databricks"])
def test_a_dialect_with_no_list_form_answers_the_whole_value_where_every_field_is_served(dialect):
    """Never an object of nulls; a role hidden a field is refused (test_object_lists_in_cypher)."""
    from provisa.transpiler.object_lists import MARKER

    said = transpile(_listed_statement().sql, dialect, generated=True).lower()
    assert MARKER not in said and "contact" in said and "phone" not in said


# -- a column that declares fields and is no JSON -----------------------------------------------------


@pytest.mark.parametrize("data_type", ["varchar", "text", "JSON", "object", "variant"])
def test_an_unmasked_grpc_read_of_a_scalar_that_declares_fields(data_type):
    from provisa.grpc.query_ir import grpc_table_to_graphql, grpc_table_to_group_by_graphql_text

    si = _schema_input()
    si.column_types[1][2] = ColumnMetadata("contact", data_type, True)
    surface = _surface(si)
    lowered = grpc_table_to_graphql(surface.context, surface.schema, "Employees", 10, None, None)
    assert lowered is not None
    assert lowered[0] == "{ employees(limit: 10) { id department contact } }"
    grouped = grpc_table_to_group_by_graphql_text(
        surface.context, "Employees", ["department"], ["count"], True, None, schema=surface.schema
    )
    assert grouped is not None and "nodes { id department contact }" in grouped
    for text in (lowered[0], grouped):
        document = parse_query(surface.schema, text, {}, ctx=surface.context)
        assert compile_query(document, surface.context, {})
