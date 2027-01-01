# Copyright (c) 2026 Kenneth Stott
# Canary: 4b7e1c93-6a2d-4f58-9e03-d1c5a8f27b64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Cypher request does not rebuild what the registry already determines (REQ-1877).

The Cypher label map is a pure function of the registry, and the translation of a Cypher statement
a pure function of its text and that map. Both are kept through the one plan store every surface
uses (``provisa.pgwire.governed_plan``): built once per schema generation, rebuilt once when the
registry changes, never shared across roles or orgs. A DIRECT-routed Cypher statement is served
over Arrow Flight through the pipeline terminal, as on every other transport."""

# Requirements: REQ-1877, REQ-345

from __future__ import annotations

import dataclasses
import json

import asyncio
import concurrent.futures
import contextvars
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pyarrow as pa
import pytest

from tests.sql_text import entry_parts

from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.compiler.sql_types import CompilationContext, TableMeta
from provisa.gql.label_map import CypherLabelMap
from provisa.executor.result import QueryResult
from provisa.pgwire import _pipeline, governed_plan
from provisa.transpiler.router import Route
from tests.role_state import RoleState
from tests.unit.role_removed import denials_when_removed_at, outcomes
from tests.unit.test_response_cache_shared import FakeCacheStore
from tests.helpers import live_read, stand_in_plan

_CYPHER = "MATCH (o:Orders) WHERE o.amount > $min RETURN o.amount AS amount"


@pytest.fixture(autouse=True)
def _graph_sessions(monkeypatch):
    """REQ-2176: every Cypher statement reads its principal's graph session; the stand-in state
    has no control plane to hold one, so each is given an empty one."""
    from tests.unit.graph_session_double import empty_graph_sessions

    empty_graph_sessions(monkeypatch)


@pytest.fixture(autouse=True)
def _no_rebuild(monkeypatch):
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)


def _ctx(table_id: int = 1) -> CompilationContext:
    table = TableMeta(
        type_name="Sales_Orders",
        table_id=table_id,
        source_id="pg",
        catalog_name="postgresql",
        source_type="postgresql",
        schema_name="public",
        table_name="orders",
        domain_id="sales",
        # A TableMeta carries the names it is queried by (label_map reads its _name_ from them).
        field_name="orders",
        display_name="",
        original_table_name="",
    )
    return CompilationContext(
        tables={"sales__orders": table},
        joins={},
        aggregate_columns={table_id: [("id", "integer"), ("amount", "float")]},
        pk_columns={},
        native_filter_columns={},
        # The per-table parameter facts of a compiled context (label_map reads them).
        parameters={},
        parameter_names={},
        physical_to_sql={},
        gql_governed_object_cols=set(),
        gql_json_columns=set(),
        exposed_to_physical={},
        column_aliases={},
    )


def _state() -> SimpleNamespace:
    return RoleState(
        contexts={"analyst": _ctx(), "admin": _ctx()},
        rls_contexts={},
        roles={
            "analyst": {"id": "analyst", "domain_access": ["*"]},
            "admin": {"id": "admin", "domain_access": ["*"]},
        },
        masking_rules={},
        tables=[],
        relationships=[],
        schema_build_cache={"tables": [], "relationships": [], "column_types": {}},
        source_catalogs={},
        # A driver with no cursor: a DIRECT read is answered whole, by the pipeline terminal.
        source_pools=SimpleNamespace(has=lambda _sid: True, supports_stream=lambda _sid: False),
        schema_boot_id="boot",
        schema_version=1,
        compiled_query_cache=CompiledQueryCache(),
        source_types={},
        cypher_label_maps={},
        model_db=None,
        tenant_db=None,
        # As AppState: always a store (REQ-1867: a hit's encoded responses are read beside it).
        response_cache_store=FakeCacheStore(),
    )


def _rebuild(state: SimpleNamespace) -> None:
    """What a schema rebuild does: swap the governance objects, then bump the generation."""
    state.contexts = {"analyst": _ctx(), "admin": _ctx()}
    state.schema_build_cache = {"tables": [], "relationships": [], "column_types": {}}
    state.schema_version += 1


class _Builds:
    """Counts label-map builds while still running the real one."""

    def __init__(self) -> None:
        self.count = 0
        self._real = CypherLabelMap.from_schema

    def __call__(self, *args, **kwargs):
        self.count += 1
        return self._real(*args, **kwargs)


@pytest.fixture
def builds(monkeypatch) -> _Builds:
    counter = _Builds()
    monkeypatch.setattr(CypherLabelMap, "from_schema", counter)
    return counter


# -- the label map --------------------------------------------------------------------------------


def _bolt_map(state, role="analyst", include_ops=True):
    from provisa.bolt.session import _bolt_label_map

    return _bolt_label_map(state.contexts[role], role, include_ops, state)


def _http_map(state, role="analyst"):
    from provisa.api.rest.cypher_exec import _build_label_map

    return _build_label_map(state.contexts[role], role, state)


@pytest.mark.parametrize("build", [_bolt_map, _http_map])
def test_n_requests_build_the_label_map_once(builds, build):
    state = _state()
    maps = [build(state) for _ in range(5)]
    assert builds.count == 1
    assert all(m is maps[0] for m in maps)


@pytest.mark.parametrize("build", [_bolt_map, _http_map])
def test_a_registry_change_rebuilds_the_label_map_exactly_once(builds, build):
    state = _state()
    before = [build(state) for _ in range(3)][0]
    _rebuild(state)
    after = [build(state) for _ in range(3)]
    assert builds.count == 2
    assert after[0] is not before and all(m is after[0] for m in after)


def test_bolt_and_http_share_the_map_their_inputs_agree_on(builds):
    state = _state()
    assert _bolt_map(state) is _http_map(state)
    assert builds.count == 1


def test_roles_never_share_a_label_map(builds):
    state = _state()
    assert _bolt_map(state, "analyst") is not _bolt_map(state, "admin")
    assert builds.count == 2


def test_every_person_acting_as_a_role_shares_its_label_map(builds):
    """The map depends on the registry and the role's scope, not on who is asking."""
    from provisa.api.rest.cypher_plan import label_map_key
    from provisa.audit.context import audit_identity_scope

    state = _state()
    with audit_identity_scope("alice", "bolt"):
        alices = _bolt_map(state)
    with audit_identity_scope("bob", "bolt"):
        bobs = _bolt_map(state)
    assert bobs is alices
    assert builds.count == 1
    assert list(state.cypher_label_maps) == [label_map_key("analyst", ["*"], True, False)]
    assert label_map_key("analyst", ["*"], True, False) == ("analyst", ("*",), True, False)


