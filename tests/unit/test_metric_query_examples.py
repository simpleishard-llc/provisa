# Copyright (c) 2026 Kenneth Stott
# Canary: 3c24ad18-9f3b-4c23-9500-a09a905c3d09
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1319: every example a metric's Query it line opens compiles on its surface.

Each example is the metric's grand total, opened at once with no arguments dialog (REQ-1319,
amended 2026-12-04).

The examples are the client's own (tests/fixtures/metric_query_examples.json, which
provisa-ui/src/pages/metrics/__tests__/metricQueries.test.ts asserts metricQueryLink answers). Each
is run through its surface's translator against a fixture model holding the metric: SQL and the
MCP chat's run_sql read the reserved metrics schema; Cypher, GraphQL, REST, JSON:API and gRPC call
provisa.query_metric, which reads it as the caller. Only the governed execution is recorded instead
of run: what reaches it is expanded over the metric's fact table (expand_metric_query), and every
surface's example expands to the same statement."""

# Requirements: REQ-1319, REQ-1317, REQ-1008

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import sqlglot
from sqlglot import expressions as exp
from fastapi import FastAPI, Request

from provisa.api.data import action_exec
from provisa.api.jsonapi import generator as jsonapi_generator
from provisa.api.rest import generator as rest_generator
from provisa.compiler import naming
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.metric_expand import expand_metric_query
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_gen import SchemaInput, build_table_path_map, generate_schema
from provisa.core.models import Metric
from provisa.executor.result import QueryResult
from tests.role_state import RoleState

pytestmark = [pytest.mark.anyio]

