# Copyright (c) 2026 Kenneth Stott
# Canary: ecf334f5-d32e-4c6a-891e-faf7b0c581a6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The compiled registry of kept plans, as every lookup uses it (REQ-2404).

A kept plan answers only what it was built under: each thing that must end one is moved here in
turn. Requests that miss on one statement at the same time build its plan once, after a start and
after a model change; a build that fails or is cancelled is never kept and one of those waiting
builds next; each waiter keeps its own deadline; and every request is given a stamp of its own."""

# Requirements: REQ-2404, REQ-1877, REQ-1176, REQ-1905, REQ-2149

from __future__ import annotations

import asyncio
import contextvars
import datetime
import gc
import threading
import time
import weakref
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from provisa.api.role_surface import RoleSurface, role_surface
from provisa._encoders import plans
from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.compiler.directives import NO_CACHE_HINT, QueryDirectives
from provisa.compiler.sql_types import ColumnRef, CompiledQuery
from provisa.core import request_deadline
from provisa.pgwire import governed_plan, statement_shape
from provisa.pgwire.governed_plan import DecisionSlot, ModelView, PlanSlot, planned, planned_now
from tests.role_state import RoleState
from tests.sql_text import entry_statement
from tests.unit.test_governed_sql_engine_internals import _state as gov_state

_SQL = "SELECT o.id FROM sales.orders o"
_MANY = 50


@pytest.fixture(autouse=True)
def rebuilding(monkeypatch):
    """Whether a schema rebuild is in progress, for a test to set."""
    now = SimpleNamespace(value=False)
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: now.value)
    return now


def _state(**over) -> RoleState:
    parts = dict(
        contexts={"analyst": object(), "admin": object()},
        rls_contexts={"analyst": object()},
        roles={"analyst": {"id": "analyst"}, "admin": {"id": "admin"}},
        masking_rules={},
        tables=[],
        relationships=[],
        metrics={},
        source_types={},
        federation_engine=None,
        security_high=False,
        schema_boot_id="boot",
        schema_version=3,
        compiled_query_cache=CompiledQueryCache(expires=False),
    )
    return RoleState(**{**parts, **over})


def _slot(state, *body, stage="sql", role="analyst", anchors=()) -> PlanSlot:
    held = (role_surface(state, role),)
    return PlanSlot(state, stage, role, *(body or (_SQL,)), held=held, extra_anchors=anchors)


# -- what ends a kept plan ------------------------------------------------------------------------


def _moved(name, value):
    return lambda state, monkeypatch: setattr(state, name, value)


@pytest.mark.parametrize(
    "move",
    [
        pytest.param(_moved("schema_version", 4), id="model version"),
        pytest.param(_moved("schema_boot_id", "another"), id="restart"),
        pytest.param(_moved("contexts", {"analyst": object()}), id="the role's context"),
        pytest.param(_moved("rls_contexts", {"analyst": object()}), id="row filters"),
        pytest.param(_moved("roles", {"analyst": {"id": "analyst"}}), id="the role's rights"),
        pytest.param(_moved("masking_rules", {}), id="masks"),
        pytest.param(_moved("tables", []), id="tables"),
        pytest.param(_moved("relationships", []), id="relationships"),
        pytest.param(_moved("metrics", {}), id="metrics"),
        pytest.param(_moved("source_types", {"pg": "postgresql"}), id="sources"),
        pytest.param(_moved("federation_engine", object()), id="engine"),
        pytest.param(_moved("security_high", True), id="security mode"),
        pytest.param(
            lambda state, monkeypatch: monkeypatch.setenv("PROVISA_DEFAULT_ROW_LIMIT", "7"),
            id="default row limit",
        ),
    ],
)
def test_a_kept_plan_ends_with_what_it_was_built_under(move, monkeypatch):
    monkeypatch.setenv("PROVISA_DEFAULT_ROW_LIMIT", "100")
    state = _state()
    _slot(state).keep("plan")
    assert _slot(state).cached() == "plan"
    move(state, monkeypatch)
    assert _slot(state).cached() is None


def test_a_kept_plan_is_found_by_its_own_statement_role_and_stage_alone():
    state = _state()
    schema = object()
    _slot(state, _SQL, {"id": 1}, anchors=(schema,)).keep("plan")
    assert _slot(state, _SQL, {"id": 1}, anchors=(schema,)).cached() == "plan"
    for other in (
        _slot(state, _SQL + " ", {"id": 1}, anchors=(schema,)),
        _slot(state, _SQL, {"id": 2}, anchors=(schema,)),
        _slot(state, _SQL, {"id": "1"}, anchors=(schema,)),
        _slot(state, _SQL, {"id": 1}, anchors=(schema,), role="admin"),
        _slot(state, _SQL, {"id": 1}, anchors=(schema,), stage="compiled"),
        _slot(state, _SQL, {"id": 1}, anchors=(object(),)),
        _slot(state, _SQL, {"id": 1}),
    ):
        assert other.cached() is None


def test_a_plan_is_never_served_to_a_reader_of_another_entitlement_mask(monkeypatch):
    """REQ-2219: the same role and statement, and a caller whose rights differ."""
    from provisa.entitlements import runtime

    mask = SimpleNamespace(value="a")
    monkeypatch.setattr(runtime, "current_mask_hash", lambda state, role_id: mask.value)
    state = _state()
    _slot(state).keep("plan of a")
    mask.value = "b"
    assert _slot(state).cached() is None
    mask.value = ""
    assert _slot(state).cached() is None
    mask.value = "a"
    assert _slot(state).cached() == "plan of a"


def test_a_plan_never_crosses_an_org_or_environment():
    """Each org's runtime, in each of its environments, holds a registry of its own."""
    from provisa.api.org_runtime import OrgRuntime

    made = OrgRuntime.__dataclass_fields__["compiled_query_cache"].default_factory
    prod = _state(compiled_query_cache=made())
    branch = _state(**{**vars(prod), "compiled_query_cache": made()})
    _slot(prod).keep("plan")
    assert _slot(branch).cached() is None


