# Copyright (c) 2026 Kenneth Stott
# Canary: 8a4f2b7d-15c3-4e96-b0da-6f39d1e8c275
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The approval hook is asked in the one stage every statement goes through, after governance and
before anything is read, once per statement and never from what is kept (REQ-203, REQ-204)."""

# Requirements: REQ-203, REQ-204

from __future__ import annotations

import ast
import inspect
import json
from pathlib import Path

import pytest

import provisa
from provisa.auth.approval_hook import ApprovalHookConfig, ApprovalResponse
from provisa.compiler.directives import NO_CACHE_HINT
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.sql_text import entry_statement
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401

_SQL = "SELECT o.id FROM sales.orders o"


class _Hook:
    def __init__(self, approved: bool = True, additional_filter: str | None = None) -> None:
        self.asked: list = []
        self.answer = ApprovalResponse(approved, "said so", additional_filter)

    async def evaluate(self, request):
        self.asked.append(request)
        return self.answer


@pytest.fixture(autouse=True)
def _no_response_cache(pipeline):  # noqa: F811
    """As the real state where caching is off."""
    from provisa.cache.store import NoopCacheStore

    pipeline.state.response_cache_store = NoopCacheStore()


@pytest.fixture
def asked_of(pipeline):  # noqa: F811
    """Installs a hook on the stand-in state, on the one table, as the schema build flags it."""
    region = {"column_name": "region", "data_type": "varchar", "visible_to": ["analyst"]}
    pipeline.state.tables[0]["columns"].append(region)

    def install(hook: _Hook | None, scope: str = "") -> _Hook | None:
        pipeline.state.approval_hook = hook
        pipeline.state.approval_hook_config = ApprovalHookConfig(scope=scope) if hook else None
        pipeline.state.table_approval_hooks = {1: True}
        pipeline.state.source_approval_hooks = {}
        return hook

    return install


async def _raw(p, sql=_SQL, **how):
    return await p.mod._govern_and_route(sql, "analyst", **how)


async def _compiled(p, sql=_SQL, **how):
    return await p.mod._govern_and_route_compiled(
        entry_statement(sql), "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=True, **how
    )


async def _prepared(p, sql=_SQL):
    """As pgwire runs a prepared statement: governed at its Describe, planned at each Execute."""
    governed = await p.mod.govern_statement(sql, "analyst")
    return await p.mod.plan_pgwire_statement(governed, None, deliver=None)


_PATHS = {"raw": _raw, "compiled": _compiled, "prepared": _prepared}
_every_path = pytest.mark.parametrize("path", list(_PATHS))


@pytest.mark.asyncio
@_every_path
async def test_a_denied_read_is_never_planned(pipeline, asked_of, path):  # noqa: F811
    hook = asked_of(_Hook(approved=False))
    with pytest.raises(pipeline.mod.ApprovalDenied, match="said so"):
        await _PATHS[path](pipeline)
    (request,) = hook.asked
    assert (request.tables, request.operation, request.roles) == (["1"], "query", ["analyst"])
    assert request.columns == ["id"]


@pytest.mark.asyncio
@_every_path
async def test_a_kept_plan_keeps_no_decision(pipeline, asked_of, path):  # noqa: F811
    run = _PATHS[path]
    unfiltered = (await run(pipeline)).sql
    allowed = asked_of(_Hook())
    assert (await run(pipeline)).sql == unfiltered
    assert len(allowed.asked) == 1
    asked_of(_Hook(approved=False))
    with pytest.raises(pipeline.mod.ApprovalDenied):
        await run(pipeline)
    asked_of(_Hook(additional_filter="region = 'us-east'"))
    assert "us-east" in (await run(pipeline)).sql
    asked_of(_Hook(additional_filter="region = 'us-west'"))
    west = (await run(pipeline)).sql
    assert "us-west" in west and "us-east" not in west
    asked_of(None)
    assert (await run(pipeline)).sql == unfiltered


@pytest.mark.asyncio
@_every_path
async def test_a_filter_holds_in_every_branch_on_the_tables_own_rows(pipeline, asked_of, path):  # noqa: F811
    asked_of(_Hook(additional_filter="region = 'us-east'"))
    run = _PATHS[path]
    union = "SELECT id FROM sales.orders UNION ALL SELECT id FROM sales.orders"
    assert (await run(pipeline, union)).sql.count("us-east") == 2
    # The statement's own "region" is a constant; the filter reads the table's column.
    named = "WITH c AS (SELECT id, 'us-east' AS region FROM sales.orders) SELECT id FROM c"
    assert (await run(pipeline, named)).sql.count("us-east") >= 1
    plain = (await run(pipeline, "WITH c AS (SELECT id FROM sales.orders) SELECT id FROM c")).sql
    assert "us-east" in plain


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize(
    "predicate", ["orders.region = 'us-east'", "sales.orders.region = 'us-east'"]
)
async def test_a_filter_may_name_the_table_as_it_is_registered(pipeline, asked_of, path, predicate):  # noqa: F811
    asked_of(_Hook(additional_filter=predicate))
    assert "us-east" in (await _PATHS[path](pipeline)).sql


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize(
    "predicate", ["tenant = 1", "x.region = 'a'", "o.region = 'a'", "region = = 'a'"]
)
async def test_a_filter_that_cannot_be_applied_refuses(pipeline, asked_of, path, predicate):  # noqa: F811
    asked_of(_Hook(additional_filter=predicate))
    with pytest.raises(pipeline.mod.ApprovalDenied):
        await _PATHS[path](pipeline)


@pytest.mark.asyncio
@_every_path
async def test_a_table_the_hook_does_not_cover_is_not_asked_for(pipeline, asked_of, path):  # noqa: F811
    hook = asked_of(_Hook(approved=False))
    pipeline.state.table_approval_hooks = {2: True}
    await _PATHS[path](pipeline)
    assert hook.asked == []
    pipeline.state.source_approval_hooks = {"pg": True}
    with pytest.raises(pipeline.mod.ApprovalDenied):
        await _PATHS[path](pipeline)


@pytest.mark.asyncio
@_every_path
async def test_a_refusal_is_recorded(pipeline, asked_of, path, monkeypatch):  # noqa: F811
    recorded = []

    async def _denial(sql, role_id, *_args, **_named):
        recorded.append((sql, role_id))

    monkeypatch.setattr("provisa.audit.pipeline.write_denial", _denial)
    asked_of(_Hook(approved=False))
    with pytest.raises(pipeline.mod.ApprovalDenied):
        await _PATHS[path](pipeline)
    ((statement, role),) = recorded
    assert "orders" in statement and role == "analyst"


@pytest.mark.asyncio
async def test_a_request_is_not_pre_keyed_while_a_hook_is_set(pipeline, asked_of, monkeypatch):  # noqa: F811
    """An exact repeat is answered by its pre-key without being governed: not while a hook must be
    asked of it."""
    from provisa.pgwire import request_prekey

    made = []
    real = request_prekey.slot
    monkeypatch.setattr(request_prekey, "slot", lambda *a, **k: made.append(1) or real(*a, **k))
    sql = "-- @provisa cache=true\n" + _SQL
    asked_of(_Hook(approved=False))
    with pytest.raises(pipeline.mod.ApprovalDenied):
        await _raw(pipeline, sql, serve_cached=True)
    assert made == []


@pytest.mark.asyncio
@_every_path
async def test_no_hook_costs_a_statement_nothing(pipeline, path, monkeypatch):  # noqa: F811
    """Where none is set, nothing of the stage is worked out."""
    from provisa.mv import view_read

    def _never(*_args, **_named):
        raise AssertionError("worked out with no hook set")

    monkeypatch.setattr(view_read, "tables_behind", _never)
    monkeypatch.setattr(view_read, "tables_copied_behind", _never)
    monkeypatch.setattr("provisa.auth.approval_hook.should_check", _never)
    await _PATHS[path](pipeline)


@pytest.mark.asyncio
async def test_asking_whether_a_read_is_refused_plans_none(pipeline, asked_of, monkeypatch):  # noqa: F811
    """REQ-2282: the hook's and the role's refusal are the read's own, and nothing is routed."""

    async def _never(*_args, **_named):
        raise AssertionError("planned")

    monkeypatch.setattr(pipeline.mod, "route_governed", _never)
    admit, state = pipeline.mod.admit_read, pipeline.state
    allowed = asked_of(_Hook(additional_filter="region = 'us-east'"))
    await admit(_SQL, "analyst", state)
    assert len(allowed.asked) == 1
    for refusal in (_Hook(approved=False), _Hook(additional_filter="tenant = 1")):
        asked_of(refusal)
        with pytest.raises(pipeline.mod.ApprovalDenied):
            await admit(_SQL, "analyst", state)
    asked_of(None)
    with pytest.raises(PermissionError):
        await admit("SELECT id FROM hr.salaries", "analyst", state)


