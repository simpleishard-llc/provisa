# Copyright (c) 2026 Kenneth Stott
# Canary: cbf11979-93c2-47c1-ab94-b89ca5ab5650
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2427, THE COLUMNS OF AN ANSWER: a question that names no columns is answered with every
column the role is served, and an answer that leaves some out lists them. The list comes from the
statement, the role's catalog and the question's words; a column the role is not served is in
neither the prompt nor the list."""

# Requirements: REQ-2427

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import sqlglot

from provisa.agents.contract import SQL_CYPHER
from provisa.compiler.context import build_context
from provisa.compiler.parser import parse_query
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_rewrite import make_semantic_sql
from provisa.cypher.parser import parse_cypher
from provisa.executor.result import QueryResult
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.nl import runner
from provisa.nl.answered import Account, ModelInput
from provisa.nl.job import InMemoryJobStore, NlJob, new_job_id
from provisa.nl.loop import LLMClient
from provisa.nl.prompt import EVERY_COLUMN, build_prompt
from provisa.transpiler.router import Route
from tests.helpers import stand_in_plan
from tests.role_state import RoleState
from tests.unit.test_nl_selected_domains import _ROLE, _col

_EMPLOYEES = ["id", "first_name", "last_name", "contact", "department", "hire_date", "ssn"]
_SHIFTS = ["id", "employee_id", "starts"]
_EVERY = "id, first_name, last_name, contact, department, hire_date, ssn"
_SOME = "SELECT id, first_name, last_name, contact FROM shelter.employees"
_ASKED = "show me the shelter employees"
_REST = [{"table": "employees", "columns": ["department", "hire_date", "ssn"]}]


def _state(hidden: frozenset[str] = frozenset()) -> RoleState:
    """The role ``analyst`` over the shelter's employees and their shifts, not served ``hidden``."""

    def table(tid: int, name: str, columns: list[str]) -> dict:
        return {
            "id": tid,
            "source_id": "pg",
            "domain_id": "shelter",
            "schema_name": "public",
            "table_name": name,
            "columns": [
                {"column_name": c, "visible_to": ["steward" if c in hidden else "analyst"]}
                for c in columns
            ],
            "write_ops": [],
            "write_returns_rows": True,
            "write_refused_forms": [],
            "enable_aggregates": True,
            "enable_group_by": True,
        }

    def link(name: str, *ends: object, cardinality: str) -> dict:
        source, target, column, to = ends
        return {
            "id": name,
            "source_table_id": source,
            "target_table_id": target,
            "source_column": column,
            "target_column": to,
            "cardinality": cardinality,
        }

    given = SchemaInput(
        tables=[table(1, "employees", _EMPLOYEES), table(2, "shifts", _SHIFTS)],
        relationships=[
            link("shift-employee", 2, 1, "employee_id", "id", cardinality="many-to-one"),
            link("employee-shifts", 1, 2, "id", "employee_id", cardinality="one-to-many"),
        ],
        column_types={
            1: [_col("id"), *(_col(c, "varchar(100)") for c in _EMPLOYEES[1:])],
            2: [_col("id"), _col("employee_id"), _col("starts", "varchar(100)")],
        },
        naming_rules=[],
        role=_ROLE,
        domains=[{"id": "shelter", "description": "Shelter"}],
    )
    return RoleState(
        schemas={"analyst": generate_schema(given)},
        contexts={"analyst": build_context(given)},
        roles={"analyst": _ROLE},
        tables=[],
        metrics={},
        config=SimpleNamespace(vector_models=[], nl=SimpleNamespace(rate_limit=None)),
        rate_limiter=None,
        security_high=False,
        engine_conn=None,
        schema_build_cache={},
    )


def _plan(state: RoleState):
    return stand_in_plan(
        route=Route.DIRECT,
        ctx=state.contexts["analyst"],
        audit=SimpleNamespace(enforced={"row_filters": {}}),
    )


def _left_out(statement, question=_ASKED, state=None) -> list[dict]:
    state = state or _state()
    tree = sqlglot.parse_one(statement, read="postgres") if type(statement) is str else statement
    account = Account("analyst")
    account.add(_plan(state), tree, state)
    return account.to_dict(ModelInput(), "", question)["left_out"]


# -- the list --------------------------------------------------------------------------------


def test_an_answer_with_every_served_column_leaves_out_none():
    assert _left_out(f"SELECT {_EVERY} FROM shelter.employees") == []
    assert _left_out("SELECT * FROM shelter.employees") == []
    assert _left_out("SELECT e.* FROM shelter.employees e LIMIT 5") == []


