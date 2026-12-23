# Copyright (c) 2026 Kenneth Stott
# Canary: 55cee4f8-9350-402c-b45d-df22c24b19c7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The audit write the ONE governed pipeline performs (REQ-596, REQ-074, REQ-1386).

query_audit_log is the fact table every ops report view reads. Before this, no production path
wrote it — the pipeline governed and executed without ever appending a row, so the reports were
empty on a live install. These tests hold the write at the pipeline (never per transport), the
identity channel that carries the acting principal into it, and the once-per-statement guarantee.
"""

# Requirements: REQ-596, REQ-074, REQ-689, REQ-1386

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.region_launch import EU_US
import sqlglot

from provisa.audit.context import (
    audit_identity_scope,
    current_audit_identity,
    with_audit_identity,
)
from provisa.audit.pipeline import (
    PendingAudit,
    begin_audit,
    resolve_table_ids,
    write_audit,
    write_denial,
)

REPO = Path(__file__).resolve().parents[2]


@dataclass
class _Ctx:
    """Stands in for GovernanceContext — only table_map is read here."""

    table_map: dict[str, int]


def _gov(table_map: dict[str, int]):
    """A governance context resolving ``table_map``, enforcing nothing."""
    from provisa.compiler.stage2 import GovernanceContext

    gov = GovernanceContext()
    gov.table_map = dict(table_map)
    return gov


class _CapturingState:
    """An AppState stand-in whose tenant_db records the audit insert."""

    def __init__(self, org_id: str = "default") -> None:
        self.tenant_db = object()
        self.record_db = self.tenant_db
        self.org_id = org_id
        # REQ-1454: the audit seam meters the active hour against the control plane. None is the
        # single-tenant/desktop shape — no org registry, so nothing to meter — which is what these
        # tests exercise; the metering itself has its own suite.
        self.admin_db = None
        self.model_stamp = 1
        # REQ-826: no Hot-count store — these tests are about the audit row; counting has its
        # own (test_replica_hot.py, test_audit_writer.py).
        self.hot_counts = None
        # REQ-2077: no model store, so no role grant is marked used (test_role_grants.py).
        self.model_db = None
        # The model's tables, which the row names its table ids by.
        self.tables = [
            {"id": 7, "source_id": "sales-pg", "schema_name": "public", "table_name": "orders"},
            {"id": 9, "source_id": "sales-pg", "schema_name": "public", "table_name": "customers"},
            {"id": 12, "source_id": "hr-pg", "schema_name": "hr", "table_name": "salaries"},
        ]


@pytest.fixture
def captured(monkeypatch):
    """The rows the audit writer inserted. The write happens on the writer's thread
    (provisa.audit.writer), so a test waits for it with ``_audited``."""
    from provisa.encryption import NullEncryption

    rows: list[dict] = []

    async def _log_queries(pool, batch):  # noqa: ANN001
        rows.extend(batch)

    monkeypatch.setattr("provisa.audit.query_log.log_queries", _log_queries)
    monkeypatch.setattr("provisa.encryption.runtime.encryption_service", NullEncryption)
    return rows


def _audited(coro) -> None:
    """Run ``coro`` and wait until every audit record it enqueued is written."""
    from provisa.audit.writer import audit_writer_status, flush_audit

    try:
        asyncio.run(coro)
    finally:
        assert flush_audit(5.0), audit_writer_status()


# ------------------------------------------------------------------ table ids


def test_resolve_table_ids_uses_the_governance_table_map():
    """The ids recorded are the same registered_tables ids governance resolved — the ops
    usage spine (ops_table_usage) casts each element to BIGINT, so a name would break it."""
    tree = sqlglot.parse_one("SELECT * FROM sales.orders JOIN sales.customers USING (id)")
    ctx = _Ctx(table_map={"sales.orders": 7, "orders": 7, "sales.customers": 9, "customers": 9})
    assert resolve_table_ids(tree, ctx) == [7, 9]


def test_resolve_table_ids_skips_unregistered_references():
    """A CTE alias is not a registered table and contributes no usage row."""
    tree = sqlglot.parse_one("WITH t AS (SELECT * FROM sales.orders) SELECT * FROM t")
    ids = resolve_table_ids(tree, _Ctx(table_map={"sales.orders": 7, "orders": 7}))
    assert ids == [7]


def test_resolve_table_ids_deduplicates_a_self_join():
    tree = sqlglot.parse_one("SELECT * FROM sales.orders a JOIN sales.orders b ON a.id = b.id")
    assert resolve_table_ids(tree, _Ctx(table_map={"sales.orders": 7, "orders": 7})) == [7]


# ------------------------------------------------------------------ identity channel


def test_begin_audit_returns_none_without_an_acting_principal():
    """Startup seeding and materialization refreshes are not user queries: no identity is
    bound, so no row is opened — the pipeline must not invent a principal."""
    tree = sqlglot.parse_one("SELECT 1")
    assert begin_audit("SELECT 1", "analyst", tree, _gov({}), 1) is None


def test_begin_audit_records_the_bound_principal_and_surface():
    tree = sqlglot.parse_one("SELECT * FROM sales.orders")
    with audit_identity_scope("alice", "pgwire"):
        pending = begin_audit(
            "SELECT * FROM sales.orders", "analyst", tree, _gov({"sales.orders": 7, "orders": 7}), 4
        )
    assert pending is not None
    assert (pending.user_id, pending.surface, pending.role_id) == ("alice", "pgwire", "analyst")
    assert pending.table_ids == [7]
    assert pending.model_stamp == 4  # the stamp of the model it was governed under


def test_audit_identity_scope_restores_the_previous_binding():
    with audit_identity_scope("alice", "http"):
        with audit_identity_scope("bob", "grpc"):
            inner = current_audit_identity()
            assert inner is not None and inner.user_id == "bob"
        outer = current_audit_identity()
        assert outer is not None and outer.user_id == "alice"
    assert current_audit_identity() is None


def test_with_audit_identity_binds_inside_the_awaited_coroutine():
    """pgwire, Flight SQL, gRPC and the airport govern on the main loop from a worker thread via
    run_coroutine_threadsafe, which does NOT carry ContextVars across the thread boundary. The
    wrapper binds the principal where the coroutine actually runs."""

    async def _inner():
        ident = current_audit_identity()
        return None if ident is None else (ident.user_id, ident.surface)

    async def _main():
        return await with_audit_identity("carol", "flight", _inner())

    assert asyncio.run(_main()) == ("carol", "flight")
    assert current_audit_identity() is None


def test_with_audit_identity_unbinds_after_the_coroutine_raises():
    async def _boom():
        raise ValueError("terminal failed")

    async def _main():
        with pytest.raises(ValueError):
            await with_audit_identity("carol", "flight", _boom())
        return current_audit_identity()

    assert asyncio.run(_main()) is None


# ------------------------------------------------------------------ the write


def test_write_audit_appends_the_completed_statement(captured):
    pending = PendingAudit(
        user_id="alice",
        surface="pgwire",
        role_id="analyst",
        query_text="SELECT * FROM sales.orders",
        language="sql",
        table_ids=[7],
        started=0.0,
        model_stamp=1,
        enforced={},
    )
    _audited(write_audit(pending, 200, _CapturingState()))
    assert len(captured) == 1
    row = captured[0]
    assert row["user_id"] == "alice"
    assert row["role_id"] == "analyst"
    assert row["source"] == "pgwire"
    assert row["status_code"] == 200
    assert row["table_ids"] == [7]
    assert row["duration_ms"] >= 0
    assert row["tenant_id"] == "default"


def test_the_recorded_tenant_is_the_org_that_owns_the_row(captured):
    """The tenant IS the org (REQ-594). This read the meta-RLS ContextVar, which production sets
    nowhere, so every row landed with a NULL tenant and every ops report showed a NULL column."""
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org("kstott")
    try:
        _audited(
            write_audit(
                PendingAudit(
                    "alice", "http", "org_admin", "SELECT 1", [], 0.0, 1, {}, language="sql"
                ),
                200,
                _CapturingState(org_id="default"),
            )
        )
    finally:
        reset_current_org(token)
    assert captured[0]["tenant_id"] == "kstott"


def test_write_audit_on_a_none_record_writes_nothing(captured):
    _audited(write_audit(None, 200, _CapturingState()))
    assert captured == []


def test_write_audit_refuses_to_run_without_a_tenant_database(captured):
    """query_audit_log lives in org_<id>. No bound org runtime means the row would land in the
    wrong place (or nowhere) — that is a wiring defect, not something to swallow."""

    class _NoTenant:
        record_db = None
        org_id = "default"

    pending = PendingAudit("alice", "pgwire", "analyst", "SELECT 1", [], 0.0, 1, {}, language="sql")
    with pytest.raises(RuntimeError, match="record database"):
        _audited(write_audit(pending, 200, _NoTenant()))
    assert captured == []


def test_write_denial_records_a_403_with_the_refused_tables(captured):
    """policy_denials reads exactly these rows."""
    tree = sqlglot.parse_one("SELECT * FROM hr.salaries")
    with audit_identity_scope("mallory", "http"):
        _audited(
            write_denial(
                "SELECT * FROM hr.salaries",
                "analyst",
                tree,
                _Ctx({"hr.salaries": 12, "salaries": 12}),
                _CapturingState(),
            )
        )
    assert len(captured) == 1
    assert captured[0]["status_code"] == 403
    assert captured[0]["table_ids"] == [12]
    assert captured[0]["table_names"] == ["hr-pg.hr.salaries"]
    assert captured[0]["user_id"] == "mallory"


def test_write_denial_without_a_resolved_tree_records_no_tables(captured):
    """A statement refused before governance resolved anything (unknown role) touched no
    registered table — the row says so rather than guessing."""
    with audit_identity_scope("mallory", "http"):
        _audited(write_denial("SELECT 1", "ghost", None, None, _CapturingState()))
    assert len(captured) == 1
    assert captured[0]["table_ids"] == []


def test_the_denial_of_a_removed_set_of_roles_is_recorded_with_its_members(captured):
    """A set of roles acts as its meta-role, which a rebuild removes: the refusal of a request
    still acting as it is recorded, naming the roles it acted as."""
    from provisa.pgwire.governed_plan import ModelView
    from provisa.security.meta_role import meta_role_id
    from tests.role_state import RoleState

    acting = meta_role_id(("reader", "checker"))
    state = RoleState(contexts={}, **vars(_CapturingState()))
    assert acting not in state.meta_roles
    with audit_identity_scope("mallory", "http"):
        with pytest.raises(PermissionError, match="No schema for role"):
            ModelView(state, acting, "SELECT 1")
    _audited(asyncio.sleep(0))
    ((row),) = captured
    assert (row["role_id"], row["status_code"], row["query_text_enc"]) == (acting, 403, b"SELECT 1")
    assert row["enforced"] == {"acting_roles": ["checker", "reader"]}


def test_write_denial_without_an_identity_writes_nothing(captured):
    tree = sqlglot.parse_one("SELECT * FROM hr.salaries")
    _audited(
        write_denial("SELECT * FROM hr.salaries", "analyst", tree, _Ctx({}), _CapturingState())
    )
    assert captured == []


# ------------------------------------------------------------------ once per statement


def _plan_with_audit(pending: PendingAudit | None):
    from provisa.pgwire._pipeline import _Plan
    from provisa.transpiler.router import Route

    return _Plan(
        approval_asked=False,
        read_table_ids=(),
        route=Route.ENGINE,
        sql="SELECT 1",
        source_id="s",
        dialect="duckdb",
        audit=pending,
    )


def test_finalize_audit_writes_once_per_plan(captured):
    """The govern-then-stream surfaces finalize at their own terminal; a plan that also reaches
    _execute_plan must not produce a second row."""
    from provisa.pgwire._pipeline import finalize_audit

    plan = _plan_with_audit(
        PendingAudit("alice", "flight", "analyst", "SELECT 1", [], 0.0, 1, {}, language="sql")
    )

    async def _main():
        await finalize_audit(plan, 200, _CapturingState())
        await finalize_audit(plan, 500, _CapturingState())

    _audited(_main())
    assert len(captured) == 1
    assert captured[0]["status_code"] == 200


# ------------------------------------------------------------------ surface coverage


def _read(rel: str) -> str:
    return (REPO / rel).read_text()


@pytest.mark.parametrize(
    ("surface", "module", "marker"),
    [
        ("http", "provisa/auth/middleware.py", "audit_identity_scope"),
        ("pgwire", "provisa/pgwire/server.py", "with_audit_identity"),
        ("pgwire COPY", "provisa/pgwire/copy_handler.py", "with_audit_identity"),
        ("flight", "provisa/api/flight/server.py", "audit_identity_scope"),
        ("grpc", "provisa/grpc/auth.py", "set_audit_identity"),
        ("mcp", "provisa/api/mcp/server.py", "audit_identity_scope"),
        ("bolt", "provisa/bolt/session.py", "audit_identity_scope"),
        ("airport", "provisa/api/airport/query.py", "with_audit_identity"),
    ],
)
def test_every_caller_facing_surface_binds_an_acting_principal(surface, module, marker):
    """No identity bound means begin_audit returns None and the statement goes unaudited. A new
    surface that forgets to bind one silently drops itself out of every ops report."""
    assert marker in _read(module), f"{surface} does not bind an audit identity"


@pytest.mark.parametrize(
    ("surface", "module"),
    [
        ("pgwire", "provisa/pgwire/server.py"),
        ("pgwire COPY", "provisa/pgwire/copy_handler.py"),
        ("flight", "provisa/api/flight/server.py"),
        ("grpc", "provisa/grpc/server.py"),
        ("airport", "provisa/api/airport/query.py"),
    ],
)
def test_every_govern_then_stream_terminal_finalizes_its_audit(surface, module):
    """These surfaces drain the engine themselves and never reach _execute_plan, so they must
    write the row at their own terminal — otherwise their traffic never reaches the reports."""
    assert "finalize_audit" in _read(module), f"{surface} terminal never writes its audit row"


@pytest.mark.parametrize(
    ("surface", "module"),
    [
        ("cypher REST exec", "provisa/api/rest/cypher_exec.py"),
        ("cypher REST router", "provisa/api/rest/cypher_router.py"),
        ("bolt", "provisa/bolt/session.py"),
    ],
)
def test_cypher_reads_reach_the_one_terminal_that_audits_them(surface, module):
    """Cypher over HTTP and Bolt run no terminal of their own: their reads go through
    _execute_plan, which writes the audit row (REQ-074/REQ-1386)."""
    source = _read(module)
    assert "_execute_plan(" in source, f"{surface} does not execute through the pipeline"
    for terminal in ("_dispatch_execution", "_execute_with_api", "_execute_with_gql_remote"):
        assert terminal not in source, f"{surface} still runs its own terminal {terminal}"


def test_require_governed_plan_callers_are_the_known_surface_set():
    """Each require_governed_plan call outside the pipeline marks a govern-then-stream surface.
    A new one must be added to the finalize coverage above, not left silently unaudited."""
    import subprocess

    out = [
        path
        for path in subprocess.run(
            # The call-site spelling, not the bare name: a file that only MENTIONS
            # require_governed_plan in prose (e.g. execution_auth.py's REQ-1760 docstring,
            # documenting the invariant its own separate stamp_is_valid re-check relies on)
            # is not a govern-then-stream terminal and must not trip this check.
            ["grep", "-rln", "require_governed_plan(", "provisa"],
            cwd=REPO,
            capture_output=True,
            text=True,
            check=False,
        ).stdout.split()
        if path.endswith(".py")
    ]
    known = {
        "provisa/pgwire/_pipeline.py",
        "provisa/pgwire/server.py",
        "provisa/pgwire/copy_handler.py",
        # bolt's reads go through _execute_plan, which writes the audit row itself.
        "provisa/bolt/session.py",
        "provisa/api/flight/server.py",
        "provisa/api/airport/query.py",
        "provisa/api/rest/cypher_exec.py",
        "provisa/api/rest/cypher_router.py",
        "provisa/grpc/server.py",
    }
    assert set(out) - known == set(), (
        "a new surface verifies a governed plan but is not in the audited set"
    )


def test_the_row_names_the_region_whose_data_answered(captured, region_launch):
    """REQ-1922: a statement's row names the answering node's region, unless the statement read
    only what another region keeps, in place there — then that region."""

    region_launch(EU_US, requested="us")
    pending = PendingAudit("alice", "pgwire", "analyst", "SELECT 1", [], 0.0, 1, {}, language="sql")
    _audited(write_audit(pending, 200, _CapturingState()))
    _audited(write_audit(pending, 200, _CapturingState(), answered_in="eu"))
    assert [row["region"] for row in captured] == ["us", "eu"]


def test_a_kept_plan_derives_its_audited_reads_once(monkeypatch):
    # Requirements: REQ-074, REQ-1877
    """The tables a kept plan's statement reads and what was enforced on it are functions of its
    statement and governance context: derived for the first call it answers and kept in its memo,
    while each record is handed its own list of the ids."""
    from provisa.audit import provenance

    derived: list[int] = []
    real = provenance.enforced_summary

    def _counting(gov, table_ids, tree=None):
        derived.append(1)
        return real(gov, table_ids, tree)

    monkeypatch.setattr(provenance, "enforced_summary", _counting)
    tree = sqlglot.parse_one("SELECT * FROM sales.orders")
    gov = _gov({"sales.orders": 7, "orders": 7})
    kept: dict = {}
    with audit_identity_scope("alice", "http"):
        first = begin_audit("q", "analyst", tree, gov, 1, kept=kept)
        second = begin_audit("q", "analyst", tree, gov, 1, kept=kept)
    assert first is not None and second is not None
    assert derived == [1]
    assert first.table_ids == second.table_ids == [7]
    assert first.table_ids is not second.table_ids
    assert first.enforced == second.enforced


def test_a_statement_with_no_kept_plan_derives_its_audited_reads_per_call(monkeypatch):
    # Requirements: REQ-074
    from provisa.audit import provenance

    derived: list[int] = []
    real = provenance.enforced_summary

    def _counting(gov, table_ids, tree=None):
        derived.append(1)
        return real(gov, table_ids, tree)

    monkeypatch.setattr(provenance, "enforced_summary", _counting)
    tree = sqlglot.parse_one("SELECT * FROM sales.orders")
    with audit_identity_scope("alice", "http"):
        begin_audit("q", "analyst", tree, _gov({"sales.orders": 7, "orders": 7}), 1)
        begin_audit("q", "analyst", tree, _gov({"sales.orders": 7, "orders": 7}), 1)
    assert derived == [1, 1]
