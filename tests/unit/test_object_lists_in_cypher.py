# Copyright (c) 2026 Kenneth Stott
# Canary: 5670df5e-92d1-4d32-8868-1fdc57afafce
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Cypher generated from a GraphQL read of an object column, over a list of objects (REQ-1408,
REQ-1929): in rows, under a relationship and in a group's nodes it answers each item's selected
fields, as it answers an object's, on DuckDB and ClickHouse here and on PostgreSQL and Trino in
tests/integration/test_object_lists_on_engines.py. A dialect with no form of a list answers the
whole value to a role served all of it, and refuses by name any other."""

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
from provisa.compiler.parser import parse_query
from provisa.compiler.schema_gen import generate_schema
from provisa.compiler.sql_gen import compile_query
from provisa.transpiler.object_lists import MARKER
from provisa.transpiler.transpile import transpile, transpile_to_duckdb
from tests.unit.test_nl_object_column_every_language import _ROLE, _column, _schema_input
from tests.unit.test_object_column_types import _field

_INSIDE = "contact { phone tel: phone age ok pay addr { street } }"
#: Each place the column is read in, as the GraphQL its Cypher is generated from.
READS = {
    "rows": f"{{ employees {{ id {_INSIDE} }} }}",
    "a relationship": f"{{ pets {{ id employee {{ id {_INSIDE} }} }} }}",
    "a group's nodes": (
        "{ employeesGroupBy(by: [department]) { groupKey aggregate { count }"
        f" nodes {{ id {_INSIDE} }} }} }}"
    ),
}
_HOME = "1 Elm St"
_ITEM = {
    "phone": 'a "b" \u00e9',
    "home": _HOME,
    "age": 5,
    "ok": True,
    "pay": 1.5,
    "addr": {"street": "Elm", "pin": "9"},
}
_SPARE = {"phone": None, "home": _HOME, "ok": False}
_ITEM_READ = {
    "phone": 'a "b" \u00e9',
    "tel": 'a "b" \u00e9',
    "age": 5,
    "ok": True,
    "pay": 1.5,
    "addr": {"street": "Elm"},
}
_SPARE_READ = {
    "phone": None,
    "tel": None,
    "age": None,
    "ok": False,
    "pay": None,
    "addr": None,
}
_STREETS = [{"street": "Elm", "pin": "9"}, None, {"street": "Oak", "pin": "8"}]
#: What the column holds, and what a role served ``phone``, ``age``, ``ok``, ``pay`` and the street
#: reads of it.
VALUES = [
    pytest.param([_ITEM, _SPARE], [_ITEM_READ, _SPARE_READ], id="two items"),
    pytest.param([], [], id="an empty list"),
    pytest.param([_ITEM, None], [_ITEM_READ, None], id="an absent item"),
    pytest.param(
        [{**_ITEM, "addr": _STREETS}],
        [{**_ITEM_READ, "addr": [{"street": "Elm"}, None, {"street": "Oak"}]}],
        id="a list inside an item",
    ),
    pytest.param(
        {**_ITEM, "addr": _STREETS},
        {**_ITEM_READ, "addr": [{"street": "Elm"}, None, {"street": "Oak"}]},
        id="a list inside an object",
    ),
    pytest.param(_ITEM, _ITEM_READ, id="one object"),
    pytest.param("null", None, id="a JSON null"),
    pytest.param(None, None, id="no value"),
]
#: A value with no field to select, as a role served every field reads it and as one that is not does:
#: text there may hold a hidden field.
NEITHER = [
    pytest.param(5, 5, None, id="a number"),
    pytest.param("call in", "call in", None, id="a text"),
    pytest.param([5, _ITEM, None], [5, _ITEM_READ, None], [None, _ITEM_READ, None], id="an item"),
    pytest.param(
        {**_ITEM, "addr": 5}, {**_ITEM_READ, "addr": 5}, {**_ITEM_READ, "addr": None}, id="a field"
    ),
]
#: The role served every field of the column.
WHOLE = "hr"


def said(held: object) -> str | None:
    """``held`` as the JSON text the column holds; None where it is null."""
    return held if held is None or held == "null" else json.dumps(held)


def surface(role: str = _ROLE) -> SimpleNamespace:
    """The schema and context of ``role``: ``home`` and the address's ``pin`` are hr's alone."""
    fields = [
        _field("phone"),
        _field("home", hidden=True),
        _field("age", type="integer"),
        _field("ok", type="boolean"),
        _field("pay", type="number"),
        _field("addr", type="object", fields=[_field("street"), _field("pin", hidden=True)]),
    ]
    si = _schema_input()
    si.role["id"] = role
    for table in si.tables:
        for column in table["columns"]:
            column["visible_to"] = [_ROLE, "hr"]
    si.tables[0]["columns"][2] = _column("contact", object_fields=fields)
    si.tables[0]["columns"][2]["visible_to"] = [_ROLE, "hr"]
    return SimpleNamespace(schema=generate_schema(si), context=build_context(si), role=si.role)


def generated_cypher(found: SimpleNamespace, graphql: str) -> str:
    from provisa.api.admin.dev_queries import _compile_cypher_for_result

    document = parse_query(found.schema, graphql, {}, ctx=found.context)
    cypher, refused = _compile_cypher_for_result(
        found.context, SimpleNamespace(), found.role, document, {}, False, False, 0
    )
    assert refused is None and cypher is not None
    return cypher


def cypher_sql(found: SimpleNamespace, cypher: str) -> tuple[str, Any]:
    """``cypher`` as the SQL its front end runs, and its answer's variables."""
    from provisa.compiler.sql_rewrite import make_semantic_sql
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.gql.label_map import CypherLabelMap
    from provisa.gql.translator import cypher_to_sql
    from tests.sql_text import rewrite_semantic_to_physical

    ctx = found.context
    labels = CypherLabelMap.from_schema(ctx, domain_access=["*"], all_tables=None)
    tree, _params, variables = cypher_to_sql(parse_cypher(cypher), labels, {})
    tree = make_semantic_sql(apply_graph_rewrites(tree, variables, labels), ctx)
    return rewrite_semantic_to_physical(tree.sql(dialect="postgres"), ctx), variables


