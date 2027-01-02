# Copyright (c) 2026 Kenneth Stott
# Canary: 7c2e5a91-4b8d-4f36-a1e0-6d9b3f8c2e47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A forced redirect asked for over NL (REQ-1194, REQ-1224 amended 2026-10-04).

``POST /query/nl`` takes ``redirect`` / ``redirect_format``; the job runs every branch's statement
with that delivery, and a delivered branch answers the delivery's handle instead of rows. A format
that cannot be read is refused before a job is created."""

# Requirements: REQ-1194, REQ-1224, REQ-354

from __future__ import annotations

from types import SimpleNamespace

import pytest
import sqlglot
import sqlglot.expressions as exp
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from provisa.api.rest import nl_router
from provisa.nl import executor
from tests.helpers import stand_in_plan

pytestmark = pytest.mark.asyncio


class _Jobs:
    def __init__(self) -> None:
        self.jobs: dict = {}

    async def put(self, job) -> None:
        self.jobs[job.job_id] = job

    async def get(self, job_id):
        return self.jobs.get(job_id)


@pytest.fixture
def nl(monkeypatch):
    import provisa.api.app as app_mod

    ran: list = []
    jobs = _Jobs()

    async def _run_job(job_id, nl_query, role, app_state, llm, strict, delivery, scope):
        ran.append(delivery)

    async def _llm(state):
        return object()

    monkeypatch.setattr(nl_router, "_run_job", _run_job)
    monkeypatch.setattr(nl_router, "_get_llm", _llm)
    monkeypatch.setattr(nl_router, "_job_store", jobs)
    guarded = {"id": "default", "capabilities": [], "domain_access": ["*"]}
    monkeypatch.setattr(
        app_mod,
        "state",
        SimpleNamespace(
            rate_limiter=None,
            config=None,
            security_high=False,
            auth_middleware_active=False,
            roles={"default": guarded},
        ),
        raising=False,
    )
    monkeypatch.setattr(
        "provisa.executor.redirect.request_redirect_config",
        lambda threshold: SimpleNamespace(default_format=None, threshold=threshold),
    )
    app = FastAPI()
    app.include_router(nl_router.router)
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    return SimpleNamespace(client=client, ran=ran, jobs=jobs)


async def _settle() -> None:
    import asyncio

    for _ in range(20):
        await asyncio.sleep(0.01)


async def test_a_forced_redirect_runs_the_job_with_that_delivery(nl):
    resp = await nl.client.post(
        "/query/nl", json={"q": "count orders", "redirect": True, "redirect_format": "parquet"}
    )
    assert resp.status_code == 202, resp.text
    await _settle()
    (delivery,) = nl.ran
    assert delivery is not None and delivery.output_format == "parquet"


async def test_without_the_option_the_job_runs_with_no_delivery(nl):
    resp = await nl.client.post("/query/nl", json={"q": "count orders"})
    assert resp.status_code == 202, resp.text
    await _settle()
    assert nl.ran == [None]


async def test_a_format_that_cannot_be_read_is_refused_before_a_job(nl):
    resp = await nl.client.post(
        "/query/nl", json={"q": "count orders", "redirect": True, "redirect_format": "xlsx"}
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"] == "invalid_redirect_format"
    await _settle()
    assert nl.ran == [] and nl.jobs.jobs == {}


async def test_a_delivered_branch_answers_the_handle(monkeypatch):
    handle = {"sink": "s3", "redirect_url": "http://store/x", "row_count": 2}
    seen: dict = {}

    async def _batch(sql, role, state, *, deliver, buffered, answered):
        seen.update(deliver=deliver, buffered=buffered)
        return SimpleNamespace(redirect=handle, rows=[], column_names=[])

    monkeypatch.setattr("provisa.pgwire._pipeline.execute_sql_batch", _batch)
    delivery = object()
    out = await executor.execute(
        "SELECT id FROM sales.orders", "sql", "analyst", object(), deliver=delivery
    )
    assert out == {"redirect": handle}
    assert seen == {"deliver": delivery, "buffered": True}


async def test_an_undelivered_branch_answers_its_rows(monkeypatch):
    async def _batch(sql, role, state, *, deliver, buffered, answered):
        return SimpleNamespace(
            redirect=None,
            rows=[(1,), (2,)],
            column_names=["id"],
            column_types=None,
            result_shape=None,
        )

    monkeypatch.setattr("provisa.pgwire._pipeline.execute_sql_batch", _batch)
    out = await executor.execute(
        "SELECT id FROM sales.orders", "sql", "analyst", object(), deliver=None
    )
    assert out == {"columns": ["id"], "rows": [{"id": 1}, {"id": 2}]}


@pytest.mark.usefixtures("exact_decimals")
async def test_a_money_column_is_a_number_in_an_nl_sql_answer(monkeypatch):  # REQ-2171
    import json
    from decimal import Decimal

    from provisa.executor.result import QueryResult
    from provisa.api.json_response import dumps

    async def _shape():
        return [("id", "integer"), ("price", "money"), ("total", "numeric(18,2)")]

    async def _batch(sql, role, state, *, deliver, buffered, answered):
        result = QueryResult(
            rows=[(1, Decimal("12.34"), Decimal("5.60"))], column_names=["id", "price", "total"]
        )
        result.result_shape = _shape
        return result

    monkeypatch.setattr("provisa.pgwire._pipeline.execute_sql_batch", _batch)
    out = await executor.execute(
        "SELECT id, price, total FROM sales.orders", "sql", "analyst", object(), deliver=None
    )
    written = json.loads(dumps(out))
    assert written["rows"] == [{"id": 1, "price": 12.34, "total": "5.60"}]


async def test_a_money_column_the_engine_types_money_is_a_number(monkeypatch):  # REQ-2171
    import json
    from decimal import Decimal

    from provisa.executor.result import QueryResult
    from provisa.api.json_response import dumps

    async def _batch(sql, role, state, *, deliver, buffered, answered):
        return QueryResult(
            rows=[(Decimal("12.34"),)], column_names=["price"], column_types=["money"]
        )

    monkeypatch.setattr("provisa.pgwire._pipeline.execute_sql_batch", _batch)
    out = await executor.execute("SELECT price FROM t", "sql", "analyst", object(), deliver=None)
    assert json.loads(dumps(out))["rows"] == [{"price": 12.34}]


def _statement() -> exp.Expr:
    """What the translator answers: a sqlglot statement, as the pipeline entry takes it."""
    return sqlglot.parse_one("SELECT 1", read="postgres")


def _stub_cypher(monkeypatch, plan, result):
    """Everything in the NL Cypher branch up to the compiled pipeline, stubbed: the statement
    the branch compiles is not under test, the typing of its result is."""

    async def _route(*a, **k):
        return plan

    async def _plan(p, state):
        return result

    monkeypatch.setattr(
        executor, "_get_ctx", lambda state, role: SimpleNamespace(number_columns=set())
    )
    monkeypatch.setattr(
        "provisa.api.rest.cypher_plan.GraphModel",
        lambda *a, **k: SimpleNamespace(role={"domain_access": []}, masked=dict),
    )
    monkeypatch.setattr(
        "provisa.gql.label_map.CypherLabelMap.from_schema",
        classmethod(lambda cls, *a, **k: SimpleNamespace(nodes={}, relationships={}, aliases={})),
    )
    monkeypatch.setattr("provisa.cypher.parser.parse_cypher", lambda q, lm: None)
    monkeypatch.setattr("provisa.cypher.params.collect_param_names", lambda q: [])
    monkeypatch.setattr("provisa.cypher.params.bind_params", lambda n, p: None)
    monkeypatch.setattr(
        "provisa.gql.translator.cypher_to_sql", lambda *a, **k: (_statement(), None, {})
    )
    monkeypatch.setattr("provisa.gql.graph_rewriter.apply_graph_rewrites", lambda s, g, lm: s)
    monkeypatch.setattr("provisa.compiler.sql_rewrite.make_semantic_sql", lambda s, c: s)
    monkeypatch.setattr("provisa.pgwire._pipeline._govern_and_route_compiled", _route)
    monkeypatch.setattr("provisa.pgwire._pipeline._execute_plan", _plan)


@pytest.mark.usefixtures("exact_decimals")
async def test_a_money_column_is_a_number_in_an_nl_cypher_answer(monkeypatch):  # REQ-2171
    import json
    from decimal import Decimal

    from provisa.executor.result import QueryResult
    from provisa.api.json_response import dumps

    async def _shape():
        return [("id", "integer"), ("price", "money"), ("total", "numeric(18,2)")]

    result = QueryResult(
        rows=[(1, Decimal("12.34"), Decimal("5.60"))], column_names=["id", "price", "total"]
    )
    _stub_cypher(monkeypatch, stand_in_plan(result_shape=_shape), result)
    out = await executor.execute(
        "MATCH (o:Order) RETURN o.id AS id, o.price AS price, o.total AS total",
        "cypher",
        "analyst",
        SimpleNamespace(roles={}),
        deliver=None,
    )
    written = json.loads(dumps(out))
    assert written["rows"] == [{"id": 1, "price": 12.34, "total": "5.60"}]


async def test_a_money_column_the_engine_types_money_is_a_number_in_nl_cypher(monkeypatch):
    import json
    from decimal import Decimal

    from provisa.executor.result import QueryResult
    from provisa.api.json_response import dumps

    result = QueryResult(rows=[(Decimal("12.34"),)], column_names=["price"], column_types=["money"])
    _stub_cypher(monkeypatch, stand_in_plan(result_shape=None), result)
    out = await executor.execute(
        "MATCH (o:Order) RETURN o.price AS price",
        "cypher",
        "analyst",
        SimpleNamespace(roles={}),
        deliver=None,
    )
    assert json.loads(dumps(out))["rows"] == [{"price": 12.34}]


@pytest.mark.usefixtures("exact_decimals")
async def test_a_money_property_of_a_returned_node_is_a_number_in_nl_cypher(monkeypatch):
    # REQ-2171
    import json
    from decimal import Decimal

    from provisa.executor.result import QueryResult
    from provisa.gql.translator_types import GraphVarKind
    from provisa.api.json_response import dumps

    node = {
        "id": "1",
        "label": "Order",
        "tableLabel": "Order",
        "properties": {"price": Decimal("12.34"), "total": Decimal("5.60"), "name": "a"},
    }
    result = QueryResult(rows=[(node,)], column_names=["o"])
    _stub_cypher(monkeypatch, stand_in_plan(result_shape=None), result)
    nm = SimpleNamespace(
        label="Order",
        table_id=7,
        physical_properties={"price": "price", "total": "total", "name": "name"},
    )
    monkeypatch.setattr(
        "provisa.gql.label_map.CypherLabelMap.from_schema",
        classmethod(
            lambda cls, *a, **k: SimpleNamespace(nodes={"Order": nm}, relationships={}, aliases={})
        ),
    )
    monkeypatch.setattr(
        executor, "_get_ctx", lambda state, role: SimpleNamespace(number_columns={(7, "price")})
    )
    monkeypatch.setattr(
        "provisa.gql.translator.cypher_to_sql",
        lambda *a, **k: (
            _statement(),
            None,
            {"o": GraphVarKind.NODE},
        ),
    )
    out = await executor.execute(
        "MATCH (o:Order) RETURN o", "cypher", "analyst", SimpleNamespace(roles={}), deliver=None
    )
    written = json.loads(dumps(out))
    assert written["rows"][0]["o"]["properties"] == {"price": 12.34, "total": "5.60", "name": "a"}


async def test_a_money_attribute_of_a_returned_relationship_is_a_number_in_nl_cypher(monkeypatch):
    # REQ-2171
    import json
    from decimal import Decimal

    from provisa.executor.result import QueryResult
    from provisa.gql.translator_types import GraphVarKind
    from provisa.api.json_response import dumps

    edge = {
        "id": "e1",
        "type": "PLACED",
        "startNode": {"id": "1"},
        "endNode": {"id": "2"},
        "properties": {"fee": Decimal("1.50"), "note": "x"},
        "junctionTable": "placements",
    }
    result = QueryResult(rows=[(edge,)], column_names=["r"])
    _stub_cypher(monkeypatch, stand_in_plan(result_shape=None), result)
    rm = SimpleNamespace(
        via=SimpleNamespace(table_name="placements", number_attributes=frozenset({"fee"}))
    )
    monkeypatch.setattr(
        "provisa.gql.label_map.CypherLabelMap.from_schema",
        classmethod(
            lambda cls, *a, **k: SimpleNamespace(
                nodes={}, relationships={"k": rm}, aliases={"PLACED": [rm]}
            )
        ),
    )
    monkeypatch.setattr(
        "provisa.gql.translator.cypher_to_sql",
        lambda *a, **k: (
            _statement(),
            None,
            {"r": GraphVarKind.EDGE},
        ),
    )
    out = await executor.execute(
        "MATCH ()-[r:PLACED]->() RETURN r",
        "cypher",
        "analyst",
        SimpleNamespace(roles={}),
        deliver=None,
    )
    written = json.loads(dumps(out))
    assert written["rows"][0]["r"]["properties"] == {"fee": 1.5, "note": "x"}
