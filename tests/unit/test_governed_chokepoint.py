# Copyright (c) 2026 Kenneth Stott
# Canary: 2a7f9c14-6d3b-4e81-9f02-7c5a1e8b3d6f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SECURITY: the single governed-execution chokepoint (one pipeline).

The platform's core safety claim is that EVERY byte of data returned to any client
passed through the one governance pipeline — RLS, column masking, column visibility,
write ACL. If a code path could route around it, an attacker (or an accidental
"second pipeline") could egress ungoverned data: unmasked columns, other tenants'
rows. This module makes that claim ENFORCED, two complementary ways:

  1. Runtime (round-trip stamp) — the TOP of the pipeline mints an unforgeable
     capability stamp for every plan; the terminal (_execute_plan) refuses to run
     any plan it did not itself stamp. You can only ask the pipeline whether an
     output came from it; nothing else can mint or forge a stamp. A hand-crafted /
     side-door / replayed-un-minted plan is rejected before a single row is read.

  2. Static (parallel-pipeline ratchet) — a "second pipeline" is characterised by
     CO-LOCATING routing (decide_route) + governance (apply_governance) + execution.
     Exactly one module may do that (the real pipeline); the GraphQL path is a known,
     documented exception pending its own collapse. A NEW module that co-locates the
     signature (a resurrected _compile_govern_execute) fails this test by name.
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from provisa.cache.store import NoopCacheStore
from provisa.executor.result import QueryResult
from provisa.pgwire import _pipeline
from provisa.pgwire._pipeline import _Plan, _mint_stamp, require_governed_plan, stamp_is_valid
from provisa.transpiler.router import Route
import sqlglot
from provisa.transpiler.bind_style import BoundStatement
from tests.helpers import RendersTrees, engine_statement

_REPO_ROOT = Path(__file__).resolve().parents[2]
_PROVISA = _REPO_ROOT / "provisa"


# --------------------------------------------------------------------------- #
# 1. Runtime: the round-trip stamp — an un-minted plan cannot execute.
# --------------------------------------------------------------------------- #
def test_stamp_mint_is_valid_and_forgery_is_not():
    minted = _mint_stamp()
    assert stamp_is_valid(minted) is True
    # A caller cannot forge or guess a stamp — the token space is 256-bit random and
    # membership is known only to the pipeline.
    assert stamp_is_valid("f" * 64) is False
    assert stamp_is_valid("") is False
    assert stamp_is_valid(None) is False


async def test_execute_plan_refuses_unstamped_plan():
    """An attacker/side-door that assembles a plan and calls the terminal directly is
    rejected — governed data cannot egress around the pipeline."""
    plan = _Plan(
        approval_asked=False,
        read_table_ids=(),
        route=Route.ENGINE,
        sql="SELECT 1",
        source_id="pg",
        dialect="trino",
        physical_sql="SELECT 1",
    )  # no stamp — not produced by the pipeline top
    with pytest.raises(PermissionError, match="ungoverned plan"):
        await _pipeline._execute_plan(plan, state=object())


async def test_execute_plan_refuses_forged_stamp():
    plan = _Plan(
        approval_asked=False,
        read_table_ids=(),
        route=Route.ENGINE,
        sql="SELECT 1",
        source_id="pg",
        dialect="trino",
        physical_sql="SELECT 1",
        stamp="f" * 64,
    )
    with pytest.raises(PermissionError, match="ungoverned plan"):
        await _pipeline._execute_plan(plan, state=object())