def test_the_label_map_is_not_an_entry_the_plan_store_can_evict(builds):
    """The plan store is bounded and evicts; a label map lasts the schema generation."""
    state = _state()
    first = _bolt_map(state)
    state.compiled_query_cache.clear()  # every plan evicted
    assert _bolt_map(state) is first
    assert builds.count == 1


def test_a_new_generation_drops_the_previous_generations_label_maps(builds):
    state = _state()
    _bolt_map(state, "analyst")
    _bolt_map(state, "admin")
    _bolt_map(state, "analyst", include_ops=False)
    assert len(state.cypher_label_maps) == 3
    _rebuild(state)
    _bolt_map(state, "analyst")
    assert len(state.cypher_label_maps) == 1


def test_a_new_model_in_force_drops_the_label_maps_of_the_one_it_replaces():
    """REQ-2149: a label map holds the context it was built from, a whole names table with it.
    Kept until the next Cypher read, a replaced model's stayed for as long as none came. A
    statement a rebuild overtook puts its map where no later request looks."""
    from provisa.api.org_runtime import OrgRuntime

    runtime = OrgRuntime(org_id="kept_label_maps")
    replaced = runtime.cypher_label_maps
    replaced[("analyst", ("*",), True, False)] = "the replaced model's"
    with runtime.building():
        assert runtime.cypher_label_maps is replaced  # in force until the new model is
        runtime.publish_model()
    replaced[("admin", ("*",), True, False)] = "a statement's it overtook"
    assert runtime.cypher_label_maps == {}


def test_no_label_map_is_kept_while_the_schema_is_rebuilding(builds, monkeypatch):
    state = _state()
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: True)
    _bolt_map(state)
    _bolt_map(state)
    assert builds.count == 2 and state.cypher_label_maps == {}


def _flight_map(state, context):
    """As the Flight surface builds it, whose class needs a server to run."""
    from provisa.api.rest.cypher_plan import GraphModel, kept_label_map

    return kept_label_map(
        GraphModel(state, "analyst", context),
        domain_access=["*"],
        cross_domain=False,
        business_view=False,
        build=lambda: CypherLabelMap.from_schema(context, domain_access=["*"]),
    )


def _maps_by_surface():
    from provisa.api.rest.cypher_exec import _build_label_map
    from provisa.bolt.session import _bolt_label_map

    return {
        "http": lambda state, ctx: _build_label_map(ctx, "analyst", state),
        "bolt": lambda state, ctx: _bolt_label_map(ctx, "analyst", False, state),
        "bolt ops": lambda state, ctx: _bolt_label_map(ctx, "analyst", True, state),
        "flight": _flight_map,
    }


