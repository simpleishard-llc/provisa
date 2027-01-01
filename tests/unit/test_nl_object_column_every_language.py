# Copyright (c) 2026 Kenneth Stott
# Canary: 5c0e9b7d-2f64-4a18-b3d5-91e7a6c4d802
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A question whose query selects an object column (``employees { id contact { phone email } }``)
is answered in all six languages, with the same rows (REQ-1408, REQ-1929).

``contact`` is a JSON column whose fields are declared: GraphQL selects inside it as it selects
inside a relationship, and it is a column of its table, not a relationship. Each language's request
is the one the NL page derives, run through that language's real executor, and its SQL is answered
by DuckDB over rows whose ``contact`` also holds a field the role is not served (``home``) and one
nobody declared (``note``)."""

# Requirements: REQ-1408, REQ-1929

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import duckdb
import pytest

from provisa.compiler import naming as _naming
from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.parser import parse_query
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_gen import compile_query
from provisa.executor.result import QueryResult
from provisa.nl import executor
from provisa.nl.runner import (
    _aggregation_plan_from_graphql,
    _generate_grpc_query,
    _generate_jsonapi_query,
    _generate_openapi_query,
)
from provisa.pgwire import governed_plan
from provisa.transpiler.transpile import transpile_to_duckdb
from tests.grpc_model import serving_state
from tests.helpers import stand_in_plan
from tests.role_state import RoleState
from tests.sql_text import entry_parts
from tests.unit.test_grpc_read_mask_relations import _context, _ProxyRequest, _request, _run

_ROLE = "clerk"
_ROWS = "{ employees { id contact { phone email } } }"
_RELATED = "{ pets { id employee { id contact { phone email } } } }"
_GROUPED = (
    "{ employeesGroupBy(by: [department]) { groupKey aggregate { count }"
    " nodes { id contact { phone email } } } }"
)
_GROUPED_RELATED = (
    "{ petsGroupBy(by: [species]) { groupKey aggregate { count }"
    " nodes { id employee { id contact { phone email } } } } }"
)
_ADA = {"phone": "555-1", "email": "ada@s.org"}
_BOB = {"phone": "555-2", "email": None}
#: What the role must never be answered: the value of ``home``, and of the undeclared ``note``.
_UNSERVED = ("1 Elm St", "on leave")

_PATH_MAP = {
    "employees": {"domain_id": "shelter", "table_name": "employees", "path_name": "employees"},
    "pets": {"domain_id": "shelter", "table_name": "pets", "path_name": "pets"},
}


def _column(name: str, **more: Any) -> dict:
    return {"column_name": name, "visible_to": [_ROLE], **more}


def _table(table_id: int, name: str, columns: list[dict]) -> dict:
    return {
        "id": table_id,
        "source_id": "shelter-pg",
        "domain_id": "shelter",
        "schema_name": "public",
        "table_name": name,
        "enable_aggregates": True,
        "enable_group_by": True,
        "columns": columns,
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
    }


def _schema_input() -> SchemaInput:
    fields = [
        {"name": "phone", "type": "string", "visible_to": []},
        {"name": "email", "type": "string", "visible_to": [_ROLE]},
        {"name": "home", "type": "string", "visible_to": ["hr"]},
    ]
    return SchemaInput(
        tables=[
            _table(
                1,
                "employees",
                [_column("id"), _column("department"), _column("contact", object_fields=fields)],
            ),
            _table(2, "pets", [_column("id"), _column("species"), _column("employee_id")]),
        ],
        relationships=[
            {
                "id": "pet-employee",
                "source_table_id": 2,
                "target_table_id": 1,
                "source_column": "employee_id",
                "target_column": "id",
                "cardinality": "many-to-one",
            }
        ],
        column_types={
            1: [
                ColumnMetadata(column_name="id", data_type="integer", is_nullable=False),
                ColumnMetadata(column_name="department", data_type="varchar", is_nullable=False),
                ColumnMetadata(column_name="contact", data_type="jsonb", is_nullable=True),
            ],
            2: [
                ColumnMetadata(column_name="id", data_type="integer", is_nullable=False),
                ColumnMetadata(column_name="species", data_type="varchar", is_nullable=False),
                ColumnMetadata(column_name="employee_id", data_type="integer", is_nullable=False),
            ],
        },
        naming_rules=[],
        role={"id": _ROLE, "capabilities": ["query_development"], "domain_access": ["*"]},
        domains=[{"id": "shelter", "description": "Shelter"}],
    )


@pytest.fixture()
def surface():
    _naming.configure(gql="apollo_graphql", sql="snake")
    si = _schema_input()
    yield SimpleNamespace(schema=generate_schema(si), context=build_context(si))
    _naming.configure()


def _on_duckdb(sql: str, params: list, *, bob: dict | None = _BOB) -> QueryResult:
    con = duckdb.connect()
    con.execute("CREATE SCHEMA public")
    con.execute("CREATE TABLE public.employees (id INTEGER, department VARCHAR, contact JSON)")
    con.execute("CREATE TABLE public.pets (id INTEGER, species VARCHAR, employee_id INTEGER)")
    for row in (
        (1, "care", json.dumps({**_ADA, "home": "1 Elm St", "note": "on leave"})),
        (2, "desk", bob and json.dumps({**bob, "home": "1 Elm St", "note": "on leave"})),
    ):
        con.execute("INSERT INTO public.employees VALUES (?, ?, ?)", list(row))
    con.execute("INSERT INTO public.pets VALUES (7, 'cat', 1), (8, 'dog', 2)")
    cursor = con.execute(transpile_to_duckdb(sql, generated=False), params)
    names = [d[0] for d in cursor.description]
    rows = cursor.fetchall()
    con.close()
    return QueryResult(rows=rows, column_names=names)


@pytest.fixture()
def state(monkeypatch, surface):
    async def _govern(statement, role_id, *, state=None, **_kwargs):
        sql, exec_params = entry_parts(statement)
        return stand_in_plan(sql=sql, exec_params=list(exec_params or []), dialect="postgres")

    async def _execute(plan, _state):
        return _on_duckdb(plan.sql, plan.exec_params)

    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)
    monkeypatch.setattr("provisa.pgwire._pipeline._govern_and_route_compiled", _govern)
    monkeypatch.setattr("provisa.pgwire._pipeline._execute_plan", _execute)
    return RoleState(
        schemas={_ROLE: surface.schema},
        contexts={_ROLE: surface.context},
        rls_contexts={_ROLE: RLSContext.empty()},
        roles={_ROLE: {"id": _ROLE, "capabilities": ["query_development"], "domain_access": ["*"]}},
        masking_rules={},
        tables=[],
        schema_boot_id="boot",
        schema_version=1,
        compiled_query_cache=CompiledQueryCache(),
        approval_hook=None,
        kafka_table_configs={},
        source_types={"shelter-pg": "postgresql"},
        table_path_maps={_ROLE: _PATH_MAP},
    )


_GENERATORS = {
    "grpc": _generate_grpc_query,
    "jsonapi": _generate_jsonapi_query,
    "openapi": _generate_openapi_query,
}


def _derived(surface, language: str, graphql: str) -> str:
    plan = _aggregation_plan_from_graphql(surface.context, graphql)
    query, error = _GENERATORS[language](plan, set(), {})
    assert error is None and query is not None
    return query


async def _answer(state, surface, language: str, graphql: str) -> Any:
    """``graphql``'s answer in ``language``, with nothing the role is not served in it."""
    query = graphql if language == "graphql" else _derived(surface, language, graphql)
    answer = await executor.execute(query, language, _ROLE, state, deliver=None)
    assert not any(value in json.dumps(answer, default=str) for value in _UNSERVED)
    return answer