async def test_execute_plan_accepts_pipeline_minted_plan():
    """The round-trip: a plan carrying a stamp the pipeline itself minted passes the gate
    and executes. Proves the stamp is not merely a tripwire — the legitimate path works."""

    class _FakeEngine(RendersTrees):
        dialect = "trino"

        async def execute_engine(
            self, statement, params=None, session_hints=None, span_attrs=None, authorization=None
        ):
            # REQ-1760: the engine call carries the plan's own authorization, its stamp.
            from provisa.federation.execution_auth import verify_execution_authorization

            assert authorization is not None and authorization.stamp == plan.stamp
            verify_execution_authorization(authorization, engine_statement(statement, self.dialect))
            return QueryResult(rows=[(1,)], column_names=["n"])

    class _FakeState:
        federation_engine = _FakeEngine()
        response_cache_store = NoopCacheStore()  # AppState always holds a store

    plan = _Plan(
        approval_asked=False,
        read_table_ids=(),
        route=Route.ENGINE,
        sql="SELECT 1",
        source_id="pg",
        dialect="trino",
        physical_sql="SELECT 1",
        physical_tree=sqlglot.parse_one("SELECT 1"),
        stamp=_mint_stamp(),
    )
    result = await _pipeline._execute_plan(plan, state=_FakeState())
    assert result.rows == [(1,)]


# --------------------------------------------------------------------------- #
# 2. Static: no NEW parallel pipeline may be introduced.
# --------------------------------------------------------------------------- #
# A parallel pipeline is a module that CALLS both decide_route (routing) and
# apply_governance (governance) — i.e. re-assembles the govern+route step outside the
# one pipeline. Internal subsystems (mv refresh, discovery, cache) execute engine SQL
# but never route+govern, so they are not flagged. This is a RATCHET: extend the
# allowlist only by collapsing the entry onto the one pipeline, never by adding to it.
_ALLOWED_ROUTE_AND_GOVERN = {
    "provisa/pgwire/_pipeline.py",  # THE one governed pipeline
    # KNOWN DEBT: the GraphQL endpoint assembles its own govern+route+execute. It is a
    # parallel pipeline slated for the same collapse _compile_govern_execute got. Do NOT
    # add new entries here — collapse them onto _govern_and_route/_execute_plan instead.
    "provisa/api/data/endpoint.py",
}


def _calls_symbol(tree: ast.AST, name: str) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id == name:
                return True
            if isinstance(fn, ast.Attribute) and fn.attr == name:
                return True
    return False


def test_direct_engine_execution_verifies_the_stamp():
    """require_governed_plan is the shared last-moment gate: it rejects an un-minted plan and admits a
    pipeline-minted one. _execute_plan is not the only terminal — the Arrow/streaming sinks call this
    directly before executing plan SQL, so no terminal can run an ungoverned plan (REQ-1176)."""
    unstamped = _Plan(
        approval_asked=False,
        read_table_ids=(),
        route=Route.ENGINE,
        sql="x",
        source_id="pg",
        dialect="trino",
        physical_sql="x",
    )
    with pytest.raises(PermissionError, match="ungoverned plan"):
        require_governed_plan(unstamped)
    unstamped.stamp = "f" * 64
    with pytest.raises(PermissionError, match="ungoverned plan"):
        require_governed_plan(unstamped)
    unstamped.stamp = _mint_stamp()
    require_governed_plan(unstamped)  # a pipeline-minted plan is admitted


# Every engine terminal runs SQL directly on the engine, so EVERY call names what authorizes it
# (REQ-1760, REQ-2302): the call site passes ``authorization=`` and the terminal verifies it. A call
# that omits it is refused at run time; this names it before it runs. ``EngineRuntime.execute`` hands
# its own caller's on. A terminal handed to another call (``asyncio.to_thread``) is that call's.
_ENGINE_TERMINALS = frozenset(
    {
        "execute_engine",
        "execute_engine_sync",
        "execute_engine_arrow",
        "execute_engine_stream",
        "execute_engine_read",
        "execute_pg_engine_passthrough",
        "ctas_redirect",
        "write_result_file",
    }
)
# The backend's own methods of the same names, which the runtime's terminals call once verified.
_BEHIND_THE_TERMINAL = {"provisa/federation/runtime.py"}