def _schemas(label_map) -> set[str]:
    return {node.schema_name for node in label_map.nodes.values()}


def _moved(state) -> None:
    """A rebuild, whole, after which the role's table is in another schema."""
    _rebuild(state)
    new = state.contexts["analyst"]
    tables = {k: dataclasses.replace(t, schema_name="moved") for k, t in new.tables.items()}
    state.contexts["analyst"] = dataclasses.replace(new, tables=tables)


@pytest.mark.parametrize("surface", ["http", "bolt", "bolt ops", "flight"])
def test_a_label_map_of_a_replaced_context_is_not_kept(surface):
    """A request reads its role's context, a rebuild finishes, then it builds its label map."""
    build = _maps_by_surface()[surface]
    state = _state()
    held = state.contexts["analyst"]
    _moved(state)
    assert _schemas(build(state, held)) == {"public"}
    assert state.cypher_label_maps == {}
    later = build(state, state.contexts["analyst"])
    assert _schemas(later) == {"moved"}
    # A request still holding the old context neither reads nor drops the new model's map.
    assert _schemas(build(state, held)) == {"public"}
    assert build(state, state.contexts["analyst"]) is later


@pytest.mark.parametrize("surface", ["http", "bolt", "bolt ops", "flight"])
def test_a_label_map_a_rebuild_overtook_is_not_kept(monkeypatch, surface):
    """The rebuild finishes while the map is built, of the registry read before it."""
    build = _maps_by_surface()[surface]
    state = _state()
    real = CypherLabelMap.from_schema
    done = []

    def overtaken(*args, **kwargs):
        made = real(*args, **kwargs)
        if not done:
            done.append(1)
            _moved(state)
        return made

    monkeypatch.setattr(CypherLabelMap, "from_schema", overtaken)
    assert _schemas(build(state, state.contexts["analyst"])) == {"public"}
    assert state.cypher_label_maps == {}
    assert _schemas(build(state, state.contexts["analyst"])) == {"moved"}


def test_orgs_never_share_a_label_map(builds):
    org_a, org_b = _state(), _state()
    assert _bolt_map(org_a) is not _bolt_map(org_b)
    assert builds.count == 2


def test_the_business_view_is_not_the_ops_view(builds):
    state = _state()
    assert _bolt_map(state, include_ops=True) is not _bolt_map(state, include_ops=False)


def test_a_wider_acting_role_set_is_a_different_label_map(builds):
    """REQ-1620: a set of held roles acts as its meta-role, whose domain_access is the union;
    its map is its own, never the narrower member's."""
    state = _state()
    state.roles["analyst"]["domain_access"] = ["sales"]
    state.roles["admin"]["domain_access"] = ["sales", "hr"]
    meta = "meta:admin+analyst"
    state.roles[meta] = {"id": meta, "domain_access": ["hr", "sales"]}
    state.contexts[meta] = _ctx()
    alone = _http_map(state)
    widened = _http_map(state, meta)
    assert widened is not alone
    assert builds.count == 2


# -- the translation ------------------------------------------------------------------------------


class _Pipeline:
    """Stands in for governance, routing and the terminal: records what each request governed."""

    def __init__(self, monkeypatch, state) -> None:
        import provisa.api.app as app_mod
        from provisa.cypher import parser
        from provisa.gql import translator

        monkeypatch.setattr(app_mod, "state", state, raising=False)
        monkeypatch.setattr("provisa.compiler.sql_rewrite.make_semantic_sql", lambda sql, _c: sql)
        # REQ-2426: every surface translates through translate_cypher, which records what it
        # leaves out beside the translation.
        self.translate = MagicMock(wraps=translator.translate_cypher)
        monkeypatch.setattr(translator, "translate_cypher", self.translate)
        self.parse = MagicMock(wraps=parser.parse_cypher)
        monkeypatch.setattr(parser, "parse_cypher", self.parse)
        self.governed: list[tuple[str, list | None]] = []
        # Each statement as the pipeline was handed it (REQ-913: a tree, never text).
        self.statements: list = []
        self.governed_kw: list[dict] = []

        async def _govern(statement, _role_id, **_kw):
            self.statements.append(statement)
            sql, exec_params = entry_parts(statement)
            self.governed.append((sql, exec_params))
            self.governed_kw.append(_kw)
            # One reachable source: the DIRECT route every surface serves from the source's driver.
            return stand_in_plan(
                materialize=None,  # as _Plan: no delivery asked for (REQ-1194)
                route=Route.DIRECT,
                source_id="pg",
                sql=sql,
                exec_sql=sql,
                physical_sql=None,
                row_count=None,
                live_caps=(),  # REQ-1909: as _Plan — no capped live source bound at mint
                live_caps_org=None,
                tier_caps=None,
                tier_plan=None,
                span_attrs=None,
                warnings=[],  # as _Plan: the statement's own warnings (REQ-1350)
                result_shape=None,  # as GovernedPlan: no result shape kept (REQ-2171 reads it)
            )

        monkeypatch.setattr(_pipeline, "_govern_and_route_compiled", _govern)
        monkeypatch.setattr(_pipeline, "require_governed_plan", lambda _p: None)
        monkeypatch.setattr(_pipeline, "finalize_audit", AsyncMock(return_value=None))
        # The one terminal every Cypher transport reads through (HTTP, Bolt, Flight).
        self.terminal = AsyncMock(return_value=QueryResult(rows=[(10.5,)], column_names=["amount"]))
        monkeypatch.setattr(_pipeline, "_execute_plan", self.terminal)


