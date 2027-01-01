# Copyright (c) 2026 Kenneth Stott
# Canary: cbd1c245-ecad-42c1-9e7c-94f7a04afede
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1008 (amended 2026-12-02): every non-UI MCP tool is backed by a system command named
provisa.<name>, callable on every protocol and granted like any command, and the tool only calls it.

The parity test refuses a tool that is neither converted nor on the backlog (``PENDING``, each
entry naming its job). ``provisa.list_metrics`` and ``provisa.query_metric`` prove the path: the
same rows in SQL and through the MCP tool, and a role the command is not granted to refused on both.
"""

from __future__ import annotations

import ast
import inspect
from types import SimpleNamespace

import pytest

from provisa.api.mcp import tool_commands
from provisa.executor.result import QueryResult
from provisa.pgwire.client_statement import ClientStatement


#: The data-change tools and the command each calls (docs/arch/mcp-tool-commands.md, job 4).
_DATA_CHANGES = {
    "refresh_mv": "refresh_mv",
    "clear_graph_session": "graph_clear",
    "run_profiler": "profiler_run",
    "run_table_profile": "profile_table",
    "generate_synthetic_dataset": "synthetic_generate",
    "drop_synthetic_dataset": "synthetic_drop",
    "generate_environment_model": "environment_generate_model",
    "recopy_environment_sources": "environment_recopy_sources",
    "reset_environment_mutations": "environment_reset_mutations",
}

#: The graph walks (REQ-2402): bound everywhere but Cypher and Bolt, which walk natively.
_GRAPH_WALKS = {"shortest_path", "neighbors", "paths"}


def _every_tool() -> set[str]:
    from provisa.api.mcp.chat import _CLIENT_TOOLS, _TOOLS, _WEB_TOOLS
    from provisa.api.mcp.tool_groups import GROUP_OF

    return set(GROUP_OF) | {t["name"] for t in [*_TOOLS, *_CLIENT_TOOLS, *_WEB_TOOLS]}


class TestParity:
    def test_every_tool_is_converted_pending_native_or_out_of_scope(self):
        classes = [
            tool_commands.COMMAND_OF,
            tool_commands.PENDING,
            tool_commands.NATIVE,
            tool_commands.OUT_OF_SCOPE,
        ]
        unclassified = sorted(t for t in _every_tool() if not any(t in c for c in classes))
        assert unclassified == [], f"MCP tools with no system command and no job: {unclassified}"
        twice = sorted(t for t in _every_tool() if sum(t in c for c in classes) > 1)
        assert twice == []

    def test_no_entry_names_a_tool_that_is_not_there(self):
        named = {
            *tool_commands.COMMAND_OF,
            *tool_commands.PENDING,
            *tool_commands.NATIVE,
            *tool_commands.OUT_OF_SCOPE,
        }
        assert sorted(named - _every_tool()) == []

    def test_each_converted_tool_calls_a_shipped_system_command(self):
        from provisa.core.builtin_commands import declared
        from provisa.core.command_bindings import binding_name

        shipped = {f["name"]: f for f in declared()}
        for tool, command in tool_commands.COMMAND_OF.items():
            fn = shipped[command]
            # a read takes its tool's name; a data change the name the audit gives it
            name = tool if tool not in _DATA_CHANGES else _DATA_CHANGES[tool]
            assert command == f"provisa.{name}"
            assert fn["system"] and fn["impl_kind"] == "builtin" and fn["domain_id"] == "meta"
            # a change is a CALL; a read a query
            assert fn["kind"] == ("mutation" if tool in _DATA_CHANGES else "query"), tool
            # the MCP tool is its MCP face; every other protocol offers it
            assert binding_name(fn, "mcp") is None
            assert binding_name(fn, "sql") == command
            # REQ-2402: a graph walk is not bound on Cypher, which has shortestPath natively
            assert binding_name(fn, "cypher") == (None if tool in _GRAPH_WALKS else command)
            assert binding_name(fn, "graphql") == f"provisa_{name}"

    def test_each_converted_tool_only_calls_its_command(self):
        from provisa.api.mcp import model_tool_server, server
        from provisa.api.mcp.chat import _CLIENT_TOOL_NAMES

        bodies = {
            n.name: n
            for module in (server, model_tool_server)
            for n in ast.walk(ast.parse(inspect.getsource(module)))
            if isinstance(n, ast.AsyncFunctionDef) and n.name in tool_commands.COMMAND_OF
        }
        # a tool the browser runs (refresh_mv, once the person confirms) calls its command there
        assert set(bodies) == set(tool_commands.COMMAND_OF) - _CLIENT_TOOL_NAMES
        for name, body in bodies.items():
            calls = [ast.unparse(c.func) for c in ast.walk(body) if isinstance(c, ast.Call)]
            assert "tool_commands.call" in calls, name
            assert not [c for c in calls if c.startswith("tools.")], (name, calls)


# -- the metric commands on SQL and MCP ---------------------------------------------------------


def _metric(name: str, visible_to: list[str]) -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        description=f"{name} described",
        ai_context=f"what {name} means",
        datatype="decimal",
        from_fact="orders",
        expression="SUM(orders.amount)",
        visible_to=visible_to,
    )


@pytest.fixture
def state():
    from provisa.core.builtin_commands import declared

    functions = {}
    for fn in declared():
        if fn["name"] in tool_commands.COMMAND_OF.values():
            # as the build widens viewer's grant to the roles inheriting it
            fn["visible_to"] = ["analyst", "no_meta"]
            functions[fn["name"]] = fn
    return SimpleNamespace(
        tracked_functions=functions,
        tracked_webhooks={},
        undefined_commands={},
        model_db=None,  # no control plane is bound: no command's usage is kept (REQ-2478)
        ruled_columns={},  # REQ-2278: no column rule keyed on a tag or a classification
        meta_roles={},
        role_chains={},
        rls_contexts={},
        # The metric registry the build publishes (fact-derived metrics included).
        metrics={
            m.name: m for m in (_metric("net_revenue", ["analyst"]), _metric("headcount", ["hr"]))
        },
        # The analyst's compiled context serves it no table (the catalog reads' cases rely on it),
        # so no dimension is named to it (REQ-1958).
        contexts={"analyst": SimpleNamespace(tables={}, physical_to_sql={})},
        # The tables and relationships the build publishes: a metric's dimensions (REQ-1319).
        tables=[
            {
                "id": 1,
                "table_name": "orders",
                "columns": [
                    {"column_name": c, "is_primary_key": c == "id"}
                    for c in ("id", "amount", "region")
                ],
            }
        ],
        relationships=[],
        roles={
            "analyst": {
                "id": "analyst",
                "capabilities": ["catalog_read"],
                "domain_access": ["meta"],
            },
            # granted the command but reaching no meta domain
            "no_meta": {
                "id": "no_meta",
                "capabilities": ["catalog_read"],
                "domain_access": ["sales"],
            },
            # reaching meta, not granted the command
            "outsider": {
                "id": "outsider",
                "capabilities": ["catalog_read"],
                "domain_access": ["meta"],
            },
        },
    )


async def _sql(sql: str, role: str, state) -> list[dict] | None:
    from provisa.pgwire.function_call import maybe_invoke_registered_function

    result = await maybe_invoke_registered_function(ClientStatement(sql), role, state)
    if result is None:
        return None
    return [dict(zip(result.column_names, row)) for row in result.rows]


@pytest.fixture
def pipeline(monkeypatch):
    sent: list[tuple[str, str]] = []

    async def execute_sql_batch(sql, role, state, *args, **kwargs):
        sent.append((sql, role))
        return QueryResult(rows=[("EU", 10), ("US", 20)], column_names=["region", "value"])

    monkeypatch.setattr("provisa.pgwire._pipeline.execute_sql_batch", execute_sql_batch)
    return sent


class TestListMetrics:
    async def test_sql_and_mcp_answer_the_same_rows(self, state):
        in_sql = await _sql("SELECT * FROM provisa.list_metrics()", "analyst", state)
        in_mcp = await tool_commands.call(state, "analyst", "list_metrics", {})
        assert (
            in_sql
            == in_mcp
            == [
                {
                    "name": "net_revenue",
                    "description": "net_revenue described",
                    "ai_context": "what net_revenue means",
                    "datatype": "decimal",
                    "from_fact": "orders",
                    "dimensions": [],
                }
            ]
        )

    async def test_the_bare_name_is_no_command(self, state):
        assert await _sql("SELECT * FROM list_metrics()", "analyst", state) is None

    @pytest.mark.parametrize("role", ["outsider", "no_meta"])
    async def test_a_role_without_the_command_is_refused_on_both(self, state, role):
        from provisa.api.errors import ApiError

        assert await _sql("SELECT * FROM provisa.list_metrics()", role, state) is None
        with pytest.raises(ApiError, match="Unknown command"):
            await tool_commands.call(state, role, "list_metrics", {})


class TestQueryMetric:
    async def test_sql_and_mcp_answer_the_same_rows_as_the_caller(self, state, pipeline):
        in_sql = await _sql(
            "SELECT * FROM provisa.query_metric('net_revenue', 'region', 'year > 1')",
            "analyst",
            state,
        )
        in_mcp = await tool_commands.call(
            state,
            "analyst",
            "query_metric",
            {"metric": "net_revenue", "dimensions": "region", "filters": "year > 1"},
        )
        assert in_sql == in_mcp == [{"region": "EU", "value": 10}, {"region": "US", "value": 20}]
        assert pipeline[0] == pipeline[1]
        assert pipeline[0][1] == "analyst"

    async def test_left_out_it_is_one_grand_total(self, state, pipeline):
        from provisa.api.metric_commands import metric_sql

        await _sql("SELECT * FROM provisa.query_metric('net_revenue')", "analyst", state)
        assert pipeline == [(metric_sql("net_revenue", [], None), "analyst")]

    async def test_a_metric_not_granted_reads_as_unknown(self, state, pipeline):
        from provisa.api.errors import ApiError

        with pytest.raises(ApiError, match="Metric 'headcount' not found") as refused:
            await tool_commands.call(state, "analyst", "query_metric", {"metric": "headcount"})
        assert refused.value.status_code == 404
        assert pipeline == []

    async def test_a_role_without_the_command_is_refused_on_both(self, state, pipeline):
        from provisa.api.errors import ApiError

        assert (
            await _sql("SELECT * FROM provisa.query_metric('net_revenue')", "outsider", state)
            is None
        )
        with pytest.raises(ApiError, match="Unknown command"):
            await tool_commands.call(state, "outsider", "query_metric", {"metric": "net_revenue"})
        assert pipeline == []


# -- the statistics commands on SQL and MCP (REQ-2090) -------------------------------------------


@pytest.fixture
def duck(monkeypatch):
    """The pipeline's stand-in: runs each statement in DuckDB over ``sales`` and ``series``."""
    import duckdb
    import numpy as np
    import pandas as pd

    r = np.random.default_rng(20261202)
    region = np.where(np.arange(60) % 2 == 0, "east", "west")
    sales = pd.DataFrame(
        {
            "region": region,
            "amount": np.where(region == "east", 100.0, 110.0) + r.normal(scale=5, size=60),
            "qty": r.integers(1, 9, size=60).astype(float),
        }
    )
    series = pd.DataFrame({"t": np.arange(24), "y": 10.0 + np.arange(24) + r.normal(size=24)})
    conn = duckdb.connect()
    conn.register("sales", sales)
    conn.register("series", series)
    sent: list[tuple[str, str]] = []

    async def execute_sql_batch(sql, role, state, *args, **kwargs):
        sent.append((sql, role))
        cur = conn.execute(sql)
        return QueryResult(
            rows=[tuple(row) for row in cur.fetchall()],
            column_names=[d[0] for d in cur.description],
        )

    monkeypatch.setattr("provisa.pgwire._pipeline.execute_sql_batch", execute_sql_batch)
    monkeypatch.setattr("provisa.api.stats_commands._stats_max_rows", lambda: 1000)
    return sent


