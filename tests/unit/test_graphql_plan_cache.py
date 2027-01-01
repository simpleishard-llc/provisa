# Copyright (c) 2026 Kenneth Stott
# Canary: 4c1e8a52-7b3d-4f96-a0c5-2d9e6b1f8a34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A repeated GraphQL query reuses its compiled plan (REQ-1877, amended 2026-09-30).

Parsing, validation and compilation run once per (schema generation, role, query, variables) and are reused until the schema generation moves. The kept fields go to
the one compiled pipeline on every request, which keeps its own governed form and runs the
per-call stages (the approval hook, fresh materialized views, Kafka windows, the response
cache)."""

# Requirements: REQ-1877, REQ-2403

from __future__ import annotations

import copy
import dataclasses
import sys
from types import SimpleNamespace

import pytest
from graphql import GraphQLField, GraphQLList, GraphQLObjectType, GraphQLSchema, GraphQLString

from provisa.api.role_surface import role_surface
from provisa.api.data.graphql_plan import GraphQLPlan, PlanRequest
from provisa.pgwire import governed_plan
from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.compiler.directives import QueryDirectives
from provisa.compiler.sql_types import ColumnRef, CompiledQuery
from tests.role_state import RoleState
from tests.unit.role_removed import outcomes
from tests.unit.json_encoder.rows import field_answer


def _cq(
    sql: str = 'SELECT "order_id" FROM "sales"."orders"', sources=("sales-pg",), params=(1,)
) -> CompiledQuery:
    # The one column the statement selects, as a compile declares each (orderId over order_id).
    columns = [ColumnRef(alias=None, column="order_id", field_name="orderId", nested_in=None)]
    return CompiledQuery(
        sql=sql, params=list(params), root_field="orders", columns=columns, sources=set(sources)
    )


_ROLE = {"id": "analyst"}
# The role's schema: its one table and no command field, so the person is served it whole
# (api.person_schema.served_schema, REQ-2478).
_SCHEMA = GraphQLSchema(
    query=GraphQLObjectType("Query", {"orders": GraphQLField(GraphQLList(GraphQLString))})
)
_CTX = SimpleNamespace(exact_decimals=False)
_RLS = object()
_DIRECTIVES = QueryDirectives()


def _state(**over) -> SimpleNamespace:
    base = dict(
        compiled_query_cache=CompiledQueryCache(),
        schema_boot_id="boot",
        schema_version=7,
        approval_hook=None,
        kafka_table_configs={},
        source_types={"sales-pg": "postgresql", "events-kafka": "kafka"},
        contexts={"analyst": _CTX},
        rls_contexts={"analyst": _RLS},
        roles={"analyst": _ROLE},
        masking_rules={},
        tables=[],
        model_stamp=1,
    )
    base.update(over)
    return RoleState(**base)


def _compile_text(_text: str, variables: dict):
    """The compiler, stood in for: a statement binding the request's variables."""
    return _DIRECTIVES, [_cq(params=variables.values() or (1,))]


def _request(state, **over) -> PlanRequest:
    kwargs = dict(
        role_id="analyst",
        surface=role_surface(state, "analyst"),
        schema=_SCHEMA,
        query="{ orders { orderId } }",
        variables=None,
        eligible=True,
        compile_text=_compile_text,
        exact_decimals=False,
    )
    kwargs.update(over)
    return PlanRequest(state, **kwargs)


@pytest.fixture(autouse=True)
def _no_rebuild(monkeypatch):
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)


@pytest.mark.parametrize(
    "change",
    [
        {"query": "{ b }"},
        {"variables": {"x": False}},
        {"variables": {"x": 2}},
        {"variables": {"y": True}},
    ],
)
def test_the_plan_is_partitioned_on_the_requests_own_inputs(change):
    """What is not a value bound in the plan is its key (REQ-1877): the text, a Boolean."""
    state = _state()
    base = dict(query="{ a }", variables={"x": True})
    _request(state, **base).compiled(_DIRECTIVES, lambda: [_cq()])
    assert _request(state, **base).cached() is not None
    assert _request(state, **{**base, **change}).cached() is None, change


def test_variable_key_order_does_not_split_the_plan():
    state = _state()
    _request(state, variables={"a": 1, "b": 2}).compiled(_DIRECTIVES, lambda: [_cq(params=[1, 2])])
    assert _request(state, variables={"b": 2, "a": 1}).cached() is not None