async def _bolt(role="analyst", minimum=1, cypher=_CYPHER):
    from provisa.bolt.session import _execute_cypher

    return await _execute_cypher(cypher, {"min": minimum}, role)


async def test_a_repeated_bolt_statement_is_translated_once(monkeypatch, builds):
    pipe = _Pipeline(monkeypatch, _state())
    for minimum in (1, 2, 3):
        columns, rows, _ = await _bolt(minimum=minimum)
        assert (columns, rows) == (["amount"], [[10.5]])
    assert pipe.translate.call_count == 1
    assert pipe.parse.call_count == 1
    assert builds.count == 1
    # Each request governs the same kept SQL with its OWN bound values.
    assert len({sql for sql, _ in pipe.governed}) == 1
    assert [params for _, params in pipe.governed] == [[1], [2], [3]]


async def test_another_statement_is_its_own_translation(monkeypatch):
    pipe = _Pipeline(monkeypatch, _state())
    await _bolt()
    await _bolt(cypher=_CYPHER.replace(">", "<"))
    assert pipe.translate.call_count == 2
    assert pipe.governed[0][0] != pipe.governed[1][0]


async def test_a_registry_change_retranslates_exactly_once(monkeypatch, builds):
    state = _state()
    pipe = _Pipeline(monkeypatch, state)
    await _bolt()
    await _bolt()
    _rebuild(state)
    await _bolt()
    await _bolt()
    assert pipe.translate.call_count == 2
    assert builds.count == 2


async def test_roles_never_share_a_translation(monkeypatch):
    pipe = _Pipeline(monkeypatch, _state())
    await _bolt("analyst")
    await _bolt("admin")
    assert pipe.translate.call_count == 2


async def test_orgs_never_share_a_translation(monkeypatch):
    org_a, org_b = _state(), _state()
    pipe = _Pipeline(monkeypatch, org_a)
    await _bolt()
    import provisa.api.app as app_mod

    monkeypatch.setattr(app_mod, "state", org_b, raising=False)
    await _bolt()
    assert pipe.translate.call_count == 2


async def test_a_kept_translation_still_refuses_an_unbound_parameter(monkeypatch):
    from provisa.bolt.session import _execute_cypher

    _Pipeline(monkeypatch, _state())
    await _bolt()
    with pytest.raises(ValueError, match="Unbound Cypher parameters"):
        await _execute_cypher(_CYPHER, {}, "analyst")


async def test_a_repeated_http_statement_is_translated_once(monkeypatch, builds):
    from provisa.api.rest.cypher_router import CypherRequest, cypher_query

    state = _state()
    pipe = _Pipeline(monkeypatch, state)
    monkeypatch.setattr("provisa.pgwire.governed_plan.role_governance", MagicMock())
    validate = MagicMock(return_value=[])
    monkeypatch.setattr("provisa.compiler.sql_validator.validate_sql", validate)
    request = MagicMock()
    request.state.role = "analyst"
    request.headers = {}
    for minimum in (1, 2, 3):
        body = CypherRequest(query=_CYPHER, variables={"min": minimum})
        response = await cypher_query(body, request, query_id=None, x_provisa_stats=None)
        assert response.status_code == 200, response.body
    assert pipe.translate.call_count == 1
    assert pipe.parse.call_count == 1
    assert validate.call_count == 1
    assert builds.count == 1
    assert [params for _, params in pipe.governed] == [[1], [2], [3]]


