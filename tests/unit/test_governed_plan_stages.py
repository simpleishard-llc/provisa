# Copyright (c) 2026 Kenneth Stott
# Canary: 6a2d8f35-9b1c-4e70-8d3a-1f5c7e0b4a92
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every surface reuses a repeated statement's governed plan through one mechanism (REQ-1877).

The raw-SQL stage (pgwire, Flight SQL, /data/sql, MCP) and the compiled stage (Cypher, gRPC, REST,
JSON:API, GraphQL over Flight, NL) keep their governed result in the same store under the same
rules as the GraphQL endpoint's plan: governed once until the schema generation or a governance
object changes, never shared across roles, persons or stages."""

# Requirements: REQ-1877

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from tests.sql_text import entry_statement
from provisa.api.role_surface import role_surface
from provisa.audit.context import audit_identity_scope
from provisa.pgwire import governed_plan
from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.compiler.directives import NO_CACHE_HINT
from provisa.pgwire.governed_plan import PlanSlot
from tests.unit.test_governed_sql_engine_internals import _state as gov_state
from tests.role_state import RoleState
from tests.bound_statements import handed

_SQL = "SELECT o.id FROM sales.orders o"


@pytest.fixture(autouse=True)
def _no_rebuild(monkeypatch):
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)


# -- the shared slot ------------------------------------------------------------------------------


def _slot(state, stage, role, *body) -> PlanSlot:
    """The slot of a request that takes the role's surface now."""
    return PlanSlot(state, stage, role, *body, held=(role_surface(state, role),))


def _slot_state() -> SimpleNamespace:
    return RoleState(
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
        compiled_query_cache=CompiledQueryCache(),
    )


def test_a_kept_plan_is_served_to_the_same_stage_role_and_inputs():
    state = _slot_state()
    _slot(state, "sql", "analyst", _SQL, {}).keep("plan")
    assert _slot(state, "sql", "analyst", _SQL, {}).cached() == "plan"


@pytest.mark.parametrize(
    "stage, role, body",
    [
        ("compiled", "analyst", (_SQL, {})),  # another stage, same text
        ("sql", "admin", (_SQL, {})),  # another role
        ("sql", "analyst", (_SQL + " ", {})),  # another statement
        ("sql", "analyst", (_SQL, {"tenant": "acme"})),  # other session variables
    ],
)
def test_a_plan_is_not_shared_across_stage_role_or_inputs(stage, role, body):
    state = _slot_state()
    _slot(state, "sql", "analyst", _SQL, {}).keep("plan")
    assert _slot(state, stage, role, *body).cached() is None


def test_a_plan_is_shared_across_persons_of_one_role():
    """Governance reads nothing from the acting person: what differs per person reaches the
    governed statement as the value of a session variable it names (PlanSlot.beside). Keying on the person only multiplied the entries
    (statements x roles x persons against a bound of 4,096)."""
    state = _slot_state()
    with audit_identity_scope("alice", "test"):
        _slot(state, "sql", "analyst", _SQL, {"tenant": "acme"}).keep("the role's plan")
    with audit_identity_scope("bob", "test"):
        assert _slot(state, "sql", "analyst", _SQL, {"tenant": "acme"}).cached() == (
            "the role's plan"
        )
        # a per-person value arrives as a session variable — and stays its own plan
        assert _slot(state, "sql", "analyst", _SQL, {"tenant": "globex"}).cached() is None


def test_a_kept_plan_has_no_time_expiry(monkeypatch):
    """A kept plan is invalidated by its generation and anchors, not by the clock: the org's store
    (``OrgRuntime.compiled_query_cache``) does not expire entries."""
    import time as _time

    from provisa.api.org_runtime import OrgRuntime
    from provisa.compiler import compiled_query_cache as cqc

    state = _slot_state()
    state.compiled_query_cache = OrgRuntime.__dataclass_fields__[
        "compiled_query_cache"
    ].default_factory()
    _slot(state, "sql", "analyst", _SQL).keep("plan")
    monkeypatch.setattr(
        cqc, "time", SimpleNamespace(monotonic=lambda: _time.monotonic() + 7 * 24 * 3600)
    )
    assert _slot(state, "sql", "analyst", _SQL).cached() == "plan"


def test_the_store_drops_the_least_recently_used_plan(monkeypatch):
    from provisa.compiler import compiled_query_cache as cqc

    monkeypatch.setattr(cqc, "_MAX_ENTRIES", 3)
    state = _slot_state()
    state.compiled_query_cache = cqc.CompiledQueryCache(expires=False)
    for name in ("a", "b", "c"):
        _slot(state, "sql", "analyst", name).keep(name)
    assert _slot(state, "sql", "analyst", "a").cached() == "a"  # "a" is now the most recent
    _slot(state, "sql", "analyst", "d").keep("d")
    assert len(state.compiled_query_cache) == 3
    assert _slot(state, "sql", "analyst", "b").cached() is None, "the oldest-used was kept"
    assert [_slot(state, "sql", "analyst", n).cached() for n in ("a", "c", "d")] == [
        "a",
        "c",
        "d",
    ]


@pytest.mark.parametrize(
    "change",
    [
        lambda state, monkeypatch: monkeypatch.setenv("PROVISA_DEFAULT_ROW_LIMIT", "7"),
        lambda state, monkeypatch: setattr(state, "security_high", True),
        lambda state, monkeypatch: setattr(state, "relationships", []),
        lambda state, monkeypatch: setattr(state, "metrics", {}),
        lambda state, monkeypatch: setattr(state, "source_types", {"pg": "postgresql"}),
        lambda state, monkeypatch: setattr(state, "federation_engine", object()),
    ],
    ids=[
        "default row limit",
        "security mode",
        "relationships",
        "metrics",
        "source types",
        "engine",
    ],
)
def test_a_governance_input_outside_the_statement_misses_at_once(change, monkeypatch):
    """Everything governance reads that is not the statement, the role or the session variables
    is an anchor: the two settings by value, the registry objects by identity. A changed setting
    used to reach kept plans only when their 60 s lifetime ran out."""
    monkeypatch.setenv("PROVISA_DEFAULT_ROW_LIMIT", "100")
    state = _slot_state()
    _slot(state, "sql", "analyst", _SQL).keep("plan")
    assert _slot(state, "sql", "analyst", _SQL).cached() == "plan"
    change(state, monkeypatch)
    assert _slot(state, "sql", "analyst", _SQL).cached() is None


