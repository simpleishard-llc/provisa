# Copyright (c) 2026 Kenneth Stott
# Canary: f1489431-d9ac-4e7d-8ab6-b9dcdbe0d159
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2070 (amended 2026-12-03): /data/query detects a SPARQL query and answers a SELECT as it
answers SQL and Cypher, ``{columns, rows}``, so provisa_client.query() reads it into a DataFrame
of one row per solution and one column per projected variable, over HTTP on a desktop Python and
in the browser alike."""

# Requirements: REQ-2070

from __future__ import annotations

import json
import sys
from contextlib import asynccontextmanager
from types import ModuleType, SimpleNamespace

import httpx
import pytest
import respx

from provisa.api.admin._dev_shared import detect_target
from provisa.api.data.endpoint_dev import QueryRequest, unified_query_endpoint
from provisa.api.rest import sparql_router
from provisa.sparql_query.compiler import CompiledSparql
from provisa.sparql_query.detect import is_sparql

XSD = "http://www.w3.org/2001/XMLSchema#"
BASE = "https://provisa.example/"


@pytest.mark.parametrize(
    "text",
    [
        "SELECT ?name WHERE { ?p ex:name ?name }",
        "select distinct ?s where { ?s a ex:C }",
        "SELECT (COUNT(?o) AS ?n) WHERE { ?s ex:p ?o }",
        "SELECT * WHERE { ?s ?p ?o }",
        "SELECT *{ ?s ?p ?o }",
        "SELECT $who WHERE { $who ex:name 'Ada' }",
        "PREFIX ex: <https://provisa.example/>\nSELECT ?s WHERE { ?s a ex:C }",
        "BASE <https://provisa.example/> SELECT ?s WHERE { ?s a <C> }",
        "# the orders\n  SELECT ?o WHERE { ?o a ex:Order }",
        "ASK { ?s a ex:C }",
        "CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }",
        "DESCRIBE <https://provisa.example/x>",
        "DESCRIBE<https://provisa.example/x>",
        "DESCRIBE ?s WHERE { ?s ?p ?o }",
        "describe # which\n p:x",
        "DESCRIBE :x",
        "DESCRIBE * WHERE { ?s ?p ?o }",
        "SELECT ?s WHERE { ?s ex:p ?o FILTER(ex:f(?o)) }",
    ],
)
def test_a_sparql_query_is_detected(text):
    assert is_sparql(text)
    assert detect_target(text) == "sparql"


@pytest.mark.parametrize(
    "text, target",
    [
        ("SELECT 1", "sql"),
        ("DESCRIBE shop.orders", "sql"),
        ("DESCRIBE SELECT * FROM shop.orders", "sql"),
        ("SELECT * FROM shop.orders WHERE id = $1", "sql"),
        ("SELECT $1::int", "sql"),
        ("select a, b from t where c = ?", "sql"),
        ("SELECT count(*) FROM t", "sql"),
        ("-- note\nSELECT region FROM shop.orders", "sql"),
        ("WITH x AS (SELECT 1) SELECT * FROM x", "sql"),
        ("MATCH (n:Order) RETURN n", "cypher"),
        ("{ orders { id } }", "graphql"),
        ("query Q { orders { id } }", "graphql"),
    ],
)
def test_sql_cypher_and_graphql_are_not_read_as_sparql(text, target):
    assert not is_sparql(text)
    assert detect_target(text) == target


async def test_data_query_hands_a_sparql_query_to_the_sparql_table_answer(monkeypatch):
    seen: list = []

    async def _table(query, request):
        seen.append((query, request))
        return {"columns": [], "rows": []}

    monkeypatch.setattr(sparql_router, "sparql_table", _table)
    monkeypatch.setattr("provisa.api.data.endpoint_dev._resolve_role_id", lambda *a: "analyst")
    raw = SimpleNamespace(state=SimpleNamespace())
    text = "SELECT ?s WHERE { ?s a ex:C }"
    result = await unified_query_endpoint(
        raw,  # type: ignore[arg-type]
        QueryRequest(query=text),
        x_provisa_role="analyst",
        accept="application/json",
        x_provisa_stats=None,
        x_provisa_trace=None,
    )
    assert result == {"columns": [], "rows": []}
    assert seen == [(text, raw)]


#: Two solutions of `SELECT ?name ?n ?site ?born`: an IRI, a typed integer, a plain string, a
#: date, and a variable the second solution leaves unbound.
_SOLUTIONS = [
    {
        "name": {"literal": "Ada"},
        "n": {"literal": "3", "datatype": f"{XSD}integer"},
        "site": {"iri": f"{BASE}site/1"},
        "born": {"literal": "1815-12-10", "datatype": f"{XSD}date"},
    },
    {
        "name": {"literal": "Grace", "lang": "en"},
        "n": {"literal": "7", "datatype": f"{XSD}integer"},
        "site": {"iri": f"{BASE}site/2"},
    },
]
_VARIABLES = ["name", "n", "site", "born"]


def _served(monkeypatch, form: str = "SELECT"):
    """sparql_table over a role whose compiled query is ``form`` and whose one-pipeline read
    answers _SOLUTIONS: everything up to the engine is the route's own."""
    app = ModuleType("provisa.api.app")
    app.state = SimpleNamespace()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "provisa.api.app", app)
    monkeypatch.setattr(
        "provisa.api.role_surface.role_surface", lambda _state, _role: SimpleNamespace()
    )
    monkeypatch.setattr(
        "provisa.api.graph_session.principal", lambda _state, identity: (identity, ["analyst"])
    )

    @asynccontextmanager
    async def _session(_state, _user, _claims, *, writes):
        assert writes is False
        yield None

    monkeypatch.setattr("provisa.api.graph_session.session_for", _session)
    read = SimpleNamespace(vocab=SimpleNamespace(base=BASE), terms=None)
    compiled = CompiledSparql(form=form, ast=None, variables=list(_VARIABLES))

    async def _compiled(query, surface, role_id, state):
        assert role_id == "analyst"
        return compiled, read

    async def _solutions(query, compiled_, read_, request, surface, role_id, state):
        assert (compiled_, read_) == (compiled, read)
        # The one statement that read them: its physical SQL is what the stats show a developer
        # (tests/unit/test_graph_stats_need_query_development.py).
        plan = SimpleNamespace(physical_sql="SELECT 1", exec_sql=None)
        return sparql_router.Solutions(
            list(_SOLUTIONS), (plan, SimpleNamespace(cache_entry=None), {})
        )

    monkeypatch.setattr(sparql_router, "compiled_query", _compiled)
    monkeypatch.setattr(sparql_router, "_solutions", _solutions)
    return SimpleNamespace(state=SimpleNamespace(role="analyst", identity="u-1"), headers={})