def _handed_trees(pipe: _Pipeline, values: list[list]) -> None:
    """REQ-913: each request handed the pipeline the translator's tree, never the statement
    rendered as text, with its own values beside it (``EntryStatement``), never on the tree -- so
    one request's values never ride on another's statement. REQ-1877: the kept translation's one
    tree and its one rendering, neither copied nor written again per request."""
    import sqlglot.expressions as exp

    from provisa.compiler.params import EntryStatement

    assert all(isinstance(s, EntryStatement) for s in pipe.statements), pipe.statements
    assert all(isinstance(s.tree, exp.Expr) for s in pipe.statements), pipe.statements
    assert [list(s.params) for s in pipe.statements] == values
    assert len({id(s.tree) for s in pipe.statements}) == 1, "the kept tree was copied"
    assert len({id(s.text) for s in pipe.statements}) == 1, "the kept tree was rendered again"
    assert pipe.statements[0].text == pipe.statements[0].tree.sql(dialect="postgres")


async def test_bolt_hands_the_pipeline_the_translated_tree_with_its_values(monkeypatch):
    pipe = _Pipeline(monkeypatch, _state())
    for minimum in (1, 2):
        await _bolt(minimum=minimum)
    _handed_trees(pipe, [[1], [2]])


async def test_http_hands_the_pipeline_the_translated_tree_with_its_values(monkeypatch):
    from provisa.api.rest.cypher_router import CypherRequest, cypher_query

    pipe = _Pipeline(monkeypatch, _state())
    monkeypatch.setattr("provisa.pgwire.governed_plan.role_governance", MagicMock())
    monkeypatch.setattr("provisa.compiler.sql_validator.validate_sql", MagicMock(return_value=[]))
    request = MagicMock()
    request.state.role = "analyst"
    request.headers = {}
    for minimum in (1, 2):
        body = CypherRequest(query=_CYPHER, variables={"min": minimum})
        response = await cypher_query(body, request, query_id=None, x_provisa_stats=None)
        assert response.status_code == 200, response.body
    _handed_trees(pipe, [[1], [2]])


# -- Cypher over Arrow Flight, DIRECT route ---------------------------------------------------------


def test_flight_serves_a_direct_routed_cypher_statement(monkeypatch, builds):
    """A single-source statement routes DIRECT (no engine-physical SQL): Flight runs it, where its
    source's driver has no cursor, through the pipeline terminal like every other transport,
    instead of refusing the route (from a cursor: test_flight_cypher_stream.py)."""
    from provisa.api.flight.server import ProvisaFlightServer
    from provisa_client import ProvisaClient

    state = _state()
    state.federation_engine = SimpleNamespace()
    srv = ProvisaFlightServer.__new__(ProvisaFlightServer)
    srv._state = state  # pyright: ignore[reportAttributeAccessIssue]
    monkeypatch.setattr(srv, "_run_on_loop", lambda coro, *, timeout=None: asyncio.run(coro))
    monkeypatch.setattr("provisa.compiler.sql_rewrite.make_semantic_sql", lambda sql, _ctx: sql)

    plan = stand_in_plan(
        route=Route.DIRECT,
        source_id="pg",
        sql="SELECT 1",
        physical_sql=None,
        warnings=[],
        materialize=None,  # as _Plan: no delivery asked for (REQ-1194)
    )
    govern = AsyncMock(return_value=plan)
    monkeypatch.setattr(_pipeline, "_govern_and_route_compiled", govern)
    monkeypatch.setattr(_pipeline, "require_governed_plan", lambda _p: None)
    terminal = AsyncMock(return_value=QueryResult(rows=[(10.5,)], column_names=["amount"]))
    monkeypatch.setattr(_pipeline, "_execute_plan", terminal)

    # The ticket is the Python client's own, so the two sides name the parameters alike.
    client = ProvisaClient(role="analyst")
    for minimum in (1, 2, 3):
        ticket = json.loads(client._flight_ticket(_CYPHER, {"min": minimum}).ticket)
        stream = srv._do_get_cypher(ticket)
        assert isinstance(stream, pa.flight.GeneratorStream)
    assert [list(call.args[0].params) for call in govern.await_args_list] == [[1], [2], [3]]
    assert terminal.await_count == 3
    assert all(call.args[0] is plan for call in terminal.await_args_list)
    assert builds.count == 1