def test_two_orgs_keep_separate_plans():
    """The store is the org's own: the same statement governed in two orgs is two plans."""
    org_a, org_b = _slot_state(), _slot_state()
    _slot(org_a, "sql", "analyst", _SQL).keep("a")
    assert _slot(org_b, "sql", "analyst", _SQL).cached() is None


def test_a_new_generation_or_a_replaced_governance_object_misses():
    state = _slot_state()
    _slot(state, "sql", "analyst", _SQL).keep("plan")
    state.schema_version += 1
    assert _slot(state, "sql", "analyst", _SQL).cached() is None
    state.schema_version -= 1
    assert _slot(state, "sql", "analyst", _SQL).cached() == "plan"
    for field, value in (
        ("contexts", {"analyst": object()}),
        ("rls_contexts", {"analyst": object()}),
        ("roles", {"analyst": {"id": "analyst"}}),
        ("masking_rules", {}),
        ("tables", []),
    ):
        original = getattr(state, field)
        setattr(state, field, value)
        assert _slot(state, "sql", "analyst", _SQL).cached() is None, field
        setattr(state, field, original)


def test_nothing_is_kept_during_or_across_a_rebuild(monkeypatch):
    state = _slot_state()
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: True)
    _slot(state, "sql", "analyst", _SQL).keep("plan")
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)
    assert _slot(state, "sql", "analyst", _SQL).cached() is None

    slot = _slot(state, "sql", "analyst", _SQL)
    state.schema_version += 1  # a rebuild ran while this request governed
    slot.keep("plan")
    assert len(state.compiled_query_cache) == 0


@pytest.mark.parametrize("seen_by", ["the view", "the lookup"])
def test_a_plan_s_session_form_is_not_kept_when_the_plan_is_not(monkeypatch, seen_by):
    """Looked up after the rebuild ended, the form is still of a plan built during it."""
    state = _slot_state()
    rebuilding = [seen_by == "the view"]
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: rebuilding[0])
    slot = _slot(state, "sql", "analyst", _SQL)
    rebuilding[0] = seen_by == "the lookup"
    assert slot.cached() is None
    rebuilding[0] = False
    beside = slot.beside([("region", "EU")])
    assert beside.cached() is None
    for of in (slot, beside):
        of.keep("plan")
        assert of.cached() is None


# -- the two pipeline stages ----------------------------------------------------------------------


async def _route(exec_sql, governed_sql, gov_ctx, ctx, state, **kwargs):
    from provisa.transpiler.router import Route, RouteDecision

    return (
        exec_sql,
        RouteDecision(route=Route.DIRECT, source_id="pg", dialect="postgres", reason="t"),
        False,
        {"pg"},
        (),
        {},
    )


@pytest.fixture
def pipeline(monkeypatch):
    """The one pipeline over a stand-in state, with the governance stages counted."""
    import provisa.api.app as app_mod
    from provisa.compiler import stage2
    from provisa.pgwire import _pipeline

    state = gov_state(["*"])
    state.source_dialects = {"pg": "postgres"}
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    monkeypatch.setattr("provisa.audit.pipeline.write_audit", AsyncMock(return_value=None))
    calls = {"context": 0, "govern": 0}
    # REQ-913: every governing path (the pipeline's tree stages, governed_tree, apply_governance)
    # governs through stage2.govern, so it is the one counted.
    real_build, real_govern = stage2.build_governance_context, stage2.govern

    def _build(*args, **kwargs):
        calls["context"] += 1
        return real_build(*args, **kwargs)

    def _govern(*args, **kwargs):
        calls["govern"] += 1
        return real_govern(*args, **kwargs)

    monkeypatch.setattr(stage2, "build_governance_context", _build)
    monkeypatch.setattr(stage2, "govern", _govern)
    with patch.object(_pipeline, "_optimize_and_route", new=AsyncMock(side_effect=_route)):
        yield SimpleNamespace(state=state, calls=calls, mod=_pipeline)


async def _compiled(p, sql=_SQL, role="analyst", params=None):
    return await p.mod._govern_and_route_compiled(
        entry_statement(sql, params), role, cache_hint=NO_CACHE_HINT, sdl_joins=True
    )


async def test_the_compiled_stage_governs_a_repeated_statement_once(pipeline):
    first = await _compiled(pipeline, params=[1])
    assert pipeline.calls == {"context": 1, "govern": 1}
    for value in (2, 3, 4):
        again = await _compiled(pipeline, params=[value])
        assert again.sql == first.sql
    assert pipeline.calls == {"context": 1, "govern": 1}, "a repeat was governed again"


@pytest.fixture
def tree_work(monkeypatch):
    """Counts each copy and each rendering of the trees named in ``trees``: the work a request
    does on a surface's kept statement."""
    import sqlglot.expressions as exp

    counted = SimpleNamespace(trees=[], copies=0, renders=0)
    # The class a statement's nodes take both from (sqlglot's Expression, under the Expr base).
    real_copy, real_sql = exp.Expression.copy, exp.Expression.sql

    def _copy(self, *args, **kwargs):
        if any(self is tree for tree in counted.trees):
            counted.copies += 1
        return real_copy(self, *args, **kwargs)

    def _sql(self, *args, **kwargs):
        if any(self is tree for tree in counted.trees):
            counted.renders += 1
        return real_sql(self, *args, **kwargs)

    monkeypatch.setattr(exp.Expression, "copy", _copy)
    monkeypatch.setattr(exp.Expression, "sql", _sql)
    return counted


def _built(sql: str, params: list):
    """A compiled query of ``sql`` as the compiler hands one on (``sql_gen.compiled_statement``):
    its tree and the rendering written when it was built."""
    import sqlglot

    from provisa.compiler.sql_gen import compiled_statement

    tree = sqlglot.parse_one(sql, read="postgres")
    return compiled_statement(tree, params=params, root_field="", columns=[], sources=set())