def _unauthorized_engine_calls(tree: ast.AST) -> list[int]:
    """The lines that run, or hand on to be run, an engine terminal with no ``authorization=``."""
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        runs = [node.func, *node.args]
        if any(isinstance(n, ast.Attribute) and n.attr in _ENGINE_TERMINALS for n in runs):
            if not any(kw.arg == "authorization" for kw in node.keywords):
                found.append(node.lineno)
    return found


def test_every_engine_call_names_what_authorizes_it():
    offenders = {}
    for path in _PROVISA.rglob("*.py"):
        rel = path.relative_to(_REPO_ROOT).as_posix()
        text = path.read_text()
        if rel in _BEHIND_THE_TERMINAL or not any(name in text for name in _ENGINE_TERMINALS):
            continue
        if lines := _unauthorized_engine_calls(ast.parse(text)):
            offenders[rel] = lines
    assert not offenders, (
        f"These engine calls name no authorization, so the engine refuses them: {offenders}. Pass a "
        "governed plan's (plan_authorization), run the system's own statement pinned "
        "(run_as_system), or read the catalog (catalog_read_auth)."
    )


def test_no_new_parallel_governed_pipeline():
    offenders = []
    for path in _PROVISA.rglob("*.py"):
        rel = path.relative_to(_REPO_ROOT).as_posix()
        tree = ast.parse(path.read_text())
        if _calls_symbol(tree, "decide_route") and _calls_symbol(tree, "apply_governance"):
            if rel not in _ALLOWED_ROUTE_AND_GOVERN:
                offenders.append(rel)
    assert not offenders, (
        "New parallel governed pipeline(s) detected — these modules co-locate routing "
        "(decide_route) and governance (apply_governance) instead of routing through the one "
        f"pipeline (_govern_and_route / _execute_plan): {offenders}. Collapse them onto the "
        "chokepoint; do not add them to the allowlist."
    )


def test_an_unauthorized_engine_call_is_found_however_it_is_made():
    bare = ast.parse("engine.execute_engine_stream(s)\n")
    handed = ast.parse("asyncio.to_thread(engine.execute_engine_sync, s)\n")
    mixed = ast.parse(
        "engine.execute_engine_stream(s, authorization=a)\nengine.execute_engine_arrow(s)\n"
    )
    authed = ast.parse(
        "engine.execute_engine(s, authorization=a)\n"
        "asyncio.to_thread(engine.execute_engine_sync, s, authorization=a)\n"
    )
    assert _unauthorized_engine_calls(bare) == [1]
    assert _unauthorized_engine_calls(handed) == [1]
    assert _unauthorized_engine_calls(mixed) == [2]
    assert _unauthorized_engine_calls(authed) == []


# --------------------------------------------------------------------------- #
# 3. Runtime: each engine terminal verifies what authorizes the call (REQ-2302).
# --------------------------------------------------------------------------- #
class _Ran(Exception):
    """The engine ran the statement: the terminal let it through."""


class _Backend:
    """A DuckDB-dialect backend whose every terminal says it was reached."""

    dialect = "duckdb"

    def __init__(self) -> None:
        self.ran: list[str] = []

    def bound_physical(self, tree, values, *, wrap=None):
        from provisa.transpiler.bind_style import DIALECT
        from provisa.transpiler.transpile import Lowered

        return Lowered(tree, self.dialect).bound(DIALECT, values, wrap=wrap)

    async def execute(self, _state, statement, **_kw):
        raise _Ran(statement.text)

    def _run(self, _state, statement, *_a, **_kw):
        raise _Ran(getattr(statement, "text", statement))

    execute_sync = execute_arrow = execute_stream = execute_read = _run
    ctas_redirect = write_result_file = _run