async def test_a_select_answers_a_row_per_solution_and_a_column_per_variable(monkeypatch):
    request = _served(monkeypatch)
    answer = await sparql_router.sparql_table("SELECT ?name ?n ?site ?born WHERE {}", request)  # type: ignore[arg-type]
    assert answer == {
        "columns": _VARIABLES,
        "rows": [
            ["Ada", 3, f"{BASE}site/1", "1815-12-10"],
            ["Grace", 7, f"{BASE}site/2", None],
        ],
    }
    json.dumps(answer)  # every cell is a JSON value


@pytest.mark.parametrize("form", ["ASK", "CONSTRUCT"])
async def test_a_form_that_answers_no_rows_is_refused_by_name(monkeypatch, form):
    request = _served(monkeypatch, form)
    answer = await sparql_router.sparql_table("ASK {}", request)  # type: ignore[arg-type]
    assert answer.status_code == 400
    body = json.loads(bytes(answer.body))
    assert body["code"] == "sparql.not_rows"
    assert f"A SPARQL {form} answers no rows" in body["detail"]


@respx.mock
async def test_provisa_client_reads_the_select_as_the_dataframe_on_desktop_and_in_the_browser(
    monkeypatch,
):
    from provisa_client import ProvisaClient, browser

    request = _served(monkeypatch)
    answer = await sparql_router.sparql_table("SELECT ?name ?n ?site ?born WHERE {}", request)  # type: ignore[arg-type]
    base = "http://provisa.test"
    respx.post(f"{base}/data/query").mock(return_value=httpx.Response(200, json=answer))
    desktop = ProvisaClient(base, token="tok").query_df("SELECT ?name ?n ?site ?born WHERE {}")
    in_browser = browser.decode(200, "application/json", json.dumps(answer).encode())
    for df in (desktop, in_browser):
        assert list(df.columns) == _VARIABLES
        assert df.shape == (2, 4)
        assert df["n"].tolist() == [3, 7]
        assert df["site"].tolist() == [f"{BASE}site/1", f"{BASE}site/2"]
        assert df["born"].isna().tolist() == [False, True]