async def test_a_kept_plan_hit_neither_copies_nor_renders_the_compiled_statement(
    pipeline, tree_work
):
    """REQ-913, REQ-1877: the compiled query's tree is shared by every request it is kept for; a
    request whose governed plan is kept does no work on it -- no copy, no rendering. Only a miss
    copies it, once, for governance to rewrite; its key is the rendering written when the
    compiler built it."""
    compiled = _built(_SQL + " WHERE o.id = $1", [1])
    tree = compiled.statement_tree
    tree_work.trees.append(tree)

    async def _run(value):
        statement = compiled.entry_statement([value])
        assert statement.tree is tree and statement.text == compiled.sql
        return await pipeline.mod._govern_and_route_compiled(
            statement, "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=True
        )

    first = await _run(1)
    assert pipeline.calls["govern"] == 1
    assert (tree_work.copies, tree_work.renders) == (1, 0), "a miss: governance's one copy"
    for value in (2, 3, 4):
        again = await _run(value)
        assert again.sql == first.sql and again.exec_params == [value]
    assert pipeline.calls["govern"] == 1, "a repeat was governed again"
    assert (tree_work.copies, tree_work.renders) == (1, 0), "a kept-plan hit worked on the tree"
    # The compiled query's own tree is as it was: the next request it is kept for reads it.
    assert tree.sql(dialect="postgres") == compiled.sql


async def test_the_kept_plan_key_is_the_statement_s_rendering(pipeline):
    """The key a compiled statement's governed plan is kept by is its PostgreSQL rendering, as
    when the entry wrote it per request: the same statement is one plan whatever its values, and
    statements that render differently are never served each other's plan."""
    first = _built(_SQL + " WHERE o.id = $1", [1])
    same = _built(_SQL + " WHERE o.id = $1", [2])
    other = _built(_SQL + " WHERE o.id > $1", [1])
    assert first.pipeline_statement().text == first.statement_tree.sql(dialect="postgres")
    for compiled in (first, same):
        await pipeline.mod._govern_and_route_compiled(
            compiled.pipeline_statement(), "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=True
        )
    assert pipeline.calls["govern"] == 1
    plan = await pipeline.mod._govern_and_route_compiled(
        other.pipeline_statement(), "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=True
    )
    assert pipeline.calls["govern"] == 2, "a different statement was served a kept plan"
    assert ">" in plan.sql


async def test_the_compiled_stage_regoverns_after_a_schema_change(pipeline):
    await _compiled(pipeline)
    pipeline.state.schema_version += 1
    await _compiled(pipeline)
    assert pipeline.calls["context"] == 2
    pipeline.state.masking_rules = {}  # replaced object, same generation
    await _compiled(pipeline)
    assert pipeline.calls["context"] == 3


async def test_the_compiled_stage_keeps_a_plan_per_role(pipeline):
    state = pipeline.state
    state.contexts["auditor"] = state.contexts["analyst"]
    state.roles["auditor"] = {"id": "auditor", "capabilities": [], "domain_access": ["*"]}
    # The auditor reads what the analyst reads: granted the same columns (a column a role is not
    # granted is refused on the compiled stage as on the raw one).
    state.tables = [
        {
            **t,
            "columns": [{**c, "visible_to": [*c["visible_to"], "auditor"]} for c in t["columns"]],
        }
        for t in state.tables
    ]
    await _compiled(pipeline, role="analyst")
    await _compiled(pipeline, role="auditor")
    assert pipeline.calls["context"] == 2
    await _compiled(pipeline, role="auditor")
    assert pipeline.calls["context"] == 2


async def test_the_compiled_stage_keeps_a_plan_per_temporary_table_session(pipeline):
    """REQ-615, REQ-2176: a statement compiled in a session holding temporary tables (a Bolt
    connection's ephemeral graph) is kept for that session alone, as its tables stand -- the
    same words read another session's tables at another store address. A plan kept from a
    connection that has closed, its schema dropped, is never served to the next one."""
    from provisa.compiler import temp_tables
    from provisa.compiler.temp_tables import TempSession, TempTable

    def holding(session: TempSession) -> TempSession:
        session.tables["cypher__node_labels"] = TempTable(
            "cypher__node_labels", [("node_id", "text"), ("label", "text")]
        )
        return session

    first, second = holding(TempSession()), holding(TempSession())
    token = temp_tables.bind(first)
    try:
        await _compiled(pipeline)
        await _compiled(pipeline)
        assert pipeline.calls["govern"] == 1, "a repeat in one session was governed again"
        temp_tables.unbind(token)
        token = temp_tables.bind(second)
        await _compiled(pipeline)
        assert pipeline.calls["govern"] == 2, "another session was served the first's plan"
        second.tables["cypher__node_labels"] = TempTable(
            "cypher__node_labels", [("node_id", "text"), ("label", "text"), ("x", "bigint")]
        )  # its tables changed
        second.generation += 1
        await _compiled(pipeline)
        assert pipeline.calls["govern"] == 3, "a session's changed tables were served its old plan"
    finally:
        temp_tables.unbind(token)


async def test_the_compiled_stage_keeps_a_sessions_plan_across_writes_that_leave_its_tables_shaped(
    pipeline,
):
    """REQ-2176: a principal's graph session advances its generation on every write, and begins
    at a new one after each clear; a plan reads the session's tables by address and columns, so a
    write that leaves them as they were shaped -- rows added to a label it holds, a property set --
    and a session cleared and built again alike are served the plan already governed, not
    governed again on the read after every write."""
    from provisa.compiler import temp_tables
    from provisa.compiler.temp_tables import TempSession, TempTable

    session = TempSession(id="principal", kept=True)
    session.tables["cypher__node_labels"] = TempTable(
        "cypher__node_labels", [("node_id", "text"), ("label", "text")]
    )
    token = temp_tables.bind(session)
    try:
        await _compiled(pipeline)
        for _write in range(3):
            session.generation += 1
            await _compiled(pipeline)
        session.generation = 1_800_000_000_000_000  # cleared, begun again at the clock
        await _compiled(pipeline)
        assert pipeline.calls["govern"] == 1, "a write that kept the tables' shape regoverned"
    finally:
        temp_tables.unbind(token)


