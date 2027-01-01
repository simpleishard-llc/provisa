# Copyright (c) 2026 Kenneth Stott
# Canary: 7c2e4f91-3a5b-4d6e-9f1a-8b2c5d7e9f0a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Regression test: _optimize_and_route must not raise for an API table that fails
materialization but is NOT inside a UNION (e.g. a single-object lookup keyed by a
required path param, such as an openapi get_pet_by_id endpoint).

ROOT CAUSE: _materialize_api_to_engine_cache appends ANY table that fails
materialization to `dropped_tables`, regardless of whether the SQL actually contains a
UNION referencing it. drop_union_branches_for_table is a no-op for a plain single-source
SELECT, so the table name remains in exec_sql after the "drop" attempt. A guard added to
_optimize_and_route treated that no-op as fatal and raised RuntimeError, breaking every
plain (non-union) query against a non-materializable API table.

FIX: when drop_union_branches_for_table is a no-op, the table was never removed from
exec_sql — it stays untouched and participates in normal source extraction / routing as
a live source, instead of being (a) treated as an error or (b) incorrectly folded into
the "_inlined" set used to reduce the routing source set.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import sqlglot

from provisa.api_source.engine_cache import CacheLocation
from provisa.api_source.models import ApiColumn, ApiColumnType, ParamType
from provisa.compiler.rls import RLSContext
from provisa.compiler.sql_gen import CompilationContext
from provisa.compiler.sql_types import TableMeta
from provisa.compiler.stage2 import build_governance_context
from provisa.federation.replica_address import ReplicaRoutes
from provisa.mv.registry import MVRegistry
from provisa.pgwire._pipeline import _optimize_and_route
from provisa.transpiler.bind_style import DOLLAR
from provisa.transpiler.router import Route
from tests.helpers import unscoped_role
from tests.bound_statements import handed
from tests.bound_statements import held_remote

SOURCE_ID = "ghsrc"
TABLE_ID = 7


def _ctx() -> CompilationContext:
    ctx = CompilationContext()
    ctx.tables = {
        "pets": TableMeta(
            table_id=TABLE_ID,
            field_name="pets",
            type_name="Pets",
            source_id=SOURCE_ID,
            catalog_name=SOURCE_ID,
            schema_name="public",
            table_name="pets",
            domain_id="petstore",
        )
    }
    return ctx


def _state() -> SimpleNamespace:
    return SimpleNamespace(
        # The runtime the pipeline reads this environment's unbound sources from: none here.
        _active_runtime=lambda: SimpleNamespace(unbound_sources=frozenset()),
        mv_registry=MVRegistry(),
        hot_manager=None,
        api_endpoints={},
        graphql_remote_sources=held_remote(
            {
                "gh": {
                    "source_id": SOURCE_ID,
                    "url": "https://example.test/graphql",
                    "tables": [
                        {
                            "sql_name": "pets",
                            "name": "Pet",
                            "field_name": "pets",
                            "required_args": [{"name": "name"}],
                            "columns": [{"name": "id", "type": "integer"}],
                        }
                    ],
                }
            }
        ),
        source_types={SOURCE_ID: "graphql_api"},
        source_dialects={SOURCE_ID: None},
        source_dsns={},
        source_pools=handed(
            SimpleNamespace(
                source_ids={SOURCE_ID}, bind_style=lambda _sid: DOLLAR, has=lambda _: False
            )
        ),
        # as the schema build publishes it: no table is served from a replica (REQ-826)
        replica_routes=ReplicaRoutes(),
    )


async def test_a_lone_read_lacking_a_required_parameter_is_refused_naming_it():
    """REQ-1986: a single-source (non-UNION) read of a table that leaves a required parameter
    without a value is refused, naming the table and the parameter -- it is never routed on to
    the source without it."""
    ctx = _ctx()
    rls = RLSContext.empty()
    gov_ctx = build_governance_context(
        "analyst", rls, {}, ctx, tables=[], role=unscoped_role("analyst")
    )
    state = _state()
    state.tables = [
        {
            "id": TABLE_ID,
            "source_id": SOURCE_ID,
            "table_name": "pets",
            "columns": [
                {
                    "column_name": "_nf_name",
                    "data_type": "text",
                    "native_filter_type": "graphql_arg",
                    "native_filter_required": True,
                    "required_by_steward": False,
                }
            ],
        }
    ]

    with pytest.raises(ValueError, match=r"Table 'pets' requires the parameter\(s\) \['name'\]"):
        await _optimize_and_route(
            sqlglot.parse_one("SELECT * FROM pets", read="postgres"),
            "SELECT * FROM pets",
            gov_ctx,
            ctx,
            state,
            governed_tree=sqlglot.parse_one("SELECT * FROM pets", read="postgres"),
            table_ids=(TABLE_ID,),
            views_read=(),
            nf_args={},
        )