_STATS_CALLS = {
    "describe": (
        "SELECT * FROM provisa.describe('SELECT region, amount FROM sales')",
        {"sql": "SELECT region, amount FROM sales"},
    ),
    "correlate": (
        "SELECT * FROM provisa.correlate('SELECT * FROM sales', 'amount,qty', 'spearman')",
        {"sql": "SELECT * FROM sales", "columns": "amount,qty", "method": "spearman"},
    ),
    "regress": (
        "SELECT * FROM provisa.regress('SELECT * FROM sales', 'amount', 'qty')",
        {"sql": "SELECT * FROM sales", "target": "amount", "features": "qty"},
    ),
    "compare": (
        "SELECT * FROM provisa.compare('SELECT * FROM sales', 'amount', 'region')",
        {"sql": "SELECT * FROM sales", "value": "amount", "group": "region"},
    ),
    "forecast": (
        "SELECT * FROM provisa.forecast('SELECT * FROM series', 't', 'y', 3)",
        {"sql": "SELECT * FROM series", "time": "t", "value": "y", "horizon": 3},
    ),
}


# tool, SQL call, MCP arguments, and the code the caller's error is refused with (400)
_REFUSED_STATS = [
    (
        "correlate",
        "SELECT * FROM provisa.correlate('SELECT * FROM sales', 'amount,qty', 'kendall')",
        {"sql": "SELECT * FROM sales", "columns": "amount,qty", "method": "kendall"},
        "commands.argument_not_one_of",
    ),
    (
        "correlate",
        "SELECT * FROM provisa.correlate('SELECT * FROM sales', 'amount', 'pearson')",
        {"sql": "SELECT * FROM sales", "columns": "amount", "method": "pearson"},
        "stats.too_few_columns",
    ),
    (
        "correlate",
        "SELECT * FROM provisa.correlate('SELECT * FROM sales', 'amount,nope', 'pearson')",
        {"sql": "SELECT * FROM sales", "columns": "amount,nope", "method": "pearson"},
        "stats.columns_not_in_result",
    ),
    (
        "correlate",
        "SELECT * FROM provisa.correlate('SELECT * FROM sales', 'amount,region', 'pearson')",
        {"sql": "SELECT * FROM sales", "columns": "amount,region", "method": "pearson"},
        "stats.columns_not_numeric",
    ),
    (
        "correlate",
        "SELECT * FROM provisa.correlate('SELECT * FROM sales LIMIT 2', 'amount,qty', 'pearson')",
        {"sql": "SELECT * FROM sales LIMIT 2", "columns": "amount,qty", "method": "pearson"},
        "stats.too_few_rows",
    ),
    (
        "regress",
        "SELECT * FROM provisa.regress('SELECT * FROM sales', 'amount', 'qty', 'poisson')",
        {"sql": "SELECT * FROM sales", "target": "amount", "features": "qty", "kind": "poisson"},
        "commands.argument_not_one_of",
    ),
    (
        "regress",
        "SELECT * FROM provisa.regress('SELECT * FROM sales', 'amount', ' , ')",
        {"sql": "SELECT * FROM sales", "target": "amount", "features": " , "},
        "stats.too_few_columns",
    ),
    (
        "regress",
        "SELECT * FROM provisa.regress('SELECT * FROM sales', 'nope', 'qty')",
        {"sql": "SELECT * FROM sales", "target": "nope", "features": "qty"},
        "stats.columns_not_in_result",
    ),
    (
        "regress",
        "SELECT * FROM provisa.regress('SELECT * FROM sales', 'region', 'qty')",
        {"sql": "SELECT * FROM sales", "target": "region", "features": "qty"},
        "stats.columns_not_numeric",
    ),
    (
        "regress",
        "SELECT * FROM provisa.regress('SELECT * FROM sales LIMIT 2', 'amount', 'qty')",
        {"sql": "SELECT * FROM sales LIMIT 2", "target": "amount", "features": "qty"},
        "stats.too_few_rows",
    ),
    (
        "regress",
        "SELECT * FROM provisa.regress('SELECT * FROM sales', 'qty', 'amount', 'logistic')",
        {"sql": "SELECT * FROM sales", "target": "qty", "features": "amount", "kind": "logistic"},
        "stats.logistic_target_not_binary",
    ),
    (
        "compare",
        "SELECT * FROM provisa.compare('SELECT * FROM sales WHERE region = ''east''', "
        "'amount', 'region')",
        {"sql": "SELECT * FROM sales WHERE region = 'east'", "value": "amount", "group": "region"},
        "stats.too_few_groups",
    ),
    (
        "compare",
        "SELECT * FROM provisa.compare('SELECT * FROM sales LIMIT 3', 'amount', 'region')",
        {"sql": "SELECT * FROM sales LIMIT 3", "value": "amount", "group": "region"},
        "stats.group_too_small",
    ),
    (
        "forecast",
        "SELECT * FROM provisa.forecast('SELECT * FROM series', 't', 'y', 0)",
        {"sql": "SELECT * FROM series", "time": "t", "value": "y", "horizon": 0},
        "commands.positive_integer_required",
    ),
    (
        "forecast",
        "SELECT * FROM provisa.forecast('SELECT * FROM series', 't', 'nope', 3)",
        {"sql": "SELECT * FROM series", "time": "t", "value": "nope", "horizon": 3},
        "stats.columns_not_in_result",
    ),
    (
        "forecast",
        "SELECT * FROM provisa.forecast('SELECT t, ''x'' AS y FROM series', 't', 'y', 3)",
        {"sql": "SELECT t, 'x' AS y FROM series", "time": "t", "value": "y", "horizon": 3},
        "stats.columns_not_numeric",
    ),
    (
        "forecast",
        "SELECT * FROM provisa.forecast('SELECT * FROM series LIMIT 3', 't', 'y', 3)",
        {"sql": "SELECT * FROM series LIMIT 3", "time": "t", "value": "y", "horizon": 3},
        "stats.too_few_rows",
    ),
]