def _runtime():
    from provisa.federation.runtime import EngineRuntime

    rt = EngineRuntime.__new__(EngineRuntime)
    rt.require = lambda _cap: None  # type: ignore[method-assign]
    rt._backend = _Backend()  # type: ignore[attr-defined]
    rt.engine = None  # type: ignore[assignment]
    rt._state = SimpleNamespace(source_types={})  # type: ignore[attr-defined] -- no sources
    return rt


async def _call(terminal: str, statement, **kw):
    """Run ``statement`` (DuckDB SQL) on the named terminal of a runtime."""
    rt = _runtime()
    tree = sqlglot.parse_one(statement, read="duckdb")
    if terminal == "execute_engine":
        return await rt.execute_engine(tree, **kw)
    if terminal == "execute_engine_read":
        return rt.execute_engine_read(tree, kept=True, **kw)
    return getattr(rt, terminal)(tree, **kw)


_READ_TERMINALS = (
    "execute_engine",
    "execute_engine_sync",
    "execute_engine_arrow",
    "execute_engine_stream",
    "execute_engine_read",
)


@pytest.mark.parametrize("terminal", _READ_TERMINALS)
async def test_an_engine_call_with_no_authorization_is_refused(terminal):
    with pytest.raises(PermissionError, match="no authorization"):
        await _call(terminal, "SELECT 1")


@pytest.mark.parametrize("terminal", _READ_TERMINALS)
async def test_a_governed_stamp_admits_and_a_forged_one_does_not(terminal):
    from provisa.federation.execution_auth import GovernedPlanAuth

    with pytest.raises(_Ran):
        await _call(terminal, "SELECT 1", authorization=GovernedPlanAuth(_mint_stamp()))
    with pytest.raises(PermissionError, match="governed-plan stamp"):
        await _call(terminal, "SELECT 1", authorization=GovernedPlanAuth("f" * 64))


@pytest.mark.parametrize("terminal", _READ_TERMINALS)
async def test_a_system_authorization_runs_its_one_statement_alone(terminal):
    from provisa.federation.execution_auth import SystemAuth, system_auth

    with pytest.raises(_Ran):
        await _call(terminal, "SELECT 1", authorization=system_auth("t", "SELECT 1"))
    with pytest.raises(PermissionError, match="does not match the authorized definition"):
        await _call(terminal, "SELECT 2", authorization=system_auth("t", "SELECT 1"))
    with pytest.raises(PermissionError, match="system authorization token"):
        await _call(terminal, "SELECT 1", authorization=SystemAuth("forged", "t", "SELECT 1"))


def test_a_system_authorization_cannot_be_made_without_its_statement():
    from provisa.federation.execution_auth import SystemAuth, system_auth

    with pytest.raises(TypeError):
        system_auth("t")  # pyright: ignore[reportCallIssue]
    with pytest.raises(TypeError):
        SystemAuth("token", "t")  # pyright: ignore[reportCallIssue]


@pytest.mark.parametrize("terminal", ["ctas_redirect", "write_result_file"])
def test_a_result_is_written_out_for_a_governed_plan_alone(terminal):
    """A result file is a query response: the system's own authorization does not write one."""
    from provisa.federation.execution_auth import GovernedPlanAuth, system_auth

    run = getattr(_runtime(), terminal)
    # ctas_redirect runs a physical tree with its values; write_result_file a written statement.
    statement = (
        sqlglot.parse_one("SELECT 1", read="duckdb")
        if terminal == "ctas_redirect"
        else BoundStatement("SELECT 1", (), None)
    )
    for refused in (None, system_auth("t", "SELECT 1"), GovernedPlanAuth("f" * 64)):
        with pytest.raises(PermissionError):
            run(statement, "parquet", (), authorization=refused)
    with pytest.raises(_Ran):
        run(statement, "parquet", (), authorization=GovernedPlanAuth(_mint_stamp()))