@pytest.mark.parametrize(
    "sql",
    [
        _SOME,
        "WITH e AS (SELECT * FROM shelter.employees) "
        "SELECT e.id, e.first_name, e.last_name, e.contact FROM e",
        "WITH e(a, b, c, d) AS (SELECT id, first_name, last_name, contact FROM shelter.employees) "
        "SELECT * FROM e",
        "SELECT id, first_name || ' ' || last_name AS name, contact FROM shelter.employees",
        "SELECT DISTINCT id, first_name, last_name, contact FROM shelter.employees",
        f"{_SOME} WHERE department = 'Adoption' ORDER BY hire_date",
        f"{_SOME} UNION ALL {_SOME}",
        "SELECT employees.id, employees.first_name, employees.last_name, employees.contact "
        "FROM shelter.employees JOIN shelter.shifts ON shifts.employee_id = employees.id",
        "SELECT id, first_name, last_name, contact, "
        "(SELECT COUNT(shifts.id) FROM shelter.shifts WHERE shifts.employee_id = employees.id) "
        "FROM shelter.employees",
        "SELECT id, first_name, last_name, contact, ROW_NUMBER() OVER (ORDER BY ssn) "
        "FROM shelter.employees",
    ],
    ids=[
        "plain",
        "cte",
        "cte_columns",
        "expression",
        "distinct",
        "condition",
        "union",
        "joined_only",
        "count_beside",
        "window",
    ],
)
def test_the_served_columns_left_out_are_listed(sql):
    assert _left_out(sql) == _REST


def test_each_table_the_answer_shows_has_its_own():
    assert _left_out(
        f"SELECT {', '.join(f'employees.{c}' for c in _EMPLOYEES)}, shifts.starts "
        "FROM shelter.employees JOIN shelter.shifts ON shifts.employee_id = employees.id"
    ) == [{"table": "shifts", "columns": ["id", "employee_id"]}]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) FROM shelter.employees",
        "SELECT department, COUNT(*) AS n FROM shelter.employees GROUP BY department",
        "WITH g AS (SELECT department, COUNT(*) AS n FROM shelter.employees GROUP BY department) "
        "SELECT department, n FROM g",
        "SELECT * FROM (SELECT MAX(hire_date) AS latest FROM shelter.employees) AS t",
        "SELECT department, JSON_AGG(JSON_BUILD_OBJECT('id', id)) FROM shelter.employees "
        "GROUP BY department",
    ],
    ids=["aggregate", "grouping", "grouped_cte", "derived_aggregate", "grouped_details"],
)
def test_an_aggregate_or_a_grouping_lists_none(sql):
    assert _left_out(sql) == []


@pytest.mark.parametrize(
    ("question", "sql"),
    [
        ("first name and department of each employee", "SELECT first_name, department"),
        ("the names of the employees", "SELECT first_name, last_name"),
        ("employee hire dates", "SELECT hire_date"),
    ],
)
def test_a_question_that_names_columns_is_answered_with_those(question, sql):
    assert _left_out(f"{sql} FROM shelter.employees", question) == []


def test_a_condition_names_no_column_asked_for():
    sql = "SELECT first_name, department FROM shelter.employees WHERE department = 'Adoption'"
    (left,) = _left_out(sql, "employees in the Adoption department")
    assert left["columns"] == ["id", "last_name", "contact", "hire_date", "ssn"]


def test_a_key_is_not_named_by_the_table_it_leads_to():
    sql = "SELECT employee_id, starts FROM shelter.shifts"
    assert _left_out(sql, "which employees are on shift") == [
        {"table": "shifts", "columns": ["id"]}
    ]
    assert _left_out(sql, "employee IDs of each shift") == []


def test_a_column_the_role_is_not_served_is_never_named():
    state = _state(hidden=frozenset({"ssn"}))
    assert _left_out(_SOME, state=state) == [
        {"table": "employees", "columns": ["department", "hire_date"]}
    ]


# -- the statements compiled from GraphQL and Cypher -------------------------------------------


def _graphql(state: RoleState, query: str):
    ctx = state.contexts["analyst"]
    (compiled,) = compile_query(parse_query(state.schemas["analyst"], query, {}, ctx=ctx), ctx, {})
    return compiled.pipeline_statement().tree


def _cypher(state: RoleState, query: str):
    ctx = state.contexts["analyst"]
    labels = CypherLabelMap.from_schema(ctx, domain_access=_ROLE["domain_access"])
    tree, _, graph = cypher_to_sql(parse_cypher(query, labels), labels, {})
    return make_semantic_sql(apply_graph_rewrites(tree, graph, labels), ctx)