class TestStatistics:
    @pytest.mark.parametrize("tool", sorted(_STATS_CALLS))
    async def test_sql_and_mcp_answer_the_same_row_as_the_caller(self, state, duck, tool):
        sql, arguments = _STATS_CALLS[tool]
        in_sql = await _sql(sql, "analyst", state)
        in_mcp = await tool_commands.call(state, "analyst", tool, arguments)
        assert in_sql is not None and len(in_sql) == 1
        assert in_sql == in_mcp
        assert duck and {role for _, role in duck} == {"analyst"}
        # each statement the SQL call sent, the MCP call sent too
        half = len(duck) // 2
        assert duck[:half] == duck[half:]

    @pytest.mark.parametrize("tool", sorted(_STATS_CALLS))
    @pytest.mark.parametrize("role", ["outsider", "no_meta"])
    async def test_a_role_without_the_command_is_refused_on_both(self, state, duck, tool, role):
        from provisa.api.errors import ApiError

        sql, arguments = _STATS_CALLS[tool]
        assert await _sql(sql, role, state) is None
        with pytest.raises(ApiError, match="Unknown command"):
            await tool_commands.call(state, role, tool, arguments)
        assert duck == []

    @pytest.mark.parametrize(("tool", "sql", "arguments", "code"), _REFUSED_STATS)
    async def test_a_caller_error_is_a_named_400_on_both(
        self, state, duck, tool, sql, arguments, code
    ):
        """An unknown method, a column not in the result or not numeric, too few columns, rows or
        groups is the caller's error, answered by name (400), never a ValueError the surfaces
        answer as HTTP 500 (REQ-1008)."""
        from provisa.api.errors import ApiError

        with pytest.raises(ApiError) as in_sql:
            await _sql(sql, "analyst", state)
        with pytest.raises(ApiError) as in_mcp:
            await tool_commands.call(state, "analyst", tool, arguments)
        for refused in (in_sql.value, in_mcp.value):
            assert (refused.status_code, refused.code) == (400, code)
        assert in_sql.value.params == in_mcp.value.params


# -- the provisa namespace ----------------------------------------------------------------------


class TestNamespace:
    def test_cypher_reads_a_system_command_call(self):
        from provisa.cypher.command_call import parse_command_call

        call = parse_command_call("CALL provisa.query_metric('net_revenue')", {})
        assert call is not None and call.name == "provisa.query_metric"
        assert parse_command_call("CALL provisa.metric('net_revenue', [])", {}) is None

    def test_a_registered_command_may_not_take_a_system_name(self):
        from provisa.core.command_bindings import CommandBindingRefused, check_names

        with pytest.raises(CommandBindingRefused, match="namespace provisa"):
            check_names([{"name": "provisa.mine", "impl_kind": "python"}])

    def test_the_shipped_commands_pass_the_name_check(self):
        from provisa.core.builtin_commands import declared
        from provisa.core.command_bindings import check_names

        check_names(declared())


# -- the search commands on SQL and MCP ---------------------------------------------------------

_HIT = {
    "schema": "sales",
    "table": "orders",
    "breadcrumb": "sales > orders",
    "matched_on": {"level": "column", "column": "amount"},
    "score": 0.9,
    "branch": {"columns": [{"name": "amount"}], "foreign_keys": []},
}
_TERM = {
    "id": 7,
    "name": "revenue",
    "definition": "Money earned.",
    "status": "approved",
    "grounding": "grounded",
    "refs": [{"table_id": 1, "column_name": "amount"}],
    "bindings": ["provisa://acme/sales/tables/orders/amount"],
    "experts": [],
    "domains": ["sales"],
    "paths": [[{"term_id": 7, "name": "revenue", "status": "approved"}]],
}
_PASSAGE = {
    "document_id": 1,
    "document_title": "Policy",
    "source": "policy.md",
    "section": "Revenue",
    "page": None,
    "quote": "Revenue is recognised on delivery.",
    "score": 0.8,
    "ordinal": 2,
    "reached": "nearest the question",
    "term": None,
    "term_definition": None,
}
_EXPLORE = {
    "sql": {"query": "SELECT 1", "error": None},
    "cypher": {"query": None, "error": "no graph for it"},
    "nl": {"query": "revenue?", "error": None},
    "notebook": {"cells": ["%%sql\nSELECT 1"], "error": None},
}


@pytest.fixture
def searched(monkeypatch):
    """The search implementations, each answering one fixed result and noting who called."""
    from provisa.api import search_commands

    calls: list[tuple] = []

    async def search_catalog(state, role, query, k=5):
        calls.append(("search_catalog", role, query, k))
        return [_HIT]

    async def search_terms(state, role, query, *, limit=25):
        calls.append(("search_terms", role, query, limit))
        return [_TERM]

    async def search_reference_library(state, role, question, k=5):
        calls.append(("search_reference_library", role, question, k))
        return [_PASSAGE]

    async def generate_explore_queries(state, role, question, domains=None):
        calls.append(("generate_explore_queries", role, question, domains))
        return _EXPLORE

    for fn in (search_catalog, search_terms, search_reference_library, generate_explore_queries):
        monkeypatch.setattr(search_commands, fn.__name__, fn)
    return calls


_SEARCHES = [
    # tool, SQL call, MCP arguments, the call the implementation sees
    (
        "search_catalog",
        "SELECT * FROM provisa.search_catalog('order amount', 3)",
        {"query": "order amount", "k": 3},
        ("search_catalog", "analyst", "order amount", 3),
    ),
    (
        "search_terms",
        "SELECT * FROM provisa.search_terms('revenue', 10)",
        {"query": "revenue", "limit": 10},
        ("search_terms", "analyst", "revenue", 10),
    ),
    (
        "search_reference_library",
        "SELECT * FROM provisa.search_reference_library('when is revenue recognised?', 2)",
        {"question": "when is revenue recognised?", "k": 2},
        ("search_reference_library", "analyst", "when is revenue recognised?", 2),
    ),
    (
        "generate_explore_queries",
        "SELECT * FROM provisa.generate_explore_queries('revenue?', 'sales,crm')",
        {"question": "revenue?", "domains": "sales,crm"},
        ("generate_explore_queries", "analyst", "revenue?", ["crm", "sales"]),
    ),
]