# --- the code rule --------------------------------------------------------------------------------

_PIPELINE = Path(provisa.__file__).parent / "pgwire" / "_pipeline.py"

#: What plans a statement already asked for, and the functions that may call it: the two that ask
#: first, and the steps of a statement already asked for.
_PLANNERS = {
    "route_governed": {
        "_route_bounded",  # asks
        "_two_step_plan",
        "_run_staged",
        "_run_two_step",
        "route_governed",
    },
    "_route_compiled": {"_govern_and_route_compiled_planned", "_route_compiled"},
}
_ASKS = {
    "_approved",
    "_govern_and_route_compiled_planned",
    "approved_load",
    "approved_kept_read",
}


def _callers(tree: ast.AST, name: str) -> dict[str, list[int]]:
    """Each top-level function calling ``name``, with the lines it does on."""
    found: dict[str, list[int]] = {}
    for function in ast.iter_child_nodes(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for node in ast.walk(function):
            if not isinstance(node, ast.Call):
                continue
            called = node.func
            said = called.attr if isinstance(called, ast.Attribute) else getattr(called, "id", "")
            if said == name:
                found.setdefault(function.name, []).append(node.lineno)
    return found


def test_no_statement_is_planned_before_the_hook_is_asked():
    tree = ast.parse(_PIPELINE.read_text())
    asks = _callers(tree, "_approval_stage")
    assert set(asks) == _ASKS
    # A statement governed from its text is asked for through ``_approved``: by the one step that
    # routes it, and by the one that only says whether it is refused.
    through = _callers(tree, "_approved")
    assert set(through) == {"_route_bounded", "admit_read"}
    asks |= through
    for planner, allowed in _PLANNERS.items():
        callers = _callers(tree, planner)
        assert set(callers) == allowed
        for caller in asks.keys() & callers.keys():
            assert max(asks[caller]) < min(callers[caller]), caller
    # A cached answer is read after the hook too.
    for reader in ("_cached_before_routing", "_cached_plan"):
        callers = _callers(tree, reader)
        assert set(callers) <= {
            "route_governed",
            "_govern_and_route_compiled_planned",
            "_pre_keyed_plan",  # reached only where no hook is set
        }, callers
        compiled = callers.get("_govern_and_route_compiled_planned", [])
        assert all(line > max(asks["_govern_and_route_compiled_planned"]) for line in compiled)


def test_only_the_pipeline_plans_a_statement():
    """A plan is what the terminals run: it is made in the pipeline, behind the stage above, and
    its planners are called nowhere else. Data written past it (a COPY's rows) asks first."""
    package = _PIPELINE.parents[1]
    for path in sorted(package.rglob("*.py")):
        if path == _PIPELINE:
            continue
        tree = ast.parse(path.read_text())
        for name in ("_Plan", *_PLANNERS):
            assert not _callers(tree, name), f"{path} calls {name}"
    from provisa.pgwire import copy_handler

    load = inspect.getsource(copy_handler.CopyHandler._handle_copy_from)
    assert load.index("self._approved(") < load.index("_send_copy_in_response(")
    assert "approved_load(" in inspect.getsource(copy_handler.CopyHandler._approved)


def test_a_stream_ended_by_a_denial_says_why():
    """A subscription's last frame names the denial as the HTTP answer does."""
    from provisa.api.data.stream_end import graphql_stream_error
    from provisa.pgwire._pipeline import ApprovalDenied

    frame = graphql_stream_error(ApprovalDenied("not now"), "s1", "t")
    (error,) = json.loads(frame.removeprefix("data: "))["errors"]
    assert error["message"] == "Approval denied: not now"
    assert error["extensions"]["code"] == "data.approval_denied"
    assert error["extensions"]["params"] == {"reason": "not now"}


# --- a table made from a query (REQ-1926) ---------------------------------------------------------

_MADE = "pg.public.made"
_READS = "CREATE TABLE sales.made AS SELECT o.id AS n FROM sales.orders o"
_READS_NONE = "CREATE TABLE sales.made AS SELECT 1 AS n"


@pytest.fixture
def making(pipeline, monkeypatch):  # noqa: F811
    """Plans a client's CREATE TABLE ... AS SELECT, admitted for the source ``pg``."""
    from provisa.pgwire.table_from_query import Placed

    async def admitted(asked, _sql, _state, _role_id):
        return Placed(asked, "sales", "pg", "public")

    monkeypatch.setattr("provisa.pgwire.table_from_query.admitted", admitted)
    return lambda sql: _raw(pipeline, sql, may_create=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("sql,read", [(_READS, ["1"]), (_READS_NONE, [])])
@pytest.mark.parametrize("covered_by", ["all", "source"])
async def test_a_table_made_from_a_query_is_asked_for_as_a_mutation(
    pipeline,  # noqa: F811
    asked_of,
    making,
    sql,
    read,
    covered_by,
):
    hook = asked_of(_Hook(approved=False), scope="all" if covered_by == "all" else "")
    pipeline.state.table_approval_hooks = {}
    pipeline.state.source_approval_hooks = {"pg": True} if covered_by == "source" else {}
    with pytest.raises(pipeline.mod.ApprovalDenied, match="said so"):
        await making(sql)
    (request,) = hook.asked
    assert (request.operation, request.tables) == ("mutation", [*read, _MADE])
    assert "n" in request.columns


@pytest.mark.asyncio
async def test_a_covered_table_it_reads_is_asked_for_with_the_one_it_makes(asked_of, making):
    hook = asked_of(_Hook())  # the table read alone is flagged
    assert (await making(_READS)).approval_asked
    assert [(r.operation, r.tables) for r in hook.asked] == [("mutation", ["1", _MADE])]
    await making(_READS_NONE)
    assert len(hook.asked) == 1  # nothing it reads or writes is covered


@pytest.mark.asyncio
async def test_a_plain_read_after_it_is_asked_for_as_a_read(pipeline, asked_of, making):  # noqa: F811
    """The two share the kept governing of one query, and nothing of the new table."""
    hook = asked_of(_Hook())
    await making(_READS)
    await _raw(pipeline, "SELECT o.id AS n FROM sales.orders AS o")
    assert (hook.asked[-1].operation, hook.asked[-1].tables) == ("query", ["1"])


@pytest.mark.asyncio
@pytest.mark.parametrize("added", ["region = 'us-east'", "EXISTS (SELECT 1)", "1 = 0"])
async def test_a_filter_the_new_table_must_hold_refuses_it(
    pipeline,  # noqa: F811
    asked_of,
    making,
    added,
):
    """REQ-203: a filter holds on every covered table read or written, or the statement is refused."""
    asked_of(_Hook(additional_filter=added), scope="all")
    for sql in (_READS, _READS_NONE):
        with pytest.raises(pipeline.mod.ApprovalDenied):
            await making(sql)


@pytest.mark.asyncio
async def test_a_filter_on_what_it_reads_narrows_the_rows_it_takes(asked_of, making):
    asked_of(_Hook(additional_filter="sales.orders.region = 'us-east'"), scope="all")
    assert "us-east" in (await making(_READS)).sql
    asked_of(_Hook(additional_filter="region = 'us-east'"))  # only the table read is covered
    assert "us-east" in (await making(_READS)).sql
