# Copyright (c) 2026 Kenneth Stott
# Canary: 4c7be1f2-90a6-4d35-8e1b-7f2a6d0c93e8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the approval hook is told, and that its answer holds (REQ-203, amended 2026-12-13).

No request is answered from anything kept without asking. A filter holds on every covered table
the statement reads or writes, or the request is refused: no statement form the caller picks makes
the difference. The hook is told who asks, what is done and every column it is done with."""

# Requirements: REQ-203, REQ-247

from __future__ import annotations

import copy
import dataclasses
import time
from types import SimpleNamespace

import pytest

from provisa.audit.context import audit_identity_scope
from provisa.auth.approval_hook import ApprovalHookConfig, ApprovalResponse
from provisa.compiler.directives import NO_CACHE_HINT
from provisa.compiler.governed_relation import read_through, relations
from provisa.core.view_builds import view_build_id
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.sql_text import apply_governance, entry_statement, statement_tree
from tests.unit.test_cache_before_route import _CACHED, _OPT_IN, _PLAIN, pipe  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_write_admission import _gov

_EAST = "region = 'east'"


class _Hook:
    def __init__(self, approved=True, additional_filter=None) -> None:
        self.asked: list = []
        self._answer = (approved, "said so", additional_filter)

    async def evaluate(self, request):
        self.asked.append(request)
        return ApprovalResponse(*self._answer)


def _install(state, hook: _Hook | None, tables=(1,), scope: str = "") -> _Hook | None:
    state.approval_hook = hook
    state.approval_hook_config = ApprovalHookConfig(scope=scope) if hook else None
    state.table_approval_hooks = {t: True for t in tables}
    state.source_approval_hooks = {}
    return hook


# --- nothing kept answers without asking ----------------------------------------------------------


async def _cached_raw(p):
    return await p.mod._govern_and_route(_CACHED, "analyst", params=[7], serve_cached=True)


async def _cached_compiled(p):
    return await p.mod._govern_and_route_compiled(
        entry_statement(_PLAIN, [7]),
        "analyst",
        state=p.state,
        cache_hint=_OPT_IN,
        serve_cached=True,
        sdl_joins=True,
    )


_CACHED_PATHS = {"raw": _cached_raw, "compiled": _cached_compiled}


@pytest.fixture(params=list(_CACHED_PATHS))
def cached(pipe, request):  # noqa: F811
    """Runs one opted-in read whole, over a response cache that keeps answers."""

    async def run():
        plan = await _CACHED_PATHS[request.param](pipe)
        return plan, await pipe.mod._execute_plan(plan, pipe.state)

    return SimpleNamespace(run=run, state=pipe.state, denied=pipe.mod.ApprovalDenied)


@pytest.mark.asyncio
async def test_a_cached_repeat_is_asked_for_again(cached):
    from provisa.transpiler.router import Route

    hook = _install(cached.state, _Hook())
    await cached.run()
    plan, _rows = await cached.run()
    assert plan.route == Route.CACHE, "the repeat was not a cached answer: it proves nothing"
    assert len(hook.asked) == 2
    _install(cached.state, _Hook(approved=False))
    with pytest.raises(cached.denied):
        await cached.run()


@pytest.mark.asyncio
async def test_an_answer_kept_before_the_hook_was_set_is_asked_for(cached):
    _install(cached.state, None)
    await cached.run()
    await cached.run()
    _install(cached.state, _Hook(approved=False))
    with pytest.raises(cached.denied):
        await cached.run()


# --- the filter holds on every covered table ------------------------------------------------------


@pytest.fixture
def two(pipeline):  # noqa: F811
    """``sales.orders(id, region, note)`` and ``sales.payments(id, amount)``, both covered."""
    from provisa.cache.store import NoopCacheStore

    state = pipeline.state
    for name in ("region", "note"):
        state.tables[0]["columns"].append(
            {
                "column_name": name,
                "data_type": "varchar",
                "embedding": False,
                "native_type": None,
                "visible_to": ["analyst"],
            }
        )
    payments = copy.deepcopy(state.tables[0])
    payments.update(id=2, table_name="payments")
    payments["columns"] = [
        {
            "column_name": c,
            "data_type": "integer",
            "embedding": False,
            "native_type": None,
            "visible_to": ["analyst"],
        }
        for c in ("id", "amount")
    ]
    state.tables.append(payments)
    context = state.contexts["analyst"]
    context.tables["payments"] = dataclasses.replace(
        context.tables["orders"],
        table_id=2,
        field_name="payments",
        type_name="Payments",
        table_name="payments",
    )
    state.response_cache_store = NoopCacheStore()
    return pipeline


async def _raw(p, sql):
    return (await p.mod._govern_and_route(sql, "analyst")).sql


async def _compiled(p, sql):
    plan = await p.mod._govern_and_route_compiled(
        entry_statement(sql), "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=True
    )
    return plan.sql


_PATHS = {"raw": _raw, "compiled": _compiled}
_every_path = pytest.mark.parametrize("path", list(_PATHS))

_REFUSED = {
    "a covered table without the column": ("SELECT id FROM sales.payments", _EAST),
    "beside one with it, in a branch that reads nothing": (
        "SELECT id FROM sales.payments UNION ALL SELECT id FROM sales.orders WHERE false",
        _EAST,
    ),
    "beside one with it, in EXISTS": (
        "SELECT id FROM sales.payments WHERE EXISTS (SELECT 1 FROM sales.orders)",
        _EAST,
    ),
    "with it, beside one without": (
        "SELECT id FROM sales.orders WHERE EXISTS (SELECT 1 FROM sales.payments)",
        _EAST,
    ),
    "two conditions, each held by one table": (
        "SELECT id FROM sales.payments UNION ALL SELECT id FROM sales.orders",
        "region = 'east' AND amount > 5",
    ),
    "a name the statement gives a table": ("SELECT ord.id FROM sales.payments ord", "ord.id = 1"),
    "such a name beside the table meant": (
        "SELECT id FROM sales.orders UNION ALL SELECT id FROM sales.payments o",
        "o.id = 1",
    ),
    "a registered table the statement does not read": (
        "SELECT orders.id FROM sales.payments orders",
        "orders.id = 1",
    ),
    "the named table without the column": (
        "SELECT id FROM sales.payments",
        "payments.region = 'a'",
    ),
    "a subquery reading the row outside it by the table's name": (
        "SELECT id FROM sales.orders o",
        "EXISTS (SELECT 1 FROM sales.payments p WHERE p.id = orders.id)",
    ),
    "a subquery reading the row outside it by a bare name": (
        "SELECT x.id FROM (SELECT 'east' AS region) c, LATERAL (SELECT id FROM sales.orders) x",
        "EXISTS (SELECT 1 FROM sales.payments p WHERE region = 'east')",
    ),
}


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("case", list(_REFUSED))
async def test_a_filter_not_every_covered_table_can_hold_refuses(two, path, case):
    sql, predicate = _REFUSED[case]
    _install(two.state, _Hook(additional_filter=predicate), (1, 2))
    with pytest.raises(two.mod.ApprovalDenied):
        await _PATHS[path](two, sql)


_HELD = {
    "a table named by its registered name is the filter's": (
        "SELECT p.id FROM sales.payments p UNION ALL SELECT o.id FROM sales.orders o",
        "orders.region = 'east'",
        ['"o"."region" = \'east\''],
    ),
    "named with its domain": (
        "SELECT p.id FROM sales.payments p UNION ALL SELECT o.id FROM sales.orders o",
        "sales.orders.region = 'east'",
        ['"o"."region" = \'east\''],
    ),
    "one condition for each of two named tables": (
        "SELECT p.id FROM sales.payments p UNION ALL SELECT o.id FROM sales.orders o",
        "orders.region = 'east' AND payments.amount > 5",
        ['"o"."region" = \'east\'', '"p"."amount" > 5'],
    ),
    "a column both hold": (
        "SELECT p.id FROM sales.payments p UNION ALL SELECT o.id FROM sales.orders o",
        "id = 3",
        ['"o"."id" = 3', '"p"."id" = 3'],
    ),
    "a name another table goes by is not the table's": (
        "SELECT orders.id FROM sales.payments orders UNION ALL SELECT o.id FROM sales.orders o",
        "orders.region = 'east'",
        ['"o"."region" = \'east\''],
    ),
    "either of two": ("SELECT id FROM sales.orders", "region = 'east' OR id = 1", ["'east'"]),
    "a subquery of its own": (
        "SELECT id FROM sales.orders o",
        "id IN (SELECT id FROM sales.payments WHERE amount > 5)",
        ["> 5"],
    ),
    "a function": ("SELECT id FROM sales.orders", "starts_with(region, 'ea')", ["'ea'"]),
    "no row": ("SELECT id FROM sales.orders", "FALSE", ["FALSE"]),
}


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("case", list(_HELD))
async def test_a_filter_is_on_the_rows_of_the_tables_it_is_about(two, path, case):
    sql, predicate, held = _HELD[case]
    _install(two.state, _Hook(additional_filter=predicate), (1, 2))
    # Each table's conditions, by the name the statement reads the table by (REQ-039).
    governed = " ; ".join(
        condition.sql(dialect="postgres")
        for relation in relations(statement_tree(await _PATHS[path](two, sql)))
        for condition in read_through(relation.relation, under=relation.alias).predicates
    )
    for condition in held:
        assert condition in governed, governed


@pytest.mark.asyncio
@_every_path
async def test_a_table_the_hook_does_not_cover_need_not_hold_the_filter(two, path):
    _install(two.state, _Hook(additional_filter=_EAST), (1,))
    sql = "SELECT id FROM sales.orders UNION ALL SELECT id FROM sales.payments"
    assert (await _PATHS[path](two, sql)).count("'east'") == 1


_NOT_ONE_CONDITION = [
    "DROP TABLE x",
    "SELECT 1",
    "(SELECT true)",
    "region = 'east'; DROP TABLE x",
    "region = 'east' AS ok",
    "region = $1",
    "region = ?",
    "count(*) > 1",
    "5",
    "'east'",
    "*",
    "id IN (SELECT id FROM sales.payments) UNION SELECT 1",
    " ",
    "",
    {"a": 1},
    5,
    ["region = 'east'"],
]


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("predicate", _NOT_ONE_CONDITION, ids=repr)
async def test_a_filter_that_is_not_one_condition_is_a_denial(two, path, predicate):
    _install(two.state, _Hook(additional_filter=predicate))
    with pytest.raises(two.mod.ApprovalDenied, match="filter is not one condition"):
        await _PATHS[path](two, "SELECT id FROM sales.orders")


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("approved", ["false", "no", "true", 1, None, [True]], ids=repr)
async def test_only_a_true_approval_approves(two, path, approved):
    _install(two.state, _Hook(approved=approved))
    with pytest.raises(two.mod.ApprovalDenied, match="neither true nor false"):
        await _PATHS[path](two, "SELECT id FROM sales.orders")


# --- a view answered from stored rows -------------------------------------------------------------


@pytest.fixture
def viewed(two, monkeypatch):
    """``sales.v``, a view of ``sales.orders``, kept as ``kind`` says."""

    def of(kind: str):
        from provisa.mv.models import MVDefinition, MVStatus

        state = two.state
        view = copy.deepcopy(state.tables[0])
        view.update(id=3, table_name="v")
        view["columns"] = [view["columns"][0]]
        state.tables.append(view)
        context = state.contexts["analyst"]
        context.tables["v"] = dataclasses.replace(
            context.tables["orders"], table_id=3, field_name="v", type_name="V", table_name="v"
        )
        body = "SELECT id FROM sales.orders"
        mv = MVDefinition(
            id=view_build_id("sales", "v"),
            source_tables=["orders"],
            target_catalog="store",
            target_schema="store",
            target_table="mv_v",
            target_catalog_qualified=False,
            view_schema="sales",
            view_table="v",
            sql=body,
            semantic_sql=body,
            status=MVStatus.FRESH,
            last_refresh_at=time.time(),
            region="us" if kind == "bitemporal in its region" else None,
        )
        mv.built = mv.definition
        stored = mv.stored_table()
        state.mv_registry = SimpleNamespace(
            get=lambda i: mv if i == mv.id and kind != "plain" else None,
            get_fresh=lambda *_a, **_k: [],
            all=lambda: [],
        )
        home = stored if kind == "home copy" else None
        monkeypatch.setattr("provisa.mv.view_read._home_copy", lambda *_a: home)
        state.view_sql_map = {"sales.v": body}
        state.role_build_inputs = {"withdrawn_tables": []}
        if kind.startswith("bitemporal"):
            from provisa.mv.bitemporal import BitemporalSpec

            state.bitemporal_view_reads = {"sales.v": (stored, BitemporalSpec(key=("id",)))}
        state.view_context = context
        state.org_id = "root"
        return two

    return of


_VIEW_READS = [
    "SELECT id FROM sales.v",
    "SELECT id FROM sales.v UNION ALL SELECT id FROM sales.orders WHERE false",
    "SELECT v.id FROM sales.v v WHERE EXISTS (SELECT 1 FROM sales.orders)",
]


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("kind", ["bitemporal", "bitemporal in its region", "home copy"])
@pytest.mark.parametrize("sql", _VIEW_READS)
async def test_a_view_answered_from_its_own_rows_cannot_hold_the_filter(viewed, path, kind, sql):
    p = viewed(kind)
    hook = _install(p.state, _Hook(additional_filter=_EAST))
    with pytest.raises(p.mod.ApprovalDenied, match="stored rows"):
        await _PATHS[path](p, sql)
    assert hook.asked[0].tables == ["1", "3"]


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("kind", ["plain", "stored"])
@pytest.mark.parametrize("sql", _VIEW_READS)
async def test_a_view_read_through_its_definition_holds_it(viewed, path, kind, sql):
    p = viewed(kind)
    _install(p.state, _Hook(additional_filter=_EAST))
    reads = 1 + ("sales.orders" in sql)
    assert (await _PATHS[path](p, sql)).count("'east'") == reads


@pytest.fixture
def commanded(two, monkeypatch):
    """``sales.v``, a stored view over a code command given a table as an argument alone;
    ``sales.w``, a view over ``v``; ``sales.u``, a plain view of ``sales.orders``."""

    async def _serving(*_a):
        """No source here has a server of its own to wait for."""

    monkeypatch.setattr(two.mod, "_await_source_servers", _serving)

    def of(given: str):
        from provisa.mv.models import MVDefinition, MVStatus

        state = two.state
        context = state.contexts["analyst"]
        for table_id, name in ((3, "v"), (4, "w"), (5, "u")):
            view = copy.deepcopy(state.tables[0])
            view.update(id=table_id, table_name=name)
            view["columns"] = [view["columns"][0]]
            state.tables.append(view)
            context.tables[name] = dataclasses.replace(
                context.tables["orders"],
                table_id=table_id,
                field_name=name,
                type_name=name.upper(),
                table_name=name,
            )
        body = f"SELECT r.id FROM rank_orders('{given}') AS r"
        mv = MVDefinition(
            id=view_build_id("sales", "v"),
            source_tables=[],
            target_catalog="store",
            target_schema="store",
            target_table="mv_v",
            target_catalog_qualified=False,
            view_schema="sales",
            view_table="v",
            sql=body,
            semantic_sql=body,
            status=MVStatus.FRESH,
            last_refresh_at=time.time(),
        )
        mv.built = mv.definition
        state.mv_registry = SimpleNamespace(
            get=lambda i: mv if i == mv.id else None,
            get_fresh=lambda *_a, **_k: [],
            all=lambda: [],
        )
        state.tracked_functions = {
            "rank_orders": {
                "name": "rank_orders",
                "impl_kind": "code_command",
                "kind": "query",
                "arguments": [{"name": "orders", "arg_kind": "table_ref"}],
                "output_columns": [{"name": "id", "type": "integer"}],
            }
        }
        state.stored_view_reads = {"sales.v"}
        state.view_sql_map = {
            "sales.v": f"SELECT * FROM {mv.stored_table()}",
            "sales.w": "SELECT id FROM sales.v",
            "sales.u": "SELECT id FROM sales.orders",
        }
        state.role_build_inputs = {"withdrawn_tables": [], "rls_rules": [], "tables": state.tables}
        state.view_context = context
        state.org_id = "root"
        return two

    return of


_COMMANDED_READS = {
    "the view": ("SELECT id FROM sales.v", "sales.orders", ["1", "3"]),
    "a view over it": ("SELECT id FROM sales.w", "sales.orders", ["1", "3", "4"]),
    "the view, its command given a view": ("SELECT id FROM sales.v", "sales.u", ["1", "3", "5"]),
}


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("case", list(_COMMANDED_READS))
async def test_a_table_given_to_a_views_command_is_asked_for(commanded, path, case):
    sql, given, tables = _COMMANDED_READS[case]
    p = commanded(given)
    hook = _install(p.state, _Hook(approved=False))
    with pytest.raises(p.mod.ApprovalDenied, match="said so"):
        await _PATHS[path](p, sql)
    assert [asked.tables for asked in hook.asked] == [tables]


_BESIDE = ["", " UNION ALL SELECT id FROM sales.orders"]


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("beside", _BESIDE)
@pytest.mark.parametrize("case", list(_COMMANDED_READS))
async def test_a_filter_on_a_table_given_to_a_views_command_refuses(commanded, path, case, beside):
    """The filter is a row rule on the table, which no value in the stored rows answers."""
    sql, given, _tables = _COMMANDED_READS[case]
    p = commanded(given)
    _install(p.state, _Hook(additional_filter=_EAST))
    with pytest.raises(PermissionError, match="cannot filter view 'v'"):
        await _PATHS[path](p, sql + beside)


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("beside", _BESIDE)
@pytest.mark.parametrize("case", ["the view", "a view over it"])
async def test_a_filter_refuses_though_the_table_is_related_to_the_view(
    commanded, path, case, beside
):
    sql, given, _tables = _COMMANDED_READS[case]
    p = commanded(given)
    p.state.relationships = [
        {
            "source_table_id": 3,
            "source_column": "id",
            "target_table_id": 1,
            "target_column": "id",
        }
    ]
    _install(p.state, _Hook(additional_filter=_EAST))
    with pytest.raises(p.mod.ApprovalDenied, match="stored rows"):
        await _PATHS[path](p, sql + beside)


def _behind(definition: str, **state) -> set[int]:
    from provisa.mv.view_read import tables_behind

    gov = _gov()
    gov.table_map = {"sales.orders": 1, "sales.payments": 2, "sales.v": 3, "sales.o": 4}
    views = {"sales.v": definition, "sales.o": "SELECT id FROM sales.payments"}
    tree = statement_tree("SELECT id FROM sales.v")
    return tables_behind(tree, views, SimpleNamespace(**state), gov)


def test_a_name_a_view_gives_a_cte_is_no_view_behind_it():
    assert _behind("WITH o AS (SELECT id FROM sales.orders) SELECT id FROM o") == {1, 3}


def test_a_view_a_domain_owns_is_behind_a_view_as_a_table():
    assert _behind("SELECT id FROM sales.o") == {2, 3, 4}
    assert _behind("SELECT id FROM sales.o", owned_view_reads={"sales.o"}) == {3, 4}


# --- what the hook is told ------------------------------------------------------------------------


@pytest.mark.asyncio
@_every_path
async def test_the_hook_is_told_the_authenticated_user(two, path):
    hook = _install(two.state, _Hook())
    with audit_identity_scope("alice@x", "http"):
        await _PATHS[path](two, "SELECT id FROM sales.orders")
    (asked,) = hook.asked
    assert (asked.user, asked.roles) == ("alice@x", ["analyst"])


@pytest.mark.asyncio
@_every_path
async def test_no_role_stands_in_for_a_user(two, path):
    """The server's own work has no authenticated user: it asks by its own name."""
    from provisa.audit.context import SystemReader, reader_scope

    hook = _install(two.state, _Hook())
    with reader_scope(SystemReader.VIEW_REFRESH):
        await _PATHS[path](two, "SELECT id FROM sales.orders")
    assert (hook.asked[0].user, hook.asked[0].roles) == ("system:view-refresh", ["analyst"])


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize(
    "sql, columns",
    [
        ("SELECT id FROM sales.orders o WHERE o.region = 'x'", ["id", "region"]),
        ("SELECT id AS x FROM sales.orders ORDER BY note", ["id", "note"]),
        ("SELECT count(*) AS n FROM sales.orders GROUP BY region", ["region"]),
        (
            "SELECT o.id FROM sales.orders o WHERE EXISTS (SELECT 1 FROM sales.payments"
            " WHERE amount > 1)",
            ["amount", "id"],
        ),
    ],
)
async def test_the_hook_is_told_every_column_read(two, path, sql, columns):
    hook = _install(two.state, _Hook())
    await _PATHS[path](two, sql)
    assert sorted(hook.asked[0].columns) == columns