# tool, SQL call, MCP arguments, and the status and code the caller's error is refused with
_REFUSED_SEARCHES = [
    (
        "search_catalog",
        "SELECT * FROM provisa.search_catalog('   ', 3)",
        {"query": "   ", "k": 3},
        400,
        "commands.argument_required",
    ),
    (
        "search_catalog",
        "SELECT * FROM provisa.search_catalog('orders', 0)",
        {"query": "orders", "k": 0},
        400,
        "commands.positive_integer_required",
    ),
    (
        "search_terms",
        "SELECT * FROM provisa.search_terms('', 10)",
        {"query": "", "limit": 10},
        400,
        "commands.argument_required",
    ),
    (
        "search_terms",
        "SELECT * FROM provisa.search_terms('revenue', 0)",
        {"query": "revenue", "limit": 0},
        400,
        "commands.positive_integer_required",
    ),
    (
        "search_reference_library",
        "SELECT * FROM provisa.search_reference_library('  ', 2)",
        {"question": "  ", "k": 2},
        400,
        "commands.argument_required",
    ),
    (
        "search_reference_library",
        "SELECT * FROM provisa.search_reference_library('revenue?', 0)",
        {"question": "revenue?", "k": 0},
        400,
        "commands.positive_integer_required",
    ),
]


class TestSearchCommands:
    @pytest.mark.parametrize(("tool", "sql", "arguments", "seen"), _SEARCHES)
    async def test_sql_and_mcp_answer_the_same_rows_as_the_caller(
        self, state, searched, tool, sql, arguments, seen
    ):
        in_sql = await _sql(sql, "analyst", state)
        in_mcp = await tool_commands.call(state, "analyst", tool, arguments)
        assert in_sql == in_mcp and in_sql
        assert searched == [seen, seen]

    @pytest.mark.parametrize(("tool", "sql", "arguments", "seen"), _SEARCHES)
    @pytest.mark.parametrize("role", ["outsider", "no_meta"])
    async def test_a_role_without_the_command_is_refused_on_both(
        self, state, searched, tool, sql, arguments, seen, role
    ):
        from provisa.api.errors import ApiError

        assert await _sql(sql, role, state) is None
        with pytest.raises(ApiError, match="Unknown command"):
            await tool_commands.call(state, role, tool, arguments)
        assert searched == []

    async def test_left_out_the_trailing_arguments_take_their_defaults(self, state, searched):
        await _sql("SELECT * FROM provisa.search_catalog('q')", "analyst", state)
        await _sql("SELECT * FROM provisa.search_terms('q')", "analyst", state)
        await _sql("SELECT * FROM provisa.search_reference_library('q')", "analyst", state)
        await _sql("SELECT * FROM provisa.generate_explore_queries('q')", "analyst", state)
        assert searched == [
            ("search_catalog", "analyst", "q", 5),
            ("search_terms", "analyst", "q", 25),
            ("search_reference_library", "analyst", "q", 5),
            ("generate_explore_queries", "analyst", "q", None),
        ]

    @pytest.mark.parametrize(
        "bare",
        [
            "SELECT * FROM search_catalog('q')",
            "SELECT * FROM search_terms('q')",
            "SELECT * FROM search_reference_library('q')",
            "SELECT * FROM generate_explore_queries('q')",
            "SELECT * FROM search_text('q')",
        ],
    )
    async def test_the_bare_name_is_no_command(self, state, searched, bare):
        assert await _sql(bare, "analyst", state) is None

    async def test_the_mcp_tools_read_their_rows_back_as_they_answer(self, state, searched):
        from provisa.api import search_commands

        call = tool_commands.call
        assert search_commands.catalog_from_rows(
            await call(state, "analyst", "search_catalog", {"query": "q"})
        ) == [_HIT]
        assert search_commands.terms_from_rows(
            await call(state, "analyst", "search_terms", {"query": "q"})
        ) == [_TERM]
        assert await call(state, "analyst", "search_reference_library", {"question": "q"}) == [
            _PASSAGE
        ]
        assert (
            search_commands.explore_from_rows(
                await call(state, "analyst", "generate_explore_queries", {"question": "q"})
            )
            == _EXPLORE
        )

    @pytest.mark.parametrize(("tool", "sql", "arguments", "status", "code"), _REFUSED_SEARCHES)
    async def test_a_caller_error_is_named_on_both(self, state, tool, sql, arguments, status, code):
        """A blank search or a count below one is the caller's error, answered by name (4xx),
        never a ValueError the surfaces answer as HTTP 500."""
        from provisa.api.errors import ApiError

        with pytest.raises(ApiError) as in_sql:
            await _sql(sql, "analyst", state)
        with pytest.raises(ApiError) as in_mcp:
            await tool_commands.call(state, "analyst", tool, arguments)
        for refused in (in_sql.value, in_mcp.value):
            assert (refused.status_code, refused.code) == (status, code)

    async def test_the_nl_rate_limit_is_a_named_429_on_both(self, state):
        from unittest.mock import AsyncMock

        from provisa.api.errors import ApiError

        state.config = SimpleNamespace(nl=SimpleNamespace(rate_limit=5))
        state.rate_limiter = SimpleNamespace(allow=AsyncMock(return_value=(False, 12.0)))
        with pytest.raises(ApiError) as in_sql:
            await _sql("SELECT * FROM provisa.generate_explore_queries('q')", "analyst", state)
        with pytest.raises(ApiError) as in_mcp:
            await tool_commands.call(
                state, "analyst", "generate_explore_queries", {"question": "q"}
            )
        for refused in (in_sql.value, in_mcp.value):
            assert (refused.status_code, refused.code) == (429, "commands.nl_rate_limited")
            assert refused.headers == {"Retry-After": "12"}

    async def test_sql_reads_a_listed_value_as_json_text(self, state, searched):
        import json

        [row] = await _sql("SELECT * FROM provisa.search_catalog('q')", "analyst", state)
        assert list(row) == [
            "schema",
            "table",
            "breadcrumb",
            "matched_level",
            "matched_column",
            "score",
            "branch",
        ]
        assert json.loads(row["branch"]) == _HIT["branch"]
        notebook = next(
            r
            for r in await _sql(
                "SELECT * FROM provisa.generate_explore_queries('q')", "analyst", state
            )
            if r["target"] == "notebook"
        )
        assert notebook["query"] is None and json.loads(notebook["cells"]) == ["%%sql\nSELECT 1"]


# -- the data-change commands: CALL and MCP ------------------------------------------------------

#: The standard source_admin's own rights (core/standard_roles.yaml).
_SOURCE_ADMIN = ("catalog_read", "source_registration", "table_registration", "lineage_report")

#: Each command's grant, mirroring the right its tool asks (standard_roles.yaml): ``loader`` holds
#: source_admin's rights, ``env_admin`` org_admin's environment rights. ``no_right`` is granted
#: every command and holds no right: the change inside asks the right again.
_GRANTED = {
    "provisa.graph_clear": ["viewer", "analyst", "loader", "env_admin", "no_right"],
    "provisa.refresh_mv": ["loader", "no_right"],
    "provisa.profiler_run": ["loader", "no_right"],
    "provisa.profile_table": ["loader", "no_right"],
    "provisa.synthetic_generate": ["env_admin", "no_right"],
    "provisa.synthetic_drop": ["env_admin", "no_right"],
    "provisa.environment_generate_model": ["env_admin", "no_right"],
    "provisa.environment_recopy_sources": ["env_admin", "no_right"],
    "provisa.environment_reset_mutations": ["env_admin", "no_right"],
}