API_SOURCE_ID = "petstore-api"


def _openapi_ctx() -> CompilationContext:
    ctx = CompilationContext()
    ctx.tables = {
        "get_pet_by_id": TableMeta(
            table_id=TABLE_ID,
            field_name="get_pet_by_id",
            type_name="GetPetById",
            source_id=API_SOURCE_ID,
            catalog_name=API_SOURCE_ID,
            schema_name="public",
            table_name="get_pet_by_id",
            domain_id="petstore",
        )
    }
    return ctx


class _FakeAcquireCtx:
    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *exc):
        return False


def _openapi_state() -> SimpleNamespace:
    ep = SimpleNamespace(
        source_id=API_SOURCE_ID,
        table_name="get_pet_by_id",
        path="/pet/{petId}",
        ttl=60,
        promotions=[],
        default_params={},
        response_normalizer=None,
        query_template=None,
        columns=[
            ApiColumn(name="id", type=ApiColumnType.string),
            ApiColumn(name="petId", type=ApiColumnType.string, param_type=ParamType.path),
        ],
    )
    # PG hydrate always misses (no pre-seeded row for this specific petId): the cache is empty.
    # A failed read would raise (REQ-1661, amended 2026-09-30) -- a miss is no rows, not an error.
    conn = AsyncMock()
    conn.capabilities = SimpleNamespace(schemas=True)
    conn.fetch = AsyncMock(return_value=[])
    return SimpleNamespace(
        # The runtime the pipeline reads this environment's unbound sources from: none here.
        _active_runtime=lambda: SimpleNamespace(unbound_sources=frozenset()),
        mv_registry=MVRegistry(),
        hot_manager=None,
        api_endpoints={(ep.source_id, "get_pet_by_id"): ep},
        # The registered table the statement reads (its endpoint is keyed by source and name).
        tables=[
            {
                "id": TABLE_ID,
                "source_id": API_SOURCE_ID,
                "table_name": "get_pet_by_id",
                "columns": [
                    {
                        "column_name": "_nf_petId",
                        "data_type": "text",
                        "native_filter_type": "path_param",
                        "native_filter_required": True,
                        "required_by_steward": False,
                    }
                ],
            }
        ],
        graphql_remote_sources=held_remote({}),
        api_sources={},
        org_id="default",
        source_cache={},
        response_cache_default_ttl=300,
        federation_engine=MagicMock(),
        tenant_db=SimpleNamespace(acquire=lambda: _FakeAcquireCtx(conn)),
        # A second, pooled RDBMS source alongside the API source — matches the real demo
        # topology (pet-store-pg is always registered too): the inlined read is still never
        # sent to it.
        source_types={API_SOURCE_ID: "openapi", "pgsrc": "postgresql"},
        source_federation_hints={},
        source_dialects={API_SOURCE_ID: None, "pgsrc": "postgres"},
        source_dsns={},
        source_pools=handed(
            SimpleNamespace(source_ids={API_SOURCE_ID, "pgsrc"}, has=lambda sid: sid == "pgsrc")
        ),
        # none of the stand-in's tables carries an operator floor (REQ-030, REQ-826)
        replica_routes=ReplicaRoutes(),
    )


async def test_openapi_path_param_table_routes_through_engine_cache_not_tenant_db():
    """A required-path-param openapi lookup (get_pet_by_id keyed by _nf_petId) must resolve
    the param and land the REST result as an inlined VALUES CTE, collapsing the query to a
    single live (pooled) source — never leave it on Route.API against the unmaterialized API
    source (which _execute_plan has no branch for and would misroute to state.tenant_db,
    raising "no such table")."""
    from provisa.api.data.materialization import statement_scratch

    ctx = _openapi_ctx()
    rls = RLSContext.empty()
    gov_ctx = build_governance_context(
        "analyst", rls, {}, ctx, tables=[], role=unscoped_role("analyst")
    )
    state = _openapi_state()
    loc = CacheLocation("cat", "sch", "relational")
    rest_result = SimpleNamespace(from_cache=False, rows=[{"id": "1"}])

    with (
        patch("provisa.api_source.engine_cache.cache_location", return_value=loc),
        patch("provisa.api_source.engine_cache.cache_table_name", return_value="r_x"),
        patch("provisa.api_source.engine_cache.table_known_live", return_value=False),
        patch("provisa.api_source.engine_cache.ensure_cache_schema"),
        patch("provisa.api_source.engine_cache.table_exists", return_value=False),
        patch(
            "provisa.api_source.router_integration.handle_api_query",
            new=AsyncMock(return_value=rest_result),
        ) as m_handle,
        patch("provisa.api_source.engine_cache.create_and_insert"),
        patch("provisa.api_source.engine_cache.schedule_drop", new=MagicMock()),
    ):
        # Planned as every statement is, in its own scope (REQ-1986: a parameterized table's
        # live read is this statement's).
        with statement_scratch():
            (
                exec_sql,
                decision,
                optimized,
                sources,
                _opts,
                _held,
            ) = await _optimize_and_route(
                sqlglot.parse_one(
                    "SELECT * FROM get_pet_by_id WHERE \"_nf_petId\" = '1'", read="postgres"
                ),
                "SELECT * FROM get_pet_by_id WHERE \"_nf_petId\" = '1'",
                gov_ctx,
                ctx,
                state,
                governed_tree=sqlglot.parse_one(
                    "SELECT * FROM get_pet_by_id WHERE \"_nf_petId\" = '1'", read="postgres"
                ),
                table_ids=(TABLE_ID,),
                views_read=(),
                nf_args={"petId": "1"},
            )

    assert m_handle.await_args.args[1] == {"petId": "1"}
    # Its only source inlined as rows, it reads no source and is the engine's: never a direct
    # read of the tenant's database, which it does not read (REQ-863).
    assert sources == set()
    assert decision.route == Route.ENGINE
    assert decision.reason == "landed: one_source: reads no source"