def test_a_kept_plan_binds_each_requests_own_variables():
    """REQ-1877: the query is compiled for its shape, and every request binds its own values."""
    state = _state()
    _request(state, variables={"a": 1, "b": "x"}).compiled(
        _DIRECTIVES, lambda: [_cq(params=[1, "x"])]
    )
    for a, b in ((2, "y"), (3, "z"), (1, "x")):
        plan = _request(state, variables={"a": a, "b": b}).cached()
        assert plan is not None and plan.prepared_copies()[0].params == [a, b]


def test_a_recorded_plan_is_served_to_the_next_identical_request():
    state = _state()
    first = _request(state)
    assert first.cached() is None
    first.compiled(_DIRECTIVES, lambda: [_cq()])

    plan = _request(state).cached()
    assert isinstance(plan, GraphQLPlan)
    assert plan.directives is _DIRECTIVES
    assert [c.sql for c in plan.prepared_copies()] == ['SELECT "order_id" FROM "sales"."orders"']


def test_each_hit_gets_its_own_copies():
    state = _state()
    req = _request(state)
    original = [_cq()]
    req.compiled(_DIRECTIVES, lambda: original)
    original[0].sql = "MUTATED AFTER RECORD"
    original[0].params.append(99)

    plan = _request(state).cached()
    assert plan is not None
    one = plan.prepared_copies()
    one[0].sql = "MUTATED BY A REQUEST"
    one[0].params.append(42)
    one[0].sources.add("other")
    two = plan.prepared_copies()
    assert two[0].sql == 'SELECT "order_id" FROM "sales"."orders"'
    assert two[0].params == [1]
    assert two[0].sources == {"sales-pg"}


def test_a_new_schema_generation_misses():
    state = _state()
    _request(state).compiled(_DIRECTIVES, lambda: [_cq()])
    state.schema_version += 1
    assert _request(state).cached() is None


@pytest.mark.parametrize("anchor", ["roles", "contexts", "rls_contexts", "schema"])
def test_a_replaced_governance_object_misses_even_under_the_same_generation(anchor):
    """The rebuild swaps the per-role objects before it bumps schema_version; a plan built from
    the old objects must not be served against the new ones."""
    state = _state()
    _request(state).compiled(_DIRECTIVES, lambda: [_cq()])
    if anchor == "schema":
        assert _request(state, schema=object()).cached() is None
        return
    setattr(state, anchor, {"analyst": {"id": "analyst"} if anchor == "roles" else object()})
    assert _request(state).cached() is None


def test_nothing_is_recorded_while_a_rebuild_is_in_progress(monkeypatch):
    state = _state()
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: True)
    _request(state).compiled(_DIRECTIVES, lambda: [_cq()])
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)
    assert _request(state).cached() is None


def test_nothing_is_recorded_when_the_generation_moved_during_the_compile():
    state = _state()
    req = _request(state)
    state.schema_version += 1  # a rebuild started and finished while this request compiled
    req.compiled(_DIRECTIVES, lambda: [_cq()])
    assert _request(state).cached() is None
    assert len(state.compiled_query_cache) == 0


def test_a_plan_is_kept_under_an_approval_hook():
    """The kept fields are compiled, not governed: the hook is asked by the pipeline per call."""
    state = _state(approval_hook=object())
    _request(state).compiled(_DIRECTIVES, lambda: [_cq()])
    assert _request(state).cached() is not None


def test_a_kafka_query_is_kept_unwindowed():
    """The Kafka window is the pipeline's prepare step, per call: the kept field has none."""
    state = _state(kafka_table_configs={"events": object()})
    _request(state).compiled(_DIRECTIVES, lambda: [_cq(sources=("events-kafka",))])
    plan = _request(state).cached()
    assert plan is not None
    assert plan.prepared_copies()[0].sql == 'SELECT "order_id" FROM "sales"."orders"'


def test_an_ineligible_request_neither_reads_nor_writes():
    state = _state()
    _request(state).compiled(_DIRECTIVES, lambda: [_cq()])
    off = _request(state, eligible=False)
    assert off.cached() is None
    off.compiled(_DIRECTIVES, lambda: [_cq("SELECT 2")])
    plan = _request(state).cached()
    assert plan is not None and plan.prepared_copies()[0].sql != "SELECT 2"