@pytest.fixture
def changes(monkeypatch):
    """A state granting the data-change commands as the standard roles are, the caller ``ada``
    bound in org ``acme``, and each change the command makes recorded instead of made."""
    from provisa.api import data_change_commands, graph_session
    from provisa.api.admin import environment_data_router, profiler_router, synthetic_router
    from provisa.api.org_runtime import OrgRegistry
    from provisa.core.builtin_commands import declared

    functions = {}
    for fn in declared():
        if fn["name"] in _GRANTED:
            fn["visible_to"] = _GRANTED[fn["name"]]
            functions[fn["name"]] = fn
    # A system command is admitted by its grant and meta reach (REQ-1008): ``loader`` holds what
    # the standard source_admin holds, command_execution not among it.
    meta = {"domain_access": ["meta"]}
    roles = {
        "analyst": {"id": "analyst", "capabilities": ["catalog_read"], **meta},
        "loader": {"id": "loader", "capabilities": list(_SOURCE_ADMIN), **meta},
        "env_admin": {
            "id": "env_admin",
            "capabilities": ["catalog_read", "environment_management", "environment_data"],
            **meta,
        },
        "no_right": {"id": "no_right", "capabilities": ["catalog_read"], **meta},
        # the standard viewer: every data domain, no reach into meta
        "viewer": {
            "id": "viewer",
            "capabilities": ["glossary_read", "data_product_read", "environment_switch"],
            "domain_access": ["*"],
        },
        "outsider": {
            "id": "outsider",
            "capabilities": [
                "command_execution",
                "source_registration",
                "table_registration",
                "environment_management",
                "environment_data",
            ],
            **meta,
        },
    }
    state = SimpleNamespace(
        tracked_functions=functions,
        tracked_webhooks={},
        undefined_commands={},
        ruled_columns={},
        meta_roles={},
        role_chains={},
        rls_contexts={},
        model_stamp="stamp",
        admin_db=None,
        roles=roles,
        contexts={r: SimpleNamespace(tables={}) for r in roles},
        # client_text renders a command's message in the org's model names; ``acme`` has no
        # model built, so its registry holds no runtime and the text is told unchanged.
        org_registry=OrgRegistry(),
    )
    # the admin routes' own right checks read the app's roles
    monkeypatch.setattr("provisa.api.app.state", state)
    audited: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "provisa.audit.pipeline.enqueue_audit",
        lambda pending, *a, **k: audited.append((pending.user_id, pending.query_text)),
    )
    made: list[tuple] = []

    def as_caller(request) -> tuple:
        ident = request.state.identity
        return (ident.user_id, ident.acting_roles, request.state.active_org_id)

    async def refresh_view(_state, mv_id, **_kw):
        made.append(("refresh_mv", mv_id))
        return {"success": True, "message": f"MV {mv_id!r} refreshed"}

    async def clear(_state, user_id):
        made.append(("graph_clear", user_id))

    async def run_profiler(request, source_id):
        made.append(("profiler_run", as_caller(request), source_id))
        return [
            {"table": "orders", "run_id": "r1", "error": None, "not_read": None},
            {
                "table": "events",
                "run_id": None,
                "error": None,
                "not_read": "needs day",
                "requires": ["day"],
            },
        ]

    async def run_profile_now(request, table_id):
        made.append(("profile_table", as_caller(request), table_id))
        return {"runId": "r2", "rowCount": 10, "profiledRows": 10}

    async def generate_dataset(request, dataset_id):
        made.append(("synthetic_generate", as_caller(request), dataset_id))
        return {"id": dataset_id, "status": "generated"}

    async def drop_dataset(request, dataset_id):
        made.append(("synthetic_drop", as_caller(request), dataset_id))
        return {"id": dataset_id, "dropped": True}

    async def recopy_sources(request, org_id, name, body):
        made.append(("recopy", as_caller(request), org_id, name, body.sources))
        return {"sources": body.sources or ["pg"], "refreshed": "ok"}

    async def generate_model(request, org_id, name, body):
        made.append(("generate", as_caller(request), org_id, name, body.runs, body.seed))
        return {"status": "awaiting_confirmation", "warning": {"digest": "abc", "rows": 5}}

    async def confirm_generation(request, org_id, name, body):
        made.append(("confirm", as_caller(request), org_id, name, body.runs, body.digest))
        return {"status": "generating", "tables": 1, "warning": body.digest}

    async def reset_mutations(request, org_id, name):
        made.append(("reset", as_caller(request), org_id, name))
        return {"tables": [3, 4], "refreshed": "ok"}

    real = {}
    monkeypatch.setattr(data_change_commands, "refresh_view", refresh_view)
    monkeypatch.setattr(graph_session, "clear", clear)
    for module, fns in (
        (profiler_router, (run_profiler, run_profile_now)),
        (synthetic_router, (generate_dataset, drop_dataset)),
        (
            environment_data_router,
            (recopy_sources, generate_model, confirm_generation, reset_mutations),
        ),
    ):
        for fn in fns:
            real[fn.__name__] = (module, getattr(module, fn.__name__))
            monkeypatch.setattr(module, fn.__name__, fn)

    from provisa.audit.context import audit_identity_scope
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org("acme")
    with audit_identity_scope("ada", "mcp"):
        yield SimpleNamespace(state=state, made=made, audited=audited, real=real)
    reset_current_org(token)


_ADA_AS = {
    "loader": ("ada", ["loader"], "acme"),
    "env_admin": ("ada", ["env_admin"], "acme"),
}

#: The changes whose command asks the right itself before the change.
_RIGHT_ASKED_BY_THE_COMMAND = {
    "refresh_mv",
    "recopy_environment_sources",
    "generate_environment_model",
    "reset_environment_mutations",
}

_CHANGES = [
    # tool, role, Cypher CALL, MCP arguments, the change made
    (
        "refresh_mv",
        "loader",
        "CALL provisa.refresh_mv('mv1')",
        {"mv_id": "mv1"},
        ("refresh_mv", "mv1"),
    ),
    (
        "clear_graph_session",
        "analyst",
        "CALL provisa.graph_clear()",
        {},
        ("graph_clear", "ada"),
    ),
    (
        "run_profiler",
        "loader",
        "CALL provisa.profiler_run('prof')",
        {"source_id": "prof"},
        ("profiler_run", _ADA_AS["loader"], "prof"),
    ),
    (
        "run_table_profile",
        "loader",
        "CALL provisa.profile_table(7)",
        {"table_id": 7},
        ("profile_table", _ADA_AS["loader"], 7),
    ),
    (
        "generate_synthetic_dataset",
        "env_admin",
        "CALL provisa.synthetic_generate('d1')",
        {"dataset_id": "d1"},
        ("synthetic_generate", _ADA_AS["env_admin"], "d1"),
    ),
    (
        "drop_synthetic_dataset",
        "env_admin",
        "CALL provisa.synthetic_drop('d1')",
        {"dataset_id": "d1"},
        ("synthetic_drop", _ADA_AS["env_admin"], "d1"),
    ),
    (
        "recopy_environment_sources",
        "env_admin",
        "CALL provisa.environment_recopy_sources('dev', 'pg,mongo')",
        {"env": "dev", "sources": "pg,mongo"},
        ("recopy", _ADA_AS["env_admin"], "acme", "dev", ["pg", "mongo"]),
    ),
    (
        "generate_environment_model",
        "env_admin",
        "CALL provisa.environment_generate_model('dev', '{\"12\": \"r1\"}', 3)",
        {"env": "dev", "runs": '{"12": "r1"}', "seed": 3},
        ("generate", _ADA_AS["env_admin"], "acme", "dev", {12: "r1"}, 3),
    ),
    (
        "reset_environment_mutations",
        "env_admin",
        "CALL provisa.environment_reset_mutations('dev')",
        {"env": "dev"},
        ("reset", _ADA_AS["env_admin"], "acme", "dev"),
    ),
]


async def _cypher(cypher: str, role: str, state) -> list[dict]:
    from provisa.api.data.action_exec import run_cypher_call
    from provisa.cypher.command_call import parse_command_call

    call = parse_command_call(cypher, {})
    assert call is not None, cypher
    _cols, rows = await run_cypher_call(call, state, role)
    return rows