_CATALOG_READS = [
    "SELECT table_name FROM \"cat\".information_schema.tables WHERE table_schema = 's'",
    "SELECT lower(c.column_name) FROM INFORMATION_SCHEMA.columns c "
    "JOIN information_schema.key_column_usage k ON c.column_name = k.column_name",
    "SELECT relname FROM pg_catalog.pg_class",
    "SELECT table_name FROM information_schema.tables "
    "UNION ALL SELECT table_name FROM information_schema.views",
    "SHOW TABLES",
    "DESCRIBE orders",
]


@pytest.mark.parametrize("sql", _CATALOG_READS)
async def test_a_catalog_read_is_admitted(sql):
    from provisa.federation.execution_auth import catalog_read_auth

    with pytest.raises(_Ran):
        await _call("execute_engine", sql, authorization=catalog_read_auth("t"))


_NOT_CATALOG_READS = [
    "SELECT * FROM orders",
    'SELECT * FROM "cat".public.orders',
    # a role-gated table reached beside, under or through a catalog object
    "SELECT * FROM information_schema.tables t, public.orders o",
    "SELECT * FROM information_schema.tables WHERE table_name IN (SELECT name FROM s.people)",
    "SELECT table_name FROM information_schema.tables UNION ALL SELECT name FROM s.people",
    "WITH t AS (SELECT * FROM s.people) SELECT * FROM t",
    # a table named as the catalog's, in no catalog schema
    "SELECT * FROM public.information_schema",
    'SELECT * FROM information_schema.public."tables"',
    "SELECT * FROM read_csv('/etc/passwd')",
    "SELECT * FROM information_schema.tables, read_csv('/etc/passwd')",
    "SELECT pg_terminate_backend(1) FROM pg_catalog.pg_class",
    "SELECT 1",
    # not a read
    "DELETE FROM information_schema.tables",
    "INSERT INTO s.t SELECT table_name FROM information_schema.tables",
    "CREATE TABLE s.t AS SELECT table_name FROM information_schema.tables",
    "DROP TABLE orders",
    "ANALYZE orders",
    "DESCRIBE SELECT * FROM orders",
]


@pytest.mark.parametrize("sql", _NOT_CATALOG_READS)
async def test_a_catalog_read_authorizes_nothing_else(sql):
    from provisa.federation.execution_auth import catalog_read_auth

    with pytest.raises(PermissionError, match="authorized to read the catalog alone"):
        await _call("execute_engine", sql, authorization=catalog_read_auth("t"))


def _on_trino(sql: str) -> BoundStatement:
    """``sql`` as the Trino engine writes its own SQL for its driver: under EXECUTE IMMEDIATE's
    writer node, and for a physical tree under its routines' too."""
    import sqlglot

    from provisa.federation.engine import build_trino_engine
    from provisa.transpiler.sqlglot_nodes import RoutinesHead

    tree = RoutinesHead(this=sqlglot.parse_one(sql, read="trino"))
    return build_trino_engine().backend.bound_physical(tree, ())


@pytest.mark.parametrize("sql", _CATALOG_READS)
def test_a_catalog_read_is_admitted_as_trino_writes_it(sql):
    from provisa.federation.execution_auth import catalog_read_auth, verify_execution_authorization

    verify_execution_authorization(catalog_read_auth("t"), _on_trino(sql))


@pytest.mark.parametrize("sql", _NOT_CATALOG_READS)
def test_a_catalog_read_authorizes_nothing_else_as_trino_writes_it(sql):
    from provisa.federation.execution_auth import catalog_read_auth, verify_execution_authorization

    with pytest.raises(PermissionError, match="authorized to read the catalog alone"):
        verify_execution_authorization(catalog_read_auth("t"), _on_trino(sql))


async def test_a_forged_catalog_read_is_refused():
    from provisa.federation.execution_auth import CatalogReadAuth

    with pytest.raises(PermissionError, match="catalog-read token"):
        await _call("execute_engine", "SHOW TABLES", authorization=CatalogReadAuth("f" * 64, "t"))
