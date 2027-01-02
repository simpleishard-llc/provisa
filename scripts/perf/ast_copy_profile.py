# Copyright (c) 2026 Kenneth Stott
# Canary: 3f0b6d2e-8c41-4a5f-9e27-b1d4c6a8e903
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Profile SQLGlot tree copying on the request path (measure only; changes nothing).

The mini benchmark's query set (demo/named/perf/bench/queries.QUERIES, the SQL, GraphQL and
Cypher texts mini.sh/mini-job.sh send through harness_trial.py) is planned in-process, with no
server and no source, through the real front doors' planning code:

- SQL: ``_pipeline._govern_and_route`` (pgwire and /data/sql), the bench's literal-embedded text;
- GraphQL: ``generated_plan.compile_generated_graphql`` then ``_govern_and_route_compiled`` per
  root field (/data/graphql's compiled entrance, as its EXPLAIN plans it);
- Cypher: ``cypher_router.planned_read`` (/data/cypher up to the plan it runs).

Each stops at the routed, transpiled plan: nothing executes. The state is the real ``AppState``
with the perf demo's model built offline (``scripts/cypher_golden.model_inputs``, as the golden
corpora build it) and registered by the server's own ``_build_and_register_schemas``; each source
the server would hold a direct driver for holds one here, never connected, so the router makes
the decision the server makes. The engine is ``$PROVISA_ENGINE`` (duckdb, pg, trino), one
process per engine (``run-all`` starts them).

Per query and front door, cold (an empty plan store and every provisa/sqlglot memo cleared before
each request) and warm (the same request again):

- ``baseline``: wall time of the request with nothing patched (median of ``--reps``);
- ``copies``: ``Expression.__deepcopy__`` wrapped (the one place every ``copy()``, ``maybe_copy``,
  builder default and ``transform()`` default lands): top-level copies, nodes copied, time in
  copying; each copy's call site (first frame outside sqlglot and ``copy.py``), the sqlglot entry
  it came through, the pipeline pass enclosing it, and whether the tree copied predates the
  request (shared or cached) or was made by it, and in that case whether it outlives the request
  (kept in a cache) or dies with it (avoidable: the request could have changed the tree it owns);
