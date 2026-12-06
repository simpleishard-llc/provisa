# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0c6e2a-8b47-4f19-9a3e-7c21f04b6d93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A relationship feeds a code table from a view the statement reads through its expansion
(REQ-2099).

A view whose build is not fresh is read through its own SQL, expanded into the statement and
governed with it (provisa.mv.view_read). Its reference is gone from the statement that is routed,
so the view's registered table is no longer among the tables the statement names -- yet the
statement still reads it. A relationship whose source is that view feeds the code table it joins:
the feed's source is read anywhere in the governed statement, inside an expanded view body too.
"""

# Requirements: REQ-2099
from __future__ import annotations

from unittest.mock import patch

import duckdb
import pytest
import sqlglot

from provisa.compiler.sql_gen import CompilationContext
from provisa.compiler.view_expand import views_expanded
from provisa.executor.result import QueryResult
from provisa.mongodb.pipeline_table import PipelineRead
from provisa.mv.registry import MVRegistry
from provisa.mv.view_read import expanded_views
from provisa.transpiler.transpile import transpile
from tests.helpers import governed_for_role, unscoped_role
from tests.unit.test_relationship_fed_code_table import (
    _CUSTOMERS,
    CUSTOMERS,
    RISK,
    _meta,
)
from tests.unit.test_relationship_fed_code_table import _state as _fed_state

pytestmark = pytest.mark.unit

FEATURES = 9  # the view the relationship feeds the code table from

# The view's body, as the pipeline routes a read of it while its build is stale: expanded in
# place of its reference, which the statement no longer names.
_EXPANDED = (
    'SELECT "c"."id", "r"."score" FROM (SELECT id, email, plan, tenure_months '
    'FROM "public"."customers") AS "c" '
    'JOIN "public"."churn_risk" AS "r" ON "r"."customer_id" = "c"."id"'
)


def _ctx() -> CompilationContext:
    ctx = CompilationContext()
    ctx.tables = {
        "customers": _meta(CUSTOMERS, "customers", "pg"),
        "churn_risk": _meta(RISK, "churn_risk", "model"),
        "customer_features": _meta(FEATURES, "customer_features", "pg"),
    }
    ctx.joins = {}
    return ctx


def _state():
    state = _fed_state()
    [rel] = state.relationships
    rel["source_table_id"] = FEATURES
    # What routing reads after the materialize stage: one source, no pooled connection.
    state._active_runtime = lambda: type("R", (), {"unbound_sources": frozenset()})()
    state.mv_registry = MVRegistry()
    state.source_dialects = {"pg": "postgres", "model": "python"}
    state.source_dsns = {}
    state.source_pools = type("P", (), {"source_ids": set(), "has": staticmethod(lambda _: False)})
    return state


async def _route_expanded(views_read: tuple[int, ...]) -> list[dict]:
    """Route the expanded read of the view as the analyst through the post-governance stage,
    the feed's read governed and answered from the customers. Returns the argument sets the code
    table was called with."""
    from provisa.compiler.rls import RLSContext
    from provisa.compiler.stage2 import build_governance_context
    from provisa.pgwire._pipeline import _optimize_and_route

    ctx = _ctx()
    called: list[dict] = []

    async def govern(statement, role_id, *, session_vars=None):
        assert role_id == "analyst"
        return governed_for_role(statement, ctx, role_id)

    async def execute(plan):
        db = duckdb.connect()
        db.execute(
            "CREATE TABLE customers (id INTEGER, email VARCHAR, region VARCHAR, plan VARCHAR, "
            "tenure_months INTEGER)"
        )
        db.executemany("INSERT INTO customers VALUES (?, ?, ?, ?, ?)", _CUSTOMERS)
        db.execute("CREATE VIEW customer_features AS SELECT * FROM customers")
        cursor = db.execute(transpile(plan, "duckdb", generated=False).replace('"public".', ""))
        return QueryResult(
            rows=sorted(cursor.fetchall()), column_names=[d[0] for d in cursor.description]
        )

    async def read_each(state, table, argument_sets, *, joined):
        called.extend(argument_sets)
        return PipelineRead(rows=[], columns=[("customer_id", "bigint"), ("score", "double")])

    gov_ctx = build_governance_context(
        "analyst", RLSContext.empty(), {}, ctx, tables=[], role=unscoped_role("analyst")
    )
    with (
        patch("provisa.pgwire._pipeline._govern_and_route", side_effect=govern),
        patch("provisa.pgwire._pipeline._execute_plan", side_effect=execute),
        patch("provisa.codesource.table.read_each", side_effect=read_each),
        patch("provisa.api_source.engine_cache.cache_location"),
    ):
        await _optimize_and_route(
            sqlglot.parse_one(_EXPANDED, read="postgres"),
            _EXPANDED,
            gov_ctx,
            ctx,
            _state(),
            governed_tree=sqlglot.parse_one(_EXPANDED, read="postgres"),
            table_ids=(CUSTOMERS, RISK),
            views_read=views_read,
            nf_args={},
        )
    return called


async def test_a_stale_view_feeding_a_code_table_gets_every_customer_scored():
    called = await _route_expanded(views_read=(FEATURES,))
    assert [c["customer_id"] for c in called] == [1, 2, 3, 4]
    assert called[0] == {
        "customer_id": 1,
        "email": "ann@example.com",
        "plan": "pro",
        "tenure_months": 12,
    }


async def test_without_the_view_read_the_code_table_is_refused_for_its_parameters():
    """The feed's source must be read by the statement: reading only the tables of its body, not
    the view, feeds nothing."""
    with pytest.raises(ValueError, match="customer_id"):
        await _route_expanded(views_read=())


# --- the views a governed statement reads through their expansion -----------------------------


def test_each_view_expanded_is_read_nested_ones_too():
    views = {
        "postrade.view_trade_legs": 'SELECT trade_ref FROM "postrade"."allocations"',
        "postrade.view_trade_status": (
            'SELECT l.trade_ref FROM "postrade"."view_trade_legs" AS l '
            'JOIN "postrade"."trade_match" AS m ON m.trade_ref = l.trade_ref'
        ),
    }
    marked = views_expanded(
        sqlglot.parse_one('SELECT trade_ref FROM "postrade"."view_trade_status"'),
        views,
        mark=True,
        views=views,
    )
    table_map = {
        "postrade.view_trade_legs": 21,
        "postrade.view_trade_status": 22,
        "postrade.allocations": 23,
        "postrade.trade_match": 24,
    }
    assert sorted(expanded_views(marked, table_map)) == [21, 22]


def test_a_statement_that_expands_no_view_reads_none_through_one():
    statement = sqlglot.parse_one('SELECT trade_ref FROM "postrade"."allocations"')
    assert expanded_views(statement, {}) == ()


async def test_a_governed_read_of_a_stale_view_carries_the_view_it_expanded(monkeypatch):
    from provisa.audit.context import audit_identity_scope
    from provisa.compiler.compiled_query_cache import CompiledQueryCache
    from provisa.pgwire import _pipeline
    from tests.unit.test_view_inputs_in_service import (
        _OVER_A_SERVED_TABLE,
        _VIEW,
        _build,
        _view,
    )

    state = _build(monkeypatch, view=_view(_OVER_A_SERVED_TABLE), withdrawn=[])
    monkeypatch.setattr(
        state._active_runtime(), "compiled_query_cache", CompiledQueryCache(), raising=False
    )
    with audit_identity_scope("ada", "http"):
        governed = await _pipeline.govern_statement(
            'SELECT id FROM "sales"."refund_notes" LIMIT 5', "r"
        )
    assert _VIEW not in governed.table_ids
    assert governed.views_read == (_VIEW,)