EXAMPLES = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "metric_query_examples.json").read_text()
)
ROLE = EXAMPLES["role"]
FACT = EXAMPLES["metric"]["table"]
# Fact-derived (REQ-1320), as the maintainer's fact_pet_inquiries_id_count is: it lives in the
# metric registry (state.metrics) and never in the loaded config (store_config leaves out every
# metric whose from_fact is set: its fact table brings it).
METRIC = Metric(
    name=EXAMPLES["metric"]["name"],
    expression=EXAMPLES["metric"]["expression"],
    visible_to=[ROLE],
    from_fact=FACT,
)
COLUMNS = EXAMPLES["metric"]["columns"]
_DOMAINS = [{"id": "shelter", "description": "Shelter"}, {"id": "meta", "description": "Meta"}]
_ROLES = {
    ROLE: {
        "id": ROLE,
        "capabilities": ["usage", "catalog_read", "command_execution"],
        "domain_access": ["shelter", "meta"],
    }
}
_TYPES = {"id": "integer", "species": "varchar", "inquired_on": "date"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _query_metric() -> dict:
    """provisa.query_metric as the system commands ship it, granted to the role."""
    from provisa.core.builtin_commands import declared

    (fn,) = [f for f in declared() if f["name"] == EXAMPLES["served"]["command"]]
    fn["visible_to"] = [ROLE]
    return fn


def _si(fn: dict) -> SchemaInput:
    return SchemaInput(
        tables=[
            {
                "id": 1,
                "source_id": "pg1",
                "domain_id": "shelter",
                "schema_name": "public",
                "table_name": FACT,
                "columns": [{"column_name": c, "visible_to": [ROLE]} for c in COLUMNS],
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
        ],
        relationships=[],
        column_types={
            1: [
                ColumnMetadata(column_name=c, data_type=_TYPES[c], is_nullable=c != "id")
                for c in COLUMNS
            ]
        },
        naming_rules=[],
        role=_ROLES[ROLE],
        domains=_DOMAINS,
        functions=[fn],
        webhooks=[],
        metrics=[METRIC.model_dump()],
        # Domain-prefixed root fields, as the maintainer's deployment serves them
        # (m__provisaQueryMetric).
        domain_prefix=True,
    )


@pytest.fixture
def model(monkeypatch):
    """The fixture model's state for the role, its REST and JSON:API routers, and the statements
    the governed execution was handed."""
    naming.configure(gql="apollo_graphql", sql="snake")
    fn = _query_metric()
    si = _si(fn)
    # The command is registered under its GraphQL field name too, as app_loaders registers it, so
    # the GraphQL endpoint's lookup (_split_action_fields, _execute_action_field) finds it.
    gql_field = EXAMPLES["served"]["graphql_field"]
    state = RoleState(
        schemas={ROLE: generate_schema(si)},
        contexts={ROLE: build_context(si)},
        rls_contexts={ROLE: RLSContext(rules={})},
        table_path_maps={ROLE: build_table_path_map(si)},
        roles=_ROLES,
        tracked_functions={fn["name"]: fn, gql_field: fn},
        tracked_webhooks={},
        schema_build_cache={"domains": _DOMAINS},
        # The loaded config holds no fact-derived metric (store_config); the registry does.
        config=SimpleNamespace(metrics=[]),
        metrics={METRIC.name: METRIC},
    )
    monkeypatch.setattr("provisa.audit.pipeline.enqueue_audit", lambda *a, **k: None)
    handed: list[str] = []

    async def execute(sql, role_id, _state):
        assert role_id == ROLE
        handed.append(sql)
        return QueryResult(rows=[(3,)], column_names=["value"])

    monkeypatch.setattr(
        "provisa.pgwire._pipeline.execute_sql_batch", AsyncMock(side_effect=execute)
    )

    app = FastAPI()

    @app.middleware("http")
    async def _role(request: Request, call_next):  # pyright: ignore[reportUnusedFunction]
        request.state.role = request.headers.get("x-provisa-role")
        return await call_next(request)

    app.include_router(rest_generator.create_rest_router(state))
    app.include_router(jsonapi_generator.create_jsonapi_router(state))
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    return SimpleNamespace(state=state, client=client, handed=handed)


def _expanded(sql: str) -> str:
    """``sql`` read over the metric's fact table (REQ-1317), as the SQL pipeline expands it, its
    identifiers written unquoted (the MCP chat quotes every identifier it runs)."""
    tables = {FACT: {"id": 1, "columns": COLUMNS}}
    parsed = sqlglot.parse_one(sql, read="postgres")
    tree = expand_metric_query(parsed, {METRIC.name: METRIC}, tables, [])
    assert tree is not None, f"{sql!r} does not read the metrics schema"
    for ident in tree.find_all(exp.Identifier):
        ident.set("quoted", False)
    return tree.sql(dialect="postgres")


async def _sql(link: dict, _model) -> str:
    return link["state"]["sql"]


async def _mcp(link: dict, _model) -> str:
    """The Explore MCP chat's request: its tool and arguments, run as the chat runs run_sql."""
    from provisa.api.mcp.chat import _TOOLS
    from provisa.api.mcp.sql_quoting import quote_identifiers

    before, rest = EXAMPLES["mcp_ask"].split("{{tool}}")
    between, after = rest.split("{{args}}")
    pattern = f"{re.escape(before)}(?P<tool>\\w+){re.escape(between)}(?P<args>.*){re.escape(after)}"
    m = re.fullmatch(pattern, link["state"]["mcpQuestion"])
    assert m is not None, link
    assert m["tool"] in {t["name"] for t in _TOOLS}
    assert m["tool"] == "run_sql"
    sql, problem = quote_identifiers(json.loads(m["args"])["sql"])
    assert problem is None
    return sql


async def _cypher(link: dict, model) -> str:
    from provisa.cypher.command_call import parse_command_call

    call = parse_command_call(link["state"]["query"], {})
    assert call is not None, link
    await action_exec.run_cypher_call(call, model.state, ROLE)
    return model.handed[-1]


# The maintainer's reproduction (REQ-1319, 2026-12-04): provisa.query_metric called on its served
# GraphQL field for the metric's grand total. It answered HTTP 500 ValueError: the command read the
# metric registry from the loaded config, which holds no fact-derived metric.
GRAPHQL_COMMAND_CALL = (
    f"query {{ {EXAMPLES['served']['graphql_field']}"
    f'(metric: "{EXAMPLES["metric"]["name"]}", dimensions: "") }}'
)


async def _graphql_call(query: str, model) -> list:
    """``query`` run as the GraphQL endpoint runs a command field (api/data/endpoint.py
    _handle_query): validated against the role's schema, split out as an action field by its
    GraphQL field name, and executed under that name."""
    from graphql import OperationDefinitionNode, parse, validate

    from provisa.api.data.mutations import _execute_action_field, _split_action_fields

    schema = model.state.schemas[ROLE]
    document = parse(query)
    assert [e.message for e in validate(schema, document)] == []
    assert isinstance(document.definitions[0], OperationDefinitionNode)
    action_sels, regular = _split_action_fields(document, model.state)
    assert regular == []
    (field_node,) = action_sels
    return await _execute_action_field(
        field_node.name.value, field_node, model.state, None, role_id=ROLE
    )


async def _rest(link: dict, model) -> str:
    method, url = link["state"]["openApiUrl"].split(" ", 1)
    assert method == "GET"
    resp = await model.client.get(url, headers={"X-Provisa-Role": ROLE})
    assert resp.status_code == 200, resp.text
    return model.handed[-1]


async def _jsonapi(link: dict, model) -> str:
    s = link["state"]
    assert s["jsonapiWrite"] is False
    # The JSON:API explorer's read of a command (provisa-ui/src/pages/jsonapi/useCommandCall.ts).
    resp = await model.client.get(
        f"/data/jsonapi/{s['jsonapiDomain']}/commands/{s['jsonapiCommand']}",
        params=s["jsonapiArgs"],
        headers={"X-Provisa-Role": ROLE, "accept": "application/vnd.api+json"},
    )
    assert resp.status_code == 200, resp.text
    return model.handed[-1]


async def _grpc(link: dict, model) -> str:
    """CallCommand's binding of a request (grpc/server.py _handle_call_command, and its HTTP mirror
    /data/grpc-command): the command its GraphQL binding names, its arguments bound by name."""
    body = link["state"]["grpcBody"]
    assert link["state"]["grpcCommand"] == body["name"]
    args = json.loads(json.dumps(body["args"]))  # its args_json
    name = action_exec.command_named(model.state, ROLE, "graphql", body["name"])
    bound = action_exec.bind_named_args(name, args, model.state, ROLE)
    await action_exec.invoke_tracked_function(name, bound, model.state, ROLE)
    return model.handed[-1]


async def _graphql(link: dict, model) -> str:
    """The GraphQL explorer's run of provisa.query_metric's served field (REQ-1319, amended
    2026-12-05: a metric's GraphQL link calls that field)."""
    assert link["to"] == "/query"
    await _graphql_call(link["state"]["query"], model)
    return model.handed[-1]


_SURFACES = {
    "sql": _sql,
    "graphql": _graphql,
    "mcp": _mcp,
    "cypher": _cypher,
    "rest": _rest,
    "jsonapi": _jsonapi,
    "grpc": _grpc,
}


def test_the_examples_cover_every_surface_offered():
    assert set(EXAMPLES["links"]) == set(_SURFACES)


def test_the_served_command_is_the_one_graph_schema_lists():
    from provisa.api.rest.cypher_router import served_commands

    naming.configure(gql="apollo_graphql", sql="snake")
    fn = _query_metric()
    schema = generate_schema(_si(fn))
    state = SimpleNamespace(roles=_ROLES, tracked_functions={fn["name"]: fn}, tracked_webhooks={})
    assert served_commands(schema, state, ROLE) == [EXAMPLES["served"]]


def test_grpc_names_the_command_by_its_graphql_binding():
    from provisa.core.command_bindings import binding_name

    grpc_name = EXAMPLES["links"]["grpc"]["state"]["grpcBody"]["name"]
    assert binding_name(_query_metric(), "graphql") == grpc_name


def test_sql_reads_the_metric_s_grand_total_as_the_server_builds_it():
    from provisa.compiler.metric_expand import metric_semantic_sql

    assert EXAMPLES["links"]["sql"]["state"]["sql"] == metric_semantic_sql(METRIC.name, [], None)


@pytest.mark.parametrize("surface", list(_SURFACES))
async def test_each_example_compiles_to_the_metric_s_grand_total(model, surface):
    sql = await _SURFACES[surface](EXAMPLES["links"][surface], model)
    assert _expanded(sql) == EXAMPLES["expanded"]


async def test_the_graphql_command_call_answers_the_metric_s_grand_total(model):
    """The maintainer's exact query answers the grand total, not a 500, and is the GraphQL link."""
    assert EXAMPLES["links"]["graphql"]["state"]["query"] == GRAPHQL_COMMAND_CALL
    rows = await _graphql_call(GRAPHQL_COMMAND_CALL, model)
    assert rows == [{"value": 3}]
    assert _expanded(model.handed[-1]) == EXAMPLES["expanded"]


async def test_an_unknown_metric_on_the_graphql_command_is_a_named_404(model):
    """A metric the caller may not read is the caller's error, named, never a 500."""
    from provisa.api.errors import ApiError

    query = GRAPHQL_COMMAND_CALL.replace(EXAMPLES["metric"]["name"], "ghost")
    with pytest.raises(ApiError) as refused:
        await _graphql_call(query, model)
    assert (refused.value.status_code, refused.value.code) == (404, "schema.metric_not_found")
    assert refused.value.params == {"metric": "ghost"}
    assert model.handed == []


# ── the optional grain (REQ-1319, amended 2026-12-04: Query it offers a dimension picker) ──────


def test_the_grouped_examples_cover_every_surface_offered():
    assert set(EXAMPLES["grouped"]["links"]) == set(_SURFACES)


def test_the_grain_is_picked_from_the_server_s_dimension_list():
    from provisa.compiler.metric_dimensions import metric_dimensions

    tables = [
        {
            "id": 1,
            "table_name": FACT,
            "columns": [{"column_name": c, "is_primary_key": False} for c in COLUMNS],
        }
    ]
    listed = metric_dimensions(METRIC, tables, [], [METRIC])
    assert set(EXAMPLES["grouped"]["dimensions"]) <= set(listed)


def test_sql_reads_the_grouped_metric_as_the_server_builds_it():
    from provisa.compiler.metric_expand import metric_semantic_sql

    grouped = EXAMPLES["grouped"]
    assert grouped["links"]["sql"]["state"]["sql"] == metric_semantic_sql(
        METRIC.name, grouped["dimensions"], None
    )


@pytest.mark.parametrize("surface", list(_SURFACES))
async def test_each_grouped_example_compiles_to_the_metric_grouped(model, surface):
    sql = await _SURFACES[surface](EXAMPLES["grouped"]["links"][surface], model)
    assert _expanded(sql) == EXAMPLES["grouped"]["expanded"]


async def test_an_optional_argument_left_out_of_the_rest_read_takes_its_default(model):
    """REQ-2168: dimensions and filters are optional; the read naming the metric alone, as the
    OpenAPI page sends it with nothing else typed in, is the metric's grand total."""
    url = f"/data/rest/meta/commands/{EXAMPLES['served']['command']}"
    resp = await model.client.get(
        url, params={"metric": METRIC.name}, headers={"X-Provisa-Role": ROLE}
    )
    assert resp.status_code == 200, resp.text
    assert _expanded(model.handed[-1]) == EXAMPLES["expanded"]
