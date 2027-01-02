# Copyright (c) 2026 Kenneth Stott
# Canary: f2006e1b-b90a-4883-a9f7-b22cbae1dc2e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A GraphQL query as the OData request that answers its rows (REQ-2136, OPEN AS QUERY).

Each query is answered over the small DuckDB model of test_sql_to_api.py twice: as written, and as
the OData service answers the request the query became, through its own router. The model holds
nulls in every column filtered and sorted by, where OData's comparisons and order are not SQL's. A
query OData has no exact request for is refused, naming the part that has none."""

# Requirements: REQ-2136, REQ-2193

from __future__ import annotations

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from graphql import parse

from provisa.api.odata.model import Property
from provisa.api.odata.edm import edm_type
from provisa.api.odata.request import _comparison, _literal, odata_writer
from provisa.api.odata.router import create_odata_router
from provisa.api.role_surface import RoleSurface
from provisa.compiler.graphql_to_api import api_requests
from provisa.compiler.parser import coerce_variable_defaults, parse_query
from provisa.compiler.rls import RLSContext
from provisa.compiler.sql_to_api import Equivalent, NoEquivalent
from provisa.executor.drivers.duckdb_arrow import arrow_rows
from provisa.executor.result import ArrowResult
from provisa.transpiler.transpile import transpile_to_duckdb
from tests.helpers import stand_in_plan
from tests.role_state import RoleState
from tests.sql_text import entry_parts
from tests.unit.test_graphql_to_api import QUERIES, ROLE, _answered, _answers
from tests.unit.test_sql_to_api import _snake_case, joined, store  # noqa: F401 -- fixtures

#: The queries every other API answers that OData has an exact request for too.
_SHARED = (
    "columns",
    "one_filter",
    "filters_anded",
    "in_list",
    "in_list_with_a_comma",
    "filters_ored",
    "filter_negated",
    "filter_null",
    "filter_ilike",
    "sorted_nulls_first",
    "page",
    "page_from_anywhere",
    "offset_alone",
    "related_row",
    "related_rows",
    "related_two_deep",
    "related_alone",
    "related_filtered",
    "variables",
    "variable_where",
    "variable_default",
    "variable_in_a_relationship",
    "aliases",
    "relationship_read_twice_alike",
    "typename",
)
#: Where a null, a negation, a pattern or an expansion tells OData's reading from GraphQL's.
_OWN: dict[str, str] = {
    "not_equal_to_a_nullable": '{ pets(where: {breed_name: {neq: "Beagle"}}) { id } }',
    "negated_equality": '{ pets(where: {_not: {breed_name: {eq: "Beagle"}}}) { id } }',
    "negated_list": '{ pets(where: {_not: {breed_name: {in: ["Beagle"]}}}) { id } }',
    "negated_comparison": "{ pets(where: {_not: {parent_id: {gt: 1}}}) { id } }",
    "negated_null_test": "{ pets(where: {_not: {breed_name: {is_null: true}}}) { id } }",
    "negated_twice": '{ pets(where: {_not: {_not: {breed_name: {neq: "Beagle"}}}}) { id } }',
    "negated_either": (
        '{ pets(where: {_not: {_or: [{breed_name: {eq: "Beagle"}}, {parent_id: {eq: 9}}]}}) '
        "{ id } }"
    ),
    "negated_both": (
        '{ pets(where: {_not: {breed_name: {eq: "Beagle"}, parent_id: {eq: 1}}}) { id } }'
    ),
    "negated_pattern": '{ pets(where: {_not: {breed_name: {like: "B%"}}}) { id } }',
    "empty_list_negated": "{ pets(where: {_not: {breed_name: {in: []}}}) { id } }",
    "every_row": "{ pets(where: {_and: []}) { id } }",
    "starts_with": '{ pets(where: {name: {like: "T%"}}) { id } }',
    "ends_with": '{ pets(where: {name: {like: "%y"}}) { id } }',
    "contains": '{ pets(where: {name: {ilike: "%E%"}}) { id } }',
    "pattern_of_any_text": '{ pets(where: {breed_name: {like: "%"}}) { id } }',
    "pattern_with_no_wildcard": '{ pets(where: {name: {like: "Rex"}}) { id } }',
    "sorted_by_the_key": "{ pets(order_by: [{id: desc}]) { id } }",
    "sorted_as_odata_places_nulls": (
        "{ pets(order_by: [{breed_name: desc_nulls_last}, {id: desc}]) { id } }"
    ),
    "related_sorted_and_paged": (
        "{ breeds { name pets(order_by: [{id: desc}], limit: 1, offset: 1) { id } } }"
    ),
    "related_by_a_negation": (
        '{ breeds { name assignments(where: {_not: {status: {in: ["done"]}}}) { id } } }'
    ),
}
_ANSWERED = {name: QUERIES[name] for name in _SHARED} | {n: (q, {}) for n, q in _OWN.items()}

#: Each query OData has no exact request for, and the part of it named.
_REFUSED: dict[str, tuple[str, str | None]] = {
    "related_condition": ('{ breeds(where: {pets: {name: {eq: "Tom"}}}) { name } }', "pets"),
    "related_order": ("{ pets(order_by: [{parent: {name: asc}}]) { id } }", "parent.name"),
    "nulls_last": ("{ pets(order_by: [{breed_name: asc}]) { id } }", "breed_name: asc"),
    "nulls_first": ("{ pets(order_by: [{breed_name: desc}]) { id } }", "breed_name: desc"),
    "distinct": ("{ pets(distinct_on: [name]) { id } }", "distinct_on"),
    "one_character": ('{ pets(where: {name: {like: "R_x"}}) { id } }', "name: {like: 'R_x'}"),
    "inner_run": ('{ pets(where: {name: {like: "R%x"}}) { id } }', "name: {like: 'R%x'}"),
    "case_past_ascii": (
        '{ pets(where: {name: {ilike: "é%"}}) { id } }',
        "name: {ilike: 'é%'}",
    ),
    "regular_expression": ('{ pets(where: {name: {regex: "R"}}) { id } }', "name: {regex: ...}"),
    "null_condition": ("{ pets(where: {breed_name: null}) { id } }", "breed_name: null"),
    "null_negated": ("{ pets(where: {_not: null}) { id } }", "_not: null"),
    "null_combined": ("{ pets(where: {_and: null}) { id } }", "_and: null"),
    "null_compared": ("{ pets(where: {breed_name: {eq: null}}) { id } }", "breed_name: {eq: null}"),
    "aggregate": ("{ pets_aggregate { aggregate { count } } }", None),
    "group_by": ("{ pets_group_by(by: [breed_name]) { groupKey } }", None),
    "no_rows": ("{ pets(limit: 0) { id } }", "limit: 0"),
}


@pytest.fixture(scope="module")
def surface(joined):  # noqa: F811
    return RoleSurface(
        schema=joined.schema,
        context=joined.ctx,
        rls=RLSContext.empty(),
        table_path_map=joined.path_map,
    )


def _request(surface: RoleSurface, text: str, variables: dict) -> Equivalent:
    document = parse_query(surface.schema, text, None, ctx=surface.context)
    given = coerce_variable_defaults(document, variables)
    (requests,) = api_requests(
        document,
        given,
        surface.schema,
        surface.context,
        surface.table_path_map,
        {"odata": odata_writer(surface)},
    )
    return requests["odata"]


@pytest.fixture
def service(surface, store, monkeypatch):  # noqa: F811
    """The OData service over ``store``, each statement run as the service hands it on."""

    async def govern(statement, _role_id, **_kwargs):
        sql, params = entry_parts(statement)
        return stand_in_plan(
            sql=transpile_to_duckdb(sql, generated=True), exec_params=list(params or [])
        )

    async def execute(plan, _state):
        table = store.execute(plan.sql, plan.exec_params).to_arrow_table()
        return ArrowResult(table, to_rows=arrow_rows)

    monkeypatch.setattr("provisa.pgwire._pipeline._govern_and_route_compiled", govern)
    monkeypatch.setattr("provisa.pgwire._pipeline._execute_plan", execute)
    state = RoleState(
        surfaces={ROLE: surface},
        roles={ROLE: {"id": ROLE, "capabilities": [], "domain_access": ["*"]}},
        masking_rules={},
        tables=[],
        source_types={"sales-pg": "postgresql"},
    )
    app = FastAPI()

    @app.middleware("http")
    async def _role(request: Request, call_next):
        request.state.role = ROLE
        return await call_next(request)

    app.include_router(create_odata_router(state))
    return TestClient(app)


@pytest.mark.parametrize("name", _ANSWERED)
def test_the_request_answers_the_rows_of_the_query(joined, store, surface, service, name):  # noqa: F811
    text, variables = _ANSWERED[name]
    request = _request(surface, text, variables)
    assert request.query is not None, f"{request.clause}: {request.reason}"
    answer = service.get(request.query)
    assert answer.status_code == 200, (request.query, answer.text)
    asked = _answered(joined, store, text, variables)
    assert asked, "the query answers no row, so it tells no two requests apart"
    (root,) = parse(text).definitions[0].selection_set.selections
    assert _answers(asked, answer.json()["value"], root), (request.query, asked, answer.json())


@pytest.mark.parametrize("name", _REFUSED)
def test_a_query_with_no_exact_request_is_refused_by_name(surface, name):
    text, clause = _REFUSED[name]
    request = _request(surface, text, {})
    assert request.query is None
    assert request.clause == clause
    assert request.reason


def test_an_expansion_past_the_depth_served_is_refused(surface):
    text = "{ pets { parent { parent { parent { parent { parent { id } } } } } } }"
    request = _request(surface, text, {})
    assert request.query is None
    assert "nested deeper than 4" in (request.reason or "")


def _property(data_type: str) -> Property:
    return Property("c", edm_type(data_type), "c", data_type)


@pytest.mark.parametrize(
    ("data_type", "value", "literal"),
    [
        ("varchar", "O'Hara", "'O''Hara'"),
        ("integer", 7, "7"),
        ("bigint", "9007199254740993", "9007199254740993"),
        ("double", 1e-7, "0.0000001"),
        ("decimal(10,2)", "12.50", "12.50"),
        ("boolean", True, "true"),
        ("date", "2026-03-04", "2026-03-04"),
        ("time", "10:30:00", "10:30:00"),
        ("timestamp", "2026-03-04 10:30:00", "2026-03-04T10:30:00Z"),
        ("timestamptz", "2026-03-04T10:30:00+02:00", "2026-03-04T08:30:00Z"),
        ("uuid", "12345678-1234-1234-1234-123456789abc", "12345678-1234-1234-1234-123456789abc"),
    ],
)
def test_a_value_is_written_by_its_propertys_type(data_type, value, literal):
    assert _literal(_property(data_type), value) == literal


@pytest.mark.parametrize(
    ("data_type", "value"),
    [
        ("integer", "1 or true"),
        ("date", "soon"),
        ("timestamp", "2026-03-04T10:30:00+02:00"),  # the column drops the offset, OData applies it
        ("bytea", "x"),
    ],
)
def test_a_value_its_property_cannot_hold_is_refused(data_type, value):
    with pytest.raises(NoEquivalent):
        _literal(_property(data_type), value)


@pytest.mark.parametrize("data_type", ["jsonb", "interval", "inet", "int4range"])
def test_a_column_odata_holds_only_as_text_is_tested_for_null_alone(data_type):
    assert _comparison(_property(data_type), "is_null", True, False) == "c eq null"
    with pytest.raises(NoEquivalent):
        _comparison(_property(data_type), "eq", "1", False)


@pytest.mark.parametrize("data_type", ["text", "varchar(20)", "character varying", "char(3)"])
def test_a_text_column_is_compared(data_type):
    assert _comparison(_property(data_type), "eq", "a", False) == "c eq 'a'"
