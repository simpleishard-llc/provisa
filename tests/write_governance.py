# Copyright (c) 2026 Kenneth Stott
# Canary: 3b7e1d92-5c48-4f06-a1e3-8d2f6c9b0e57
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The governance a write is admitted by, for tests of the statements a surface compiles.

A surface's compiled write (a GraphQL mutation, a Cypher CREATE/SET/DELETE) is admitted, and
given the role's row filter, by the one admission in the governance stage
(provisa/compiler/write_admission.py). These helpers build the governance for the table the
statement writes, so a test asserts what that stage does to the statement it compiled."""

from __future__ import annotations

import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.naming import relation_key
from provisa.compiler.stage2 import GovernanceContext
from tests.sql_text import apply_governance
from tests.role_state import RoleState


def grants_over(role_id: str, columns: list[str] | tuple[str, ...]) -> dict[str, dict]:
    """``role_id``'s write grants on a table, one per operation, over ``columns`` (a delete too):
    rows and check unstated, so the role's read row filter is both (REQ-2074)."""
    return {
        op: {
            "role": role_id,
            "operation": op,
            "columns": [] if op == "delete" else list(columns),
            "rows": None,
            "check": None,
            "presets": [],
        }
        for op in ("insert", "update", "delete")
    }


def write_governance(
    tables: dict[str, tuple[int, list[str]]],
    *,
    rls: dict[int, str] | None = None,
    writable: dict[int, list[str]] | None = None,
    can_write: bool = True,
    role_id: str = "writer",
    write_ops: dict[int, set[str]] | None = None,
) -> GovernanceContext:
    """Governance for ``role_id`` over ``tables`` — ``{"schema.table": (table_id, columns)}`` —
    holding the write right (unless ``can_write`` is False), with write grants over every column
    unless ``writable`` says which (REQ-2074), with ``rls`` as its row filters."""
    gov = GovernanceContext()
    gov.role_id = role_id
    gov.can_write = can_write
    gov.table_map = {ref: tid for ref, (tid, _) in tables.items()}
    gov.all_columns = {tid: [(c, "varchar") for c in cols] for tid, cols in tables.values()}
    named = writable if writable is not None else {tid: cols for tid, cols in tables.values()}
    gov.write_grants = {tid: grants_over(role_id, cols) for tid, cols in named.items()}
    gov.rls_rules = dict(rls or {})
    # Each table's source takes every write unless ``write_ops`` says which
    # (executor/write_capability.py).
    every = {"insert", "update", "delete"}
    offered = write_ops if write_ops is not None else {tid: every for tid, _ in tables.values()}
    gov.write_ops = {tid: frozenset(ops) for tid, ops in offered.items()}
    # ... and returns the rows it writes wherever it takes any (executor/write_capability.py).
    gov.write_returns_rows = {tid: bool(ops) for tid, ops in offered.items()}
    gov.write_refused_forms = {tid: frozenset() for tid in offered}
    return gov


def target_ref(sql: str) -> str:
    """The name the governance table map holds the table ``sql`` writes under, as the governance
    stage reads it (``naming.relation_key``): ``catalog.schema.table`` when the statement names
    its catalog, else ``schema.table``, else the bare name (REQ-1366: a qualified name never
    falls back to a shorter one)."""
    tree = sqlglot.parse_one(sql, read="postgres")
    target = tree.this.this if isinstance(tree.this, exp.Schema) else tree.this
    assert isinstance(target, exp.Table), sql
    key = relation_key(target)
    assert key is not None, sql
    return key


def admitted(sql: str, gov: GovernanceContext, params: list | None = None) -> str:
    """``sql`` as the governance stage admits it (raises when it does not)."""
    return apply_governance(sql, gov, {}, params)


def run_after_write(table_id: int, table_name: str, source_id: str) -> dict[str, list]:
    """Finalize a successful write plan through the pipeline's terminal and record what the
    steps after a write did."""
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import patch

    from provisa.kafka import change_events as _change_mod
    from provisa.pgwire._pipeline import _Plan, finalize_audit
    from provisa.transpiler.router import Route

    calls: dict[str, list] = {
        "invalidated": [],
        "stale": [],
        "events": [],
        "changed": [],
        "hot": [],
    }

    class _Store:
        async def invalidate_by_table(self, tid, tenant_id=None):
            calls["invalidated"].append(tid)
            return 1

    state = RoleState(
        response_cache_store=_Store(),
        model_db="fake",
        tenant_db="fake",
        org_id="org-a",
        model_stamp=1,
        contexts={
            "writer": SimpleNamespace(
                tables={
                    table_name: SimpleNamespace(
                        table_id=table_id, table_name=table_name, source_id=source_id
                    )
                }
            )
        },
        mv_registry=SimpleNamespace(mark_stale=calls["stale"].append),
        hot_manager=None,
    )
    plan = _Plan(
        approval_asked=False,
        read_table_ids=tuple((table_id,)),
        route=Route.DIRECT,
        sql="INSERT",
        source_id=source_id,
        dialect="postgres",
        role_id="writer",
        table_ids=(table_id,),
        writes_tables=True,
        written_table_id=table_id,
        ctx=state.contexts["writer"],
    )

    async def _no_replica(_state, _table_id, _source_id, _reason):
        return False  # no replica store here: the build request has its own tests

    async def _changed(_state, table_id, source_id, reason):
        # REQ-2054: the commands that run when the table changes are asked for (they have their
        # own tests); the step only records that they were.
        calls["changed"].append((table_id, source_id, reason))

    async def _hot(_state, table_id):
        calls["hot"].append(table_id)

    with (
        patch("provisa.cache.hot_tables.table_written", _hot),
        patch.object(_change_mod, "emit_change_event", lambda *a: calls["events"].append(a)),
        patch("provisa.federation.replica_builds.request_if_replicated", _no_replica),
        patch("provisa.scheduler.table_triggers.source_changed", _changed),
    ):
        asyncio.run(finalize_audit(plan, 200, state))
    return calls