class TestDataChanges:
    def test_the_data_changes_are_off_the_backlog(self):
        assert not set(_DATA_CHANGES) & set(tool_commands.PENDING)
        assert {tool_commands.COMMAND_OF[t] for t in _DATA_CHANGES} == set(_GRANTED)

    def test_each_change_is_granted_where_its_tools_right_first_enters(self):
        """The default grant mirrors the right the tool asks: the standard role whose own
        capabilities first name it (every role inheriting it is granted it too); a tool asking
        none, viewer."""
        from importlib import resources

        import yaml

        from provisa.api.mcp.tool_groups import RIGHTS_OF
        from provisa.core.builtin_commands import declared

        standard = yaml.safe_load(
            resources.files("provisa.core").joinpath("standard_roles.yaml").read_text()
        )
        # refresh_mv is Polly's alone: the admin refresh's rights (schema_mutation.refresh_mv), a
        # view's author among them (REQ-2516)
        refresh = frozenset({"table_registration", "create_view"})
        rights = {**RIGHTS_OF, "refresh_mv": refresh}
        shipped = {f["name"]: f for f in declared()}
        for tool in _DATA_CHANGES:
            needs = rights[tool]
            holders = sorted(r for r, d in standard.items() if needs & set(d["capabilities"]))
            granted = shipped[tool_commands.COMMAND_OF[tool]]["visible_to"]
            assert granted == (holders if needs else ["viewer"]), tool

    @pytest.mark.parametrize(("tool", "role", "cypher", "arguments", "change"), _CHANGES)
    async def test_call_and_mcp_make_the_same_change_as_the_caller(
        self, changes, tool, role, cypher, arguments, change
    ):
        in_call = await _cypher(cypher, role, changes.state)
        in_mcp = await tool_commands.call(changes.state, role, tool, arguments)
        assert in_call == in_mcp and in_call
        assert changes.made == [change, change]
        # each call recorded as the caller's
        assert [user for user, _ in changes.audited] == ["ada", "ada"]

    @pytest.mark.parametrize(("tool", "role", "cypher", "arguments", "change"), _CHANGES)
    @pytest.mark.parametrize("refused", ["outsider", "no_meta"])
    async def test_a_role_not_granted_the_command_is_refused_on_both_and_nothing_changes(
        self, changes, tool, role, cypher, arguments, change, refused
    ):
        from provisa.api.errors import ApiError

        changes.state.roles["no_meta"] = {
            "id": "no_meta",
            "capabilities": ["command_execution", "source_registration", "environment_data"],
            "domain_access": ["sales"],
        }
        changes.state.contexts["no_meta"] = SimpleNamespace(tables={})
        # granted every command that needs meta reach; a caller-scoped one needs none, so it is
        # not granted here (test_a_viewer_clears_its_own_graph_session_on_every_surface)
        for command in changes.state.tracked_functions.values():
            if not command["caller_scoped"]:
                command["visible_to"] = [*command["visible_to"], "no_meta"]
        with pytest.raises(ApiError, match="Unknown command"):
            await _cypher(cypher, refused, changes.state)
        sql = cypher.replace("CALL ", "SELECT * FROM ", 1)
        assert await _sql(sql, refused, changes.state) is None
        with pytest.raises(ApiError, match="Unknown command"):
            await tool_commands.call(changes.state, refused, tool, arguments)
        assert changes.made == []

    @pytest.mark.parametrize(
        ("tool", "role", "cypher", "arguments", "change"),
        [c for c in _CHANGES if c[0] in _RIGHT_ASKED_BY_THE_COMMAND],
    )
    async def test_granted_without_the_right_the_change_is_refused_on_both(
        self, changes, tool, role, cypher, arguments, change
    ):
        from provisa.api.errors import ApiError

        with pytest.raises(ApiError, match="Missing capability") as in_call:
            await _cypher(cypher, "no_right", changes.state)
        with pytest.raises(ApiError, match="Missing capability") as in_mcp:
            await tool_commands.call(changes.state, "no_right", tool, arguments)
        assert in_call.value.status_code == in_mcp.value.status_code == 403
        assert changes.made == []

    @pytest.mark.parametrize(
        ("tool", "arguments", "route"),
        [
            ("run_profiler", {"source_id": "prof"}, "run_profiler"),
            ("run_table_profile", {"table_id": 7}, "run_profile_now"),
            ("generate_synthetic_dataset", {"dataset_id": "d1"}, "generate_dataset"),
            ("drop_synthetic_dataset", {"dataset_id": "d1"}, "drop_dataset"),
        ],
    )
    async def test_granted_without_the_right_the_admin_route_refuses_it(
        self, monkeypatch, changes, tool, arguments, route
    ):
        """These reach the admin route the UI calls, whose own guard asks the right before
        anything is read: no database is bound, so a refusal after a read would fail on it."""
        from provisa.api.errors import ApiError

        module, real = changes.real[route]
        monkeypatch.setattr(module, route, real)
        with pytest.raises(ApiError, match="Missing capability") as refused:
            await tool_commands.call(changes.state, "no_right", tool, arguments)
        assert refused.value.status_code == 403
        assert changes.made == []

    def test_the_loader_holds_what_source_admin_holds(self):
        from importlib import resources

        import yaml

        standard = yaml.safe_load(
            resources.files("provisa.core").joinpath("standard_roles.yaml").read_text()
        )
        assert set(_SOURCE_ADMIN) == set(standard["source_admin"]["capabilities"])
        assert "command_execution" not in _SOURCE_ADMIN

    @pytest.mark.parametrize(
        ("tool", "arguments"),
        [
            ("run_profiler", {"source_id": "prof"}),
            ("run_table_profile", {"table_id": 7}),
            ("refresh_mv", {"mv_id": "mv1"}),
        ],
    )
    async def test_source_admin_keeps_its_tools_without_command_execution(
        self, changes, tool, arguments
    ):
        assert await tool_commands.call(changes.state, "loader", tool, arguments)
        assert len(changes.made) == 1

    def test_a_user_command_still_needs_command_execution(self):
        from provisa.security.mutation_authz import command_reachable

        reach = {"id": "r", "domain_access": ["meta", "sales"]}
        for domain in ("meta", "sales"):
            mine = {"name": "mine", "kind": "mutation", "domain_id": domain, "visible_to": ["r"]}
            assert not command_reachable(mine, {**reach, "capabilities": ["catalog_read"]})
            assert command_reachable(
                mine, {**reach, "capabilities": ["catalog_read", "command_execution"]}
            )
        # a system command outside meta is no exception either
        shipped = {"name": "x", "kind": "mutation", "domain_id": "sales", "visible_to": ["r"]}
        assert not command_reachable({**shipped, "system": True}, {**reach, "capabilities": []})

    async def test_an_environment_owner_holds_what_owning_it_confers(self, monkeypatch, changes):
        """The caller's rights are its identity's, as over HTTP: acting in an environment it
        created, it holds what owning it confers (REQ-1528); in another's, nothing more."""
        from provisa.api import data_change_commands
        from provisa.api.admin.capabilities import has_capability_request
        from provisa.auth.models import AuthIdentity, RoleAssignment
        from provisa.core import env_authority
        from provisa.core.request_context import reset_current_env, set_current_env
        from provisa.entitlements.runtime import entitlements_scope

        owner = {"dev": "ada", "qa": "bob"}

        async def environment_owner(_db, _org, env):
            return owner[env]

        async def read_held(_pool, _identity, _source, _defaults):
            return [RoleAssignment("no_right", "*")]

        monkeypatch.setattr(env_authority, "environment_owner", environment_owner)
        monkeypatch.setattr("provisa.auth.held_assignments.read_held", read_held)
        changes.state.admin_db = object()
        changes.state.org_id = "acme"
        changes.state.auth_config = {"assignments_source": "provisa"}
        changes.state.surfaces = {"no_right": object()}
        ada = AuthIdentity(user_id="ada", email=None, display_name=None, roles=[])
        for env, owns in (("dev", True), ("qa", False)):
            token = set_current_env(env)
            try:
                with entitlements_scope(ada):  # as every surface binds its caller
                    request = await data_change_commands.caller_request(changes.state, "no_right")
            finally:
                reset_current_env(token)
            held = env_authority.ENVIRONMENT_OWNER_CAPABILITIES if owns else frozenset()
            assert request.state.identity.env_capabilities == held
            assert has_capability_request(request, "create_view") is owns

    async def test_a_viewer_clears_its_own_graph_session_on_every_surface(self, changes):
        """provisa.graph_clear is caller-scoped: viewer, with no reach into meta, is admitted by
        its grant, and the session cleared is the caller's own."""
        assert await _cypher("CALL provisa.graph_clear()", "viewer", changes.state) == [
            {"cleared": True}
        ]
        assert await _sql("SELECT * FROM provisa.graph_clear()", "viewer", changes.state) == [
            {"cleared": True}
        ]
        assert await tool_commands.call(changes.state, "viewer", "clear_graph_session", {}) == [
            {"cleared": True}
        ]
        assert changes.made == [("graph_clear", "ada")] * 3

    async def test_a_viewer_cannot_clear_another_principals_session(self, changes):
        from provisa.api.errors import ApiError
        from provisa.audit.context import audit_identity_scope

        # the session is the bound principal's: no argument names another
        with pytest.raises(ApiError, match="argument"):
            await _cypher("CALL provisa.graph_clear('bob')", "viewer", changes.state)
        with pytest.raises(ApiError, match="argument"):
            await tool_commands.call(
                changes.state, "viewer", "clear_graph_session", {"user_id": "bob"}
            )
        assert changes.made == []
        # bob, acting as viewer, clears bob's and only bob's
        with audit_identity_scope("bob", "mcp"):
            await tool_commands.call(changes.state, "viewer", "clear_graph_session", {})
        assert changes.made == [("graph_clear", "bob")]

    async def test_only_a_caller_scoped_command_skips_the_reach_into_meta(self, changes):
        from provisa.api.errors import ApiError

        changes.state.tracked_functions["provisa.profiler_run"]["visible_to"].append("viewer")
        with pytest.raises(ApiError, match="Unknown command"):
            await tool_commands.call(changes.state, "viewer", "run_profiler", {"source_id": "prof"})
        assert changes.made == []

    def test_only_a_builtin_may_be_caller_scoped(self):
        from provisa.core.models import Function

        with pytest.raises(ValueError, match="only a builtin command is caller_scoped"):
            Function.model_validate(
                {
                    "name": "mine",
                    "source_id": "",
                    "function_name": "mine",
                    "returns": "",
                    "impl_kind": "python",
                    "binding": {"callable": "x:y"},
                    "caller_scoped": True,
                }
            )

    async def test_the_second_generation_call_confirms_the_digest(self, changes):
        rows = await _cypher(
            "CALL provisa.environment_generate_model('dev', null, 0, 1.0, 'abc')",
            "env_admin",
            changes.state,
        )
        assert rows == [{"status": "generating", "tables": 1, "warning": '"abc"'}]
        assert changes.made == [("confirm", _ADA_AS["env_admin"], "acme", "dev", {}, "abc")]

    async def test_the_mcp_tools_read_their_rows_back_as_they_answered(self, changes):
        from provisa.api.data_change_commands import answer

        call = tool_commands.call
        st = changes.state
        assert answer(
            "run_profiler", await call(st, "loader", "run_profiler", {"source_id": "p"})
        ) == [
            {"table": "orders", "run_id": "r1", "error": None, "not_read": None, "requires": None},
            {
                "table": "events",
                "run_id": None,
                "error": None,
                "not_read": "needs day",
                "requires": ["day"],
            },
        ]
        assert answer(
            "generate_environment_model",
            await call(st, "env_admin", "generate_environment_model", {"env": "dev"}),
        ) == {"status": "awaiting_confirmation", "warning": {"digest": "abc", "rows": 5}}
        assert answer(
            "reset_environment_mutations",
            await call(st, "env_admin", "reset_environment_mutations", {"env": "dev"}),
        ) == {"tables": [3, 4], "refreshed": "ok"}
        assert answer(
            "clear_graph_session", await call(st, "analyst", "clear_graph_session", {})
        ) == {"cleared": True}