def contact_of(columns: list[str], row: tuple, variables: Any) -> Any:
    """The contact the one row of a read answers, wherever the read holds it."""
    from provisa.gql.assembler import assemble_rows

    (answer,) = assemble_rows([dict(zip(columns, row, strict=True))], variables)
    for holder in ("employee", "nodes"):
        answer = answer.get(holder, answer)
    return (answer[0] if isinstance(answer, list) else answer)["contact"]


@pytest.fixture(autouse=True)
def names():
    _naming.configure(gql="apollo_graphql", sql="snake")
    yield
    _naming.configure()


def _on_duckdb(sql: str, held: object) -> tuple[list[str], tuple]:
    con = duckdb.connect()
    con.execute("CREATE SCHEMA public")
    con.execute("CREATE TABLE public.employees (id INTEGER, department VARCHAR, contact JSON)")
    con.execute("CREATE TABLE public.pets (id INTEGER, species VARCHAR, employee_id INTEGER)")
    con.execute("INSERT INTO public.employees VALUES (1, 'care', ?)", [said(held)])
    con.execute("INSERT INTO public.pets VALUES (7, 'cat', 1)")
    cursor = con.execute(transpile_to_duckdb(sql, generated=True))
    columns = [d[0] for d in cursor.description]
    (row,) = cursor.fetchall()
    return columns, row


@pytest.mark.parametrize("held,read", VALUES)
@pytest.mark.parametrize("place", READS)
def test_the_generated_cypher_answers_the_selected_fields_of_each_item(place, held, read):
    found = surface()
    sql, variables = cypher_sql(found, generated_cypher(found, READS[place]))
    assert contact_of(*_on_duckdb(sql, held), variables) == read


@pytest.mark.parametrize("held,whole,read", NEITHER)
@pytest.mark.parametrize("place", READS)
def test_a_value_with_no_fields_is_itself_for_a_role_served_every_field(place, held, whole, read):
    from provisa.executor.json_encoders import graphql_field, result_batches
    from provisa.executor.result import QueryResult

    for role, expected in ((WHOLE, whole), (_ROLE, read)):
        found = surface(role)
        sql, variables = cypher_sql(found, generated_cypher(found, READS[place]))
        assert contact_of(*_on_duckdb(sql, held), variables) == expected
        if place == "a group's nodes":
            document = parse_query(found.schema, READS[place], {}, ctx=found.context)
            (compiled,) = compile_query(document, found.context, {})
            columns, row = _on_duckdb(compiled.sql, held)
            (group,) = json.loads(
                graphql_field(result_batches(QueryResult([row], columns)), compiled.columns).body
            )
            assert group["nodes"][0]["contact"] == expected


@pytest.mark.parametrize("held,read", VALUES)
def test_the_generated_cypher_answers_each_item_on_clickhouse(held, read):
    assert _on_clickhouse(surface(), held) == read


@pytest.mark.parametrize("held,whole,read", NEITHER)
def test_a_value_with_no_fields_on_clickhouse(held, whole, read):
    assert _on_clickhouse(surface(WHOLE), held) == whole
    assert _on_clickhouse(surface(), held) == read


def _on_clickhouse(found: SimpleNamespace, held: object) -> Any:
    """The contact the rows' generated Cypher answers of ``held`` on ClickHouse."""
    from chdb import session

    sql, variables = cypher_sql(found, generated_cypher(found, READS["rows"]))
    text = said(held)
    value = "NULL" if text is None else exp.Literal.string(text).sql("clickhouse")
    server = session.Session()
    try:
        server.query("CREATE DATABASE IF NOT EXISTS public")
        server.query("DROP TABLE IF EXISTS public.employees")
        server.query(
            "CREATE TABLE public.employees (id Int32, department String, contact Nullable(String))"
            " ENGINE = Memory"
        )
        server.query(f"INSERT INTO public.employees VALUES (1, 'care', {value})")
        answer = json.loads(
            str(server.query(transpile(sql, "clickhouse", generated=True), "JSONCompact"))
        )
        server.query("DROP TABLE public.employees")
    finally:
        server.close()
    (row,) = answer["data"]
    return contact_of([c["name"] for c in answer["meta"]], tuple(row), variables)