def test_nothing_is_kept_while_the_model_is_rebuilt(rebuilding):
    state = _state()
    slot = _slot(state)
    rebuilding.value = True
    assert slot.cached() is None
    rebuilding.value = False
    slot.keep("read while it moved")
    assert _slot(state).cached() is None


def test_a_request_of_the_model_before_does_not_drop_the_plan_of_the_model_after():
    state = _state()
    before = _slot(state)
    state.schema_version += 1
    _slot(state).keep("after")
    assert before.cached() is None
    assert _slot(state).cached() == "after"


def test_a_decision_ends_with_what_it_was_made_under():
    memo: dict = {}
    key = plans.Key("decision", "", "route")
    engine = object()
    DecisionSlot(memo, key, (engine,), ("boot", 1, None)).keep("direct")
    assert DecisionSlot(memo, key, (engine,), ("boot", 1, None)).cached() == "direct"
    assert DecisionSlot(memo, key, (object(),), ("boot", 1, None)).cached() is None
    assert DecisionSlot(memo, key, (engine,), ("boot", 2, None)).cached() is None
    assert DecisionSlot(memo, plans.Key("decision", "", "x"), (engine,)).cached() is None
    # Another form of the statement decides for itself.
    other = governed_plan.undecided({**memo, "fact": 1})
    assert other == {"fact": 1}


def test_values_of_two_types_are_two_keys():
    day = datetime.date(2026, 12, 12)
    values = [1, True, 1.0, "1", None, [1], [[1]], {"a": 1}, {"a": "1"}, 2**70, day, str(day), b"1"]
    keys = {plans.Key("sql", "r", _SQL, value) for value in values}
    assert len(keys) == len(values)
    assert plans.Key("sql", "r", "ab") != plans.Key("sql", "r", "a", "b")
    assert plans.Key("sql", "r", {"a": 1, "b": 2}) == plans.Key("sql", "r", {"b": 2, "a": 1})
    assert plans.Key("sql", "r", frozenset("ab")) == plans.Key("sql", "r", frozenset("ba"))
    with pytest.raises(ValueError, match="not a stage"):
        plans.Key("nowhere", "r", _SQL)


# -- built once -----------------------------------------------------------------------------------