- ``--pstats``: a cProfile of the warm and cold passes, for cross-checking the copy share.

    scripts/perf/ast_copy_profile.py run --engine duckdb --out OUT.json [--reps 15] [--pstats P]
    scripts/perf/ast_copy_profile.py run-all --out-dir DIR [--reps 15]
    scripts/perf/ast_copy_profile.py report DIR/*.json
"""

from __future__ import annotations

import argparse
import asyncio
import copy as copy_module
import functools
import gc
import importlib.util
import json
import os
import statistics
import subprocess
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
CONFIG = REPO / "demo" / "named" / "perf" / "config.yaml"
BENCH = REPO / "demo" / "named" / "perf" / "bench"
ROLE = "org_admin"
ENGINES = ("duckdb", "pg", "trino")
DOORS = ("sql", "graphql", "cypher")


def _module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# --- the state: the perf demo's model on the real AppState, no server, no source -----------------


def _org_admin() -> dict:
    """org_admin as the control plane stores it: the standard role, its rights folded."""
    from provisa.core.db import STANDARD_ROLE_RIGHTS, STANDARD_ROLES

    return {
        "id": ROLE,
        "capabilities": sorted(STANDARD_ROLE_RIGHTS[ROLE]),
        "domain_access": list(STANDARD_ROLES[ROLE].domain_access),
        "parents": [],
    }


def _hold_sources(state: Any, raw: dict) -> None:
    """Each source's catalog, type and dialect, and a direct driver (never connected) for each
    source the server builds a pool for (app_loaders._build_source_pools_and_enums), so the
    router decides as the server does."""
    from provisa.api.app_loaders import catalog_name_for_source
    from provisa.compiler.sql_rewrite import FLAT_NAMESPACE_SOURCES
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.core.source_type_descriptor import dialects
    from provisa.executor.drivers.registry import create_driver, has_driver
    from provisa.transpiler.router import CODE_SOURCES, VIRTUAL_SOURCES

    state.source_types[DERIVED_SOURCE_ID] = "derived"
    for src in raw["sources"]:
        sid, stype = src["id"], src["type"]
        state.source_types[sid] = stype
        state.source_catalogs[sid] = catalog_name_for_source(
            state, stype, sid, src.get("federation_hints")
        )
        state.source_dialects[sid] = src.get("dialect") or ""
        state.source_cache[sid] = {
            "cache_enabled": src.get("cache_enabled", True),
            "cache_ttl": src.get("cache_ttl"),
        }
        if src.get("federation_hints"):
            state.source_federation_hints[sid] = dict(src["federation_hints"])
        if has_driver(stype) and (
            stype not in VIRTUAL_SOURCES or stype in FLAT_NAMESPACE_SOURCES or stype in CODE_SOURCES
        ):
            dialect = dialects().get(stype, stype)
            state.source_dsns[sid] = f"{src.get('host')}:{src.get('port')}/{src.get('database')}"
            state.source_pools._drivers[sid] = create_driver(stype)
            state.source_pools._made_at[sid] = 0
            state.source_pools._dialects[sid] = dialect
            state.source_pools._vector[sid] = None


def build_state() -> Any:
    """The real AppState holding the perf demo's model for org_admin, its default org bound for
    the rest of the process."""
    import yaml

    from provisa.api.app import state
    from provisa.api.app_loaders import _build_and_register_schemas
    from provisa.core import process_region
    from provisa.core.request_context import set_current_env, set_current_org

    raw = yaml.safe_load(CONFIG.read_text())
    process_region.bind_from_environment(raw)
    golden = _module("cypher_golden", REPO / "scripts" / "cypher_golden.py")
    si, tables, relationships, column_types = golden.model_inputs(CONFIG, parameters=True)
    set_current_org(state.org_id)
    set_current_env(None)
    _hold_sources(state, raw)
    _build_and_register_schemas(
        roles=[_org_admin()],
        tables=tables,
        relationships=relationships,
        col_types_converted=column_types,
        naming_rules=[],
        domains=si.domains,
        domain_prefix=si.domain_prefix,
        kafka_physical={},
        tracked_functions=[],
        tracked_webhooks=[],
        gql_object_cols={},
        rls_rules=[],
        metrics=[],
        field_numbers=None,
        withdrawn_tables=[],
        withdrawn_relationships=[],
    )
    state.tables = tables
    state.relationships = relationships
    state.metrics = {}
    state.schema_boot_id = "ast-copy-profile"
    state.schema_version = 1
    return state


# --- the front doors, each to the plan it would run ---------------------------------------------


class _Planned(BaseException):
    """Raised where a front door hands its plan to execution: the request stops there."""

    def __init__(self, plan: Any, statement: Any) -> None:
        super().__init__("planned")
        self.plan = plan
        self.statement = statement


async def _stop_at_execution(plan: Any, *_args: Any, **_kwargs: Any) -> Any:
    """The terminal's last step before a driver: the statement written for it (the DIRECT
    source's driver, or the engine's), then the request stops."""
    raise _Planned(plan, written_statement(plan))


def written_statement(plan: Any) -> Any:
    """``plan``'s statement as its terminal writes it for the driver it runs on."""
    from provisa.api.app import state
    from provisa.pgwire._pipeline import engine_statement
    from provisa.transpiler.router import Route

    if plan.route == Route.DIRECT:
        return plan.bound_statement(state.source_pools)
    if plan.route == Route.ENGINE:
        return engine_statement(plan, state.federation_engine)
    raise RuntimeError(f"a plan on route {plan.route} is not one the bench's reads take")


def _http_request() -> Any:
    """A request as the auth middleware leaves it: no headers, the acting role established."""
    from starlette.requests import Request

    request = Request(
        {"type": "http", "method": "POST", "path": "/", "headers": [], "query_string": b""}
    )
    request.state.role = ROLE
    return request


def _sql_text(sql: str, params: dict) -> str:
    """The SQL as the bench sends it over pgwire: each :name replaced by its literal
    (run_benchmark.py's SqlTransport)."""
    for name, value in params.items():
        sql = sql.replace(f":{name}", f"'{value}'" if isinstance(value, str) else str(value))
    return sql


async def plan_sql(text: str, params: dict) -> Any:
    """pgwire's simple query: govern_pgwire_plan, which stops at the plan."""
    from provisa.pgwire._pipeline import govern_pgwire_plan
    from provisa.pgwire.client_statement import ClientStatement

    plan = await govern_pgwire_plan(ClientStatement(_sql_text(text, params)), ROLE, deliver=None)
    return plan, written_statement(plan)


async def plan_graphql(text: str, params: dict) -> Any:
    """POST /data/graphql (endpoint.graphql_endpoint), stopped where its root field's plan is
    handed to execution."""
    from provisa.api.data.endpoint import GraphQLRequest, graphql_endpoint

    try:
        await graphql_endpoint(
            _http_request(),
            GraphQLRequest(query=text, variables=params or None),
            x_provisa_role=None,
            accept=None,
            x_provisa_redirect=None,
            x_provisa_redirect_threshold=None,
            x_provisa_redirect_format=None,
            x_provisa_stats=None,
            x_provisa_normalized=None,
            x_provisa_trace=None,
        )
    except _Planned as planned:
        return planned.plan, planned.statement
    raise RuntimeError("the GraphQL request was answered without a plan")


async def plan_cypher(text: str, params: dict) -> Any:
    """POST /data/cypher up to its plan (cypher_router.planned_read)."""
    from provisa.api.rest.cypher_router import CypherRequest, planned_read

    planned = await planned_read(CypherRequest(query=text, variables=params), _http_request())
    plan = getattr(planned, "plan", None)
    if plan is None:
        raise RuntimeError(f"the Cypher request was refused: {getattr(planned, 'body', planned)!r}")
    return plan, written_statement(plan)


PLANNERS: dict[str, Callable[[str, dict], Awaitable[Any]]] = {
    "sql": plan_sql,
    "graphql": plan_graphql,
    "cypher": plan_cypher,
}


@dataclass(frozen=True)
class Request:
    query: str
    door: str
    text: str
    params: dict

    @property
    def key(self) -> str:
        return f"{self.query}/{self.door}"


def bench_requests() -> list[Request]:
    """Every (query, front door) cell of the mini benchmark's matrix that has a text."""
    queries = _module("queries", BENCH / "queries.py")
    out = []
    for q in queries.QUERIES:
        for door in DOORS:
            text = getattr(q, door)
            if text:
                out.append(Request(q.id, door, text, dict(q.params)))
    return out


def install_stops() -> None:
    """Stop every front door at execution (nothing executes, no source is reached)."""
    from provisa.api.data import endpoint
    from provisa.pgwire import _pipeline

    endpoint._executed = _stop_at_execution
    _pipeline._execute_plan = _stop_at_execution


def describe(planned: tuple[Any, Any]) -> dict:
    """What a plan routes, for the record: its route, source and the statement it sends."""
    plan, statement = planned
    return {
        "route": plan.route.name,
        "source_id": plan.source_id,
        "statement": str(getattr(statement, "sql", statement))[:400],
    }


# --- counting the copies ----------------------------------------------------------------------

#: The pipeline passes a copy is attributed to: the nearest enclosing function of these names
#: (innermost first wins), else the call site's own module.
PASSES: dict[str, str] = {
    # front ends
    "compile_query": "graphql compile",
    "compile_generated_graphql": "graphql compile",
    "prepared_copies": "graphql kept plan (copy out)",
    "record": "kept plan (copy in)",
    "cypher_to_sql": "cypher translate",
    "apply_graph_rewrites": "cypher graph rewrites",
    "expand_functions": "cypher functions",
    "make_semantic_sql": "semantic naming",
    "statement": "entry statement",
    "pipeline_statement": "entry statement",
    "prepare_front_end": "sql front end",
    "sql_shape_digest": "plan-cache key (shape digest)",
    "_shape_digest_from_tree": "plan-cache key (shape digest)",
    "parse_one": "parse",
    # governance
    "semantic_trees": "view expansion",
    "entitlement_violations": "entitlement rule",
    "validate_sql": "validation (V-rules)",
    "governed_tree": "governance (stage2)",
    "govern": "governance (stage2)",
    "resolve_settings": "session settings",
    "govern_statement": "governance (statement)",
    "_govern_compiled": "governance (compiled)",
    # routing, lowering, transpiling
    "lowered_to_catalog_physical": "lowering to catalog-physical",
    "decide_route": "route decision",
    "propagate_literal_predicates": "literal predicate propagation",
    "_engine_physical": "engine physical form",
    "lowered_statement": "transpile (lowered statement)",
    "transpile": "transpile",
    "route_governed": "routing (sql)",
    "_route_compiled": "routing (compiled)",
    "with_physical": "engine physical render",
    "bound": "driver statement (bound)",
    "bound_statement": "driver statement (bound)",
    "engine_statement": "driver statement (bound)",
}

_SKIP_FILES = (copy_module.__file__, __file__)


def _is_sqlglot(filename: str) -> bool:
    return f"{os.sep}sqlglot{os.sep}" in filename


def _short(filename: str) -> str:
    for marker in (f"{os.sep}site-packages{os.sep}", f"{REPO}{os.sep}"):
        if marker in filename:
            return filename.split(marker, 1)[1]
    return filename


@dataclass
class Copy:
    seconds: float
    nodes: int
    site: str  # file:line function of the first frame outside sqlglot
    entry: str  # the outermost sqlglot function the copy came through
    stage: str  # the pipeline pass enclosing it
    source: str  # "shared" | "owned-kept" | "owned-discarded"
    source_type: str
    copy_of_copy: bool


@dataclass
class _Request:
    """One attributed request. Every object it records is held until the request ends, so no
    id it records is reused by a later object while it runs."""

    preexisting: list[Any]  # every Expr alive when the request began (shared, cached, model)
    preexisting_ids: set[int]
    made: list[tuple[Any, Any, Copy]] = field(default_factory=list)  # (source, copy, record)
    copy_ids: set[int] = field(default_factory=set)


class CopyRecorder:
    """``Expression.__deepcopy__`` wrapped: each top-level copy (one a copy is not already making)
    is timed around the original alone; in ``attribute`` mode its call site, pass, node count and
    source are recorded too (outside the timed part)."""

    def __init__(self, attribute: bool) -> None:
        import threading

        self.attribute = attribute
        self._local = threading.local()
        self.seconds = 0.0
        self.count = 0
        self.request: _Request | None = None
        self.records: list[Copy] = []
        #: (copy seconds, copies) of each request between begin() and end()
        self.per_request: list[tuple[float, int]] = []
        self._began = (0.0, 0)

    def install(self) -> Callable[[], None]:
        from sqlglot.expressions.core import Expression

        original = Expression.__deepcopy__
        recorder = self

        def __deepcopy__(node: Any, memo: Any) -> Any:  # noqa: N807 -- the method it wraps
            local = recorder._local
            if getattr(local, "depth", 0):
                return original(node, memo)
            local.depth = 1
            began = time.perf_counter()
            try:
                made = original(node, memo)
            finally:
                local.depth = 0
            elapsed = time.perf_counter() - began
            recorder.seconds += elapsed
            recorder.count += 1
            if recorder.attribute and recorder.request is not None:
                recorder._attribute(node, made, elapsed)
            return made

        Expression.__deepcopy__ = __deepcopy__  # type: ignore[method-assign]

        def uninstall() -> None:
            Expression.__deepcopy__ = original  # type: ignore[method-assign]

        return uninstall

    def _attribute(self, node: Any, made: Any, elapsed: float) -> None:
        request = self.request
        assert request is not None
        frame = sys._getframe(2)
        entry = "copy.deepcopy"
        while frame is not None and (
            frame.f_code.co_filename in _SKIP_FILES or _is_sqlglot(frame.f_code.co_filename)
        ):
            if _is_sqlglot(frame.f_code.co_filename):
                entry = f"{_short(frame.f_code.co_filename)}:{frame.f_code.co_name}"
            frame = frame.f_back
        if frame is None:
            site, stage = "<none>", "<none>"
        else:
            code = frame.f_code
            site = f"{_short(code.co_filename)}:{frame.f_lineno} {code.co_name}"
            stage = ""
            walk = frame
            while walk is not None and not stage:
                stage = PASSES.get(walk.f_code.co_name, "")
                walk = walk.f_back
            stage = stage or f"other ({_short(code.co_filename)})"
        nodes = sum(1 for _ in made.walk())
        record = Copy(
            seconds=elapsed,
            nodes=nodes,
            site=site,
            entry=entry,
            stage=stage,
            source="shared" if id(node) in request.preexisting_ids else "owned",
            source_type=type(node).__name__,
            copy_of_copy=id(node) in request.copy_ids,
        )
        request.made.append((node, made, record))
        request.copy_ids.add(id(made))

    def begin(self) -> None:
        self._began = (self.seconds, self.count)
        if self.attribute:
            gc.collect()
            from sqlglot.expressions.core import Expr

            alive = [o for o in gc.get_objects() if isinstance(o, Expr)]
            self.request = _Request(preexisting=alive, preexisting_ids={id(o) for o in alive})

    def end(self) -> None:
        """Close the request. A tree it made and copied is kept when something other than the
        tree itself (and this recorder) still holds the tree's root once the request is over: a
        kept plan, a memo, the model. Otherwise it dies with the request."""
        seconds, count = self._began
        self.per_request.append((self.seconds - seconds, self.count - count))
        request = self.request
        if request is None:
            return
        self.request = None
        gc.collect()
        owned = [
            (source, record) for source, _made, record in request.made if record.source == "owned"
        ]
        roots = {id(root): root for root in (_root(source) for source, _ in owned)}
        held = _held_from_outside(roots, request, owned)
        for source, record in owned:
            record.source = "owned-kept" if id(_root(source)) in held else "owned-discarded"
        self.records.extend(record for _s, _m, record in request.made)


def _root(node: Any) -> Any:
    while node.parent is not None:
        node = node.parent
    return node


def _held_from_outside(roots: dict[int, Any], request: _Request, owned: list) -> set[int]:
    """The ids of ``roots`` something holds besides their own trees and the recorder: one pass
    over every referrer of any of them."""
    if not roots:
        return set()
    import types

    mine = {id(request.made), id(request.preexisting), id(roots), id(owned)} | {
        id(entry) for entry in (*request.made, *owned)
    }
    held: set[int] = set()
    for referrer in gc.get_referrers(*roots.values()):
        if id(referrer) in mine or isinstance(referrer, types.FrameType):
            continue
        for referent in gc.get_referents(referrer):
            rid = id(referent)
            if rid not in roots or rid in held:
                continue
            # A node of the tree itself (a child's parent pointer) is not a holder.
            if getattr(referrer, "parent", None) is referent and _root(referrer) is referent:
                continue
            held.add(rid)
    return held


# --- one engine's run ----------------------------------------------------------------------------


def clear_plan_caches(state: Any) -> None:
    """Cold: no kept plan, routing decision or translation, and every provisa/sqlglot memo empty
    (as bench_compile clears them). The model build (surfaces, label maps) stays."""
    state.compiled_query_cache.clear()
    state.routing_cache.clear()
    for held in gc.get_objects():
        if isinstance(held, functools._lru_cache_wrapper) and getattr(
            held, "__module__", ""
        ).startswith(("provisa", "sqlglot")):
            held.cache_clear()


async def _one(state: Any, request: Request, cold: bool) -> float:
    if cold:
        clear_plan_caches(state)
    began = time.perf_counter()
    planned = await PLANNERS[request.door](request.text, request.params)
    elapsed = time.perf_counter() - began
    del planned
    return elapsed


async def _series(state: Any, request: Request, cold: bool, reps: int, around=None) -> list[float]:
    """``reps`` requests, each cold or each warm (a warm series is primed by one request first)."""
    if not cold:
        await _one(state, request, cold=False)
    out = []
    for _ in range(reps):
        if around is not None:
            around.begin()
        out.append(await _one(state, request, cold))
        if around is not None:
            around.end()
    return out


def _median(values: list[float] | list[int]) -> float:
    return statistics.median(values) if values else 0.0


async def run_engine(reps: int, pstats_path: Path | None) -> dict:
    from provisa.core.connection_loop import _InlineExecutor

    # As pgwire/Bolt run a request: on its connection's thread, off-loop work inline (REQ-1882).
    asyncio.get_running_loop().set_default_executor(_InlineExecutor())
    state = build_state()
    install_stops()
    requests = bench_requests()
    cells: dict[str, dict] = {}
    for request in requests:
        cell: dict[str, Any] = {"query": request.query, "door": request.door}
        planned = await PLANNERS[request.door](request.text, request.params)
        cell["plan"] = describe(planned)
        del planned
        for mode, cold in (("cold", True), ("warm", False)):
            baseline = await _series(state, request, cold, reps)
            light = CopyRecorder(attribute=False)
            uninstall = light.install()
            try:
                timed = await _series(state, request, cold, reps, around=light)
            finally:
                uninstall()
            attributed = CopyRecorder(attribute=True)
            uninstall = attributed.install()
            try:
                await _series(state, request, cold, 1, around=attributed)
            finally:
                uninstall()
            cell[mode] = {
                "baseline_ms": _median(baseline) * 1e3,
                "instrumented_ms": _median(timed) * 1e3,
                "copies": _median([n for _s, n in light.per_request]),
                # The median request's: a collection that lands inside one copy is not copying.
                "copy_ms": _median([secs for secs, _n in light.per_request]) * 1e3,
                "records": [r.__dict__ for r in attributed.records],
            }
        cells[request.key] = cell
    out: dict[str, Any] = {
        "engine": os.environ["PROVISA_ENGINE"],
        "reps": reps,
        "commit": subprocess.run(
            ["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True
        ).stdout.strip(),
        "python": sys.version.split()[0],
        "cells": cells,
    }
    if pstats_path is not None:
        import cProfile

        profiler = cProfile.Profile()
        profiler.enable()
        for request in requests:
            await _series(state, request, True, reps)
            await _series(state, request, False, reps)
        profiler.disable()
        profiler.dump_stats(pstats_path)
        out["pstats"] = str(pstats_path)
        out["cprofile"] = cprofile_copy_share(pstats_path)
    return out


def cprofile_copy_share(path: Path) -> dict:
    """From a cProfile of the run: the time in sqlglot's ``Expression.__deepcopy__`` (cumulative,
    its recursive calls counted once) against the time of the front doors' planning."""
    import pstats

    stats = pstats.Stats(str(path))
    raw: dict[Any, Any] = stats.stats  # type: ignore[attr-defined]
    deepcopy = planning = 0.0
    calls = 0
    callers: Counter[str] = Counter()
    for (filename, line, name), (cc, _nc, _tt, ct, who) in raw.items():
        if name == "__deepcopy__" and filename.endswith(
            f"sqlglot{os.sep}expressions{os.sep}core.py"
        ):
            deepcopy += ct
            calls += cc
            for (cfile, cline, cname), (_c1, _c2, _t1, cct) in who.items():
                callers[f"{_short(cfile)}:{cline} {cname}"] += cct
        if name in ("plan_sql", "plan_graphql", "plan_cypher") and filename == __file__:
            planning += ct
    return {
        "deepcopy_s": deepcopy,
        "deepcopy_primitive_calls": calls,
        "planning_s": planning,
        "share": deepcopy / planning if planning else 0.0,
        "top_callers": callers.most_common(10),
    }


# --- the report ----------------------------------------------------------------------------------


def _cell_summary(mode: dict) -> dict:
    records = mode["records"]
    seconds = sum(r["seconds"] for r in records) or 1e-12
    avoidable = sum(r["seconds"] for r in records if r["source"] == "owned-discarded")
    return {
        "baseline_ms": mode["baseline_ms"],
        "copies": mode["copies"],
        "nodes": sum(r["nodes"] for r in records),
        "copy_ms": mode["copy_ms"],
        "share": mode["copy_ms"] / mode["baseline_ms"] if mode["baseline_ms"] else 0.0,
        "avoidable_ms": mode["copy_ms"] * avoidable / seconds,
        "by_source": Counter(r["source"] for r in records),
    }


def _pct(value: float) -> str:
    return f"{value:.1%}"


def report(paths: list[Path]) -> str:
    runs = [json.loads(p.read_text()) for p in paths]
    lines: list[str] = []
    add = lines.append
    for run in runs:
        add(f"\n### Engine `{run['engine']}` (commit {run['commit'][:10]}, {run['reps']} reps)\n")
        add(
            "| query | door | route | mode | plan ms | copies | nodes copied | copy ms | copy share "
            "| shared / kept / discarded | avoidable ms |"
        )
        add("|---|---|---|---|---|---|---|---|---|---|---|")
        for cell in run["cells"].values():
            for mode in ("cold", "warm"):
                s = _cell_summary(cell[mode])
                src = s["by_source"]
                add(
                    f"| {cell['query']} | {cell['door']} | {cell['plan']['route']} | {mode} "
                    f"| {s['baseline_ms']:.2f} | {s['copies']:.0f} | {s['nodes']} "
                    f"| {s['copy_ms']:.3f} | {_pct(s['share'])} "
                    f"| {src['shared']} / {src['owned-kept']} / {src['owned-discarded']} "
                    f"| {s['avoidable_ms']:.3f} |"
                )
        add("\nPer front door (mean over its queries):\n")
        add(
            "| door | mode | plan ms | copies | nodes copied | copy ms | copy share | avoidable ms |"
        )
        add("|---|---|---|---|---|---|---|---|")
        for door in DOORS:
            for mode in ("cold", "warm"):
                summaries = [
                    _cell_summary(c[mode]) for c in run["cells"].values() if c["door"] == door
                ]
                if not summaries:
                    continue
                n = len(summaries)
                plan = sum(s["baseline_ms"] for s in summaries) / n
                copy_ms = sum(s["copy_ms"] for s in summaries) / n
                add(
                    f"| {door} | {mode} | {plan:.2f} "
                    f"| {sum(s['copies'] for s in summaries) / n:.1f} "
                    f"| {sum(s['nodes'] for s in summaries) / n:.0f} | {copy_ms:.3f} "
                    f"| {_pct(copy_ms / plan if plan else 0.0)} "
                    f"| {sum(s['avoidable_ms'] for s in summaries) / n:.3f} |"
                )
        if "cprofile" in run:
            cp = run["cprofile"]
            add(
                f"\ncProfile cross-check: `Expression.__deepcopy__` cumulative {cp['deepcopy_s']:.3f} s "
                f"of {cp['planning_s']:.3f} s planning ({_pct(cp['share'])}, under the profiler's "
                f"own overhead), {cp['deepcopy_primitive_calls']} top-level calls.\n"
            )
    for run in runs:
        add(_warm_sites(run))
    add(_grouped(runs, "entry", "sqlglot entry (how the copy was asked for)"))
    add(_grouped(runs, "stage", "pass"))
    add(_avoidable_by_query(runs))
    add(_sites(runs))
    return "\n".join(lines)


def _warm_sites(run: dict) -> str:
    """The copies a warm request (a kept plan answering) still makes, on one engine."""
    seconds: Counter[tuple[str, str, str]] = Counter()
    count: Counter[tuple[str, str, str]] = Counter()
    cells: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    for key, cell in run["cells"].items():
        for r in cell["warm"]["records"]:
            k = (r["site"], r["entry"], r["source"])
            seconds[k] += r["seconds"]
            count[k] += 1
            cells[k].add(key)
    out = [
        f"\n### Copies left on the warm path, engine `{run['engine']}` (one request per cell)\n",
        "| call site | sqlglot entry | source | copies | copy ms | cells |",
        "|---|---|---|---|---|---|",
    ]
    for k, secs in seconds.most_common():
        out.append(
            f"| `{k[0]}` | {k[1]} | {k[2]} | {count[k]} | {secs * 1e3:.3f} | {len(cells[k])} |"
        )
    return "\n".join(out)


def _grouped(runs: list[dict], key: str, title: str) -> str:
    """Copy time and count by ``key`` of the attributed copies (cold requests), split by source."""
    seconds: Counter[str] = Counter()
    count: Counter[str] = Counter()
    split: dict[str, Counter[str]] = defaultdict(Counter)
    for run in runs:
        for cell in run["cells"].values():
            for r in cell["cold"]["records"]:
                seconds[r[key]] += r["seconds"]
                count[r[key]] += 1
                split[r[key]][r["source"]] += r["seconds"]
    total = sum(seconds.values()) or 1e-12
    out = [
        f"\n### By {title}, cold requests, all engines\n",
        f"| {key} | copies | copy ms | share | shared ms | kept ms | discarded (avoidable) ms |",
        "|---|---|---|---|---|---|---|",
    ]
    for name, secs in seconds.most_common():
        d = split[name]
        out.append(
            f"| {name} | {count[name]} | {secs * 1e3:.2f} | {_pct(secs / total)} "
            f"| {d['shared'] * 1e3:.2f} | {d['owned-kept'] * 1e3:.2f} "
            f"| {d['owned-discarded'] * 1e3:.2f} |"
        )
    return "\n".join(out)


def _avoidable_by_query(runs: list[dict]) -> str:
    """Per query and door, the avoidable copy time of one cold request on each engine."""
    rows: dict[str, dict[str, float]] = defaultdict(dict)
    totals: dict[str, dict[str, float]] = defaultdict(dict)
    for run in runs:
        for key, cell in run["cells"].items():
            s = _cell_summary(cell["cold"])
            rows[key][run["engine"]] = s["avoidable_ms"]
            totals[key][run["engine"]] = s["copy_ms"]
    engines = [run["engine"] for run in runs]
    out = [
        "\n### Avoidable copy time per cold request, ms (avoidable / all copying)\n",
        "| query / door | " + " | ".join(engines) + " |",
        "|---|" + "---|" * len(engines),
    ]
    for key in rows:
        out.append(
            f"| {key} | "
            + " | ".join(f"{rows[key][e]:.2f} / {totals[key][e]:.2f}" for e in engines)
            + " |"
        )
    return "\n".join(out)


def _sites(runs: list[dict], top: int = 15) -> str:
    """The call sites by copy time over every engine, query, door and mode (one attributed
    request each), with the pass enclosing them, the sqlglot entry and the source split."""
    seconds: Counter[str] = Counter()
    count: Counter[str] = Counter()
    nodes: Counter[str] = Counter()
    detail: dict[str, Counter[str]] = defaultdict(Counter)
    for run in runs:
        for cell in run["cells"].values():
            for mode in ("cold", "warm"):
                for r in cell[mode]["records"]:
                    site = r["site"]
                    seconds[site] += r["seconds"]
                    count[site] += 1
                    nodes[site] += r["nodes"]
                    detail[site][f"stage={r['stage']}"] += 1
                    detail[site][f"entry={r['entry']}"] += 1
                    detail[site][f"source={r['source']}"] += 1
                    if r["copy_of_copy"]:
                        detail[site]["copy_of_copy"] += 1
    total = sum(seconds.values()) or 1e-12
    out = [
        f"\n### Top {top} call sites by copy time (all engines, doors, cold and warm)\n",
        "| # | call site | copy ms | share | copies | nodes | pass | sqlglot entry "
        "| shared / kept / discarded | copy of a copy |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for i, (site, secs) in enumerate(seconds.most_common(top), start=1):
        d = detail[site]

        def most(prefix: str, d: Counter[str] = d) -> str:
            found = [(k[len(prefix) :], v) for k, v in d.items() if k.startswith(prefix)]
            return ", ".join(f"{k} ({v})" for k, v in sorted(found, key=lambda kv: -kv[1])[:2])

        out.append(
            f"| {i} | `{site}` | {secs * 1e3:.3f} | {_pct(secs / total)} | {count[site]} "
            f"| {nodes[site]} | {most('stage=')} | {most('entry=')} "
            f"| {d['source=shared']} / {d['source=owned-kept']} / {d['source=owned-discarded']} "
            f"| {d['copy_of_copy']} |"
        )
    return "\n".join(out)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("run", help="one engine ($PROVISA_ENGINE or --engine)")
    one.add_argument("--engine", choices=ENGINES, required=True)
    one.add_argument("--out", type=Path, required=True)
    one.add_argument("--reps", type=int, default=15)
    one.add_argument("--pstats", type=Path)
    every = commands.add_parser("run-all", help="every engine, one process each")
    every.add_argument("--out-dir", type=Path, required=True)
    every.add_argument("--reps", type=int, default=15)
    rep = commands.add_parser("report", help="markdown tables from run outputs")
    rep.add_argument("paths", type=Path, nargs="+")
    args = parser.parse_args(argv)
    if args.command == "run":
        if os.environ.get("PROVISA_ENGINE") != args.engine:
            raise SystemExit("run in a process whose PROVISA_ENGINE is the engine (run-all does)")
        sys.path.insert(0, str(REPO))
        result = asyncio.run(run_engine(args.reps, args.pstats))
        args.out.write_text(json.dumps(result, indent=1))
        return 0
    if args.command == "run-all":
        args.out_dir.mkdir(parents=True, exist_ok=True)
        for engine in ENGINES:
            subprocess.run(
                [
                    sys.executable,
                    __file__,
                    "run",
                    "--engine",
                    engine,
                    "--reps",
                    str(args.reps),
                    "--out",
                    str(args.out_dir / f"{engine}.json"),
                    "--pstats",
                    str(args.out_dir / f"{engine}.pstats"),
                ],
                env={**os.environ, "PROVISA_ENGINE": engine},
                check=True,
            )
        return 0
    print(report(args.paths))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