@pytest.mark.asyncio
async def test_the_compilers_own_output_names_do_not_stand_for_the_columns(two):
    """GraphQL, gRPC and REST hand on a compiled query whose columns are only its output."""
    from provisa.compiler.sql_gen import compiled_statement

    tree = statement_tree("SELECT id AS key FROM sales.orders o WHERE o.region = 'x'")
    compiled = compiled_statement(tree, params=[], root_field="", columns=[], sources=set())
    hook = _install(two.state, _Hook())
    await two.mod._govern_and_route_compiled(
        compiled.pipeline_statement(),
        "analyst",
        cache_hint=NO_CACHE_HINT,
        compiled=compiled,
        sdl_joins=True,
    )
    assert sorted(hook.asked[0].columns) == ["id", "region"]


@pytest.mark.parametrize(
    "sql, columns",
    [
        ("UPDATE sales.orders SET region = 'west' WHERE id = 1", ["id", "region"]),
        ("UPDATE sales.orders AS o SET region = 'west' WHERE o.id = 1", ["id", "region"]),
        ("INSERT INTO sales.orders (region) VALUES ('west') RETURNING id", ["id", "region"]),
        ("DELETE FROM sales.orders WHERE id = 1", ["id", "region"]),
    ],
)
def test_a_write_names_the_columns_it_reads_too(sql, columns):
    from provisa.compiler.approval_filter import columns_written

    assert sorted(columns_written(statement_tree(sql), _gov())) == columns