def _by_id(rows: list[dict]) -> dict:
    return {int(r["id"]): r for r in rows}


# -- what each language asks for ------------------------------------------------------------------


@pytest.mark.parametrize(
    "language,graphql,query",
    [
        ("grpc", _ROWS, "QueryEmployees(read_mask=[id, contact.phone, contact.email])"),
        (
            "jsonapi",
            _ROWS,
            "/data/jsonapi/shelter/employees?fields[employees]=id,contact"
            "&page[size]=20&page[total]=true",
        ),
        (
            "openapi",
            _ROWS,
            "GET /data/rest/shelter/employees?fields=id,contact.phone,contact.email&limit=20",
        ),
        (
            "grpc",
            _RELATED,
            "QueryPets(read_mask=[id, employee.id, employee.contact.phone, "
            "employee.contact.email])",
        ),
        (
            "jsonapi",
            _RELATED,
            "/data/jsonapi/shelter/pets?fields[pets]=id&include=employee"
            "&page[size]=20&page[total]=true",
        ),
        (
            "openapi",
            _RELATED,
            "GET /data/rest/shelter/pets?fields=id,employee.id,employee.contact.phone,"
            "employee.contact.email&limit=20",
        ),
        (
            "grpc",
            _GROUPED,
            "QueryEmployeesGroupBy(by=[department], funcs=[count], include_nodes=true, "
            "include=[id, contact.phone, contact.email])",
        ),
        (
            "jsonapi",
            _GROUPED,
            "/data/jsonapi/shelter/employees?groupBy=department&aggregate=count&includeNodes=true",
        ),
        (
            "openapi",
            _GROUPED,
            "GET /data/rest/shelter/employees?groupBy=department&aggregate=count"
            "&includeNodes=id,contact.phone,contact.email",
        ),
        (
            "grpc",
            _GROUPED_RELATED,
            "QueryPetsGroupBy(by=[species], funcs=[count], include_nodes=true, "
            "include=[id, employee.id, employee.contact.phone, employee.contact.email])",
        ),
        (
            "jsonapi",
            _GROUPED_RELATED,
            "/data/jsonapi/shelter/pets?groupBy=species&aggregate=count&includeNodes=true"
            "&include=employee.id,employee.contact",
        ),
        (
            "openapi",
            _GROUPED_RELATED,
            "GET /data/rest/shelter/pets?groupBy=species&aggregate=count"
            "&includeNodes=id,employee.id,employee.contact.phone,employee.contact.email",
        ),
    ],
)
def test_the_request_names_the_object_column_as_a_column(surface, language, graphql, query):
    assert _derived(surface, language, graphql) == query


