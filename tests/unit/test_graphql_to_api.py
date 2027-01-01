# Copyright (c) 2026 Kenneth Stott
# Canary: e915a574-2b6d-43ae-9e2b-d66bbdb82efb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A GraphQL query as the same read on REST, JSON:API and gRPC (REQ-062, SEE IT IN).

Each query is answered over a small DuckDB model twice: as written, and as what each API makes of
the request the query became, read by that API's own code. The rows are compared, in order, on
every field the query selects."""

# Requirements: REQ-062, REQ-1929

from __future__ import annotations

import json
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from graphql import FieldNode, parse

from provisa.api.data.endpoint_grpc_proxy import aggregate_graphql_text, row_read_graphql
from provisa.api.jsonapi import generator as jsonapi_generator
from provisa.api.rest.generator import rest_read_graphql
from provisa.compiler.graphql_to_api import SEE_IT_IN, api_requests
from provisa.compiler.parser import coerce_variable_defaults, parse_query
from provisa.compiler.rls import RLSContext
from provisa.compiler.sql_gen import compile_query
from provisa.transpiler.transpile import transpile
from tests.role_state import RoleState
from tests.unit.test_sql_to_api import _snake_case, joined, store  # noqa: F401 -- fixtures

ROLE = "admin"

#: Each query, with its variables.
QUERIES: dict[str, tuple[str, dict]] = {
    "columns": ("{ pets { id name } }", {}),
    "one_filter": ('{ pets(where: {name: {eq: "Rex"}}) { id name } }', {}),
    "filters_anded": (
        '{ pets(where: {id: {gt: 1, lte: 3}, name: {neq: "Tom"}}) { id name } }',
        {},
    ),
    "in_list": ('{ pets(where: {name: {in: ["Rex", "Zed"]}}) { id } }', {}),
    "in_list_with_a_comma": ('{ pets(where: {name: {in: ["Rex", "a,b"]}}) { id } }', {}),
    "filters_ored": (
        '{ pets(where: {_or: [{name: {eq: "Rex"}}, {id: {gte: 3}}]}) { id name } }',
        {},
    ),
    "filter_negated": ('{ pets(where: {_not: {name: {eq: "Rex"}}}) { id name } }', {}),
    "filter_null": ("{ pets(where: {breed_name: {is_null: true}}) { id breed_name } }", {}),
    "filter_ilike": ('{ pets(where: {name: {ilike: "r%"}}) { id name } }', {}),
    "filter_by_a_related_row": (
        '{ breeds(where: {pets: {name: {eq: "Tom"}}}) { name species } }',
        {},
    ),
    "filter_by_a_row_two_away": (
        '{ breeds(where: {assignments: {employee: {dept: {eq: "cats"}}}}) { name } }',
        {},
    ),
    "sorted": ("{ pets(order_by: [{name: desc}]) { id name } }", {}),
    "sorted_by_two": ("{ assignments(order_by: [{status: asc}, {id: desc}]) { id status } }", {}),
    "sorted_nulls_first": (
        "{ pets(order_by: [{breed_name: asc_nulls_first}, {id: asc}]) { id breed_name } }",
        {},
    ),
    "sorted_by_a_related_column": (
        "{ pets(order_by: [{parent: {name: desc_nulls_last}}, {id: asc}]) { id name } }",
        {},
    ),
    "page": ("{ pets(order_by: [{id: asc}], limit: 2, offset: 2) { id } }", {}),
    "page_from_anywhere": ("{ pets(order_by: [{id: asc}], limit: 2, offset: 1) { id } }", {}),
    "offset_alone": ("{ pets(order_by: [{id: asc}], offset: 3) { id } }", {}),
    "distinct_on": (
        "{ pets(distinct_on: [breed_name], order_by: [{breed_name: asc}, {id: asc}]) "
        "{ id breed_name } }",
        {},
    ),
    "related_row": ("{ assignments { id employee { name dept } } }", {}),
    "related_rows": ("{ breeds { name pets { id name } } }", {}),
    "related_two_deep": ("{ breeds { name assignments { id employee { name } } } }", {}),
    "related_alone": ("{ breeds { pets { name } } }", {}),
    "related_filtered": (
        "{ breeds { name pets(where: {id: {gt: 1}}) { id name } } }",
        {},
    ),
    "related_sorted_and_cut": (
        "{ breeds(order_by: [{name: asc}]) { name pets(order_by: [{name: asc}], limit: 1) "
        "{ id name } } }",
        {},
    ),
    "related_two_deep_filtered": (
        '{ breeds { name assignments(where: {employee: {dept: {eq: "cats"}}}) '
        "{ id employee { name } } } }",
        {},
    ),
    "variables": (
        "query Q($name: String!, $n: Int, $o: Int) "
        "{ pets(where: {name: {neq: $name}}, order_by: [{id: asc}], limit: $n, offset: $o) "
        "{ id name } }",
        {"name": "Tom", "n": 2, "o": 1},
    ),
    "variable_where": (
        "query Q($w: PetsWhere) { pets(where: $w) { id } }",
        {"w": {"_or": [{"id": {"eq": 1}}, {"id": {"eq": 4}}]}},
    ),
    "variable_default": (
        "query Q($n: Int = 2) { pets(order_by: [{id: asc}], limit: $n) { id } }",
        {},
    ),
    "variable_in_a_relationship": (
        "query Q($min: Int!) { breeds { name pets(where: {id: {gt: $min}}) { id } } }",
        {"min": 2},
    ),
    "aliases": (
        "{ mine: assignments(order_by: [{id: asc}], limit: 3) { key: id who: employee { called: name } } }",
        {},
    ),
    "relationship_read_twice_alike": (
        "{ assignments { id a: employee { name } b: employee { dept } } }",
        {},
    ),
    "typename": ("{ pets { __typename id parent { __typename name } } }", {}),
    "aggregate": ("{ pets_aggregate { aggregate { count max { id } } } }", {}),
    "aggregate_filtered": (
        "{ pets_aggregate(where: {id: {gt: 1}}) { aggregate { count min { name } } } }",
        {},
    ),
    "aggregate_filtered_by_either": (
        '{ pets_aggregate(where: {_or: [{name: {eq: "Rex"}}, {id: {gt: 3}}]}) { aggregate { count } } }',
        {},
    ),
    "group_by": (
        "{ pets_group_by(by: [breed_name], order_by: [{groupKey: {breed_name: asc}}]) "
        "{ groupKey aggregate { count sum { id } } } }",
        {},
    ),
    "group_by_top": (
        "{ assignments_group_by(by: [status], where: {id: {lt: 16}}, "
        "order_by: [{aggregate: {count: desc}}, {aggregate: {max: {id: asc}}}], limit: 2) "
        "{ groupKey aggregate { count max { id } } } }",
        {},
    ),
    "group_by_having": (
        "{ assignments_group_by(by: [status], having: {count: {gt: 1}}, "
        "order_by: [{groupKey: {status: asc}}]) { groupKey aggregate { count } } }",
        {},
    ),
    "group_by_nodes": (
        "{ assignments_group_by(by: [status], order_by: [{groupKey: {status: asc}}]) "
        "{ groupKey aggregate { count } nodes { id employee { name } } } }",
        {},
    ),
}


def _answered(model, con, text: str, variables: dict):
    """What ``text`` answers, each object keyed by the fields' own names, whatever their aliases."""
    document = parse_query(model.schema, text, None, ctx=model.ctx)
    given = coerce_variable_defaults(document, variables)
    (compiled,) = compile_query(document, model.ctx, given)
    (root,) = document.definitions[0].selection_set.selections
    statement = transpile(compiled.sql, "duckdb", generated=True)
    rows = []
    for answered in con.execute(statement, compiled.params or None).fetchall():
        row: dict = {}
        for column, value in zip(compiled.columns, answered, strict=True):
            held = row
            for name in filter(None, (column.nested_in or "").split(".")):
                held = held.setdefault(name, {})
            if isinstance(value, str) and value[:1] in "[{":
                value = json.loads(value)
            held[column.field_name] = value
        rows.append(row)
    if compiled.is_aggregate or "groupKey" in text:
        return rows
    return [_by_field(row, root) for row in rows]