# -- the catalog reads on SQL and MCP (MCP-CMD-META-READS) ---------------------------------------

_SCHEMAS = [{"schema": "sales", "description": "Sales.", "table_count": 2}]
_TABLES = [{"table": "orders", "description": "Orders.", "column_count": 3}]
_DESCRIBED = {
    "schema": "sales",
    "table": "orders",
    "description": "Orders.",
    "columns": [{"name": "id", "type": "integer", "description": "", "state": "plain"}],
    "foreign_keys": [
        {
            "column": "customer_id",
            "references_schema": "sales",
            "references_table": "customers",
            "references_column": "id",
        }
    ],
    "unique_constraints": [{"name": "uq", "columns": ["id"]}],
    "time_travel": None,
}
_COMMANDS = [
    {
        "name": "provisa.list_schemas",
        "command": "provisa.list_schemas",
        "domain": "meta",
        "kind": "query",
        "set_returning": False,
        "void": False,
        "arguments": [{"name": "schema", "type": "text", "default": ""}],
        "description": "Schemas.",
        "type": "function",
        "hints": {"deterministic": None, "idempotent": True},
    }
]
# REQ-2478: told by the tool with what is declared of it and known of it, and nothing that is not.
_COMMANDS_TOLD = [
    {
        **{k: v for k, v in _COMMANDS[0].items() if k != "hints"},
        "idempotent": True,
        "uses_model": False,
    }
]
_ROLE = {
    "role": {"id": "analyst", "description": "Queries sales."},
    "members": [{"id": "viewer", "description": "Reads."}],
    "can_do": {"across_the_org": [], "in_every_domain": ["edit the glossary"], "in_domains": []},
    "can_switch_to": [{"id": "analyst", "description": "Queries sales."}],
}
_GRAPHQL = {
    "table_field": "salesOrders",
    "grpc_query_method": "QuerySalesOrders",
    "grpc_aggregate_method": "QuerySalesOrdersAggregate",
    "jsonapi_path": "/data/jsonapi/sales/orders?page[size]=20",
    "openapi_path": "GET /data/rest/sales/orders?limit=20",
    "columns": [{"name": "order_id", "graphql_name": "orderId"}],
}
_CYPHER = {
    "label": "Sales:Orders",
    "node_pattern": "(n:Sales:Orders)",
    "id_property": "id",
    "columns": [{"name": "order_id", "cypher_property": "orderId"}],
    "relationships": ["(:Sales:Orders)-[:PLACED_BY]->(:Sales:Customers)"],
}


@pytest.fixture
def catalog(monkeypatch):
    """The catalog implementations, each answering one fixed result and noting who called."""
    from provisa.api import catalog_commands

    calls: list[tuple] = []

    async def list_schemas(state, role):
        calls.append(("list_schemas", role))
        return _SCHEMAS

    async def list_tables(state, role, schema):
        calls.append(("list_tables", role, schema))
        return _TABLES

    async def describe_table(state, role, schema, table):
        calls.append(("describe_table", role, schema, table))
        return _DESCRIBED

    def list_commands(state, role):
        calls.append(("list_commands", role))
        return _COMMANDS

    def describe_role(state, role, switchable):
        calls.append(("describe_role", role, sorted(switchable)))
        return _ROLE

    async def graphql_field_names(state, role, schema, table):
        calls.append(("graphql_field_names", role, schema, table))
        return _GRAPHQL

    async def cypher_field_names(state, role, schema, table):
        calls.append(("cypher_field_names", role, schema, table))
        return _CYPHER

    for fn in (
        list_schemas,
        list_tables,
        describe_table,
        list_commands,
        describe_role,
        graphql_field_names,
        cypher_field_names,
    ):
        monkeypatch.setattr(catalog_commands, fn.__name__, fn)
    return calls


# tool, SQL call, MCP arguments, the call the implementation sees, the tool's answer from the rows
_CATALOG_READS = [
    ("list_schemas", "SELECT * FROM provisa.list_schemas()", {}, ("list_schemas", "analyst"), None),
    (
        "list_tables",
        "SELECT * FROM provisa.list_tables('sales')",
        {"schema": "sales"},
        ("list_tables", "analyst", "sales"),
        None,
    ),
    (
        "describe_table",
        "SELECT * FROM provisa.describe_table('sales', 'orders')",
        {"schema": "sales", "table": "orders"},
        ("describe_table", "analyst", "sales", "orders"),
        ("describe_from_rows", _DESCRIBED),
    ),
    (
        "list_commands",
        "SELECT * FROM provisa.list_commands()",
        {},
        ("list_commands", "analyst"),
        ("commands_from_rows", _COMMANDS_TOLD),
    ),
    (
        "describe_role",
        "SELECT * FROM provisa.describe_role()",
        {},
        ("describe_role", "analyst", ["analyst"]),
        ("role_from_rows", _ROLE),
    ),
    (
        "graphql_field_names",
        "SELECT * FROM provisa.graphql_field_names('sales', 'orders')",
        {"schema": "sales", "table": "orders"},
        ("graphql_field_names", "analyst", "sales", "orders"),
        ("graphql_from_rows", _GRAPHQL),
    ),
    (
        "cypher_field_names",
        "SELECT * FROM provisa.cypher_field_names('sales', 'orders')",
        {"schema": "sales", "table": "orders"},
        ("cypher_field_names", "analyst", "sales", "orders"),
        ("cypher_from_rows", _CYPHER),
    ),
]