def test_session_variables_do_not_partition_the_plan():
    """REQ-2403: compiling reads no session variable, so every caller of the role shares the plan.
    The pipeline writes the caller's values into the governed statement
    (test_kept_governance.py)."""
    from provisa.auth.derived_roles import session_vars_scope

    state = _state()
    with session_vars_scope({"tenant": "acme"}):
        _request(state).compiled(_DIRECTIVES, lambda: [_cq()])
        kept = _request(state).cached()
    assert kept is not None
    with session_vars_scope({"tenant": "beta"}):
        assert _request(state).cached() == kept


def test_recorded_plan_is_detached_from_the_request_objects():
    state = _state()
    cq = _cq()
    snapshot = copy.deepcopy(cq)
    _request(state).compiled(_DIRECTIVES, lambda: [cq])
    plan = _request(state).cached()
    assert plan is not None
    assert plan.prepared_copies()[0] == snapshot
    assert plan.prepared_copies()[0] is not cq


# --------------------------------------------------------------------------------------------- #
# The endpoint: a repeated query skips parse / validate / compile / governance
# --------------------------------------------------------------------------------------------- #


def streamed_by_field(monkeypatch) -> None:
    """The streamed answer (REQ-2399) stood in for by the per-field seam: each root field is read
    by ``endpoint._execute_one_field`` as a test sets it, and its answer written into the data
    envelope. What the streamed answer itself writes has its own tests
    (test_graphql_streamed_answer.py)."""
    from provisa.api.data import endpoint
    from provisa.api.json_response import Fragment
    from provisa.observability.request_facts import DocumentResponse

    async def _streamed(prepared, ctx, state, role_id, field_args):
        data = {}
        for compiled in prepared:
            root, answer, _redirect, _hit = await endpoint._execute_one_field(
                compiled, ctx, state, role_id, "json", **field_args
            )
            endpoint._note_field_outcome(answer)
            data[root] = None if answer is None else Fragment(answer.body)
        return DocumentResponse({"data": data})

    monkeypatch.setattr(endpoint, "_streamed_answer", _streamed)


def _endpoint_harness(monkeypatch, *, approval_hook=None, exception_handlers=None):
    """graphql_endpoint over a stand-in state, with every compile stage counted.
    ``exception_handlers``: those of the app serving the request; None: an app with none."""
    import asyncio

    from fastapi.responses import JSONResponse

    import provisa.api.app as app_module
    from provisa.api.data.endpoint_helpers import StreamedDocument
    from provisa.api.data import endpoint

    calls = {"parse": 0, "compile": 0, "execute": 0}
    document = SimpleNamespace(definitions=[])

    def _parse(schema, query, variables=None, *, ctx):
        calls["parse"] += 1
        return document

    def _compile(doc, ctx, variables):
        calls["compile"] += 1
        return [_cq(params=variables.values() or (1,))]

    seen_sql: list[str] = []
    seen_params: list[list] = []
    seen_hints: list = []

    async def _execute(compiled, *args, **kwargs):
        calls["execute"] += 1
        seen_sql.append(compiled.sql)
        seen_params.append(list(compiled.params))
        seen_hints.append(kwargs.get("cache_hint"))
        compiled.sql = "MUTATED DOWNSTREAM"
        return compiled.root_field, field_answer([{"orderId": 1}]), None, None

    async def _awake(state):
        return None

    state = RoleState(
        admin_db=None,  # as AppState without a control plane: no debug-trace settings
        schemas={"analyst": _SCHEMA},
        contexts={"analyst": _CTX},
        rls_contexts={"analyst": _RLS},
        roles={"analyst": _ROLE},
        mv_registry=SimpleNamespace(get_fresh=lambda: []),
        compiled_query_cache=CompiledQueryCache(),
        masking_rules={},
        tables=[],
        schema_boot_id="boot",
        schema_version=1,
        approval_hook=approval_hook,
        kafka_table_configs={},
        source_types={"sales-pg": "postgresql"},
        settings_overrides={},
        config=None,  # no config file: no subgraph declared (REQ-259)
        model_stamp=1,
    )
    monkeypatch.setattr(app_module, "state", state)
    monkeypatch.setattr(endpoint, "parse_query", _parse)
    monkeypatch.setattr(endpoint, "compile_query", _compile)
    monkeypatch.setattr(endpoint, "_execute_one_field", _execute)
    streamed_by_field(monkeypatch)
    monkeypatch.setattr(endpoint, "ensure_engine_awake", _awake)
    monkeypatch.setattr(endpoint, "_check_role_capability", lambda role, cap: None)
    monkeypatch.setattr(endpoint, "_split_action_fields", lambda doc, st: ([], ["orders"]))
    monkeypatch.setattr(endpoint, "_detect_introspection", lambda doc: False)
    monkeypatch.setattr(
        endpoint, "coerce_variable_defaults", lambda doc, variables: variables or {}
    )
    monkeypatch.setattr(
        endpoint, "_build_directives_with_legacy", lambda query, doc, hints: _DIRECTIVES
    )

    def call(query="{ orders { orderId } }", variables=None, request_headers=None, **headers):
        raw = SimpleNamespace(
            state=SimpleNamespace(role="analyst", tenant_id=None),
            headers=request_headers or {},
            app=SimpleNamespace(exception_handlers=exception_handlers or {}),
        )
        req = endpoint.GraphQLRequest(query=query, variables=variables)
        defaults = dict(
            x_provisa_role=None,
            accept=None,
            x_provisa_redirect=None,
            x_provisa_redirect_threshold=None,
            x_provisa_redirect_format=None,
            x_provisa_stats=None,
            x_provisa_normalized=None,
            x_provisa_trace=None,
        )
        defaults.update(headers)
        response = asyncio.run(endpoint.graphql_endpoint(raw, req, **defaults))
        # A JSON answer, or a streamed one (REQ-2399) when a test runs the streamed answer itself.
        assert isinstance(response, (JSONResponse, StreamedDocument))
        return response

    return SimpleNamespace(
        call=call,
        calls=calls,
        state=state,
        seen_sql=seen_sql,
        seen_params=seen_params,
        seen_hints=seen_hints,
    )