def test_flight_refuses_cypher_parameters_that_are_not_an_object():
    from provisa.api.flight.server import ProvisaFlightServer

    srv = ProvisaFlightServer.__new__(ProvisaFlightServer)
    srv._state = _state()  # pyright: ignore[reportAttributeAccessIssue]
    with pytest.raises(pa.flight.FlightServerError, match="variables must be a JSON object"):
        srv._do_get_cypher({"query": _CYPHER, "role": "analyst", "variables": [1]})


# -- X-Provisa-Cache on the HTTP data endpoints (REQ-536) -------------------------------------------


def _stored(monkeypatch, age_seconds: int = 7):
    """An entry kept ``age_seconds`` ago, by the store's clock held from here to the test's end."""
    from provisa.cache import store
    from provisa.cache.store import CachedResult

    now = 1_800_000_000.0
    monkeypatch.setattr(store, "time", SimpleNamespace(time=lambda: now))
    # As check_cache returns a hit: named by the key and tenant it was read under (REQ-1867).
    return CachedResult(
        data=b"",
        cached_at=now - age_seconds,
        ttl=300,
        reads=[live_read()],
        key="k",
        tenant_id=None,
    )


async def test_a_pipeline_hit_names_the_entry_it_was_served_from(monkeypatch):
    """The one read every row terminal uses hands the surface the entry, so its age is reportable."""
    from provisa.cache.middleware import build_cache_headers
    from tests.unit.test_response_cache_opt_in import _plan, _state
    from tests.unit.test_response_cache_shared import FakeCacheStore

    monkeypatch.setattr("provisa.audit.pipeline.write_audit", AsyncMock(return_value=None))
    monkeypatch.setattr(_pipeline, "_response_cache_bound", lambda: 100)
    state = _state(FakeCacheStore())
    assert await _pipeline.check_response_cache(_plan(cache_opt_in=True), state) is None
    await _pipeline.store_executed_result(
        _plan(cache_opt_in=True), state, QueryResult(rows=[(1,)], column_names=["id"])
    )
    hit = await _pipeline.check_response_cache(_plan(cache_opt_in=True), state)
    assert hit is not None and hit.rows == [(1,)]
    headers = build_cache_headers(hit.cache_entry)
    assert headers["X-Provisa-Cache"] == "HIT" and "X-Provisa-Cache-Age" in headers
    assert build_cache_headers(QueryResult(rows=[], column_names=[]).cache_entry) == {
        "X-Provisa-Cache": "MISS"
    }


async def test_data_cypher_reports_hit_on_a_hit_and_miss_on_a_miss(monkeypatch):
    """The terminal's result names the entry a HIT was served from; /data/cypher reports it."""
    from provisa.api.rest.cypher_router import CypherRequest, cypher_query

    _Pipeline(monkeypatch, _state())
    monkeypatch.setattr("provisa.pgwire.governed_plan.role_governance", MagicMock())
    monkeypatch.setattr("provisa.compiler.sql_validator.validate_sql", MagicMock(return_value=[]))
    request = MagicMock()
    request.state.role = "analyst"
    request.headers = {}
    body = CypherRequest(query=_CYPHER, variables={"min": 1})

    miss = await cypher_query(body, request, query_id=None, x_provisa_stats=None)
    assert miss.headers["X-Provisa-Cache"] == "MISS"
    assert "X-Provisa-Cache-Age" not in miss.headers

    served = QueryResult(
        rows=[(10.5,)], column_names=["amount"], cache_entry=_stored(monkeypatch, 7)
    )
    monkeypatch.setattr(_pipeline, "_execute_plan", AsyncMock(return_value=served))
    hit = await cypher_query(body, request, query_id=None, x_provisa_stats=None)
    assert hit.headers["X-Provisa-Cache"] == "HIT"
    assert hit.headers["X-Provisa-Cache-Age"] == "7"
    assert hit.body == miss.body


@pytest.mark.parametrize("accept", [None, "text/csv"])
async def test_data_sql_reports_hit_on_a_hit_and_miss_on_a_miss(monkeypatch, accept):
    import provisa.api.app as app_mod
    from provisa.api.data.endpoint_dev import SQLRequest, sql_endpoint

    state = RoleState(
        schemas={"analyst": object()}, roles={}, response_cache_store=FakeCacheStore()
    )
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    raw = MagicMock()
    raw.state.role = "analyst"
    raw.headers = {}  # no X-Provisa-Redirect: the statement answers rows

    async def _call(result):
        monkeypatch.setattr(_pipeline, "execute_sql_batch", AsyncMock(return_value=result))
        return await sql_endpoint(
            raw,
            SQLRequest(sql="SELECT 1 AS id", role="analyst"),
            x_provisa_role=None,
            accept=accept,
            x_provisa_stats=None,
        )

    miss = await _call(QueryResult(rows=[(1,)], column_names=["id"]))
    assert miss.headers["X-Provisa-Cache"] == "MISS"
    assert "X-Provisa-Cache-Age" not in miss.headers
    hit = await _call(
        QueryResult(rows=[(1,)], column_names=["id"], cache_entry=_stored(monkeypatch, 7))
    )
    assert hit.headers["X-Provisa-Cache"] == "HIT"
    assert hit.headers["X-Provisa-Cache-Age"] == "7"
    assert hit.body == miss.body


