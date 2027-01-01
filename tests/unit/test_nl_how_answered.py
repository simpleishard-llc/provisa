# Copyright (c) 2026 Kenneth Stott
# Canary: bd271f31-1d09-4917-b0f1-eb6eb1314e6e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2427 (5): what the NL job records of how its answer was reached -- the tables its statement
used, the joins it followed, the row security applied for the role, and what the model was sent --
from the statement governed, its plan's record and the prompts themselves."""

# Requirements: REQ-2427

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import sqlglot

from provisa.agents.contract import API, SQL_CYPHER
from provisa.executor.result import QueryResult
from provisa.nl import executor, runner
from provisa.nl.answered import Account, ModelInput
from provisa.nl.job import InMemoryJobStore, NlJob, new_job_id
from provisa.nl.loop import LLMClient
from provisa.transpiler.router import Route
from tests.helpers import stand_in_plan
from tests.unit.test_nl_selected_domains import _ROLE, _recorder, _state  # noqa: F401 -- fixture

_JOINED = (
    "SELECT customers.name, SUM(orders.amount) AS total FROM sales.orders "
    "JOIN sales.customers ON orders.customer_id = customers.id GROUP BY customers.name"
)
_ON_CUSTOMER = {
    "left": {"table": "orders", "column": "customer_id"},
    "right": {"table": "customers", "column": "id"},
}
_RULE = {"filter": "region = 'east'", "session_variables": []}


def _plan(ctx, row_filters=None, **fields):
    return stand_in_plan(
        route=Route.DIRECT,
        ctx=ctx,
        audit=SimpleNamespace(enforced={"row_filters": row_filters or {}}),
        **fields,
    )


def _account(sql, row_filters=None, role=_ROLE):
    state, _schema, ctx = _state()
    state.roles = {"analyst": role}
    account = Account("analyst")
    account.add(_plan(ctx, row_filters), sqlglot.parse_one(sql, read="postgres"), state)
    return account.to_dict(ModelInput(), "", "total per customer")


def test_it_names_the_tables_and_the_join():
    how = _account(_JOINED)
    assert how["tables"] == ["orders", "customers"]
    assert how["joins"] == [_ON_CUSTOMER]
    assert how["row_security"] == {"roles": ["analyst"], "applied": False, "tables": []}


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT c.name FROM sales.orders o, sales.customers c WHERE c.id = o.customer_id",
        "WITH o AS (SELECT customer_id AS who FROM sales.orders) "
        "SELECT c.name FROM o JOIN sales.customers c ON o.who = c.id",
        "SELECT o.id, (SELECT c.name FROM sales.customers c WHERE c.id = o.customer_id) "
        "FROM sales.orders o",
        "SELECT id FROM sales.orders WHERE customer_id IN (SELECT id FROM sales.customers)",
    ],
    ids=["where", "cte", "correlated", "in"],
)
def test_the_join_is_found_however_the_statement_writes_it(sql):
    how = _account(sql)
    assert sorted(how["tables"]) == ["customers", "orders"]
    assert how["joins"] == [_ON_CUSTOMER]


def test_a_chain_of_joins_is_each_join_once():
    how = _account(
        "SELECT e.id FROM sales.orders o JOIN sales.customers c ON o.customer_id = c.id "
        "JOIN hr.employees e ON c.manager_id = e.id WHERE c.id = o.customer_id"
    )
    assert how["joins"] == [
        _ON_CUSTOMER,
        {
            "left": {"table": "customers", "column": "manager_id"},
            "right": {"table": "employees", "column": "id"},
        },
    ]


def test_tables_related_by_another_condition_are_a_join_with_no_columns():
    how = _account("SELECT o.id FROM sales.orders o JOIN sales.customers c ON o.id > c.id")
    assert how["joins"] == [
        {
            "left": {"table": "orders", "column": None},
            "right": {"table": "customers", "column": None},
        }
    ]


def test_a_row_rule_is_said_without_its_text():
    how = _account(_JOINED, {"2": _RULE})
    assert how["row_security"] == {
        "roles": ["analyst"],
        "applied": True,
        "tables": [{"table": "customers", "rule": None}],
    }
    assert "east" not in json.dumps(how)


def test_who_administers_rules_reads_the_rule():
    admin = {**_ROLE, "capabilities": ["query_development", "access_config"]}
    how = _account(_JOINED, {"2": _RULE}, admin)
    assert how["row_security"]["tables"] == [{"table": "customers", "rule": "region = 'east'"}]


@pytest.mark.parametrize(
    ("capabilities", "constant", "rule"),
    [
        (["query_development"], "east", None),
        (["query_development", "access_config"], "east", "region = 'east'"),
        # The recorded rule holds what the reference resolved to: its text is given to nobody.
        (["query_development", "access_config"], "${secret:region}", None),
    ],
    ids=["reader", "steward", "secret_constant"],
)
def test_several_roles_asked_as_one_are_each_named(capabilities, constant, rule):
    state, _schema, ctx = _state()
    meta = "meta:analyst+steward"
    state.roles = {
        "analyst": _ROLE,
        "steward": {**_ROLE, "id": "steward", "session_vars": {"region": constant}},
        meta: {**_ROLE, "id": meta, "capabilities": capabilities, "session_vars": {}},
    }
    account = Account(meta)
    account.add(_plan(ctx, {"2": _RULE}), sqlglot.parse_one(_JOINED, read="postgres"), state)
    how = account.to_dict(ModelInput(), "", "total per customer")
    assert how["row_security"] == {
        "roles": ["analyst", "steward"],
        "applied": True,
        "tables": [{"table": "customers", "rule": rule}],
    }