class _Requests:
    """Requests that begin together, each on a thread and an event loop of its own."""

    def __init__(self, count: int = _MANY) -> None:
        self._count = count
        self._start = threading.Barrier(count)

    def run(self, request) -> list:
        answers: list = [None] * self._count

        def one(i: int) -> None:
            async def asked():
                self._start.wait(30)
                return await request(i)

            try:
                answers[i] = asyncio.run(asked())
            except Exception as exc:  # the request's answer, compared by the test
                answers[i] = exc

        # Each thread is given the request's org, as a server's connection threads are.
        threads = [
            threading.Thread(target=contextvars.copy_context().run, args=(one, i))
            for i in range(self._count)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        assert not any(thread.is_alive() for thread in threads)
        return answers


@pytest.fixture
def pipeline(monkeypatch):
    """The one pipeline over a stand-in state, its judging, governing, lowering and routing counted
    and each slow enough that requests which begin together are all there before it ends."""
    import provisa.api.app as app_mod
    from provisa.compiler import stage2
    from provisa.pgwire import _pipeline
    from provisa.transpiler.router import Route, RouteDecision

    state = gov_state(["*"])
    state.source_dialects = {"pg": "postgres"}
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    monkeypatch.setattr("provisa.audit.pipeline.write_audit", AsyncMock(return_value=None))
    calls = {"govern": 0, "judge": 0, "lower": 0, "context": 0}
    real_govern, real_build = stage2.govern, stage2.build_governance_context
    real_lower = _pipeline._off_loop

    def govern(*args, **kwargs):
        calls["govern"] += 1
        time.sleep(0.1)
        return real_govern(*args, **kwargs)

    def build(*args, **kwargs):
        calls["context"] += 1
        return real_build(*args, **kwargs)

    async def off_loop(fn, *args, **kwargs):
        name = getattr(fn, "__name__", "")
        if name == "validate_sql":  # the rules, checked off the loop as the statement is governed
            calls["judge"] += 1
        elif name not in ("govern", "governed_tree"):
            calls["lower"] += 1
        return await real_lower(fn, *args, **kwargs)

    async def route(exec_sql, governed_sql, gov_ctx, ctx, state, **kwargs):
        decision = RouteDecision(route=Route.DIRECT, source_id="pg", dialect="postgres", reason="t")
        return exec_sql, decision, False, {"pg"}, (), {}

    monkeypatch.setattr(stage2, "govern", govern)
    monkeypatch.setattr(stage2, "build_governance_context", build)
    monkeypatch.setattr(_pipeline, "_off_loop", off_loop)
    with patch.object(_pipeline, "_optimize_and_route", new=AsyncMock(side_effect=route)):
        yield SimpleNamespace(state=state, calls=calls, mod=_pipeline)


async def _compiled(p):
    return await p.mod._govern_and_route_compiled(
        entry_statement(_SQL, None), "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=True
    )


async def _sql(p):
    return await p.mod._govern_and_route(_SQL, "analyst")


def _once(p, request) -> None:
    before = dict(p.calls)
    plans_given = _Requests().run(lambda _i: request(p))
    assert not [answer for answer in plans_given if isinstance(answer, BaseException)]
    assert p.calls["govern"] - before["govern"] == 1
    assert p.calls["context"] - before["context"] == 1
    assert p.calls["judge"] - before["judge"] == 1
    assert p.calls["lower"] - before["lower"] == 1
    assert len({plan.sql for plan in plans_given}) == 1
    # REQ-1176: no two requests share a stamp, and each request's is valid.
    stamps = {plan.stamp for plan in plans_given}
    assert len(stamps) == _MANY and all(p.mod.stamp_is_valid(stamp) for stamp in stamps)


@pytest.mark.parametrize("request_of", [_compiled, _sql], ids=["compiled", "sql"])
def test_simultaneous_first_requests_compile_once(pipeline, request_of):
    _once(pipeline, request_of)  # after a start
    pipeline.state.schema_version += 1
    _once(pipeline, request_of)  # after a model change


@pytest.mark.parametrize("request_of", [_compiled, _sql], ids=["compiled", "sql"])
async def test_simultaneous_first_requests_of_one_event_loop_compile_once(pipeline, request_of):
    await asyncio.gather(*(request_of(pipeline) for _ in range(_MANY)))
    assert pipeline.calls["govern"] == 1


def _never_compiled(text, variables):
    raise AssertionError("a query with no value in it needs no proof")


def test_simultaneous_first_graphql_requests_parse_and_compile_once():
    from provisa.api.data.graphql_plan import PlanRequest

    state, schema = _state(), object()
    calls = {"parse": 0, "compile": 0}

    def parse(schema, query, ctx):
        calls["parse"] += 1
        time.sleep(0.05)
        return object()

    def build() -> list[CompiledQuery]:
        calls["compile"] += 1
        time.sleep(0.05)
        return [
            CompiledQuery(
                sql="SELECT 1",
                params=[1],
                root_field="orders",
                columns=[ColumnRef(alias=None, column="id", field_name="id", nested_in=None)],
                sources={"pg"},
            )
        ]

    async def request(_i):
        asked = PlanRequest(
            state,
            role_id="analyst",
            surface=role_surface(state, "analyst"),
            schema=schema,
            query="{ orders { id } }",
            variables=None,
            eligible=True,
            compile_text=_never_compiled,
            exact_decimals=False,
        )
        assert asked.cached() is None
        document = asked.document(schema, "{ orders { id } }", None, parse)
        return document, asked.compiled(QueryDirectives(), build)

    for _ in range(2):
        calls.update(parse=0, compile=0)
        answers = _Requests().run(request)
        assert calls == {"parse": 1, "compile": 1}
        assert len({id(document) for document, _fields in answers}) == 1
        # Each request's fields are its own to change.
        assert len({id(fields[0]) for _document, fields in answers}) == _MANY
        state.schema_version += 1


def test_a_failed_build_is_not_kept_and_one_of_those_waiting_builds_next():
    state = _state()
    built: list[int] = []

    async def request(i):
        async def build():
            built.append(i)
            await asyncio.sleep(0.05)
            if len(built) == 1:
                raise RuntimeError("the first build fails")
            return "plan", True

        return await planned(_slot(state), build)

    answers = _Requests(10).run(request)
    assert len(built) == 2
    assert sorted(map(str, answers)) == ["plan"] * 9 + ["the first build fails"]


@pytest.mark.parametrize("how", ["cancelled", "refused"])
async def test_a_build_that_ends_early_wakes_those_waiting(how):
    state = _state()
    building = asyncio.Event()

    async def never():
        building.set()
        if how == "refused":
            await asyncio.sleep(0.01)
            raise PermissionError("not for this caller")
        await asyncio.Event().wait()

    async def build():
        return "plan", True

    first = asyncio.create_task(planned(_slot(state), never))
    await building.wait()
    waiting = [asyncio.create_task(planned(_slot(state), build)) for _ in range(3)]
    await asyncio.sleep(0)
    if how == "cancelled":
        first.cancel()
    with pytest.raises((asyncio.CancelledError, PermissionError)):
        await first
    assert await asyncio.gather(*waiting) == ["plan"] * 3


def test_each_waiter_keeps_its_own_deadline():
    state = _state()
    building, let = threading.Event(), threading.Event()
    given: list = []

    def slow():
        async def build():
            building.set()
            let.wait(30)
            return "plan", True

        given.append(asyncio.run(planned(_slot(state), build)))

    async def unasked():
        raise AssertionError("another request is building it")

    def unasked_now():
        raise AssertionError("another request is building it")

    async def waiting():
        return await planned(_slot(state), unasked)

    first = threading.Thread(target=slow)
    first.start()
    assert building.wait(30)
    try:
        for wait in (
            lambda: asyncio.run(waiting()),
            lambda: planned_now(_slot(state), unasked_now),
        ):
            began = time.monotonic()
            deadline = request_deadline.Deadline(0.2, transport="pgwire", setting="limits.x")
            try:
                with pytest.raises(TimeoutError, match="exceeded its 0.2s request timeout"):
                    with request_deadline.bound(deadline):
                        wait()
            finally:
                deadline.stop()  # bound() leaves it live: its owner ends it
            assert time.monotonic() - began < 5
    finally:
        let.set()
        first.join(30)
    # The request that was building it was not cut short by theirs.
    assert given == ["plan"] and _slot(state).cached() == "plan"


async def test_a_plan_whose_model_has_since_changed_is_not_handed_to_a_later_request():
    state = _state()
    building, let = asyncio.Event(), asyncio.Event()

    async def old():
        building.set()
        await let.wait()
        return "old", True

    async def new():
        return "new", True

    first = asyncio.create_task(planned(_slot(state), old))
    await building.wait()
    waiting = asyncio.create_task(planned(_slot(state), new))  # asked of the model before
    await asyncio.sleep(0)
    state.schema_version += 1
    # A later request waits for no build of the model before, and is given none.
    assert await planned(_slot(state), new) == "new"
    let.set()
    assert await first == "old" and await waiting == "old"
    assert _slot(state).cached() == "new"


async def test_a_statement_that_is_not_kept_is_built_by_each_request():
    """A write: its checks run per call, so no request is given another's, and once that is known
    no request waits for another's."""
    state = _state()
    together = asyncio.Barrier(3)

    async def first():
        await asyncio.sleep(0)
        return "its own", False

    assert await planned(_slot(state), first) == "its own"
    assert _slot(state).cached() is None and len(state.compiled_query_cache) == 0

    async def beside():
        await together.wait()  # passed only when all three build at once
        return object(), False

    async with asyncio.timeout(10):
        built = await asyncio.gather(*(planned(_slot(state), beside) for _ in range(3)))
    assert len(set(map(id, built))) == 3


# -- a runtime served no more ---------------------------------------------------------------------


def test_a_retired_runtime_is_freed_with_the_plans_kept_on_it(monkeypatch):
    """REQ-2149: a plan holds its surface, whose model holds the runtime, which holds the plans:
    the collector does not see into the compiled registry, so every closed demo sandbox that had
    answered one statement stayed whole in memory (Docker Image run 49225080847)."""
    from provisa.api.org_runtime import OrgRegistry, OrgRuntime

    registry = OrgRegistry()
    runtime = OrgRuntime(org_id="sbx1")
    registry.set("sbx1", runtime)
    under = plans.Under((runtime,), ("boot", 1))
    runtime.compiled_query_cache.plans.keep(plans.Key("sql", "analyst", _SQL), under, [runtime])
    gone = weakref.ref(runtime)
    del runtime, under
    registry.invalidate("sbx1")
    gc.collect()
    assert gone() is None


async def test_a_plan_built_while_its_runtime_is_retired_answers_and_is_not_kept():
    state = _state()
    store = state.compiled_query_cache

    async def _retired_meanwhile():
        store.close()
        return "plan", True

    assert await governed_plan.planned(_slot(state), _retired_meanwhile) == "plan"
    assert len(store) == 0
    _slot(state).keep("plan")
    assert len(store) == 0


def test_a_plan_kept_as_its_runtime_is_retired_is_dropped(monkeypatch):
    """The store is closed after the request asked whether to keep its plan."""
    state = _state()
    slot = _slot(state)

    def _closes_next() -> bool:
        state.compiled_query_cache.close()
        return True

    monkeypatch.setattr(slot, "may_keep", _closes_next)
    slot.keep("plan")
    assert len(state.compiled_query_cache) == 0


# -- a model rebuilt in place ---------------------------------------------------------------------


def _served():
    """An org runtime, and the state a request bound to it reads, as ``AppState`` routes to it."""
    from provisa.api.org_runtime import OrgRuntime

    runtime = OrgRuntime(org_id="acme")
    runtime.roles = {"analyst": {"id": "analyst"}}

    class Routed(SimpleNamespace):
        def _active_runtime(self):
            return runtime

        def model_id(self, of):
            return f"boot.{of.model.serial}"

    return runtime, Routed(schema_version=3, security_high=False, federation_engine=None)


def _of(state, model, *body) -> PlanSlot:
    """The slot of a request served through a surface of ``model``, the view it took of it."""
    surface = RoleSurface(context=object(), model=model)
    view = ModelView(state, "analyst", surface=surface)
    return PlanSlot(state, "sql", "analyst", *(body or (_SQL,)), held=(surface,), view=view)


def _rebuilt(runtime) -> None:
    with runtime.building():
        runtime.tables = []
        runtime.publish_model()


def test_a_model_replaced_by_a_rebuild_is_freed_with_the_plans_made_from_it():
    """REQ-2149: a server whose callers send statements it has not seen before kept the whole model
    of each of its last saves, until 4,096 newer plans had pushed the old ones out."""
    runtime, state = _served()
    old = weakref.ref(runtime.served_model)
    slot = _of(state, runtime.served_model)
    slot.keep([runtime.served_model])
    assert slot.cached() is not None
    del slot
    _rebuilt(runtime)
    gc.collect()
    assert old() is None
    assert len(runtime.compiled_query_cache) == 0


def test_a_statement_a_rebuild_overtakes_keeps_nothing_in_the_new_models_store():
    """It began on the old model and ends on it: its plan answers it, and no later request could
    be answered by it."""
    runtime, state = _served()
    old = runtime.served_model
    with runtime.reading(old):
        _rebuilt_elsewhere(runtime)
        late = _of(state, old)
        assert planned_now(late, lambda: ("old plan", True)) == "old plan"
        late.keep("old plan")
    assert len(runtime.compiled_query_cache) == 0


def test_a_statement_a_rebuild_overtakes_still_finds_the_plan_it_looked_up():
    runtime, state = _served()
    old = runtime.served_model
    with runtime.reading(old):
        slot = _of(state, old)
        slot.keep("old plan")
        _rebuilt_elsewhere(runtime)
        assert slot.cached() == "old plan"


def test_what_a_statement_of_the_old_model_keeps_late_takes_nothing_from_the_new_models_plans():
    """Its slot was taken before the rebuild, and its plan is built after."""
    runtime, state = _served()
    with runtime.reading(runtime.served_model):
        late = _of(state, runtime.served_model)
        _rebuilt_elsewhere(runtime)
        contextvars.Context().run(_new_plan, runtime, state)
        late.keep("old plan")
    assert len(runtime.compiled_query_cache) == 1
    old = weakref.ref(late)
    del late
    assert old() is None
    assert len(runtime.compiled_query_cache) == 1


def _new_plan(runtime, state) -> None:
    _of(state, runtime.served_model, "SELECT 2").keep("new plan")


def _rebuilt_elsewhere(runtime) -> None:
    """The rebuild is another request's work."""
    contextvars.Context().run(_rebuilt, runtime)


def test_the_new_models_plans_stay_while_it_is_in_force():
    runtime, state = _served()
    _rebuilt(runtime)
    slot = _of(state, runtime.served_model)
    slot.keep("new plan")
    with runtime.building():
        pass  # a build that ends without its model in force
    assert slot.cached() == "new plan"
    assert len(runtime.compiled_query_cache) == 1


class _Tables(list):
    """A table list a weak reference can watch."""


def test_what_was_worked_out_from_a_replaced_models_tables_goes_with_them():
    """REQ-2149: the caches kept by a list's identity (``identity_caches``) held each replaced
    model's whole table list, about 39,000 objects a rebuild at 300 tables, until as many later
    models had passed through as each cache has room for."""
    from provisa.audit import query_log

    runtime, _ = _served()
    runtime.served_model.tables = _Tables(
        [{"id": 1, "source_id": "s", "schema_name": "public", "table_name": "orders"}]
    )
    replaced = weakref.ref(runtime.served_model.tables)
    assert query_log.qualified_table_names([1], runtime.served_model.tables) == ["s.public.orders"]
    _rebuilt(runtime)
    gc.collect()
    assert replaced() is None


def test_a_list_the_new_model_shares_keeps_what_was_worked_out_from_it():
    from provisa.audit import query_log

    runtime, _ = _served()
    shared = [{"id": 1, "source_id": "s", "schema_name": "public", "table_name": "orders"}]
    runtime.served_model.tables = shared
    query_log.qualified_table_names([1], shared)
    with runtime.building():
        runtime.tables = shared
        runtime.publish_model()
    assert query_log._named[id(shared)][0] is shared


def test_a_replaced_models_tables_read_after_the_rebuild_are_not_kept():
    """REQ-2149: a statement of the replaced model whose audit row is named after the rebuild
    (run 50053477696: two such lists held in ``query_log._named``) is answered, and its list
    goes with the statement, not when the cache fills."""
    from provisa.audit import query_log

    runtime, _ = _served()
    late = _Tables([{"id": 1, "source_id": "s", "schema_name": "public", "table_name": "orders"}])
    runtime.served_model.tables = late
    replaced = weakref.ref(late)
    _rebuilt(runtime)
    assert query_log.qualified_table_names([1], late) == ["s.public.orders"]
    del late
    gc.collect()
    assert replaced() is None


async def test_a_statements_first_plan_kept_by_its_shape_lets_a_rebuilt_model_go():
    """REQ-2149: the first plan of a statement's shape was kept with its own slot, in the registry
    that slot names; the collector does not see into that registry, so each rebuild left the whole
    old model behind (test_rebuilt_model_memory: one more old model a save, then the timeout)."""
    runtime, state = _served()
    old = weakref.ref(runtime.served_model)
    await _first_of_a_shape(state, runtime.served_model)
    _rebuilt(runtime)
    gc.collect()
    assert old() is None


async def _first_of_a_shape(state, model) -> None:
    """A statement planned by its shape for the first time, on the SQL path, under ``model``."""
    from provisa.pgwire import _pipeline

    view = ModelView(state, "analyst", surface=RoleSurface(context=object(), model=model))

    async def governed(text, _parsed):
        return view.slot("sql", text), SimpleNamespace(comment_params=()), True

    sql = "SELECT o.id FROM sales.orders o WHERE o.id = 7"
    await _pipeline._by_statement_shape(sql, None, view, [], governed, shaped=True)
    shape = view.slot("sql", [], "shape", statement_shape.split(sql, "sql").key())
    assert isinstance(shape.cached(), statement_shape._Seen)