# -- Cypher over HTTP: the X-Provisa-Redirect headers (REQ-1194, REQ-1224) -------------------------


async def test_data_cypher_forces_a_redirect_named_by_its_headers_and_answers_the_handle(
    monkeypatch,
):
    from provisa.api.rest.cypher_router import CypherRequest, cypher_query

    state = _state()
    state.settings_overrides = {}  # the operator's redirect settings: the defaults
    pipe = _Pipeline(monkeypatch, state)
    monkeypatch.setattr("provisa.pgwire.governed_plan.role_governance", MagicMock())
    monkeypatch.setattr("provisa.compiler.sql_validator.validate_sql", MagicMock(return_value=[]))
    handle = {"sink": "object-store", "redirect_url": "https://x/r", "row_count": 3}
    pipe.terminal.return_value = QueryResult(rows=[], column_names=[], redirect=handle)
    request = MagicMock()
    request.state.role = "analyst"
    request.headers = {}
    request.headers = {"x-provisa-redirect": "true", "x-provisa-redirect-format": "parquet"}
    body = CypherRequest(query=_CYPHER, variables={"min": 1})

    response = await cypher_query(body, request, query_id=None, x_provisa_stats=None)
    assert json.loads(bytes(response.body)) == {
        "type": "cypher",
        "columns": [],
        "rows": [],
        "redirect": handle,
    }
    (kw,) = pipe.governed_kw
    assert kw["deliver"] is not None and kw["deliver"].output_format == "parquet"
    assert kw["buffered"] is True  # the threshold decides when the request forces nothing


async def test_data_cypher_without_the_header_forces_nothing(monkeypatch):
    from provisa.api.rest.cypher_router import CypherRequest, cypher_query

    pipe = _Pipeline(monkeypatch, _state())
    monkeypatch.setattr("provisa.pgwire.governed_plan.role_governance", MagicMock())
    monkeypatch.setattr("provisa.compiler.sql_validator.validate_sql", MagicMock(return_value=[]))
    request = MagicMock()
    request.state.role = "analyst"
    request.headers = {}
    request.headers = {}
    body = CypherRequest(query=_CYPHER, variables={"min": 1})
    response = await cypher_query(body, request, query_id=None, x_provisa_stats=None)
    assert response.status_code == 200
    (kw,) = pipe.governed_kw
    assert kw["deliver"] is None


# -- the role removed while its request runs --------------------------------------------------------


#: As the module holds it: the tests above stand in for it.
_role_governance = governed_plan.role_governance


def _govern_for_real(monkeypatch, state) -> None:
    """The role's governance read as the server reads it, on ``state``."""
    state.model_stamp = 1
    state.federation_engine = SimpleNamespace()
    state.source_federation_hints = {}
    monkeypatch.setattr(governed_plan, "role_governance", _role_governance)


async def _http(monkeypatch):
    from provisa.api.rest.cypher_router import CypherRequest, cypher_query

    request = MagicMock()
    request.state.role = "analyst"
    request.headers = {}
    body = CypherRequest(query=_CYPHER, variables={"min": 1})
    return await cypher_query(body, request, query_id=None, x_provisa_stats=None)


async def _flight(monkeypatch):
    import provisa.api.app as app_mod
    from provisa.api.flight.server import ProvisaFlightServer

    srv = ProvisaFlightServer.__new__(ProvisaFlightServer)
    srv._state = app_mod.state  # pyright: ignore[reportAttributeAccessIssue]

    def _run(coro, *, timeout=None):
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            context = contextvars.copy_context()
            return pool.submit(context.run, asyncio.run, coro).result()

    monkeypatch.setattr(srv, "_run_on_loop", _run)
    return srv._do_get_cypher({"query": _CYPHER, "role": "analyst", "variables": {"min": 1}})


async def _over_bolt(_monkeypatch):
    return await _bolt()