def _by_field(value, node: FieldNode):
    if node.selection_set is None or value is None:
        return value
    if isinstance(value, list):
        return [_by_field(v, node) for v in value]
    out: dict = {}
    for sel in node.selection_set.selections:
        name = sel.name.value
        if name == "__typename":
            continue
        got = _by_field(value.get(sel.alias.value if sel.alias else name), sel)
        out[name] = {**(out.get(name) or {}), **got} if isinstance(got, dict) else got
    return out


def _answers(asked, answered, node: FieldNode | None) -> bool:
    """Whether ``answered`` holds what ``asked`` does: an API may answer more of a row. Rows the
    query's field ``node`` gives no order may come in any: an engine promises none, and DuckDB
    answers one such statement in two orders."""
    if isinstance(asked, dict) and isinstance(answered, dict):
        return asked.keys() <= answered.keys() and all(
            _answers(value, answered[name], _selected(node, name)) for name, value in asked.items()
        )
    if isinstance(asked, list) and isinstance(answered, list):
        if len(asked) != len(answered):
            return False
        if node is None or any(a.name.value == "order_by" for a in node.arguments):
            return all(_answers(a, b, node) for a, b in zip(asked, answered, strict=True))
        left = list(answered)
        for row in asked:
            at = next((i for i, other in enumerate(left) if _answers(row, other, node)), None)
            if at is None:
                return False
            del left[at]
        return True
    return asked == answered


def _selected(node: FieldNode | None, name: str) -> FieldNode | None:
    """The field ``name`` read below ``node``; None where a row's key names no field of the query."""
    below = node.selection_set.selections if node is not None and node.selection_set else ()
    return next((s for s in below if s.name.value == name), None)


