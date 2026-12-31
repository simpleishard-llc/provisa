# Copyright (c) 2026 Kenneth Stott
# Canary: 7fcc1692-13ba-4b3c-baa1-ad5ae9068753
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404, REQ-2403: a warm single-source read sent straight to its source does no per-request
work that its statement or its model already decided.

The routing bench (demo/named/perf/bench/results/routing-2026-12-18.md) measured Provisa's own
CPU at 5.6 to 6.6 ms on a point lookup over pgwire, all of it repeated work. A repeat of a kept
statement walks none of its trees (the tables it reads, whether it writes, what its audit names),
lists the role's commands once per model, splits its text once, and a client's simple-protocol
Query of a Postgres source forwards the source's own text DataRows. Its terminal takes one run of
the connection's loop, the governing one: no response-cache read for a statement that does not opt
in, and no run to build its audit record. Counted, not timed."""

# Requirements: REQ-2404, REQ-2403, REQ-1863, REQ-1897

from __future__ import annotations

import sys
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import sqlglot.expressions as exp

from provisa.audit.context import audit_identity_scope
from provisa.pgwire import _pipeline, governed_plan
from provisa.transpiler.router import Route
from tests.unit.test_req_913_one_parse import _state

POINT_LOOKUP = "SELECT o.id, o.amount FROM sales.orders o WHERE o.id = 12345"


@pytest.fixture
def planning(monkeypatch):
    """The stand-in state of the one-parse test (a Postgres source, a row rule and a mask), served
    as the app's."""
    import provisa.api.app as app_mod

    state = _state()
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)
    monkeypatch.setattr("provisa.audit.pipeline.write_audit", AsyncMock(return_value=None))
    with audit_identity_scope("u-1", "test"):
        yield state


def _caller() -> str:
    """The provisa function that asked for the walk."""
    frame = sys._getframe(2)
    while frame is not None:
        name = frame.f_code.co_filename
        if "/provisa/" in name and "/sqlglot/" not in name:
            return f"{name.split('/provisa/', 1)[1]}:{frame.f_code.co_name}"
        frame = frame.f_back
    return "?"


@contextmanager
def _walks() -> Iterator[Counter[str]]:
    """Every walk of an expression tree (``find_all``) made inside, by the function that asked."""
    walks: Counter[str] = Counter()
    real = exp.Expression.find_all

    def find_all(self, *types, bfs=True):  # type: ignore[no-untyped-def]
        walks[_caller()] += 1
        return real(self, *types, bfs=bfs)

    exp.Expression.find_all = find_all  # type: ignore[method-assign]
    try:
        yield walks
    finally:
        exp.Expression.find_all = real  # type: ignore[method-assign]


async def test_a_repeated_direct_read_walks_no_tree_of_its_kept_statement(planning):
    first = await _pipeline._govern_and_route(POINT_LOOKUP, "analyst")
    with _walks() as walks:
        again = await _pipeline._govern_and_route(POINT_LOOKUP, "analyst")
        third = await _pipeline._govern_and_route(POINT_LOOKUP, "analyst")
    assert first.route == again.route == third.route == Route.DIRECT
    assert first.read_table_ids == again.read_table_ids == third.read_table_ids
    assert walks == Counter(), dict(walks)


async def test_a_repeated_direct_read_keeps_its_audit_reads(planning):
    first = await _pipeline._govern_and_route(POINT_LOOKUP, "analyst")
    again = await _pipeline._govern_and_route(POINT_LOOKUP, "analyst")
    assert first.audit is not None and again.audit is not None
    assert first.audit.table_ids == again.audit.table_ids
    assert first.audit.enforced == again.audit.enforced
    # Each record is its own: the list of ids is not shared between them.
    assert first.audit.table_ids is not again.audit.table_ids


def _commands(n: int) -> dict[str, dict]:
    return {
        f"cmd_{i}": {
            "name": f"cmd_{i}",
            "domain_id": "sales",
            "kind": "query",
            "visible_to": ["analyst"],
            "arguments": [],
            "returns": "",
        }
        for i in range(n)
    }