def test_a_rule_on_a_table_the_statement_does_not_name_is_said_and_the_table_is_not():
    # Table 99 is read beneath a view: the rows were limited, and the role is served no such table.
    how = _account("SELECT name FROM sales.customers", {"99": _RULE})
    assert how["row_security"] == {"roles": ["analyst"], "applied": True, "tables": []}
    assert how["tables"] == ["customers"]


def test_a_plan_with_no_record_of_what_was_enforced_is_refused():
    state, _schema, ctx = _state()
    plan = stand_in_plan(route=Route.DIRECT, ctx=ctx)
    with pytest.raises(RuntimeError, match="no audit record"):
        Account("analyst").add(plan, sqlglot.parse_one(_JOINED, read="postgres"), state)


class _Model(LLMClient):
    async def complete(self, prompt: str) -> str:
        return "NOT_APPLICABLE"


async def _job(state, *, choice):
    store = InMemoryJobStore()
    job_id = new_job_id()
    await store.put(NlJob(job_id=job_id, nl_query="total per customer", role="analyst"))
    await runner.run_nl_job(
        job_id, "total per customer", "analyst", state, store, _Model(), choice, deliver=None
    )
    # As the poll and a Redis store give it.
    return NlJob.from_dict(json.loads(json.dumps((await store.get(job_id)).to_dict()))).branches


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "could not convert string 'Rex' to INT32"])
async def test_the_job_records_what_it_sent_the_model(monkeypatch, failure):
    state, _schema, ctx = _state()
    failures = [failure] if failure else []

    async def _batch(sql, role, app_state, *, deliver, buffered, answered):
        if failures:
            raise RuntimeError(failures.pop())
        result = QueryResult(rows=[("Ann", 3)], column_names=["name", "total"])
        answered(_plan(ctx), result)
        return result

    replies = iter(["orders, customers", _JOINED, _JOINED])

    class _Sql:
        def __init__(self, *_a, **_k):
            pass

        async def complete(self, prompt, system=None, max_tokens=0):
            return next(replies)

    monkeypatch.setattr("provisa.pgwire._pipeline.execute_sql_batch", _batch)
    monkeypatch.setattr("provisa.pgwire.governed_plan.role_governance", lambda *_a: None)
    # Not by monkeypatch, which is undone after ``_recorder``'s own patch of the same name and would
    # leave its stand-in to every later test.
    with patch("provisa.llm.client.ProvisaLLMClient", _Sql):
        how = (await _job(state, choice=SQL_CYPHER))["sql"].how
    assert how["tables"] == ["orders", "customers"]
    assert how["joins"] == [_ON_CUSTOMER]
    # Every table by name, to choose from; the chosen two described; an attempt that failed as it
    # ran gave the next one the engine's error, which can quote a row.
    assert how["model_input"] == {
        "tables_named": 3,
        "tables_described": 2,
        "attempts": 2 if failure else 1,
        "run_errors": 1 if failure else 0,
        "terms": 0,
        "passages": 0,
    }


@pytest.mark.asyncio
async def test_the_api_choices_languages_share_the_account_of_its_graphql(monkeypatch):
    """The API choice's SQL and Cypher are compiled from its GraphQL, the one query the model wrote: what
    the answer used is that query's account, never one read again from the compiled SQL."""
    state, _schema, ctx = _state()
    graphql = "{ orders { id } }"
    compiled = sqlglot.parse_one("SELECT id FROM hr.employees", read="postgres")

    async def _chain(
        nl_query, role, app_state, check=None, *, scope=None, paths="", context=None, tables=None
    ):
        assert await check("graphql", graphql, None) is None
        assert await check("sql", "SELECT 1", compiled) is None
        return graphql, "SELECT 1", "MATCH (o:Sales:Orders) RETURN o", None

    async def _execute(query, target, role, app_state, *, deliver):
        if target == "graphql":
            executor._note_run(
                _plan(ctx, {"2": _RULE}),
                QueryResult(rows=[], column_names=[]),
                sqlglot.parse_one(_JOINED, read="postgres"),
                role,
                app_state,
            )
        return {"columns": [], "rows": []}

    async def _own(tree, role, app_state, *, shown, deliver):
        result = QueryResult(rows=[], column_names=[])
        executor._note_run(_plan(ctx), result, None, role, app_state)
        return {"columns": [], "rows": []}

    monkeypatch.setattr(executor, "execute", _execute)
    monkeypatch.setattr(executor, "execute_own_sql", _own)
    with patch.object(runner, "_generate_graphql_sql_from_nl", _chain):
        branches = await _job(state, choice=API)
    how = branches["graphql"].how
    assert how["tables"] == ["orders", "customers"]
    assert how["row_security"]["tables"] == [{"table": "customers", "rule": None}]
    assert how["model_input"]["tables_described"] == 3
    assert branches["sql"].how == how and branches["cypher"].how == how
    assert branches["openapi"].how is None