# tool, SQL call, MCP arguments, the code a name the caller does not read is refused with
_UNKNOWN_NAMES = [
    (
        "list_tables",
        "SELECT * FROM provisa.list_tables('ghost')",
        {"schema": "ghost"},
        "schema.domain_not_found",
    ),
    (
        "describe_table",
        "SELECT * FROM provisa.describe_table('sales', 'ghost')",
        {"schema": "sales", "table": "ghost"},
        "schema.table_not_found",
    ),
    (
        "graphql_field_names",
        "SELECT * FROM provisa.graphql_field_names('sales', 'ghost')",
        {"schema": "sales", "table": "ghost"},
        "schema.table_not_found",
    ),
    (
        "cypher_field_names",
        "SELECT * FROM provisa.cypher_field_names('sales', 'ghost')",
        {"schema": "sales", "table": "ghost"},
        "schema.table_not_found",
    ),
]


class TestCatalogReads:
    @pytest.mark.parametrize(("tool", "sql", "arguments", "seen", "read"), _CATALOG_READS)
    async def test_sql_and_mcp_answer_the_same_rows_as_the_caller(
        self, state, catalog, tool, sql, arguments, seen, read
    ):
        from provisa.api import catalog_commands

        in_sql = await _sql(sql, "analyst", state)
        in_mcp = await tool_commands.call(state, "analyst", tool, arguments)
        assert in_sql == in_mcp and in_sql
        assert catalog == [seen, seen]
        if read is None:
            assert in_mcp == {"list_schemas": _SCHEMAS, "list_tables": _TABLES}[tool]
        else:
            reader, answer = read
            assert getattr(catalog_commands, reader)(in_mcp) == answer

    @pytest.mark.parametrize(("tool", "sql", "arguments", "seen", "read"), _CATALOG_READS)
    @pytest.mark.parametrize("role", ["outsider", "no_meta"])
    async def test_a_role_without_the_command_is_refused_on_both(
        self, state, catalog, tool, sql, arguments, seen, read, role
    ):
        from provisa.api.errors import ApiError

        assert await _sql(sql, role, state) is None
        with pytest.raises(ApiError, match="Unknown command"):
            await tool_commands.call(state, role, tool, arguments)
        assert catalog == []

    @pytest.mark.parametrize(("tool", "sql", "arguments", "code"), _UNKNOWN_NAMES)
    async def test_an_unknown_name_is_the_caller_s_named_404_on_both(
        self, state, monkeypatch, tool, sql, arguments, code
    ):
        """A schema or table the caller does not read is its error, answered by name (4xx),
        never a ValueError the surfaces answer as HTTP 500."""
        from provisa.api.errors import ApiError
        from provisa.api.mcp import tools

        async def nothing_served(_state, _role):
            return []

        monkeypatch.setattr(tools, "_catalog", nothing_served)
        with pytest.raises(ApiError) as in_sql:
            await _sql(sql, "analyst", state)
        with pytest.raises(ApiError) as in_mcp:
            await tool_commands.call(state, "analyst", tool, arguments)
        for refused in (in_sql.value, in_mcp.value):
            assert (refused.status_code, refused.code) == (404, code)

    def test_a_role_that_is_no_meta_role_has_no_members(self):
        from provisa.api import catalog_commands

        row = {
            "role": '{"id": "a", "description": "d"}',
            "members": "null",
            "can_do": '{"across_the_org": []}',
            "can_switch_to": "[]",
        }
        assert catalog_commands.role_from_rows([row]) == {
            "role": {"id": "a", "description": "d"},
            "can_do": {"across_the_org": []},
            "can_switch_to": [],
        }


# -- the MCP chat's call_command: a command's MCP tool, called by name (REQ-2246) -----------------


async def _chat_call(state, role: str, name: str, arguments: dict) -> dict:
    from provisa.api.mcp.chat import _dispatch_tool

    return await _dispatch_tool(
        state, role, "call_command", {"name": name, "arguments": arguments}, scope=None
    )


class TestChatCallsACommand:
    def test_the_chat_offers_call_command(self):
        from provisa.api.mcp.chat import _TOOLS

        [spec] = [t for t in _TOOLS if t["name"] == "call_command"]
        assert spec["input_schema"]["required"] == ["name", "arguments"]

    def test_a_system_commands_mcp_name_is_its_tool_face(self):
        from provisa.api.mcp import command_tools
        from provisa.core.builtin_commands import declared

        shipped = {f["name"]: f for f in declared()}
        for tool, command in tool_commands.COMMAND_OF.items():
            assert command_tools.mcp_name(shipped[command]) == tool

    async def test_the_list_schemas_link_runs_in_the_chat_and_returns_rows(self, state, catalog):
        """The Commands page's MCP link for provisa.list_schemas asks the chat to call
        call_command with its MCP name, list_schemas: the chat answers its rows, as the caller."""
        answer = await _chat_call(state, "analyst", "list_schemas", {})
        assert answer == {
            "rows": _SCHEMAS,
            "row_count": len(_SCHEMAS),
            "total_rows": len(_SCHEMAS),
            "truncated": False,
        }
        assert catalog == [("list_schemas", "analyst")]

    async def test_a_role_not_granted_the_command_is_refused(self, state, catalog):
        from provisa.api.errors import ApiError

        with pytest.raises(ApiError, match="Unknown command"):
            await _chat_call(state, "outsider", "list_schemas", {})
        assert catalog == []

    async def test_a_registered_command_is_called_by_its_mcp_binding(self, state, monkeypatch):
        from provisa.api.data import action_exec
        from provisa.api.mcp.chat import run_confirmed_command

        state.tracked_functions["archive_orders"] = {
            "name": "archive_orders",
            "domain_id": "meta",
            "kind": "mutation",
            "impl_kind": "python",
            "arguments": [{"name": "before", "type": "date"}],
            "visible_to": ["analyst"],
            "language_bindings": {"mcp": {"name": "archive_old_orders"}},
        }
        # a registered command needs command_execution (REQ-870)
        state.roles["analyst"]["capabilities"].append("command_execution")
        ran: list[tuple] = []

        async def invoke(name, args, st, role):
            ran.append((name, args, role))
            return [{"archived": 3}]

        monkeypatch.setattr(action_exec, "invoke_tracked_function", invoke)
        # REQ-2114: a change, so it runs once the person confirms it, never by the model's call
        with pytest.raises(ValueError, match="must confirm it"):
            await _chat_call(state, "analyst", "archive_old_orders", {"before": "2026-01-31"})
        assert ran == []
        answer = await run_confirmed_command(
            state,
            "analyst",
            "archive_old_orders",
            {"before": "2026-01-31"},
            domains=None,
            request=None,
        )
        assert answer == {
            "rows": [{"archived": 3}],
            "row_count": 1,
            "total_rows": 1,
            "truncated": False,
        }
        assert ran == [("archive_orders", {"before": "2026-01-31"}, "analyst")]

    async def test_a_command_result_is_capped_as_run_sql_caps_its_rows(self, state, monkeypatch):
        """A command answering more rows than run_sql's cap (mcp.max_rows) gives the chat the
        first rows up to the cap and run_sql's summary of the rest, never every row."""
        from provisa.api.data import action_exec
        from provisa.api.mcp import tools as mcp_tools

        state.tracked_functions["all_orders"] = {
            "name": "all_orders",
            "domain_id": "meta",
            "kind": "query",
            "impl_kind": "python",
            "arguments": [],
            "visible_to": ["analyst"],
            "language_bindings": {"mcp": {"name": "all_orders"}},
        }
        state.roles["analyst"]["capabilities"].append("command_execution")
        rows = [{"id": i} for i in range(7)]

        async def invoke(name, args, st, role):
            return rows

        monkeypatch.setattr(action_exec, "invoke_tracked_function", invoke)
        monkeypatch.setattr(mcp_tools, "_max_rows", lambda: 3)
        answer = await _chat_call(state, "analyst", "all_orders", {})
        assert answer == {
            "rows": rows[:3],
            "row_count": 3,
            "total_rows": 7,
            "truncated": True,
        }

    async def test_a_name_no_tool_is_bound_to_is_refused_by_name(self, state):
        from provisa.api.mcp.command_tools import UnknownTool

        # the registered name of a command excluded from MCP is no tool
        with pytest.raises(UnknownTool, match="provisa.list_schemas"):
            await _chat_call(state, "analyst", "provisa.list_schemas", {})