def _counted_reachable(monkeypatch) -> list[str]:
    """Each command judged for the role (``command_reachable``), wherever it is called from."""
    import provisa.api.data.action_exec as action_exec
    import provisa.security.mutation_authz as mutation_authz

    asked: list[str] = []
    real = mutation_authz.command_reachable

    def reachable(command, role):  # type: ignore[no-untyped-def]
        asked.append(command["name"])
        return real(command, role)

    monkeypatch.setattr(mutation_authz, "command_reachable", reachable)
    monkeypatch.setattr(action_exec, "command_reachable", reachable)
    return asked


def _command_state(functions: dict[str, dict]) -> SimpleNamespace:
    return SimpleNamespace(
        roles={
            "analyst": {
                "id": "analyst",
                "capabilities": ["command_execution"],
                "domain_access": ["sales"],
            }
        },
        tracked_functions=functions,
        tracked_webhooks={},
    )


def test_a_roles_commands_are_listed_once_per_model(monkeypatch):
    from provisa.api.data.action_exec import usable_commands

    asked = _counted_reachable(monkeypatch)
    state = _command_state(_commands(40))
    first = usable_commands(state, "analyst")
    for _ in range(5):
        assert usable_commands(state, "analyst") == first
    assert len(first) == 40
    assert len(asked) == 40  # each command judged once, not once per statement


def test_a_new_model_lists_a_roles_commands_again(monkeypatch):
    from provisa.api.data.action_exec import usable_commands

    asked = _counted_reachable(monkeypatch)
    state = _command_state(_commands(3))
    assert set(usable_commands(state, "analyst")) == {"cmd_0", "cmd_1", "cmd_2"}
    # A model change replaces its lists (core/identity_caches): the new one is read.
    state.tracked_functions = _commands(2)
    assert set(usable_commands(state, "analyst")) == {"cmd_0", "cmd_1"}
    # And so is a new role map entry for the role.
    state.roles = {"analyst": {**state.roles["analyst"], "visible": True}}
    assert set(usable_commands(state, "analyst")) == {"cmd_0", "cmd_1"}
    assert len(asked) == 3 + 2 + 2


def test_a_repeated_text_is_split_once(monkeypatch):
    from provisa.compiler import sql_rewrite
    from provisa.compiler.sql_rewrite import split_sql_statements

    text = "SELECT o_orderkey FROM tpch.orders WHERE o_orderkey = 1; SELECT 'a;b' -- x\n;"
    tokenized: list[str] = []
    real = sql_rewrite.pg_tokens

    def tokenize(sql: str):  # type: ignore[no-untyped-def]
        tokenized.append(sql)
        return real(sql)

    monkeypatch.setattr(sql_rewrite, "pg_tokens", tokenize)
    first = split_sql_statements(text)
    for _ in range(5):
        assert split_sql_statements(text) == first
    assert first == ["SELECT o_orderkey FROM tpch.orders WHERE o_orderkey = 1", "SELECT 'a;b' -- x"]
    assert len(tokenized) == 1
    # Each caller is handed its own list.
    first.append("changed")
    assert split_sql_statements(text) != first


def _plan(**kw):  # type: ignore[no-untyped-def]
    """A DIRECT read's plan as the planner hands it to a streaming terminal."""
    fields = dict(
        route=Route.DIRECT,
        sql="SELECT 1",
        source_id="sales-pg",
        dialect="postgres",
        role_id="analyst",
        cache_opt_in=False,
        response_cacheable=True,
        approval_asked=False,
    )
    fields.update(kw)
    return _pipeline._Plan(**fields)


class _Store:
    stores_results = True


