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
            assert command == f"provisa.{tool}"
            assert fn["system"] and fn["impl_kind"] == "builtin" and fn["domain_id"] == "meta"
            # the MCP tool is its MCP face; every other protocol offers it
            assert binding_name(fn, "mcp") is None
            assert binding_name(fn, "sql") == command
            assert binding_name(fn, "cypher") == command
            assert binding_name(fn, "graphql") == f"provisa_{tool}"

    def test_each_converted_tool_only_calls_its_command(self):
        from provisa.api.mcp import server

        tree = ast.parse(inspect.getsource(server))
        bodies = {
            n.name: n
            for n in ast.walk(tree)
            if isinstance(n, ast.AsyncFunctionDef) and n.name in tool_commands.COMMAND_OF
        }
        assert set(bodies) == set(tool_commands.COMMAND_OF)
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
        ruled_columns={},  # REQ-2278: no column rule keyed on a tag or a classification
        meta_roles={},
        role_chains={},
        rls_contexts={},
        config=SimpleNamespace(
            metrics=[_metric("net_revenue", ["analyst"]), _metric("headcount", ["hr"])]
        ),
        contexts={"analyst": SimpleNamespace(tables={})},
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

    result = await maybe_invoke_registered_function(sql, role, state)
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
        with pytest.raises(ValueError, match="Unknown metric 'headcount'"):
            await tool_commands.call(state, "analyst", "query_metric", {"metric": "headcount"})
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
