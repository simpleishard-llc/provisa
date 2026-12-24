# Copyright (c) 2026 Kenneth Stott
# Canary: 4f8a2e6c-9d1b-4a3e-8c5f-2b7e9a1d4c6f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1877 routing addendum (2026-09-29): `_optimize_and_route_cached`
(`provisa/pgwire/_pipeline.py`) and its safety pre-check `would_materialize_optimize`
(`provisa/api/data/materialization.py`).

Covers the three invariants the addendum's own design doc requires:
  (a) a cache hit for a repeated exec-SQL shape + role + schema generation skips the routing
      recompute (`_optimize_and_route` itself is not called again)
  (b) a schema/RLS/role mutation (schema_version bump) invalidates a previously cached entry
  (c) a query whose table IS hot/API-cache-eligible is NEVER cached — every call re-runs the live
      check, proven by flipping hot-table state between two calls of the identical query and
      asserting the route differs correctly both times
"""

from __future__ import annotations

import dataclasses

import pytest
import sqlglot

from types import SimpleNamespace
from unittest.mock import patch

from tests.sql_text import would_materialize_optimize
from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.federation.replica_address import ReplicaRoutes
from provisa.compiler.rls import RLSContext
from provisa.compiler.sql_gen import CompilationContext
from provisa.compiler.sql_types import TableMeta
from provisa.compiler.stage2 import build_governance_context
from provisa.pgwire._pipeline import _optimize_and_route, _optimize_and_route_cached
from provisa.transpiler.router import Route
from provisa.mv.registry import MVRegistry
from tests.helpers import unscoped_role
from tests.bound_statements import handed
from tests.bound_statements import held_remote

PG_SOURCE_ID = "pgsrc"
API_SOURCE_ID = "petstore-api"


class _FakeHotManager:
    """Minimal stand-in for HotTableManager: which tables are hot flips on demand."""

    def __init__(self):
        self.hot: set[int] = set()
        self.auto_threshold = 500

    def entries_for(self, table_ids):
        from provisa.cache.hot_tables import HotTableEntry

        return {
            table_id: HotTableEntry(
                table_id=table_id,
                table_name="orders",
                catalog="cat",
                schema="sch",
                pk_column="id",
                rows=[{"id": 1}],
                column_names=["id"],
                is_api=True,
            )
            for table_id in table_ids
            if table_id in self.hot
        }

    generation = 1

    async def confirm(self, _engine, table_ids):
        from provisa.cache.hot_tables import Answering

        return Answering("acme", self.generation, self.entries_for(table_ids))

    def promotable_of(self, _table_ids):
        return []


def _ctx() -> CompilationContext:
    ctx = CompilationContext()
    ctx.tables = {
        "orders": TableMeta(
            table_id=1,
            field_name="orders",
            type_name="Orders",
            source_id=PG_SOURCE_ID,
            catalog_name=PG_SOURCE_ID,
            schema_name="public",
            table_name="orders",
            domain_id="sales",
        )
    }
    return ctx


def _state(hot_manager=None) -> SimpleNamespace:
    return SimpleNamespace(
        # The runtime the pipeline reads this environment's unbound sources from: none here.
        _active_runtime=lambda: SimpleNamespace(unbound_sources=frozenset()),
        mv_registry=MVRegistry(),
        hot_manager=hot_manager,
        api_endpoints={},
        graphql_remote_sources=held_remote({}),
        source_types={PG_SOURCE_ID: "postgresql"},
        source_dialects={PG_SOURCE_ID: "postgres"},
        source_dsns={},
        source_pools=handed(
            SimpleNamespace(source_ids={PG_SOURCE_ID}, has=lambda sid: sid == PG_SOURCE_ID)
        ),
        tables=[],
        schema_boot_id="boot-1",
        schema_version=1,
        routing_cache=CompiledQueryCache(ttl_seconds=3600),
        # as the schema build publishes it: no table is served from a replica (REQ-826)
        replica_routes=ReplicaRoutes(),
    )


# The registered tables the statement under test reads: ``orders`` (its id in ``_ctx``).
_ORDERS_IDS = (1,)


def _gov_ctx(ctx):
    rls = RLSContext.empty()
    return build_governance_context(
        "analyst", rls, {}, ctx, tables=[], role=unscoped_role("analyst")
    )


# --------------------------------------------------------------------------- #
# (a) cache hit skips the routing recompute
# --------------------------------------------------------------------------- #


async def test_cache_hit_skips_optimize_and_route_recompute():
    ctx = _ctx()
    gov_ctx = _gov_ctx(ctx)
    state = _state()
    sql = "SELECT * FROM sales.orders"

    with patch("provisa.pgwire._pipeline._optimize_and_route", wraps=_optimize_and_route) as m_opt:
        r1 = await _optimize_and_route_cached(
            sqlglot.parse_one(sql, read="postgres"),
            sql,
            gov_ctx,
            ctx,
            state,
            "analyst",
            governed_tree=sqlglot.parse_one(sql, read="postgres"),
            table_ids=_ORDERS_IDS,
            views_read=(),
        )
        assert m_opt.await_count == 1
        assert r1[1].route == Route.DIRECT

        r2 = await _optimize_and_route_cached(
            sqlglot.parse_one(sql, read="postgres"),
            sql,
            gov_ctx,
            ctx,
            state,
            "analyst",
            governed_tree=sqlglot.parse_one(sql, read="postgres"),
            table_ids=_ORDERS_IDS,
            views_read=(),
        )
        # The routing recompute (extract_sources/decide_route inside _optimize_and_route) must
        # not run again — this is what proves the cache actually short-circuited the work,
        # not merely returned an equal-looking result.
        assert m_opt.await_count == 1
        assert r2[1].route == r1[1].route
        assert r2[1].source_id == r1[1].source_id
        assert r2[3] == r1[3]  # sources


async def test_cache_populates_routing_cache_entry():
    ctx = _ctx()
    gov_ctx = _gov_ctx(ctx)
    state = _state()
    sql = "SELECT * FROM sales.orders"
    assert len(state.routing_cache) == 0
    await _optimize_and_route_cached(
        sqlglot.parse_one(sql, read="postgres"),
        sql,
        gov_ctx,
        ctx,
        state,
        "analyst",
        governed_tree=sqlglot.parse_one(sql, read="postgres"),
        table_ids=_ORDERS_IDS,
        views_read=(),
    )
    assert len(state.routing_cache) == 1


# --------------------------------------------------------------------------- #
# (b) schema/RLS/role mutation invalidates the cache
# --------------------------------------------------------------------------- #


async def test_schema_version_bump_invalidates_routing_cache():
    ctx = _ctx()
    gov_ctx = _gov_ctx(ctx)
    state = _state()
    sql = "SELECT * FROM sales.orders"

    with patch("provisa.pgwire._pipeline._optimize_and_route", wraps=_optimize_and_route) as m_opt:
        await _optimize_and_route_cached(
            sqlglot.parse_one(sql, read="postgres"),
            sql,
            gov_ctx,
            ctx,
            state,
            "analyst",
            governed_tree=sqlglot.parse_one(sql, read="postgres"),
            table_ids=_ORDERS_IDS,
            views_read=(),
        )
        assert m_opt.await_count == 1

        # Simulate a schema/RLS/role mutation: _rebuild_schemas_impl bumps schema_version.
        state.schema_version += 1

        await _optimize_and_route_cached(
            sqlglot.parse_one(sql, read="postgres"),
            sql,
            gov_ctx,
            ctx,
            state,
            "analyst",
            governed_tree=sqlglot.parse_one(sql, read="postgres"),
            table_ids=_ORDERS_IDS,
            views_read=(),
        )
        # A new generation's key misses the old entry and must recompute, not serve the stale
        # generation's cached route.
        assert m_opt.await_count == 2


async def test_a_change_to_the_replica_served_tables_invalidates_the_routing_cache():
    ctx = _ctx()
    gov_ctx = _gov_ctx(ctx)
    state = _state()
    sql = "SELECT * FROM sales.orders"

    with patch("provisa.pgwire._pipeline._optimize_and_route", wraps=_optimize_and_route) as m_opt:
        await _optimize_and_route_cached(
            sqlglot.parse_one(sql, read="postgres"),
            sql,
            gov_ctx,
            ctx,
            state,
            "analyst",
            governed_tree=sqlglot.parse_one(sql, read="postgres"),
            table_ids=_ORDERS_IDS,
            views_read=(),
        )
        assert m_opt.await_count == 1

        # REQ-826: a busy table was promoted or demoted, or its replica completed — the routes
        # changed with no schema build (model_reload.publish_replica_routes).
        state.replica_routes = dataclasses.replace(
            state.replica_routes, generation=state.replica_routes.generation + 1
        )

        await _optimize_and_route_cached(
            sqlglot.parse_one(sql, read="postgres"),
            sql,
            gov_ctx,
            ctx,
            state,
            "analyst",
            governed_tree=sqlglot.parse_one(sql, read="postgres"),
            table_ids=_ORDERS_IDS,
            views_read=(),
        )
        # A new generation's key misses the old entry and must recompute, not serve the stale
        # generation's cached route.
        assert m_opt.await_count == 2


async def test_role_change_uses_a_different_cache_key():
    ctx = _ctx()
    gov_ctx = _gov_ctx(ctx)
    state = _state()
    sql = "SELECT * FROM sales.orders"

    with patch("provisa.pgwire._pipeline._optimize_and_route", wraps=_optimize_and_route) as m_opt:
        await _optimize_and_route_cached(
            sqlglot.parse_one(sql, read="postgres"),
            sql,
            gov_ctx,
            ctx,
            state,
            "analyst",
            governed_tree=sqlglot.parse_one(sql, read="postgres"),
            table_ids=_ORDERS_IDS,
            views_read=(),
        )
        await _optimize_and_route_cached(
            sqlglot.parse_one(sql, read="postgres"),
            sql,
            gov_ctx,
            ctx,
            state,
            "modeler",
            governed_tree=sqlglot.parse_one(sql, read="postgres"),
            table_ids=_ORDERS_IDS,
            views_read=(),
        )
        assert m_opt.await_count == 2


# --------------------------------------------------------------------------- #
# (c) a query whose table is hot/API-cache-eligible is NEVER cached — every call re-runs the
# live check, and flipping hot state between two calls changes the route both times.
# --------------------------------------------------------------------------- #


async def test_hot_table_query_never_cached_and_route_tracks_live_state():
    ctx = _ctx()
    gov_ctx = _gov_ctx(ctx)
    hot_mgr = _FakeHotManager()
    state = _state(hot_manager=hot_mgr)
    # The registered table the hot rows are of, and the statement as the pipeline lowers it.
    state.tables = [
        {
            "id": 1,
            "source_id": PG_SOURCE_ID,
            "schema_name": "public",
            "table_name": "orders",
            "columns": [],
        }
    ]
    lowered = "SELECT * FROM public.orders"
    # Table has no PG pool and no API registration either — only the hot-mgr flag drives this
    # test; would_materialize_optimize must return True the instant ``orders`` (id 1)
    # is hot, regardless of anything else.
    sql = "SELECT * FROM sales.orders"

    # Call 1: table is NOT hot -> would_materialize_optimize is False for this call (no live
    # branch reachable) -> eligible for caching.
    assert would_materialize_optimize(sql, state, table_ids=_ORDERS_IDS) is False
    r1 = await _optimize_and_route_cached(
        sqlglot.parse_one(sql, read="postgres"),
        sql,
        gov_ctx,
        ctx,
        state,
        "analyst",
        governed_tree=sqlglot.parse_one(sql, read="postgres"),
        table_ids=_ORDERS_IDS,
        views_read=(),
    )
    assert len(state.routing_cache) == 1
    assert r1[1].route == Route.DIRECT

    # Flip the table hot BEFORE the second call.
    hot_mgr.hot.add(1)
    assert would_materialize_optimize(sql, state, table_ids=_ORDERS_IDS) is True

    with patch("provisa.pgwire._pipeline._optimize_and_route", wraps=_optimize_and_route) as m_opt:
        r2 = await _optimize_and_route_cached(
            sqlglot.parse_one(lowered, read="postgres"),
            sql,
            gov_ctx,
            ctx,
            state,
            "analyst",
            governed_tree=sqlglot.parse_one(sql, read="postgres"),
            table_ids=_ORDERS_IDS,
            views_read=(),
        )
        # The live check caught the hot flip: the cache (populated by call 1, still within TTL)
        # must NOT have been consulted — _optimize_and_route ran the full, live path instead.
        assert m_opt.await_count == 1
    # The hot inline collapses "orders" into a VALUES CTE with no live source left, so routing
    # differs from call 1's plain DIRECT-against-pgsrc route.
    assert r2[2] is True  # optimized
    assert r1[2] is False  # optimized
    # The routing cache must still hold only the one entry from call 1 — the hot call was never
    # written into it (would corrupt the no-optimization invariant the cache depends on).
    assert len(state.routing_cache) == 1

    # Flip back to not-hot for a third call: must read the still-valid call-1 cache entry again
    # (proves the live re-check, not just "never cache once a hot table is seen anywhere").
    hot_mgr.hot.discard(1)
    with patch("provisa.pgwire._pipeline._optimize_and_route", wraps=_optimize_and_route) as m_opt3:
        r3 = await _optimize_and_route_cached(
            sqlglot.parse_one(sql, read="postgres"),
            sql,
            gov_ctx,
            ctx,
            state,
            "analyst",
            governed_tree=sqlglot.parse_one(sql, read="postgres"),
            table_ids=_ORDERS_IDS,
            views_read=(),
        )
        assert m_opt3.await_count == 0
    assert r3[1].route == r1[1].route == Route.DIRECT


async def test_a_cached_route_is_not_used_for_a_source_with_no_connection():
    """REQ-1491, REQ-1942: a source's connection goes with no version the cache is keyed by."""
    from provisa.api.errors import ApiError

    ctx, state = _ctx(), _state()
    sql = "SELECT * FROM sales.orders"

    async def routed():
        return await _optimize_and_route_cached(
            sqlglot.parse_one(sql, read="postgres"),
            sql,
            _gov_ctx(ctx),
            ctx,
            state,
            "analyst",
            governed_tree=sqlglot.parse_one(sql, read="postgres"),
            table_ids=_ORDERS_IDS,
            views_read=(),
        )

    assert (await routed())[1].source_id == PG_SOURCE_ID
    assert len(state.routing_cache) == 1
    state._active_runtime = lambda: SimpleNamespace(
        unbound_sources=frozenset({PG_SOURCE_ID}), env="test"
    )
    with pytest.raises(ApiError) as refused:
        await routed()
    assert refused.value.code == "data.source_unbound"