async def test_the_compiled_stage_applies_rls_per_session_value(pipeline):
    """A plan governed for one session value is never served to another."""
    from provisa.compiler.rls import RLSContext
    from provisa.core.request_context import current_session_vars

    orders_id = pipeline.state.tables[0]["id"]
    pipeline.state.rls_contexts["analyst"] = RLSContext(
        rules={orders_id: "region = current_setting('provisa.region')"}
    )
    token = current_session_vars.set({"region": "EU"})
    try:
        eu = await _compiled(pipeline)
        current_session_vars.set({"region": "US"})
        us = await _compiled(pipeline)
    finally:
        current_session_vars.reset(token)
    assert "'EU'" in eu.sql and "'US'" in us.sql and "'EU'" not in us.sql


async def test_the_raw_stage_governs_a_repeated_statement_once(pipeline):
    await pipeline.mod._govern_and_route(_SQL, "analyst")
    assert pipeline.calls == {"context": 1, "govern": 1}
    await pipeline.mod._govern_and_route(_SQL, "analyst")
    assert pipeline.calls == {"context": 1, "govern": 1}


async def test_the_raw_stage_governs_a_statement_with_placeholders_once_for_any_values(pipeline):
    """REQ-1877, REQ-1937: /data/sql sends a statement's values apart from its text. The
    statement with its placeholders is the kept unit; the values vary per request and are
    bound, so a repeat with other values is neither governed nor parsed again."""
    from provisa.compiler.params import require_parameters_fit, statement_placeholders

    sql = "SELECT o.id FROM sales.orders o WHERE o.id = $1"
    require_parameters_fit(sql, [1])
    first = await pipeline.mod._govern_and_route(sql, "analyst", params=[1])
    assert first.exec_params == [1] and "$1" in first.sql
    assert pipeline.calls == {"context": 1, "govern": 1}
    read_before = statement_placeholders.cache_info().misses
    for value in (2, 3, "o'brien"):
        require_parameters_fit(sql, [value])
        again = await pipeline.mod._govern_and_route(sql, "analyst", params=[value])
        assert again.sql == first.sql and again.exec_params == [value]
    assert pipeline.calls == {"context": 1, "govern": 1}
    assert statement_placeholders.cache_info().misses == read_before, (
        "its placeholders were read again"
    )


def _registered_types(pipeline) -> None:
    """The registry's per-table column types, as a schema build leaves them on the state."""
    ctx = pipeline.state.contexts["analyst"]
    pipeline.state.schema_build_cache = {
        "column_types": {
            meta.table_id: [
                SimpleNamespace(
                    column_name="id", data_type="integer", subtype=None, native_type=None
                )
            ]
            for meta in ctx.tables.values()
        }
    }


async def test_a_plan_carries_its_result_shape_derived_once_and_kept(pipeline, monkeypatch):
    """REQ-1961, REQ-1877: every surface that types its answer reads the statement's result
    columns off the plan. They are derived from registered metadata when first asked for and
    kept with the governed statement: asking again, on this plan or on a repeat of the
    statement, derives nothing."""
    from provisa.compiler import result_shape

    derived = {"n": 0}
    real = result_shape.derive_result_shape

    def _derive(*args, **kwargs):
        derived["n"] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(result_shape, "derive_result_shape", _derive)
    _registered_types(pipeline)
    sql = "SELECT o.id FROM sales.orders o"
    first = await pipeline.mod._govern_and_route(sql, "analyst")
    assert derived["n"] == 0, "a surface that does not ask pays nothing"
    shape = await first.result_shape()
    assert shape is not None and [name for name, _type in shape] == ["id"]
    assert await first.result_shape() == shape and derived["n"] == 1
    again = await pipeline.mod._govern_and_route(sql, "analyst")
    assert await again.result_shape() == shape and derived["n"] == 1
    # A caller already on a thread of its own reads the kept shape without crossing to the loop.
    assert again.result_shape.now() == shape and derived["n"] == 1


async def test_a_statement_whose_columns_cannot_be_typed_says_so_once(pipeline, monkeypatch):
    """The shape is None, never a guess, and why is kept beside it."""
    from provisa.compiler import result_shape

    derived = {"n": 0}

    def _derive(*args, **kwargs):
        derived["n"] += 1
        raise result_shape.UnderivableColumn("cannot describe column 'x'")

    monkeypatch.setattr(result_shape, "derive_result_shape", _derive)
    _registered_types(pipeline)
    plan = await pipeline.mod._govern_and_route("SELECT o.id FROM sales.orders o", "analyst")
    assert await plan.result_shape() is None
    assert await plan.result_shape() is None and derived["n"] == 1


async def test_a_plans_shape_types_each_column_on_its_own(pipeline):
    """REQ-1961: an expression whose type cannot be derived does not lose the typing of the
    registered column beside it, and why it could not be typed is kept with the statement."""
    from provisa.compiler.result_shape import RegisteredType, Underived

    _registered_types(pipeline)
    plan = await pipeline.mod._govern_and_route(
        "SELECT o.id, date_trunc('day', now()) AS d FROM sales.orders o", "analyst"
    )
    shape = await plan.result_shape()
    assert shape is not None and [name for name, _type in shape] == ["id", "d"]
    assert isinstance(shape[0][1], RegisteredType) and shape[0][1] == "integer"
    assert isinstance(shape[1][1], Underived)


async def test_a_plans_shape_is_the_description_pgwire_already_made(pipeline, monkeypatch):
    """A statement Describe has described whole is not derived again for a read."""
    from provisa.compiler import result_shape

    _registered_types(pipeline)
    sql = "SELECT o.id FROM sales.orders o"
    governed = await pipeline.mod.govern_statement(sql, "analyst")
    governed.memo["result_shape"] = [("id", "integer")]

    def _derive(*args, **kwargs):
        raise AssertionError("derived again")

    monkeypatch.setattr(result_shape, "derive_result_shape", _derive)
    plan = await pipeline.mod._govern_and_route(sql, "analyst")
    assert await plan.result_shape() == [("id", "integer")]