def _requests(model, text: str, variables: dict):
    document = parse_query(model.schema, text, None, ctx=model.ctx)
    given = coerce_variable_defaults(document, variables)
    return api_requests(document, given, model.schema, model.ctx, model.path_map)


def _rest_lowered(model, request: str):
    url = urlsplit(request.removeprefix("GET "))
    _, _, _, domain, table = url.path.split("/")
    params = dict(parse_qsl(url.query))
    read = rest_read_graphql(
        SimpleNamespace(schema=model.schema, context=model.ctx, table_path_map=model.path_map),
        domain,
        table,
        params,
        limit=int(params["limit"]) if "limit" in params else None,
        offset=int(params["offset"]) if "offset" in params else None,
        fields=params.get("fields"),
        as_of=None,
        as_recorded=None,
    )
    return read.gql_query, read.variables.values


def _grpc_lowered(model, call: dict):
    body = json.loads(json.dumps(call["body"]))
    type_name = model.ctx.tables[call["root_field"]].type_name + call["variant"]
    if call["variant"]:
        return aggregate_graphql_text(model.ctx, type_name, body, ROLE, schema=model.schema), {}
    text, values, _mask = row_read_graphql(
        model.ctx, model.schema, type_name, body["limit"], body, ROLE
    )
    return text, values


class _Lowered(Exception):
    def __init__(self, text: str, values: dict) -> None:
        self.text, self.values = text, values


def _jsonapi_client(model, monkeypatch) -> TestClient:
    def stop(_state, _role, _schema, _ctx, text, values):
        raise _Lowered(text, values)

    monkeypatch.setattr(jsonapi_generator, "compile_generated_graphql", stop)
    state = RoleState(
        schemas={ROLE: model.schema},
        contexts={ROLE: model.ctx},
        rls_contexts={ROLE: RLSContext.empty()},
        roles={ROLE: {"id": ROLE, "capabilities": [], "domain_access": ["*"]}},
        masking_rules={},
        tables=[],
        source_types={"sales-pg": "postgresql"},
        table_path_maps={ROLE: model.path_map},
        server_limits={},
    )
    app = FastAPI()

    @app.middleware("http")
    async def _role(request: Request, call_next):
        request.state.role = ROLE
        return await call_next(request)

    app.include_router(jsonapi_generator.create_jsonapi_router(state))
    return TestClient(app)


def _jsonapi_lowered(model, request: str, monkeypatch):
    client = _jsonapi_client(model, monkeypatch)
    with pytest.raises(_Lowered) as caught:
        answer = client.get(request, headers={"accept": "application/vnd.api+json"})
        raise AssertionError(answer.text)
    return caught.value.text, caught.value.values


def _lowered(model, surface: str, query, monkeypatch):
    if surface == "rest":
        return _rest_lowered(model, query)
    if surface == "grpc":
        return _grpc_lowered(model, query)
    return _jsonapi_lowered(model, query, monkeypatch)


@pytest.mark.parametrize("surface", SEE_IT_IN)
@pytest.mark.parametrize("name", QUERIES)
def test_the_request_answers_the_rows_of_the_query(joined, store, monkeypatch, name, surface):  # noqa: F811
    text, variables = QUERIES[name]
    (requests,) = _requests(joined, text, variables)
    request = requests[surface]
    assert request.query is not None, f"{request.clause}: {request.reason}"
    lowered, values = _lowered(joined, surface, request.query, monkeypatch)
    asked = _answered(joined, store, text, variables)
    answered = _answered(joined, store, lowered, values)
    if surface == "jsonapi" and "_group_by" not in text and "_aggregate" not in text:
        # The row read past the page says whether another follows, and is not answered.
        size = dict(parse_qsl(urlsplit(request.query).query))["page[size]"]
        answered = answered[: int(size)]
    assert asked, "the query answers no row, so it tells no two requests apart"
    (root,) = parse(text).definitions[0].selection_set.selections
    assert _answers(asked, answered, root), (lowered, asked, answered)


@pytest.mark.parametrize("surface", SEE_IT_IN)
def test_each_root_field_has_its_own_request_in_the_order_compiled(joined, surface):  # noqa: F811
    text = (
        "query Q($n: Int!) { first: pets(limit: $n) { id } ...{ pets { id } } "
        "breeds(limit: 1) { name } second: pets(limit: 3) { name } }"
    )
    document = parse_query(joined.schema, text, None, ctx=joined.ctx)
    compiled = compile_query(document, joined.ctx, {"n": 2})
    requests = _requests(joined, text, {"n": 2})
    assert len(requests) == len(compiled) == 3
    assert [c.root_field for c in compiled] == ["first", "breeds", "second"]
    said = [json.dumps(r[surface].query) for r in requests]
    assert ["breeds" in s for s in said] == [False, True, False]
    assert "2" in said[0] and "3" in said[2]