def test_a_repeated_query_compiles_once(monkeypatch):
    h = _endpoint_harness(monkeypatch)
    h.call()
    assert h.calls == {"parse": 1, "compile": 1, "execute": 1}
    for _ in range(3):
        h.call()
    assert h.calls == {"parse": 1, "compile": 1, "execute": 4}
    compiled = 'SELECT "order_id" FROM "sales"."orders"'
    assert h.seen_sql == [compiled] * 4, "a hit must execute the SQL the miss compiled"


def test_n_values_of_a_variable_are_compiled_once_beside_the_proof(monkeypatch):
    """REQ-1877 (amended 2026-12-12): the first request compiles its query and, for its shape's
    proof, the same query with another value; every later value is bound in the kept plan."""
    h = _endpoint_harness(monkeypatch)
    for value in (1, 2, 3, 1):
        h.call(variables={"id": value})
    assert h.calls == {"parse": 1, "compile": 2, "execute": 4}
    assert h.seen_params == [[1], [2], [3], [1]]


def test_a_value_refused_by_a_kept_plan_is_answered_and_audited_as_by_its_own_compile(monkeypatch):
    """A filter value that spells no decimal, sent into a shape kept for ones that do."""
    from provisa.api.data import endpoint
    from provisa.compiler.sql_where import ExactDecimal

    read = ExactDecimal("numeric(10,2)")
    audited: list[int] = []
    monkeypatch.setattr(
        "provisa.audit.graphql.audit_graphql_request", lambda *a, **_k: audited.append(a[4])
    )

    def refused(kept: bool) -> tuple[str, list[int]]:
        h = _endpoint_harness(monkeypatch)

        def _compile(doc, ctx, variables):
            h.calls["compile"] += 1
            made = _cq(params=[read(v) for v in variables.values()])
            return [dataclasses.replace(made, value_reads=((0, read),))]

        monkeypatch.setattr(endpoint, "compile_query", _compile)
        if kept:
            for amount in ("1.5", "2.5"):
                h.call(variables={"amount": amount})
            assert h.calls["compile"] == 2, "the shape is not kept"
        audited.clear()
        with pytest.raises(ValueError, match="'abc' is not a number") as answer:
            h.call(variables={"amount": "abc"})
        return str(answer.value), list(audited)

    assert refused(kept=True) == refused(kept=False) == (refused(kept=False)[0], [500])


def test_a_schema_rebuild_recompiles(monkeypatch):
    h = _endpoint_harness(monkeypatch)
    h.call()
    h.state.schema_version += 1
    h.call()
    assert h.calls["parse"] == 2 and h.calls["compile"] == 2


def test_an_approval_hook_deployment_compiles_once_and_executes_every_request(monkeypatch):
    """The hook is the pipeline's per-call stage, reached by every execution."""
    h = _endpoint_harness(monkeypatch, approval_hook=object())
    h.call()
    h.call()
    assert h.calls == {"parse": 1, "compile": 1, "execute": 2}


