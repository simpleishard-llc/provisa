# Copyright (c) 2026 SimpleIsHard LLC
# Canary: aa7516cd-6589-425e-9694-7b3180f7b001
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1914, REQ-1895: every ENGINE terminal runs a governed write held (asked again once it has
its connection, so a write whose source moved while it waited never runs at the new place), and
COPY (<write> RETURNING ...) TO STDOUT sends its write through the one terminal every surface's
write passes, never the streaming Arrow terminal."""

# Requirements: REQ-1895, REQ-1914

from __future__ import annotations

import types
from typing import Any

import pyarrow as pa
import pytest
import sqlglot.expressions as exp

from provisa.api.org_runtime import OrgRuntime, SourcesRead
from provisa.core import admitted_writes
from provisa.federation.engine import build_duckdb_engine
from provisa.federation.execution_auth import GovernedPlanAuth, kept_write
from provisa.federation.runtime import EngineRuntime
from provisa.pgwire._pipeline import _mint_stamp
from provisa.transpiler.router import Route

READ_AT = 5


def _auth(*, writes: bool) -> GovernedPlanAuth:
    runtime = OrgRuntime(org_id="default")
    runtime.source_versions_now = {"crm": 3}
    return GovernedPlanAuth(
        _mint_stamp(),
        sources_read=SourcesRead(runtime, READ_AT),
        sources=frozenset({"crm"}),
        writes=writes,
    )


def _held() -> tuple[bool, int]:
    return kept_write() is not None, len(admitted_writes.under_way())


class _Backend:
    """Stands in for the engine: records, as each terminal's backend call runs, whether the
    governed write it runs is held."""

    local_result_formats = frozenset({"parquet"})

    def __init__(self, seen: list, real: Any) -> None:
        self.seen = seen
        self._real = real

    def bound_physical(self, physical, values, *, wrap=None):
        """A statement written as the engine's own backend writes it."""
        return self._real.bound_physical(physical, values, wrap=wrap)

    def execute_arrow(self, state, statement):
        del state, statement
        self.seen.append(_held())
        return pa.table({"x": [1]})

    def execute_stream(self, state, statement):
        del state, statement
        self.seen.append(_held())
        schema = pa.schema([("x", pa.int64())])
        return schema, iter([pa.record_batch([pa.array([1])], schema=schema)])

    def ctas_redirect(self, state, physical, output_format, values):
        del state, physical, output_format, values
        self.seen.append(_held())
        return {"files": []}

    def write_result_file(self, state, statement, output_format, path):
        del state, statement, output_format, path
        self.seen.append(_held())
        return 1

    def refresh_live_relations(self, state, sql):
        del state, sql
        self.seen.append(_held())

    def borrow_raw_pg_connection(self, state):
        raise AssertionError("open_passthrough is stood in for")


def _engine(seen: list) -> tuple[EngineRuntime, object]:
    rt = EngineRuntime(build_duckdb_engine(), types.SimpleNamespace())
    statement = rt.bound(exp.select(exp.Literal.number(1)), ())
    rt._backend = _Backend(seen, rt._backend)  # noqa: SLF001
    return rt, statement


def _run(terminal: str, rt: EngineRuntime, statement, auth, monkeypatch, seen: list) -> None:
    if terminal == "arrow":
        rt.execute_engine_arrow(statement, authorization=auth)
    elif terminal == "stream":
        _schema, batches = rt.execute_engine_stream(statement, authorization=auth)
        list(batches)
    elif terminal == "ctas":
        rt.ctas_redirect(exp.select(exp.Literal.number(1)), "parquet", (), authorization=auth)
    elif terminal == "result_file":
        rt.write_result_file(statement, "parquet", "/nonexistent/out.parquet", authorization=auth)
    elif terminal == "pg_passthrough":
        from provisa.pgwire import pg_passthrough

        monkeypatch.setattr(
            pg_passthrough, "open_passthrough", lambda *a, **k: seen.append(_held()) or object()
        )
        monkeypatch.setattr(rt, "_pg_passthrough_stream", lambda pr: pr)
        rt.execute_pg_engine_passthrough(
            "SELECT 1", None, [], tree=statement.lowered, described_oids=None, authorization=auth
        )
    else:
        raise AssertionError(terminal)