@pytest.mark.asyncio
@pytest.mark.parametrize("predicate", [None, _EAST])
async def test_a_build_is_told_as_one_and_no_filter_is_stored(two, predicate):
    hook = _install(two.state, _Hook(additional_filter=predicate))
    build = two.mod._govern_and_route("SELECT id FROM sales.orders", "analyst", building="view-v")
    if predicate is None:
        await build
    else:
        with pytest.raises(two.mod.ApprovalDenied, match="view-v"):
            await build
    assert hook.asked[0].operation == "build"


# --- writes ---------------------------------------------------------------------------------------


_WRITES_REFUSED = {
    "a row outside the filter": "INSERT INTO sales.orders (id, region) VALUES (1, 'west')",
    "a row that does not say": "INSERT INTO sales.orders (id) VALUES (1)",
    "rows read, not given": (
        "INSERT INTO sales.orders (id, region) SELECT id, region FROM sales.orders"
    ),
    "a row moved outside it": "UPDATE sales.orders SET region = 'west' WHERE id = 1",
    "every row": "TRUNCATE TABLE sales.orders",
}


def _narrowed_write(sql: str) -> str:
    from provisa.compiler.approval_filter import filter_rules, narrowed

    gov = _gov()
    return apply_governance(sql, narrowed(gov, filter_rules(_EAST, gov, covered={1}, read={1})))