def _pg_state(*, pooled: bool) -> SimpleNamespace:
    return SimpleNamespace(
        # The runtime the pipeline reads this environment's unbound sources from: none here.
        _active_runtime=lambda: SimpleNamespace(unbound_sources=frozenset()),
        mv_registry=MVRegistry(),
        hot_manager=None,
        api_endpoints={},
        graphql_remote_sources=held_remote({}),
        source_types={SOURCE_ID: "postgresql"},
        source_dialects={SOURCE_ID: "postgres"},
        source_dsns={},
        source_pools=handed(
            SimpleNamespace(
                source_ids={SOURCE_ID}, bind_style=lambda _sid: DOLLAR, has=lambda _: pooled
            )
        ),
        replica_routes=ReplicaRoutes(),
    )


async def _route_pets(state, *, is_mutation=False):
    ctx = _ctx()
    gov_ctx = build_governance_context(
        "analyst", RLSContext.empty(), {}, ctx, tables=[], role=unscoped_role("analyst")
    )
    return await _optimize_and_route(
        sqlglot.parse_one("SELECT id FROM pets", read="postgres"),
        "SELECT id FROM pets",
        gov_ctx,
        ctx,
        state,
        governed_tree=sqlglot.parse_one("SELECT id FROM pets", read="postgres"),
        table_ids=(),
        views_read=(),
        nf_args={},
        is_mutation=is_mutation,
    )


async def test_a_read_of_a_source_with_no_connection_on_this_node_is_the_engines():
    """The engine reaches the source through its own catalog; the DIRECT terminal would refuse
    a source this node holds no connection for (data.no_direct_route)."""
    _, pooled, *_ = await _route_pets(_pg_state(pooled=True))
    assert pooled.route == Route.DIRECT and pooled.source_id == SOURCE_ID
    _, unpooled, *_ = await _route_pets(_pg_state(pooled=False))
    assert unpooled.route == Route.ENGINE
    assert "no direct connection" in unpooled.reason


@pytest.mark.parametrize(
    "statement",
    [
        "RETURN range(1, 3) AS r",  # Cypher: a statement with no pattern
        None,  # pgwire: SELECT 1
    ],
)
async def test_a_statement_that_reads_no_source_is_the_engines(statement):
    """A statement that reads no source is never sent to some source's own driver: no source is
    one source (REQ-863's one_source gate), and the engine computes it."""
    if statement is None:
        sql = "SELECT 1"
    else:
        from provisa.cypher.parser import parse_cypher
        from provisa.gql.label_map import CypherLabelMap
        from provisa.gql.translator import cypher_to_sql

        empty = CypherLabelMap(nodes={}, relationships={})
        sql = cypher_to_sql(parse_cypher(statement), empty, {})[0].sql(dialect="postgres")
    ctx = _ctx()
    gov_ctx = build_governance_context(
        "analyst", RLSContext.empty(), {}, ctx, tables=[], role=unscoped_role("analyst")
    )
    _, decision, _optimized, sources, _, _ = await _optimize_and_route(
        sqlglot.parse_one(sql, read="postgres"),
        sql,
        gov_ctx,
        ctx,
        _pg_state(pooled=True),
        governed_tree=sqlglot.parse_one(sql, read="postgres"),
        table_ids=(),
        views_read=(),
        nf_args={},
    )
    assert sources == set()
    assert decision.route == Route.ENGINE
    assert decision.reason == "landed: one_source: reads no source"