_EMPLOYEE_FIELDS = "id firstName lastName contact department hireDate ssn"


@pytest.mark.parametrize(
    ("query", "listed"),
    [
        ("{ employees { id firstName lastName contact } }", _REST),
        (f"{{ employees {{ {_EMPLOYEE_FIELDS} }} }}", []),
        (
            f"{{ employees {{ {_EMPLOYEE_FIELDS} shifts {{ starts }} }} }}",
            [{"table": "shifts", "columns": ["id", "employee_id"]}],
        ),
        (
            "{ shifts { id employeeId starts employee { id firstName lastName contact } } }",
            _REST,
        ),
        ("{ employeesAggregate { aggregate { count } nodes { id } } }", []),
        (
            "{ employeesGroupBy(by: [department]) { groupKey aggregate { count } nodes { id } } }",
            [],
        ),
    ],
    ids=["some", "every", "to_many", "to_one", "aggregate", "grouping"],
)
def test_a_graphql_query_is_read_as_it_compiles(query, listed):
    state = _state()
    assert _left_out(_graphql(state, query), state=state) == listed


@pytest.mark.parametrize(
    ("query", "listed"),
    [
        ("MATCH (e:Shelter:Employees) RETURN e", []),
        (
            "MATCH (e:Shelter:Employees) RETURN e.id, e.firstName, e.lastName, e.contact",
            _REST,
        ),
        ("MATCH (e:Shelter:Employees) RETURN e.department, count(e) AS n", []),
        ("MATCH (e:Shelter:Employees) WITH e.department AS d, count(e) AS n RETURN d, n", []),
    ],
    ids=["node", "properties", "grouping", "grouped_first"],
)
def test_a_cypher_query_is_read_as_it_translates(query, listed):
    state = _state()
    assert _left_out(_cypher(state, query), state=state) == listed


# -- what the model is told --------------------------------------------------------------------


@pytest.mark.parametrize("target", ["sql", "graphql", "cypher"])
def test_every_language_is_told_to_give_every_column(target):
    assert EVERY_COLUMN[target] in build_prompt(_ASKED, target, "type Employees { id: Int }")


class _Model(LLMClient):
    async def complete(self, prompt: str) -> str:
        return "NOT_APPLICABLE"


async def _asked(monkeypatch, state: RoleState, sql: str) -> tuple[dict, list[str]]:
    """The SQL branch's account of a question the model answers with ``sql``, and what it was
    sent."""
    sent: list[str] = []

    class _Sql:
        def __init__(self, *_a, **_k):
            pass

        async def complete(self, prompt, system=None, max_tokens=0):
            sent.append(f"{system}\n{prompt}")
            return "employees" if len(sent) == 1 else sql

    async def _batch(statement, role, app_state, *, deliver, buffered, answered):
        result = QueryResult(rows=[], column_names=[])
        answered(_plan(state), result)
        return result

    monkeypatch.setattr("provisa.pgwire._pipeline.execute_sql_batch", _batch)
    monkeypatch.setattr("provisa.pgwire.governed_plan.role_governance", lambda *_a: None)
    monkeypatch.setattr(runner, "_resolve_llm_org_ctx", AsyncMock(return_value=(None, {})))
    store, job_id = InMemoryJobStore(), new_job_id()
    await store.put(NlJob(job_id=job_id, nl_query=_ASKED, role="analyst"))
    with patch("provisa.llm.client.ProvisaLLMClient", _Sql):
        await runner.run_nl_job(
            job_id,
            _ASKED,
            "analyst",
            state,
            store,
            _Model(),
            SQL_CYPHER,
            deliver=None,
            languages=["sql"],
        )
    job = json.loads(json.dumps((await store.get(job_id)).to_dict()))
    return job["branches"]["sql"]["how"], sent


@pytest.mark.asyncio
async def test_sql_is_told_and_its_answer_says_what_it_left_out(monkeypatch):
    how, sent = await _asked(monkeypatch, _state(), f"{_SOME} LIMIT 100")
    assert how["left_out"] == _REST
    assert EVERY_COLUMN["sql"] in sent[1] and _EVERY in sent[1]


@pytest.mark.asyncio
async def test_a_column_the_role_is_not_served_is_neither_sent_nor_named(monkeypatch):
    how, sent = await _asked(monkeypatch, _state(frozenset({"ssn"})), f"{_SOME} LIMIT 100")
    assert "ssn" not in "\n".join(sent) and "ssn" not in json.dumps(how)
    assert how["left_out"] == [{"table": "employees", "columns": ["department", "hire_date"]}]