@pytest.mark.parametrize("place", ["a relationship", "a group's nodes"])
def test_a_map_of_columns_is_refused_on_clickhouse_with_an_object_column_or_without(place):
    """ClickHouse has no form of the map Cypher answers there, whatever the map holds."""
    found = surface()
    for graphql in (READS[place], READS[place].replace(_INSIDE, "")):
        sql, _variables = cypher_sql(found, generated_cypher(found, graphql))
        with pytest.raises(ValueError, match="to_json.* has no form on clickhouse"):
            transpile(sql, "clickhouse", generated=True)


@pytest.mark.parametrize(
    "held", [{"first_name": "Ada"}, [{"first_name": "Ada"}]], ids=["an object", "a list"]
)
def test_a_field_is_read_by_the_name_the_value_holds_it_under(held):
    """GraphQL serves ``first_name`` as ``firstName``, and an aliased field by its alias."""
    from provisa.executor.json_encoders import graphql_field, result_batches
    from provisa.executor.result import QueryResult

    si = _schema_input()
    fields = [_field("first_name"), _field("home", hidden=True), _field("no", alias="number")]
    si.tables[0]["columns"][2] = _column("contact", object_fields=fields)
    found = SimpleNamespace(schema=generate_schema(si), context=build_context(si), role=si.role)
    inside = "contact { firstName number }"
    read: Any = {"firstName": "Ada", "number": None}
    read = [read] if isinstance(held, list) else read
    for graphql in READS.values():
        cypher = generated_cypher(found, graphql.replace(_INSIDE, inside))
        sql, variables = cypher_sql(found, cypher)
        assert contact_of(*_on_duckdb(sql, held), variables) == read
    grouped = READS["a group's nodes"].replace(_INSIDE, inside)
    document = parse_query(found.schema, grouped, {}, ctx=found.context)
    (compiled,) = compile_query(document, found.context, {})
    columns, row = _on_duckdb(compiled.sql, held)
    (group,) = json.loads(
        graphql_field(result_batches(QueryResult([row], columns)), compiled.columns).body
    )
    assert group["nodes"][0]["contact"] == read


# -- a dialect with no form of a list -----------------------------------------------------------------

_NO_FORM = ["mysql", "sqlite", "snowflake", "bigquery", "databricks"]


@pytest.mark.parametrize("dialect", _NO_FORM)
@pytest.mark.parametrize("place", READS)
def test_a_role_hidden_a_field_is_refused_by_name_where_a_list_has_no_form(place, dialect):
    """In the generated Cypher, and in a group's nodes the GraphQL reads."""
    from provisa.transpiler.object_lists import ObjectListRefused

    found = surface()
    statements = [cypher_sql(found, generated_cypher(found, READS[place]))[0]]
    if place == "a group's nodes":
        document = parse_query(found.schema, READS[place], {}, ctx=found.context)
        statements.append(compile_query(document, found.context, {})[0].sql)
    for sql in statements:
        with pytest.raises(ObjectListRefused, match=f"contact cannot be read .* on {dialect}"):
            transpile(sql, dialect, generated=True)


@pytest.mark.parametrize("held", [[_ITEM, _SPARE], _ITEM], ids=["a list", "an object"])
def test_a_role_served_every_field_is_answered_the_whole_value_on_sqlite(held):
    """As before the read was of the selected fields: the column as it is."""
    import sqlite3

    found = surface("hr")
    sql, variables = cypher_sql(found, generated_cypher(found, READS["rows"]))
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE employees (id INTEGER, department TEXT, contact TEXT)")
    con.execute("INSERT INTO employees VALUES (1, 'care', ?)", [said(held)])
    written = transpile(sql.replace('"public"."employees"', "employees"), "sqlite", generated=True)
    cursor = con.execute(written)
    (row,) = cursor.fetchall()
    assert contact_of([d[0] for d in cursor.description], row, variables) == held


# -- a read the client writes -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "fields",
    [
        "home: n.contact.home",
        "phone: n.contact.phone, home: n.contact.home",
        "addr: {pin: n.contact.addr.pin}",
        "addr: n.contact.addr",
        "note: n.contact.note",
    ],
)
def test_a_field_the_role_is_not_served_is_read_out_of_no_item(fields):
    """A written CASE of the generated shape that names one is no read of each item."""
    found = surface()
    cypher = (
        "MATCH (n:Employees) RETURN n.id AS id, "
        f"CASE WHEN n.contact IS NULL THEN NULL ELSE {{{fields}}} END AS contact"
    )
    sql, variables = cypher_sql(found, cypher)
    assert MARKER not in sql.lower()
    held = [{**_ITEM, "note": _HOME}]
    answer = json.dumps(contact_of(*_on_duckdb(sql, held), variables))
    assert _HOME not in answer and '"9"' not in answer