def test_a_normalized_request_does_not_take_the_plan_path(monkeypatch):
    from fastapi.responses import JSONResponse

    from provisa.api.data import endpoint

    h = _endpoint_harness(monkeypatch)
    h.call()

    documents = []

    async def _normalized(document, *args, **kwargs):
        documents.append(document)
        return JSONResponse({"data": {}})

    monkeypatch.setattr(endpoint, "_handle_normalized", _normalized)
    h.call(x_provisa_normalized="true")
    # X-Provisa-Normalized needs the document: it is handed the validated one (kept by its text,
    # REQ-1897 amended 2026-11-23), not the compiled plan.
    assert len(documents) == 1 and documents[0] is not None
    assert h.calls["compile"] == 1, "a normalized read took the plan path"


# --------------------------------------------------------------------------------------------- #
# Pure helpers on every surface's per-statement path are computed once per distinct input
# --------------------------------------------------------------------------------------------- #


def test_name_conversion_is_memoized(monkeypatch):
    import re

    from provisa.compiler import naming

    naming._to_snake_case.cache_clear()
    naming.domain_to_sql_name.cache_clear()
    real_sub = re.sub
    subs = {"n": 0}

    def _counting_sub(*args, **kwargs):
        subs["n"] += 1
        return real_sub(*args, **kwargs)

    monkeypatch.setattr(naming.re, "sub", _counting_sub)
    assert naming._to_snake_case("orderLineItems") == "order_line_items"
    assert naming.domain_to_sql_name("sales-analytics") == "sales_analytics"
    first = subs["n"]
    assert first > 0
    for _ in range(50):
        assert naming._to_snake_case("orderLineItems") == "order_line_items"
        assert naming.domain_to_sql_name("sales-analytics") == "sales_analytics"
    assert subs["n"] == first, "a repeated name ran the regexes again"


def test_cache_key_normalization_parses_a_statement_once(monkeypatch):
    import sqlglot

    from provisa.cache import key as cache_key_module

    cache_key_module._normalize_sql.cache_clear()
    real_parse = sqlglot.parse_one
    parses = {"n": 0}

    def _counting_parse(*args, **kwargs):
        parses["n"] += 1
        return real_parse(*args, **kwargs)

    monkeypatch.setattr(sqlglot, "parse_one", _counting_parse)
    sql = 'SELECT "order_id" FROM "sales"."orders" WHERE "region" = \'EU\' LIMIT 1'
    k1 = cache_key_module.raw_sql_cache_key(sql, [], "analyst", wire_formats=None)
    assert parses["n"] == 1
    for _ in range(20):
        assert cache_key_module.raw_sql_cache_key(sql, [], "analyst", wire_formats=None) == k1
    assert parses["n"] == 1
    assert (
        cache_key_module.raw_sql_cache_key(
            sql.replace("EU", "US"), [], "analyst", wire_formats=None
        )
        != k1
    )


def test_a_single_aggregate_root_is_answered_in_the_data_envelope(monkeypatch):
    """REQ-196: an aggregate's answer is a map ({aggregate, nodes}), not rows; it was taken for a
    binary format's response and answered bare, with no ``data`` (the weblogs demo's statement
    times query on main 15bd4bf1b)."""
    import json

    from provisa.api.data import endpoint
    from tests.timed_answers import untimed

    h = _endpoint_harness(monkeypatch)
    answer = {"aggregate": {"count": 4}, "nodes": [{"orderId": 1}]}

    async def _aggregate(compiled, *args, **kwargs):
        return compiled.root_field, field_answer(answer), None, None

    monkeypatch.setattr(endpoint, "_execute_one_field", _aggregate)
    body = json.loads(bytes(h.call().body))
    assert untimed(body) == {"data": {"orders": answer}}


def _built_cq() -> CompiledQuery:
    """A compiled field carrying its statement's tree, as the compiler hands one (REQ-913)."""
    import sqlglot

    sql = 'SELECT "order_id" FROM "sales"."orders"'
    return CompiledQuery(
        sql=sql,
        params=[1],
        root_field="orders",
        columns=[ColumnRef(alias=None, column="order_id", field_name="orderId", nested_in=None)],
        sources={"sales-pg"},
        built=(sql, sqlglot.parse_one(sql, dialect="postgres")),
    )