async def test_the_two_stages_never_share_a_plan_for_the_same_text(pipeline):
    await pipeline.mod._govern_and_route(_SQL, "analyst")
    await _compiled(pipeline)
    assert pipeline.calls["govern"] == 2


def test_a_cache_key_parses_a_statement_text_once(monkeypatch):
    """Building a plan-cache key must not cost a parse per lookup: the routing key parses its text
    once, and the validation key reads the tree the rules judge and parses nothing."""
    import sqlglot

    from provisa.compiler import compiled_query_cache as cqc
    from provisa.observability import stage_trace

    cqc.digest_held.cache_clear()
    real = stage_trace.redact_sql
    parses = {"n": 0}

    def _counting(sql):
        parses["n"] += 1
        return real(sql)

    sql = "SELECT o.id FROM sales.orders o WHERE o.id = 7"
    judged = sqlglot.parse_one(sql, read="postgres")
    read = sqlglot.Dialect.parse
    texts: list[str] = []

    def _reading(self, text, **options):
        texts.append(text)
        return read(self, text, **options)

    monkeypatch.setattr(stage_trace, "redact_sql", _counting)
    monkeypatch.setattr(sqlglot.Dialect, "parse", _reading)
    validated = cqc.compiled_query_cache_key(judged, frozenset(), "analyst", None, "boot", 1, False)
    assert texts == []
    first = cqc.routing_cache_key(sql, "analyst", "boot", 1, 0)
    for _ in range(25):
        assert cqc.routing_cache_key(sql, "analyst", "boot", 1, 0) == first
        assert (
            cqc.compiled_query_cache_key(judged, frozenset(), "analyst", None, "boot", 1, False)
            == validated
        )
    assert parses["n"] == 1
    assert texts == [sql]
    # The shape still collapses literal-only differences onto one entry.
    assert cqc.routing_cache_key(sql.replace("7", "8"), "analyst", "boot", 1, 0) == first
    # REQ-826: a route is decided under one set of replica-served tables; when that set changes
    # (a busy table promoted or demoted, a replica completed) the generation moves and the
    # route is decided again — with no schema build.
    assert cqc.routing_cache_key(sql, "analyst", "boot", 1, 1) != first


# -- the ENGINE route's statement-only work is kept with the plan ---------------------------------


async def _engine_route(exec_sql, governed_sql, gov_ctx, ctx, state, **kwargs):
    from provisa.transpiler.router import Route, RouteDecision

    return (
        exec_sql,
        RouteDecision(route=Route.ENGINE, source_id=None, dialect=None, reason="t"),
        False,
        {"pg"},
        (),
        {},
    )


class _Engine:
    """The federation engine as the pipeline's ENGINE branch reads it: a real DuckDB transpile."""

    dialect = "duckdb"
    engine = SimpleNamespace(name="duckdb", catalog_qualified=True)

    def transpile_physical(self, pg_sql: str, *, generated: bool = False) -> str:
        from provisa.transpiler.transpile import transpile_to_duckdb

        return transpile_to_duckdb(pg_sql, generated=False)

    def physical_tree(self, pg_sql: str, *, generated: bool = False):
        """The DuckDB physical tree (``EngineRuntime.physical_tree``, REQ-913)."""
        from provisa.transpiler.transpile import duckdb_lowered

        return duckdb_lowered(pg_sql, generated=generated)

    def render(self, tree) -> str:
        from provisa.transpiler.transpile import written

        return written(tree, "duckdb")


@pytest.fixture
def engine_pipeline(pipeline, monkeypatch):
    """``pipeline`` routed to the engine, with every sqlglot parse counted."""
    import sqlglot.parser

    import provisa.transpiler.transpile  # noqa: F401  # the engine's, read before the count starts
    from provisa.audit.pipeline import unlogged_reports
    from provisa.compiler import compiled_query_cache as cqc

    unlogged_reports()  # the worker's warm-up reads them before a statement does (REQ-2403)
    cqc.digest_held.cache_clear()  # no digest an earlier test's statement left
    pipeline.state.federation_engine = _Engine()
    pipeline.state.source_pools = handed(SimpleNamespace(source_ids=["pg"]))
    pipeline.state.source_catalogs = {"pg": "pg"}
    parses = {"n": 0}
    real_parse = sqlglot.parser.Parser.parse

    def _counting(self, *args, **kwargs):
        parses["n"] += 1
        return real_parse(self, *args, **kwargs)

    monkeypatch.setattr(sqlglot.parser.Parser, "parse", _counting)
    with (
        patch.object(pipeline.mod, "_optimize_and_route", new=AsyncMock(side_effect=_engine_route)),
        audit_identity_scope("u-1", "analyst"),
    ):
        yield SimpleNamespace(state=pipeline.state, mod=pipeline.mod, parses=parses)


_ENGINE_SQL = "SELECT o.id FROM sales.orders o WHERE o.id = $1"


async def test_a_repeated_engine_statement_on_the_compiled_stage_parses_once(engine_pipeline):
    """REQ-1877: lowering, the unknown-catalog check, the literal-predicate carry, the engine
    transpile and the span attributes are functions of the governed text — kept with the plan."""
    p = engine_pipeline
    entry_statement(_ENGINE_SQL)  # the surface's statement, read before the count starts
    p.parses["n"] = 0
    first = await p.mod._govern_and_route_compiled(
        entry_statement(_ENGINE_SQL, [1]), "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=True
    )
    # REQ-913: the compiled stage takes the surface's tree; it parses no text of it.
    assert first.physical_sql and p.parses["n"] == 0, "the compiled stage parsed its statement"
    for value in (2, 3, 4):
        again = await p.mod._govern_and_route_compiled(
            entry_statement(_ENGINE_SQL, [value]),
            "analyst",
            cache_hint=NO_CACHE_HINT,
            sdl_joins=True,
        )
        assert again.physical_sql == first.physical_sql
        assert again.exec_sql == first.exec_sql
        assert again.span_attrs == first.span_attrs and again.span_attrs is not first.span_attrs
        assert again.exec_params == [value]
        assert again.stamp != first.stamp
    assert p.parses["n"] == 0, "a repeated ENGINE-route statement was parsed again"