TERMINALS = ["arrow", "stream", "ctas", "result_file", "pg_passthrough"]


@pytest.mark.parametrize("terminal", TERMINALS)
def test_engine_terminal_holds_a_governed_write(terminal: str, monkeypatch) -> None:
    """A governed write reaching any ENGINE terminal is asked again once it has its connection
    and runs held (kept_write), as execute_engine and execute_engine_read do."""
    seen: list = []
    rt, statement = _engine(seen)
    _run(terminal, rt, statement, _auth(writes=True), monkeypatch, seen)
    assert seen and all(held for held, _ in seen), (
        f"{terminal}: the write ran with nothing to ask it again or hold it: {seen}"
    )


@pytest.mark.parametrize("terminal", TERMINALS)
def test_engine_terminal_holds_nothing_for_a_read(terminal: str, monkeypatch) -> None:
    seen: list = []
    rt, statement = _engine(seen)
    _run(terminal, rt, statement, _auth(writes=False), monkeypatch, seen)
    assert seen and not any(held for held, _ in seen), f"{terminal}: a read was held: {seen}"


def _copy_out(monkeypatch, writes_tables: frozenset) -> list[str]:
    from provisa.pgwire import copy_handler

    plan = types.SimpleNamespace(
        route=Route.ENGINE,
        writes_tables=writes_tables,
        two_step=None,
        code_write=None,
        keyed_write=None,
        scratch=None,
        columns=None,
        staged=None,
        embedded=None,
        temp=None,
        row_count=0,
    )
    taken: list[str] = []
    from provisa.audit import context
    from provisa.pgwire import _pipeline, server

    # Planning stands in: the plan above is what the governor gave the COPY's query.
    monkeypatch.setattr(_pipeline, "plan_pgwire_sql", lambda *a, **k: plan)
    monkeypatch.setattr(context, "with_audit_identity", lambda user, surface, planned: planned)
    monkeypatch.setattr(server, "_run_with_org", lambda org, planned: planned)
    monkeypatch.setattr(copy_handler, "run_on_connection_loop", lambda planned, **_: planned)
    monkeypatch.setattr(_pipeline, "streams_from_terminal", lambda p: True)
    handler = copy_handler.CopyHandler(types.SimpleNamespace())
    monkeypatch.setattr(
        handler, "_exec_engine_flight", lambda p, f: (taken.append("engine-arrow"), ([], 0, 0))[1]
    )
    monkeypatch.setattr(
        handler, "_exec_direct_plan", lambda p, f: (taken.append("pipeline"), ([], 0, 0))[1]
    )
    monkeypatch.setattr(handler, "_finalize_audit", lambda *a: None)
    monkeypatch.setattr(handler, "_send_copy_out_response", lambda *a: None)
    monkeypatch.setattr(handler, "_send_copy_data", lambda *a: None)
    monkeypatch.setattr(handler, "_send_copy_done", lambda *a: None)
    session = types.SimpleNamespace(user_id="u", org_id=None, time_travel=lambda: None)
    handler._copy_query_out(  # noqa: SLF001
        types.SimpleNamespace(session=session),
        "WITH w AS (INSERT INTO orders (id) VALUES (1) RETURNING id) SELECT id FROM w",
        "text",
        "analyst",
    )
    return taken


def test_copy_to_sends_a_write_through_the_pipeline_terminal(monkeypatch) -> None:
    """COPY (<write> RETURNING ...) TO STDOUT on the ENGINE route executes its data write once,
    through the terminal every surface's write passes (held, counted, audited, after-write step),
    never the streaming Arrow terminal."""
    taken = _copy_out(monkeypatch, frozenset({"crm.public.orders"}))
    assert taken == ["pipeline"], f"COPY ran a data write on the streaming terminal: {taken}"


def test_copy_to_streams_a_read_from_the_engine_terminal(monkeypatch) -> None:
    taken = _copy_out(monkeypatch, frozenset())
    assert taken == ["engine-arrow"], f"COPY did not stream a read from the engine: {taken}"