def test_each_hit_shares_the_kept_statement_tree_and_owns_its_fields():
    # Requirements: REQ-1877, REQ-913
    """No stage changes a compiled statement's tree (a step that changes it copies it first), so a
    hit is handed the kept tree itself rather than a copy of it per request; every other field
    is the request's own."""
    state = _state()
    _request(state).compiled(_DIRECTIVES, lambda: [_built_cq()])
    plan = _request(state).cached()
    assert plan is not None
    kept_tree = plan.prepared[0].built[1]
    one, two = plan.prepared_copies(), plan.prepared_copies()
    assert one[0].built[1] is kept_tree and two[0].built[1] is kept_tree
    assert one[0].statement_tree is kept_tree
    assert one[0] is not two[0] and one[0].columns is not two[0].columns
    one[0].params.append(42)
    assert two[0].params == [1]


def test_a_recorded_plan_does_not_keep_the_requests_own_field_objects():
    # Requirements: REQ-1877
    state = _state()
    cq = _built_cq()
    _request(state).compiled(_DIRECTIVES, lambda: [cq])
    plan = _request(state).cached()
    assert plan is not None
    assert plan.prepared[0] is not cq and plan.prepared[0].params is not cq.params
    assert plan.prepared[0].built[1] is cq.built[1]


def _full_cq(columns: int = 5) -> CompiledQuery:
    """A compiled field with something in every container it can hold."""
    cq = _built_cq()
    cq.columns = [
        ColumnRef(alias=None, column=f"c{i}", field_name=f"c{i}", nested_in=None)
        for i in range(columns)
    ]
    cq.params = [1, ["EU", "US"], {"k": [1]}]
    cq.table_ids = frozenset({3})
    cq.sort_columns = ["c0"]
    cq.api_args = {"ids": [1, 2], "region": "EU"}
    cq.agg_columns = ["c1"]
    cq.filters = ["c2"]
    cq.group_by_columns = ["c3"]
    cq.gql_remote_extra_selections = {"orders": {"customer": "{ id }"}}
    return cq


def _containers(value, path: str) -> dict[str, object]:
    """Every mutable container reachable in ``value``, by its path."""
    found: dict[str, object] = {}
    if isinstance(value, (list, dict, set)):
        found[path] = value
        items = value.items() if isinstance(value, dict) else enumerate(value)
        for k, v in items:
            found.update(_containers(v, f"{path}[{k!r}]"))
    return found


def test_a_copy_shares_no_container_with_the_kept_plan():
    # Requirements: REQ-1877, REQ-2403
    """Read off the dataclass, so a container field added to CompiledQuery fails here until the
    copy owns it."""
    kept = _full_cq()
    plan = GraphQLPlan(directives=_DIRECTIVES, prepared=(kept,))
    own = plan.prepared_copies()[0]
    assert own == kept
    for f in dataclasses.fields(CompiledQuery):
        if f.name == "built":
            continue  # shared on purpose (REQ-913)
        before = _containers(getattr(kept, f.name), f.name)
        after = _containers(getattr(own, f.name), f.name)
        assert before.keys() == after.keys()
        if before:
            assert getattr(kept, f.name), f"{f.name}: give _full_cq a value for it"
        for path, container in before.items():
            assert after[path] is not container, f"{path} is the kept plan's own"


def test_a_request_copy_does_not_walk_the_kept_fields():
    # Requirements: REQ-2403
    """The copy runs on every request a kept plan answers: its work is a few container copies,
    the same for a wide selection as for a narrow one, not one call per value it holds."""

    def calls(columns: int) -> int:
        plan = GraphQLPlan(directives=_DIRECTIVES, prepared=(_full_cq(columns),))
        n = 0

        def _count(_frame, event, _arg):
            nonlocal n
            n += event in ("call", "c_call")

        sys.setprofile(_count)
        try:
            plan.prepared_copies()
        finally:
            sys.setprofile(None)
        return n

    # The first copy of a class in a process also works out its slot names, which copyreg keeps on
    # the class. That is once per worker, not per request, so it is paid before the count.
    copy.copy(_full_cq())
    narrow, wide = calls(5), calls(50)
    assert narrow == wide
    assert narrow < 60


async def test_a_role_removed_while_its_request_is_planned_is_refused(monkeypatch):
    """The request's plan, then its document's: each read the role after the endpoint's check."""
    state = _state()

    async def _ask():
        req = _request(state)
        plan = req.cached()
        assert plan is None
        req.compiled(_DIRECTIVES, lambda: [_cq()])

    came_to = await outcomes(monkeypatch, state, "analyst", _ask, "{ orders { orderId } }")
    assert came_to[0] == "refused"