# -- the rows ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("language", ["graphql", "grpc", "openapi", "jsonapi"])
async def test_an_object_column_of_the_row(state, surface, language):
    answer = await _answer(state, surface, language, _ROWS)
    if language == "jsonapi":
        rows = {int(r["id"]): r["attributes"] for r in answer["data"]}
        assert all("relationships" not in r for r in answer["data"])
    else:
        rows = _by_id(
            {
                "graphql": lambda: answer["data"]["employees"],
                "grpc": lambda: answer["rows"],
                "openapi": lambda: answer["data"],
            }[language]()
        )
    assert {i: r["contact"] for i, r in rows.items()} == {1: _ADA, 2: _BOB}


@pytest.mark.parametrize("language", ["graphql", "grpc", "openapi", "jsonapi"])
async def test_an_object_column_under_a_relationship(state, surface, language):
    answer = await _answer(state, surface, language, _RELATED)
    if language == "jsonapi":
        contacts = {int(r["id"]): r["attributes"]["contact"] for r in answer["included"]}
    else:
        rows = {
            "graphql": lambda: answer["data"]["pets"],
            "grpc": lambda: answer["rows"],
            "openapi": lambda: answer["data"],
        }[language]()
        contacts = {r["employee"]["id"]: r["employee"]["contact"] for r in rows}
    assert contacts == {1: _ADA, 2: _BOB}