async def test_the_workers_warm_up_reads_the_audit_reports_so_the_first_statement_does_not(
    monkeypatch,
):
    """REQ-2403: which ops reports read the query audit log is read from the reports' SQL, once per
    worker, before it reports ready: no client's first audited statement parses them."""
    import logging

    import sqlglot.parser

    from provisa.api import app_startup, region_ops_views
    from provisa.api.admin import schema as admin_schema_mod
    from provisa.api.app import state
    from provisa.audit.pipeline import begin_audit
    from provisa.compiler.stage2 import GovernanceContext

    async def _execute(_query, context_value):
        return SimpleNamespace(errors=None)

    monkeypatch.setattr(
        state, "federation_engine", SimpleNamespace(is_connected=lambda: False), raising=False
    )
    monkeypatch.setattr(state, "is_warm", False, raising=False)
    monkeypatch.setattr(admin_schema_mod.admin_schema, "execute", _execute)
    monkeypatch.setattr(app_startup.gc, "freeze", lambda: None)
    for held in vars(region_ops_views).values():  # as a worker that has served nothing
        if hasattr(held, "cache_clear"):
            held.cache_clear()
    parses: list[str] = []
    real_parse = sqlglot.parser.Parser.parse

    def _counting(self, raw_tokens, sql=None, *args, **kwargs):
        parses.append(sql or "")
        return real_parse(self, raw_tokens, sql, *args, **kwargs)

    gov = GovernanceContext()
    gov.table_map = {"sales.orders": 1, "orders": 1}
    statement = entry_statement(_SQL)
    monkeypatch.setattr(sqlglot.parser.Parser, "parse", _counting)
    await app_startup._warmup_readiness(logging.getLogger("test"))
    assert state.is_warm
    views = [sql for sql in parses if "CREATE OR REPLACE VIEW" in sql]
    assert views and len(views) == len(set(views)), "the warm-up reads each report's SQL once"
    parses.clear()
    with audit_identity_scope("u-1", "analyst"):
        assert begin_audit(_SQL, "analyst", statement.tree, gov, 1) is not None
    assert parses == [], "a client's first audited statement parsed the ops reports"


_UNAPPROVED_JOIN = "SELECT a.id FROM sales.orders a JOIN sales.orders b ON a.id = b.id"


async def test_the_relationship_guard_holds_on_a_compiled_statement_whose_joins_are_not_the_sdls(
    pipeline,
):
    """(d): a compiled statement meets the raw stage's V-rules, the relationship guard included —
    skipped only where the GraphQL SDL defined the joins (``sdl_joins``)."""
    with pytest.raises(PermissionError, match="V002"):
        await pipeline.mod._govern_and_route_compiled(
            entry_statement(_UNAPPROVED_JOIN), "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=False
        )
    plan = await pipeline.mod._govern_and_route_compiled(
        entry_statement(_UNAPPROVED_JOIN), "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=True
    )
    assert plan.sql


async def test_ignore_relationships_lifts_the_guard_except_in_high_security_mode(pipeline):
    """The raw stage's rule (REQ-693): the capability bypasses the guard; high-security mode
    does not let it."""
    from provisa.security.rights import Capability

    pipeline.state.roles["analyst"]["capabilities"] = [Capability.IGNORE_RELATIONSHIPS.value]
    plan = await pipeline.mod._govern_and_route_compiled(
        entry_statement(_UNAPPROVED_JOIN), "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=False
    )
    assert plan.sql
    pipeline.state.security_high = True
    pipeline.state.schema_version += 1  # a new generation: the kept plan is not served
    with pytest.raises(PermissionError, match="V002"):
        await pipeline.mod._govern_and_route_compiled(
            entry_statement(_UNAPPROVED_JOIN), "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=False
        )


async def test_a_filter_the_approval_hook_adds_reaches_a_statement_already_kept(pipeline):
    """REQ-203: the hook runs per call, after the kept governance; what the plan keeps (its
    lowering and DIRECT form) was derived from the unfiltered text, so a filter the hook adds is
    derived afresh and reaches the statement that runs."""
    from provisa.auth.approval_hook import ApprovalHookConfig, ApprovalResponse

    pipeline.state.tables[0]["columns"].append(
        {"column_name": "region", "data_type": "varchar", "visible_to": []}
    )
    unfiltered = await _compiled(pipeline, params=[1])
    assert "us-east" not in unfiltered.sql

    class _Hook:
        async def evaluate(self, request):
            return ApprovalResponse(approved=True, additional_filter="orders.region = 'us-east'")

    pipeline.state.approval_hook = _Hook()
    pipeline.state.approval_hook_config = ApprovalHookConfig(scope="all")
    pipeline.state.table_approval_hooks = {}
    pipeline.state.source_approval_hooks = {}
    with audit_identity_scope("alice", "test"):
        filtered = await _compiled(pipeline, params=[1])
    assert "us-east" in filtered.sql
    pipeline.state.approval_hook = None
    again = await _compiled(pipeline, params=[1])
    assert again.sql == unfiltered.sql


async def test_a_repeated_direct_statement_on_the_compiled_stage_parses_once(pipeline, monkeypatch):
    """REQ-1877: a DIRECT read's source SQL (semantic → physical naming, the dialect transpile)
    is a function of the governed text and its destination — kept with the plan, so a repeated
    GraphQL read is not parsed or regenerated again."""
    import sqlglot.parser

    parses = {"n": 0}
    real_parse = sqlglot.parser.Parser.parse

    def _counting(self, *args, **kwargs):
        parses["n"] += 1
        return real_parse(self, *args, **kwargs)

    entry_statement(_SQL)  # the surface's statement, read before the count starts
    monkeypatch.setattr(sqlglot.parser.Parser, "parse", _counting)
    first = await _compiled(pipeline, params=[1])
    # REQ-913: the compiled stage takes the surface's tree; it parses no text of it.
    assert first.sql and parses["n"] == 0, "the compiled stage parsed its statement"
    for value in (2, 3, 4):
        again = await _compiled(pipeline, params=[value])
        assert again.sql == first.sql and again.exec_params == [value]
    assert parses["n"] == 0, "a repeated DIRECT-route statement was parsed again"