@pytest.mark.parametrize("case", list(_WRITES_REFUSED))
def test_a_write_the_filter_does_not_admit_is_refused(case):
    with pytest.raises((PermissionError, ValueError)):
        _narrowed_write(_WRITES_REFUSED[case])


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE sales.orders SET id = 9 WHERE id = 1 OR true",
        "DELETE FROM sales.orders WHERE id = 1 OR TRUE RETURNING *",
        "WITH w AS (DELETE FROM sales.orders WHERE true RETURNING id) SELECT * FROM w",
    ],
)
def test_a_write_reaches_only_the_filters_rows(sql):
    assert "'east'" in _narrowed_write(sql)


# --- a command call -------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_command_is_asked_for_as_the_authenticated_user():
    from provisa.api.data.action_exec import _require_approval

    state = SimpleNamespace(approval_hook=_Hook())
    role = {"id": "analyst", "capabilities": [], "domain_access": ["*"]}
    with audit_identity_scope("alice@x", "http"):
        await _require_approval({"name": "ship"}, {"id": 1}, state, "analyst", role)
    (asked,) = state.approval_hook.asked
    assert (asked.user, asked.roles, asked.operation) == ("alice@x", ["analyst"], "command")


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [("true", None), (True, _EAST), (True, 5)], ids=repr)
async def test_a_command_is_refused_by_an_answer_that_cannot_hold(answer):
    from provisa.api.data.action_exec import _require_approval
    from provisa.api.errors import ApiError

    state = SimpleNamespace(approval_hook=_Hook(*answer))
    role = {"id": "analyst", "capabilities": [], "domain_access": ["*"]}
    with pytest.raises(ApiError) as refused:
        await _require_approval({"name": "ship"}, {}, state, "analyst", role)
    assert refused.value.code == "functions.approval_denied"


# --- a GraphQL mutation ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_graphql_mutation_the_hook_denies_says_so(monkeypatch):
    from provisa.api.data import mutations
    from provisa.api.errors import ApiError
    from provisa.pgwire import _pipeline

    async def _denied(*_args, **_named):
        raise _pipeline.ApprovalDenied("change freeze")

    monkeypatch.setattr(_pipeline, "_govern_and_route_compiled", _denied)
    with pytest.raises(ApiError) as refused:
        await mutations._planned_write(SimpleNamespace(pipeline_statement=lambda: None), "a", None)
    assert (refused.value.status_code, refused.value.code) == (403, "data.approval_denied")
    assert refused.value.params == {"reason": "change freeze"}