def _groups(answer: Any, language: str, field: str) -> list[dict]:
    if language == "graphql":
        return answer["data"][field]
    if language == "grpc":
        return answer["group_by"]
    if language == "jsonapi":
        return [r["attributes"] for r in answer["data"]]
    return answer["data"]


@pytest.mark.parametrize("language", ["graphql", "grpc", "openapi", "jsonapi"])
async def test_an_object_column_of_a_groups_nodes(state, surface, language):
    answer = await _answer(state, surface, language, _GROUPED)
    nodes = [n for g in _groups(answer, language, "employeesGroupBy") for n in g["nodes"]]
    assert {n["id"]: n["contact"] for n in nodes} == {1: _ADA, 2: _BOB}


@pytest.mark.parametrize("language", ["graphql", "grpc", "openapi", "jsonapi"])
async def test_an_object_column_under_a_groups_nodes_relationship(state, surface, language):
    answer = await _answer(state, surface, language, _GROUPED_RELATED)
    nodes = [n for g in _groups(answer, language, "petsGroupBy") for n in g["nodes"]]
    assert {n["employee"]["id"]: n["employee"]["contact"] for n in nodes} == {1: _ADA, 2: _BOB}


def _sql(surface, graphql: str) -> tuple[str, list]:
    document = parse_query(surface.schema, graphql, {}, ctx=surface.context)
    (compiled,) = compile_query(document, surface.context, {})
    return compiled.sql, list(compiled.params)


def _served_alone(rows: list) -> None:
    text = json.dumps(rows, default=str)
    assert all(value in text for value in ("555-1", "ada@s.org", "555-2"))
    assert not any(value in text for value in _UNSERVED)


_ALL = [_ROWS, _RELATED, _GROUPED, _GROUPED_RELATED]


@pytest.mark.parametrize("graphql", _ALL)
def test_the_sql_answers_the_served_fields(surface, graphql):
    """The SQL panel is the GraphQL's compiled statement."""
    _served_alone(_on_duckdb(*_sql(surface, graphql)).rows)


@pytest.mark.parametrize("graphql", [_ROWS, _RELATED, _GROUPED])
def test_the_cypher_answers_the_served_fields(state, surface, graphql):
    """The Cypher panel is the GraphQL's own read, printed as Cypher and run by its front end."""
    from provisa.api.admin.dev_queries import _compile_cypher_for_result
    from provisa.compiler.sql_rewrite import make_semantic_sql
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.assembler import assemble_rows
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.gql.label_map import CypherLabelMap
    from provisa.gql.translator import cypher_to_sql
    from tests.sql_text import rewrite_semantic_to_physical

    ctx = surface.context
    document = parse_query(surface.schema, graphql, {}, ctx=ctx)
    cypher, refused = _compile_cypher_for_result(
        ctx, state, state.roles[_ROLE], document, {}, False, False, 0
    )
    assert refused is None and cypher is not None
    labels = CypherLabelMap.from_schema(ctx, domain_access=["*"], all_tables=None)
    tree, _params, variables = cypher_to_sql(parse_cypher(cypher), labels, {})
    tree = make_semantic_sql(apply_graph_rewrites(tree, variables, labels), ctx)
    answer = _on_duckdb(rewrite_semantic_to_physical(tree.sql(dialect="postgres"), ctx), [])
    rows = [dict(zip(answer.column_names, row, strict=True)) for row in answer.rows]
    _served_alone(assemble_rows(rows, variables))


def test_the_cypher_of_a_relationship_in_a_groups_nodes_is_refused_by_name(state, surface):
    """No Cypher is written for a group's nodes that follow a relationship, whatever they select."""
    from provisa.api.admin.dev_queries import _compile_cypher_for_result

    ctx = surface.context
    document = parse_query(surface.schema, _GROUPED_RELATED, {}, ctx=ctx)
    cypher, refused = _compile_cypher_for_result(
        ctx, state, state.roles[_ROLE], document, {}, False, False, 0
    )
    assert cypher is None and refused is not None
    assert "the relationship employee in nodes" in refused