async def test_a_repeated_engine_statement_on_the_raw_stage_parses_once(engine_pipeline):
    p = engine_pipeline
    first = await p.mod._govern_and_route("SELECT o.id FROM sales.orders o", "analyst")
    assert first.physical_sql and p.parses["n"] > 0
    p.parses["n"] = 0
    for _ in range(3):
        again = await p.mod._govern_and_route("SELECT o.id FROM sales.orders o", "analyst")
        assert again.physical_sql == first.physical_sql
        assert again.span_attrs == first.span_attrs
    assert p.parses["n"] == 0, "a repeated ENGINE-route statement was parsed again"


async def test_the_kept_engine_form_follows_the_optimized_text_and_the_engine(engine_pipeline):
    """The kept engine-physical form answers only for the exact text it was derived from and the
    engine it was transpiled for: an optimization that rewrites the statement (a hot-table inline
    changes with the data) or a swapped engine derives it again."""
    p = engine_pipeline
    first = await p.mod._govern_and_route_compiled(
        entry_statement(_ENGINE_SQL, [1]), "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=True
    )

    async def _rewritten(exec_sql, governed_sql, gov_ctx, ctx, state, role_id, **kwargs):
        out = await _engine_route(exec_sql, governed_sql, gov_ctx, ctx, state, **kwargs)
        import sqlglot

        # The optimize stage hands on a tree; the rewrite is stated as text here and read back.
        rewritten = exec_sql.sql(dialect="postgres").replace("$1", "$1 AND 1 = 1")
        return (sqlglot.parse_one(rewritten, read="postgres"), out[1], True, *out[3:])

    with patch.object(p.mod, "_optimize_and_route_cached", new=AsyncMock(side_effect=_rewritten)):
        rewritten = await p.mod._govern_and_route_compiled(
            entry_statement(_ENGINE_SQL, [1]), "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=True
        )
    assert "1 = 1" in rewritten.physical_sql and "1 = 1" not in first.physical_sql

    class _Other(_Engine):
        def render(self, tree) -> str:
            return "/* other engine */ " + super().render(tree)

    p.state.federation_engine = _Other()
    swapped = await p.mod._govern_and_route_compiled(
        entry_statement(_ENGINE_SQL, [1]), "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=True
    )
    assert swapped.physical_sql.startswith("/* other engine */")


def test_kept_pk_bounds_read_the_tree_and_follow_the_bound_values(monkeypatch):
    """REQ-1865: the bounds are resolved per execution from that execution's values; the
    row_materialize table set they are resolved against is kept. REQ-913: they are read from the
    governed tree, which is never parsed again."""
    import sqlglot
    import sqlglot.parser

    from provisa.pgwire import _pipeline

    table = SimpleNamespace(
        id=1,
        source_id="neo",
        schema_name="graph",
        table_name="customer_node",
        alias=None,
        row_materialize=True,
        columns=[
            SimpleNamespace(
                name="customer_id",
                data_type="integer",
                is_primary_key=True,
                native_filter_type=None,
            )
        ],
    )
    lookups = {"n": 0}

    def _row_tables(state):
        lookups["n"] += 1
        return {"customer_node": table}

    monkeypatch.setattr(_pipeline, "_row_materialize_tables_in_memory", _row_tables)
    sql = 'SELECT c."customer_id" FROM "graph"."customer_node" c WHERE c."customer_id" = $1'
    tree = sqlglot.parse_one(sql, read="postgres")
    parses = {"n": 0}
    real_parse = sqlglot.parser.Parser.parse

    def _counting(self, *args, **kwargs):
        parses["n"] += 1
        return real_parse(self, *args, **kwargs)

    monkeypatch.setattr(sqlglot.parser.Parser, "parse", _counting)
    state = SimpleNamespace(tables=[{"id": 1}], federation_engine=object())
    memo: dict = {}
    seen = [_pipeline._kept_pk_bounds(memo, tree, state, [value]) for value in (7, 8, 9)]
    assert parses["n"] == 0 and lookups["n"] == 1
    assert len({repr(b) for b in seen}) == 3, "the bounds did not follow the bound values"
    assert all(b for b in seen)

    state.tables = [{"id": 1}]  # a rebuild republished the registry
    _pipeline._kept_pk_bounds(memo, tree, state, [7])
    assert lookups["n"] == 2


async def test_a_statement_governed_for_one_person_is_the_same_plan_for_another(pipeline):
    """The whole stage, not only the slot: bob is served the statement governed for alice — same
    governed SQL, governed once — and a per-person RLS value (a session variable) is not shared."""
    from provisa.compiler.rls import RLSContext
    from provisa.core.request_context import current_session_vars

    orders_id = pipeline.state.tables[0]["id"]
    pipeline.state.rls_contexts["analyst"] = RLSContext(
        rules={orders_id: "region = current_setting('provisa.region')"}
    )
    token = current_session_vars.set({"region": "EU"})
    try:
        with audit_identity_scope("alice", "test"):
            alice = await _compiled(pipeline)
        with audit_identity_scope("bob", "test"):
            bob = await _compiled(pipeline)
        assert pipeline.calls == {"context": 1, "govern": 1}, "bob's request was governed again"
        assert bob.sql == alice.sql and "'EU'" in bob.sql
        assert bob.audit is not alice.audit and bob.stamp != alice.stamp
        current_session_vars.set({"region": "US"})
        with audit_identity_scope("carol", "test"):
            carol = await _compiled(pipeline)
        assert "'US'" in carol.sql and "'EU'" not in carol.sql
        # REQ-2403: the role's filter is decided once; a caller's value is only written into it.
        assert pipeline.calls == {"context": 1, "govern": 1}
    finally:
        current_session_vars.reset(token)