def test_a_read_that_does_not_opt_in_reads_no_cache_on_the_loop(monkeypatch):
    """REQ-1897 / REQ-544: the response cache is opt-in per request, so a statement that does not
    opt in dispatches no cache read to the connection's loop, passthrough or decoded."""
    state = SimpleNamespace(response_cache_store=_Store())
    monkeypatch.setattr(
        "provisa.federation.live_concurrency.acquire_plan_permits",
        lambda _state, _plan: SimpleNamespace(release=lambda: None, wrap_stream=lambda s: s),
    )
    runs: list[object] = []

    def run(coro):  # type: ignore[no-untyped-def]
        runs.append(coro)
        coro.close()

    for passthrough in ((([0], lambda: iter(())),), (None,)):
        _pipeline.serve_stream_through_cache(
            _plan(),
            state,
            run=run,
            open_rows=lambda: iter(()),
            check_rows=True,
            passthrough=passthrough[0],
        )
    assert runs == []


def test_a_read_that_opts_in_reads_the_cache(monkeypatch):
    state = SimpleNamespace(response_cache_store=_Store())
    runs: list[object] = []

    def run(coro):  # type: ignore[no-untyped-def]
        runs.append(coro)
        coro.close()
        return SimpleNamespace(rows=[])  # a hit

    _pipeline.serve_stream_through_cache(
        _plan(cache_opt_in=True),
        state,
        run=run,
        open_rows=lambda: iter(()),
        check_rows=True,
        passthrough=None,
    )
    assert len(runs) == 1


class _Session:
    """What ``_finalize_audit`` reads of its session."""

    def serving(self):  # type: ignore[no-untyped-def]
        return None


def test_a_streamed_reads_audit_record_takes_no_run_of_the_loop(monkeypatch):
    from provisa.core import connection_loop
    from provisa.pgwire.server import ProvisaSession

    runs: list[object] = []

    def run_on_connection_loop(coro, **_kw):  # type: ignore[no-untyped-def]
        runs.append(coro)
        coro.close()

    monkeypatch.setattr(connection_loop, "run_on_connection_loop", run_on_connection_loop)
    # What the loop would run: the plan finalized there, not awaited here.
    monkeypatch.setattr(_pipeline, "finalize_audit", lambda plan, status, **kw: (plan, status))
    built: list[object] = []
    monkeypatch.setattr(
        "provisa.audit.pipeline.build_audit_record",
        lambda audit, status, state, **kw: built.append((status, kw["route"])) or "record",
    )
    plan = _plan()
    ProvisaSession._finalize_audit(_Session(), plan, 200, defer_to_drain=True)  # type: ignore[arg-type]
    assert runs == []
    assert built == [(200, "direct")]
    assert plan.audit_written and plan.audit_deferred == "record"
    # A failure, and a write, are finalized on the loop as before.
    ProvisaSession._finalize_audit(_Session(), _plan(), 500)  # type: ignore[arg-type]
    ProvisaSession._finalize_audit(  # type: ignore[arg-type]
        _Session(), _plan(writes_tables=True), 200, defer_to_drain=True
    )
    assert len(runs) == 2


def test_a_simple_query_states_its_text_result_format():
    """The simple protocol answers every column in text: the statement is executed with result
    format 0 stated, which lets a Postgres source's own DataRows be forwarded (REQ-1863)."""
    from provisa.pgwire.server import ProvisaHandler

    executed: list[tuple] = []

    class _Result:
        def has_results(self) -> bool:
            return False

        def status(self) -> str:
            return "SELECT 0"

    class _Ctx:
        has_error = False

        def execute_sql(self, sql, params=None, result_fmt=None):  # type: ignore[no-untyped-def]
            executed.append((sql, params, result_fmt))
            return _Result()

    handler = SimpleNamespace(
        send_command_complete=lambda tag: None, send_ready_for_query=lambda ctx: None
    )
    ProvisaHandler._process_query_stmts(handler, _Ctx(), ["SELECT o_orderkey FROM tpch.orders"])  # type: ignore[arg-type]
    assert executed == [("SELECT o_orderkey FROM tpch.orders", None, [0])]