# -- the surfaces' own reads of a table that has an object column -------------------------------------


async def test_a_jsonapi_read_that_leaves_the_object_column_out(state):
    answer = await executor.execute(
        "/data/jsonapi/shelter/employees?fields[employees]=department",
        "jsonapi",
        _ROLE,
        state,
        deliver=None,
    )
    assert [r["attributes"] for r in answer["data"]] == [
        {"department": "care"},
        {"department": "desk"},
    ]


async def test_a_grpc_read_of_every_column(state):
    answer = await executor.execute("QueryEmployees", "grpc", _ROLE, state, deliver=None)
    assert answer["columns"] == ["id", "department", "contact"]
    assert [r["contact"] for r in answer["rows"]] == [_ADA, _BOB]


async def test_a_grpc_mask_reads_one_field_of_the_object_column(state):
    answer = await executor.execute(
        "QueryEmployees(read_mask=[id, contact.phone])", "grpc", _ROLE, state, deliver=None
    )
    assert answer["rows"][0] == {"id": 1, "contact": {"phone": "555-1"}}


@pytest.mark.parametrize("field", ["home", "note"])
async def test_a_grpc_mask_naming_an_unserved_field_is_refused_by_name(state, field):
    from provisa.grpc.query_ir import ReadMaskError

    with pytest.raises(ReadMaskError) as refused:
        await executor.execute(
            f"QueryEmployees(read_mask=[id, contact.{field}])", "grpc", _ROLE, state, deliver=None
        )
    assert refused.value.path == f"contact.{field}"


def test_the_schema_leaves_out_the_field_the_role_is_not_served(surface):
    contact = surface.schema.get_type("ContactObject")
    assert sorted(contact.fields) == ["email", "phone"]


def test_an_object_column_with_no_field_served_is_left_out():
    """Served without its fields it would be the whole JSON value, unserved fields with it."""
    si = _schema_input()
    for field in si.tables[0]["columns"][2]["object_fields"]:
        field["visible_to"] = ["hr"]
    assert "contact" not in generate_schema(si).get_type("Employees").fields
    assert (1, "contact") not in build_context(si).gql_json_columns


@pytest.mark.parametrize("graphql", _ALL)
def test_an_absent_contact_is_null_wherever_it_is_read(surface, graphql):
    """Null at every depth, as the row's own: never an object of nulls."""
    sql, params = _sql(surface, graphql)
    text = json.dumps(_on_duckdb(sql, params, bob=None).rows, default=str)
    assert "555-1" in text
    if graphql != _ROWS:  # the row's own fields are columns of the statement, put together after
        assert "phone" in text and text.count("phone") == 1


def test_a_grant_inside_an_object_column_reaches_the_roles_above(surface):
    from provisa.security.inheritance import expand_grants

    column = _schema_input().tables[0]["columns"][2]
    expand_grants([column], {"manager": ["manager", "hr"], _ROLE: [_ROLE]})
    grants = {f["name"]: f["visible_to"] for f in column["object_fields"]}
    assert grants == {"phone": [], "email": [_ROLE], "home": ["hr", "manager"]}


def test_a_schema_of_the_whole_model_holds_every_field(surface):
    """The wire proto's and the model's roles are granted every column whole."""
    from provisa.security.inheritance import granted_whole

    si = _schema_input()
    si.tables[0]["columns"] = [granted_whole(c, _ROLE) for c in si.tables[0]["columns"]]
    assert sorted(generate_schema(si).get_type("ContactObject").fields) == [
        "email",
        "home",
        "phone",
    ]


def test_the_api_documents_describe_the_object_column(state):
    from provisa.api.jsonapi.spec import generate_jsonapi_openapi_spec
    from provisa.api.rest.openapi_spec import generate_rest_openapi_spec

    row = generate_rest_openapi_spec(state, _ROLE)["components"]["schemas"]["Employees"]
    assert sorted(row["properties"]["contact"]["properties"]) == ["email", "phone"]
    jsonapi = json.dumps(generate_jsonapi_openapi_spec(state, _ROLE))
    assert '"contact": {"type": ["object", "null"], "properties": {"phone"' in jsonapi
    assert '"home"' not in jsonapi