async def test_a_plan_governed_for_a_wider_acting_role_set_is_not_served_to_a_narrower_one(
    pipeline,
):
    """REQ-1620: a set of held roles acts as its meta-role, whose domain access is the union. A
    statement admitted for (analyst + sales_reader) is that role's plan; analyst alone is governed
    again — and refused."""
    state = pipeline.state
    state.roles["analyst"]["domain_access"] = ["hr"]  # not the statement's domain (sales)
    meta = "meta:analyst+sales_reader"
    state.roles[meta] = {**state.roles["analyst"], "id": meta, "domain_access": ["*"]}
    state.contexts[meta] = state.contexts["analyst"]
    # A child of both: every grant to a member reaches it (security/inheritance.py).
    from provisa.security.inheritance import expand_column_grants

    expand_column_grants(state.tables, {meta: [meta, "analyst", "sales_reader"]})
    if "analyst" in state.rls_contexts:
        state.rls_contexts[meta] = state.rls_contexts["analyst"]
    wide = await pipeline.mod._govern_and_route(_SQL, meta)
    assert wide.sql
    with pytest.raises(PermissionError):
        await pipeline.mod._govern_and_route(_SQL, "analyst")
    before = dict(pipeline.calls)
    await pipeline.mod._govern_and_route(_SQL, meta)  # the same set: the same plan
    assert pipeline.calls == before


async def test_two_users_of_one_role_differing_in_one_attribute_never_share_a_cached_answer(
    pipeline,
):
    """REQ-866, REQ-1922: the response cache's key covers the user attributes a role's rules read
    — the raw stage resolves them into the governed statement the key is taken from — so two
    users of one role who differ only in such an attribute never share an entry."""
    from provisa.compiler.rls import RLSContext
    from provisa.core.request_context import current_session_vars

    orders_id = pipeline.state.tables[0]["id"]
    pipeline.state.rls_contexts["analyst"] = RLSContext(
        rules={orders_id: "team = current_setting('provisa.team')"}
    )
    sql = f"-- @provisa cache=true\n{_SQL}"
    keys = []
    token = current_session_vars.set({"team": "red"})
    try:
        for team in ("red", "blue", "red"):
            current_session_vars.set({"team": team})
            plan = await pipeline.mod._govern_and_route(sql, "analyst")
            keys.append(pipeline.mod._response_cache_key(plan, wire_formats=None))
    finally:
        current_session_vars.reset(token)
    red, blue, red_again = keys
    assert red is not None and blue is not None
    assert red != blue and red == red_again


# -- a role removed while its statement is being planned ------------------------------------------


async def _raw(p, role="analyst"):
    return await p.mod.govern_statement(_SQL, role)


@pytest.mark.parametrize("stage", [_raw, _compiled], ids=["sql", "compiled"])
@pytest.mark.parametrize("kept", [False, True], ids=["first request", "kept plan"])
async def test_a_role_removed_before_its_view_is_taken_is_refused(
    pipeline, monkeypatch, stage, kept
):
    """Another thread removes the role after the stage found it and before the stage reads its
    surface: the request is the refusal a role with no surface gets, recorded as a denial
    (REQ-1386), never the lookup's KeyError."""
    from provisa.api.role_surface import install_surface
    from provisa.audit import pipeline as audit

    with audit_identity_scope("alice", "test"):
        if kept:
            await stage(pipeline)
        audit.write_audit.reset_mock()  # pyright: ignore[reportFunctionMemberAccess]

        def _removed() -> bool:
            # ModelView asks whether a rebuild runs just before it reads the role's surface.
            install_surface(pipeline.state, "analyst", None)
            return False

        assert "analyst" in pipeline.state.surfaces
        monkeypatch.setattr(governed_plan, "_rebuild_in_progress", _removed)
        with pytest.raises(PermissionError, match="No schema for role 'analyst'"):
            await stage(pipeline)
        refused = audit.write_audit.await_args_list  # pyright: ignore[reportFunctionMemberAccess]
    assert [(call.args[0].role_id, call.args[1]) for call in refused] == [("analyst", 403)]


@pytest.mark.parametrize("stage", [_raw, _compiled], ids=["sql", "compiled"])
async def test_a_lookup_that_fails_for_another_reason_is_not_a_refusal(
    pipeline, monkeypatch, stage
):
    def _broken(*_args):
        raise KeyError("another key")

    monkeypatch.setattr(governed_plan, "_anchors", _broken)
    with pytest.raises(KeyError, match="another key"):
        await stage(pipeline)


@pytest.mark.parametrize("gone", ["record", "surface"])
@pytest.mark.parametrize("make", ["view", "slot", "graph model"])
async def test_every_reading_of_the_model_refuses_a_role_that_is_gone(gone, make, monkeypatch):
    """A removal drops the role's record before its surface: without either, it is refused, and
    the refusal is recorded under the request's own text."""
    from provisa.api.rest.cypher_plan import GraphModel
    from provisa.api.role_surface import install_surface
    from provisa.audit import pipeline as audit
    from provisa.pgwire.governed_plan import ModelView

    written = AsyncMock(return_value=None)
    monkeypatch.setattr(audit, "write_audit", written)
    state = _slot_state()
    state.model_stamp = 1
    if gone == "record":
        del state.roles["analyst"]
    else:
        install_surface(state, "analyst", None)
    read = {
        "view": lambda: ModelView(state, "analyst", _SQL),
        "slot": lambda: PlanSlot(state, "sql", "analyst", _SQL, held=(object(),), statement=_SQL),
        "graph model": lambda: GraphModel(state, "analyst", object(), _SQL),
    }[make]
    with (
        audit_identity_scope("alice", "test"),
        pytest.raises(PermissionError, match="No schema for role 'analyst'"),
    ):
        read()
    ((pending, status, _state),) = [call.args for call in written.await_args_list]
    assert (pending.role_id, status) == ("analyst", 403)
    assert pending.query_text == _SQL


async def test_a_write_by_a_role_removed_as_it_ran_still_finishes():
    """The after-write step reads the written table off the context the write was governed on."""
    from provisa.api.role_surface import install_surface
    from provisa.pgwire import _pipeline
    from tests.write_governance import run_after_write

    real = _pipeline._after_write

    async def _role_gone(plan, state, *args, **kwargs):
        install_surface(state, "writer", None)
        del state.roles["writer"]
        return await real(plan, state, *args, **kwargs)

    with patch.object(_pipeline, "_after_write", _role_gone):
        calls = await asyncio.to_thread(run_after_write, 7, "orders", "pg")
    assert calls["invalidated"] == calls["hot"] == [7] and calls["stale"] == ["orders"]