#: HTTP's second reading is ahead of the route's own check, which answers 503.
@pytest.mark.parametrize(
    "ask, first",
    [(_http, ["refused", "503"]), (_over_bolt, []), (_flight, [])],
    ids=["http", "bolt", "flight"],
)
async def test_a_role_removed_while_its_cypher_statement_is_translated_is_refused(
    monkeypatch, ask, first
):
    """The label map, the translation and HTTP's access check each read the role after the
    surface's own check. Once they are done the statement is the pipeline's, which reads the role
    itself (test_cache_before_route.py) and which a stand-in answers for here."""
    state = _state()
    _Pipeline(monkeypatch, state)
    _govern_for_real(monkeypatch, state)
    monkeypatch.setattr("provisa.compiler.sql_validator.validate_sql", MagicMock(return_value=[]))
    came_to = await outcomes(monkeypatch, state, "analyst", lambda: ask(monkeypatch), _CYPHER)
    assert came_to[: len(first)] == first
    rest = came_to[len(first) :]
    refused = rest.count("refused")
    assert refused > 3 and rest == [
        *["refused"] * refused,
        *["answered"] * (len(rest) - refused),
    ]


@pytest.mark.parametrize(
    "ask, at",
    [
        (_http, "provisa.api.rest.cypher_router._build_label_map"),
        (_http, "provisa.api.rest.cypher_router.intercept_precompile"),
        (_http, "provisa.api.rest.cypher_router.recorded_refusal"),
        (_http, "provisa.compiler.sql_validator.validate_sql"),
        (_over_bolt, "provisa.bolt.session._bolt_label_map"),
        (_flight, "provisa.api.rest.cypher_plan.GraphModel"),
    ],
    ids=lambda v: v.rsplit(".", 1)[-1] if isinstance(v, str) else v.__name__.strip("_"),
)
async def test_a_role_removed_between_two_readings_of_its_statement_is_refused(
    monkeypatch, ask, at
):
    """Ahead of the label map, of the translation's scope, of the access check, and of the record
    of what the check refused: refused once and recorded under the text the client sent."""
    from provisa.compiler.sql_validator import ValidationViolation

    state = _state()
    _Pipeline(monkeypatch, state)
    _govern_for_real(monkeypatch, state)
    monkeypatch.setattr(
        "provisa.compiler.sql_validator.validate_sql",
        MagicMock(return_value=[ValidationViolation("V001", "no")]),
    )
    denied = await denials_when_removed_at(
        monkeypatch, state, "analyst", lambda: ask(monkeypatch), at
    )
    assert denied == [("analyst", _CYPHER)]


def test_a_label_map_of_a_role_whose_record_is_gone_is_refused(monkeypatch):
    """A removal drops the role's record before its surface, which the request may hold."""
    from provisa.api.rest.cypher_exec import _build_label_map
    from provisa.audit import pipeline as audit
    from provisa.audit.context import audit_identity_scope

    state = _state()
    state.model_stamp = 1
    written = AsyncMock(return_value=None)
    monkeypatch.setattr(audit, "write_audit", written)
    context = state.contexts["analyst"]
    del state.roles["analyst"]
    with audit_identity_scope("alice", "http"), pytest.raises(PermissionError, match="No schema"):
        _build_label_map(context, "analyst", state, _CYPHER)
    ((pending, status, _state_),) = [call.args for call in written.await_args_list]
    assert (pending.role_id, pending.query_text, status) == ("analyst", _CYPHER, 403)


def test_the_columns_a_role_does_not_read_as_stored_are_its_own_and_any_member_roles():
    # REQ-665: what decides whether a write of a key may say where a row points.
    from provisa.api.rest.cypher_plan import GraphModel
    from provisa.compiler.rls import HIDDEN, PLAIN, MemberReads, RLSContext

    state = _state()
    state.masking_rules = {(1, "analyst"): {"amount": object()}, (1, "admin"): {"id": object()}}
    context = state.contexts["analyst"]
    # A role with no row rules holds no context of them.
    assert GraphModel(state, "analyst", context).masked() == {1: frozenset({"amount"})}
    plain = (PLAIN, None, "integer")
    state.rls_contexts = {
        "analyst": RLSContext(
            rules={},
            member_reads={
                1: MemberReads(("TRUE", "id = 1"), {"id": (plain, plain)}),
                2: MemberReads(
                    ("TRUE", "id = 1"),
                    {"key": (plain, (HIDDEN, None, "integer")), "name": (plain, plain)},
                ),
            },
        )
    }
    assert GraphModel(state, "analyst", state.contexts["analyst"]).masked() == {
        1: frozenset({"amount"}),
        2: frozenset({"key"}),
    }