@pytest.mark.parametrize(
    "graphql,field,path",
    [
        (_RELATED, "employee", "contact"),
        (_GROUPED_RELATED, "nodes", "employee.contact"),
    ],
)
def test_an_object_an_engine_embeds_as_text_is_read_as_json(surface, graphql, field, path):
    document = parse_query(surface.schema, graphql, {}, ctx=surface.context)
    (compiled,) = compile_query(document, surface.context, {})
    (column,) = [c for c in compiled.columns if c.field_name == field]
    assert path in column.json_text


def test_an_object_in_a_groups_nodes_is_json_in_the_statement_not_text_read_again(surface):
    """So a text the column holds stays the text it is."""
    from provisa.transpiler.transpile import transpile_to_trino

    document = parse_query(surface.schema, _GROUPED, {}, ctx=surface.context)
    (compiled,) = compile_query(document, surface.context, {})
    (column,) = [c for c in compiled.columns if c.field_name == "nodes"]
    assert "contact" not in column.json_text
    written = transpile_to_trino(compiled.sql, generated=True)
    (_before, value) = written.split("'contact': CASE", 1)
    assert "END FORMAT JSON))" in value


# -- the gRPC server and its HTTP proxy -------------------------------------------------------------

_PROTO = (
    'syntax = "proto3"; package provisa.v1;'
    " message Employees { optional int64 id = 1; optional string department = 2;"
    " optional string contact = 3; }"
)


def _statement_rows(surface, graphql: str) -> QueryResult:
    return _on_duckdb(*_sql(surface, graphql))


@pytest.mark.parametrize(
    "paths,selected,contact",
    [
        (["id", "contact.phone"], "{ employees { id contact { phone } } }", {"phone": "555-1"}),
        (["id", "contact"], "{ employees { id contact { phone email } } }", _ADA),
    ],
)
async def test_the_grpc_server_writes_the_object_as_json(surface, paths, selected, contact):
    from provisa.grpc.descriptor import OrgDescriptor
    from provisa.grpc.server import ProvisaServicer

    pb2 = OrgDescriptor(_PROTO)
    servicer = ProvisaServicer(serving_state((surface.schema, surface.context), role=_ROLE), pb2)
    servicer._emit_trailing_metadata = MagicMock()
    servicer._meter_msg = lambda msg: msg
    context = _context()
    context.invocation_metadata = MagicMock(return_value=[("x-provisa-role", _ROLE)])
    result = _statement_rows(surface, selected)
    _govern, sent = await _run(servicer, _request(paths), context, result, type_name="Employees")
    first = pb2.Employees.FromString(sent[0])
    assert first.id == 1 and json.loads(first.contact) == contact


@pytest.mark.parametrize("body", [{}, {"read_mask": {"paths": ["id", "department", "contact"]}}])
async def test_the_http_grpc_proxy_answers_the_object(surface, body):
    from provisa.api.data import endpoint_grpc_proxy as proxy

    result = _statement_rows(surface, "{ employees { id department contact { phone email } } }")
    plan = stand_in_plan(warnings=[])
    with (
        patch(
            "provisa.api.app.state", serving_state((surface.schema, surface.context), role=_ROLE)
        ),
        patch.object(proxy, "_govern_and_route_compiled", AsyncMock(return_value=plan)),
        patch.object(proxy, "_execute_plan", AsyncMock(return_value=result)),
    ):
        response = await proxy.grpc_proxy(
            "Employees", _ProxyRequest(body, {"x-provisa-role": _ROLE})
        )
    assert json.loads(response.body) == [
        {"id": 1, "department": "care", "contact": _ADA},
        {"id": 2, "department": "desk", "contact": _BOB},
    ]
