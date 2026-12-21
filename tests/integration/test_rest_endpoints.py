# Copyright (c) 2026 Kenneth Stott
# Canary: adac7a54-5950-48d0-94b1-987099185458
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration tests for auto-generated REST endpoints (REQ-222).

Tests the REST route generation layer in two complementary ways:
  1. Direct Python API — tests _parse_where_params, _parse_order_by_params,
     _build_graphql_query, _get_scalar_fields without any HTTP round-trip.
  2. HTTP via AsyncClient — tests the full FastAPI handler when the live
     AppState (schemas, contexts, pools) is available.
"""

from __future__ import annotations

import json

import pytest
import pytest_asyncio

from provisa.api._query_helpers import NO_VARIABLES, request_variables
from provisa.api.rest.generator import (
    _build_graphql_query,
    _get_scalar_fields,
    _parse_order_by_params,
    _parse_where_params,
)
from tests import source_login

pytestmark = [pytest.mark.e2e, pytest.mark.asyncio(loop_scope="session")]

# ---------------------------------------------------------------------------
# Unit-style tests of the Python REST generator API (no HTTP, no PG needed)
# ---------------------------------------------------------------------------


class TestParseWhereParams:
    """Test _parse_where_params — the ?filter=JSON query param (list of field/comparator/value)."""

    @staticmethod
    def _filter(*entries):
        return {"filter": json.dumps(list(entries))}

    async def test_simple_eq_filter(self):
        params = self._filter({"field": "region", "comparator": "eq", "value": "us-east"})
        result = _parse_where_params(params)
        assert result == {"region": {"eq": "us-east"}}

    async def test_numeric_gt_filter(self):
        params = self._filter({"field": "amount", "comparator": "gt", "value": 100})
        result = _parse_where_params(params)
        assert "amount" in result
        assert "gt" in result["amount"]

    async def test_in_filter_list_value(self):
        params = self._filter(
            {"field": "region", "comparator": "in", "value": ["us-east", "eu-west"]}
        )
        result = _parse_where_params(params)
        assert result["region"]["in"] == ["us-east", "eu-west"]

    async def test_unknown_op_ignored(self):
        params = self._filter({"field": "region", "comparator": "INVALID", "value": "x"})
        result = _parse_where_params(params)
        assert result == {}

    async def test_non_where_params_ignored(self):
        params = {"limit": "10", "offset": "0", "region": "us-east"}
        result = _parse_where_params(params)
        assert result == {}

    async def test_multiple_filters_collected(self):
        params = self._filter(
            {"field": "region", "comparator": "eq", "value": "us-east"},
            {"field": "amount", "comparator": "gte", "value": 500},
        )
        result = _parse_where_params(params)
        assert "region" in result
        assert "amount" in result

    async def test_malformed_entry_ignored(self):
        # Missing comparator segment.
        params = self._filter({"field": "region", "value": "us-east"})
        result = _parse_where_params(params)
        assert result == {}


class TestParseOrderByParams:
    """Test _parse_order_by_params — the ?orderBy=JSON query param (list of field/direction)."""

    @staticmethod
    def _order(*entries):
        return {"orderBy": json.dumps(list(entries))}

    async def test_asc_ordering(self):
        params = self._order({"field": "created_at", "direction": "asc"})
        result = _parse_order_by_params(params)
        assert result == [{"field": "created_at", "dir": "asc"}]

    async def test_desc_ordering(self):
        params = self._order({"field": "amount", "direction": "desc"})
        result = _parse_order_by_params(params)
        assert result == [{"field": "amount", "dir": "desc"}]

    async def test_invalid_direction_defaults_to_asc(self):
        params = self._order({"field": "amount", "direction": "INVALID"})
        result = _parse_order_by_params(params)
        assert result[0]["dir"] == "asc"

    async def test_non_order_by_params_ignored(self):
        params = {"limit": "5"}
        result = _parse_order_by_params(params)
        assert result == []

    async def test_multiple_ordering_columns(self):
        params = self._order(
            {"field": "created_at", "direction": "desc"},
            {"field": "amount", "direction": "asc"},
        )
        result = _parse_order_by_params(params)
        fields = {o["field"] for o in result}
        assert fields == {"created_at", "amount"}


def _schema():
    from tests.unit.test_rest_generator import _build_test_schema

    return _build_test_schema()[0]


class TestBuildGraphQLQuery:
    """Test _build_graphql_query string construction."""

    async def test_simple_no_args(self):
        q = _build_graphql_query("orders", ["id", "amount"], NO_VARIABLES, [], None, None)
        assert "orders" in q
        assert "id" in q
        assert "amount" in q

    async def test_limit_appears_in_query(self):
        q = _build_graphql_query("orders", ["id"], NO_VARIABLES, [], 5, None)
        assert "limit: 5" in q

    async def test_offset_appears_in_query(self):
        q = _build_graphql_query("orders", ["id"], NO_VARIABLES, [], None, 10)
        assert "offset: 10" in q

    async def test_where_clause_is_a_variable(self):
        variables = request_variables(_schema(), "orders", {"region": {"eq": "us-east"}})
        q = _build_graphql_query("orders", ["id"], variables, [], None, None)
        assert "where: $where" in q
        assert "us-east" not in q
        assert variables.values == {"where": {"region": {"eq": "us-east"}}}

    async def test_order_by_clause_appears(self):
        order_by = [{"field": "amount", "dir": "desc"}]
        q = _build_graphql_query("orders", ["id"], NO_VARIABLES, order_by, None, None)
        assert "order_by" in q
        assert "amount" in q
        assert "desc" in q

    async def test_numeric_value_reads_as_its_column_type(self):
        variables = request_variables(_schema(), "orders", {"amount": {"gt": "100"}})
        # REQ-1961 (amended 2026-11-23): a sized numeric filter value is its exact digits.
        assert variables.values == {"where": {"amount": {"gt": "100"}}}

    async def test_in_operator_value_is_a_list(self):
        where = {"region": {"in": ["us-east", "eu-west"]}}
        variables = request_variables(_schema(), "orders", where)
        assert variables.values == {"where": where}

    async def test_fields_joined_with_space(self):
        fields = ["id", "amount", "region"]
        q = _build_graphql_query("orders", fields, NO_VARIABLES, [], None, None)
        for field in fields:
            assert field in q


class TestGetScalarFields:
    """Test _get_scalar_fields using a minimal in-memory GraphQL schema."""

    def _make_schema(self):
        from graphql import (
            GraphQLField,
            GraphQLInt,
            GraphQLList,
            GraphQLObjectType,
            GraphQLSchema,
            GraphQLString,
        )

        order_type = GraphQLObjectType(
            "Order",
            {
                "id": GraphQLField(GraphQLInt),  # type: ignore[arg-type]
                "region": GraphQLField(GraphQLString),  # type: ignore[arg-type]
                "amount": GraphQLField(GraphQLInt),  # type: ignore[arg-type]
            },
        )
        query_type = GraphQLObjectType(
            "Query",
            {
                "orders": GraphQLField(GraphQLList(order_type)),
            },
        )
        return GraphQLSchema(query=query_type)  # type: ignore[arg-type]

    async def test_scalar_fields_returned(self):
        schema = self._make_schema()
        fields = _get_scalar_fields(schema, "orders")
        assert "id" in fields
        assert "region" in fields
        assert "amount" in fields

    async def test_unknown_table_returns_empty(self):
        schema = self._make_schema()
        fields = _get_scalar_fields(schema, "nonexistent")
        assert fields == []

    async def test_no_query_type_returns_empty(self):
        from graphql import GraphQLSchema

        schema = GraphQLSchema()
        fields = _get_scalar_fields(schema, "orders")
        assert fields == []


# ---------------------------------------------------------------------------
# HTTP integration tests (require live PG + AppState)
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def rest_tenant_db():
    """REQ-074/REQ-1386: a real tenant database for the audit row every executed statement writes.

    query_audit_log lives in the org's tenant schema, so a state that serves a governed REST query
    must be bound to one. A throwaway org id gives this module a schema of its own, dropped at
    teardown.
    """
    import os
    import uuid as _uuid

    from provisa.audit.query_log import init_audit_schema
    from provisa.core.database import Database, create_engine_from_url

    org = f"rest{_uuid.uuid4().hex[:8]}"
    engine = create_engine_from_url(os.environ["TENANT_DATABASE_URL"], pool_size=2)
    db = Database(engine, name="tenant", search_path=f"org_{org}")
    # The full tenant schema, not just the audit tables: the governed pipeline reads the org's
    # registered_tables (REQ-1865 PK bounds, row-materialize lookup) on every compiled query.
    from pathlib import Path

    from provisa.core.db import init_schema

    schema_sql = (Path(__file__).parents[2] / "provisa" / "core" / "schema.sql").read_text()
    await init_schema(db, schema_sql, org_id=org)
    await init_audit_schema(db, org_id=org)
    try:
        yield db
    finally:
        async with db.acquire() as conn:
            await conn.execute(f"DROP SCHEMA IF EXISTS org_{org} CASCADE")
        await db.close()


@pytest.fixture(scope="module")
def _rest_app_state(tenant_db):
    """Build a minimal AppState with a schema for 'admin' role.

    Skips the module if PG is not reachable or the schema is missing.
    """
    pytest.importorskip("asyncpg")
    return None  # actual construction deferred to async fixture below


class TestRestEndpointsHTTP:
    """HTTP-level tests using httpx.AsyncClient against the FastAPI app.

    These tests require a running PostgreSQL instance with the full Provisa
    schema pre-loaded (same stack as the other integration tests).
    """

    async def _make_client(self, rest_tenant_db, with_customers: bool = False):
        """Construct a minimal AppState and return an AsyncClient. ``with_customers`` adds the
        customers table and its relationships with orders in both directions (REQ-1929)."""
        httpx = pytest.importorskip("httpx")
        from provisa.api.rest.generator import create_rest_router
        from provisa.api.app import AppState
        from provisa.compiler.rls import RLSContext
        from fastapi import FastAPI

        # Build a full schema using generate_schema so WHERE/limit args are available
        try:
            from provisa.compiler.schema_gen import SchemaInput, generate_schema
            from provisa.compiler.introspect import ColumnMetadata
            from provisa.compiler.context import build_context

            def _col(name, dtype="varchar(100)", nullable=True):
                return ColumnMetadata(column_name=name, data_type=dtype, is_nullable=nullable)

            tables = [
                {
                    "id": 1,
                    "source_id": "test-pg",
                    "domain_id": "default",
                    "schema_name": "public",
                    "table_name": "orders",
                    # The table's write operations: this suite reads, and the registry row carries
                    # the column the schema build reads (no writes declared).
                    "write_ops": [],
                    "write_returns_rows": False,
                    "write_refused_forms": [],
                    "columns": [
                        {"column_name": "id", "visible_to": ["org_admin"]},
                        {"column_name": "region", "visible_to": ["org_admin"]},
                        {"column_name": "amount", "visible_to": ["org_admin"]},
                    ],
                }
            ]
            column_types = {
                1: [
                    _col("id", "integer", nullable=False),
                    _col("region", "varchar(50)"),
                    _col("amount", "decimal(10,2)"),
                ]
            }
            relationships: list[dict] = []
            if with_customers:
                tables[0]["columns"].append(
                    {"column_name": "customer_id", "visible_to": ["org_admin"]}
                )
                column_types[1].append(_col("customer_id", "integer", nullable=False))
                tables.append(
                    {
                        "id": 2,
                        "source_id": "test-pg",
                        "domain_id": "default",
                        "schema_name": "public",
                        "table_name": "customers",
                        "write_ops": [],
                        "write_returns_rows": False,
                        "write_refused_forms": [],
                        "columns": [
                            {"column_name": "id", "visible_to": ["org_admin"]},
                            {"column_name": "name", "visible_to": ["org_admin"]},
                            {"column_name": "email", "visible_to": ["auditor"]},
                        ],
                    }
                )
                column_types[2] = [
                    _col("id", "integer", nullable=False),
                    _col("name", "varchar(100)"),
                    _col("email", "varchar(200)"),
                ]
                relationships = [
                    {
                        "id": "ord-cust",
                        "source_table_id": 1,
                        "target_table_id": 2,
                        "source_column": "customer_id",
                        "target_column": "id",
                        "cardinality": "many-to-one",
                    },
                    {
                        "id": "cust-ord",
                        "source_table_id": 2,
                        "target_table_id": 1,
                        "source_column": "id",
                        "target_column": "customer_id",
                        "cardinality": "one-to-many",
                        "alias": "orders",
                    },
                ]
            # REQ-1297: an org's data-plane administrator, without the platform-bypass 'admin'
            # capability. Every column above grants org_admin explicitly, so the schema it sees comes
            # from real grants rather than from a wildcard.
            role = {
                "description": "Test role.",
                "id": "org_admin",
                "capabilities": ["query_development", "full_results", "usage", "write"],
                "domain_access": ["*"],
            }
            si = SchemaInput(
                tables=tables,
                relationships=relationships,
                column_types=column_types,
                naming_rules=[],
                role=role,
                domains=[{"id": "default", "description": "Default"}],
                source_types={"test-pg": "postgresql"},
            )
            schema = generate_schema(si)
            ctx = build_context(si)
        except Exception:
            raise

        from provisa.executor.pool import SourcePool
        import os

        source_pool = SourcePool()
        await source_pool.add(
            "test-pg",
            source_type="postgresql",
            host=os.environ.get("PG_HOST", "localhost"),
            port=int(os.environ.get("PG_PORT", "5432")),
            database=os.environ.get("PG_DATABASE", "provisa"),
            # REQ-2387: the source signs in as the source login, not the control plane's.
            user=source_login.USER,
            password=source_login.password(),
            made_at=0,
        )

        app_state = AppState()
        app_state.schemas = {"org_admin": schema}
        app_state.contexts = {"org_admin": ctx}
        app_state.rls_contexts = {"org_admin": RLSContext.empty()}
        # Governance serves a role the columns of the registry a server loads (visible_to).
        app_state.tables = tables
        # Governance takes the acting role's record (38b902192: a role reaches the domains it
        # lists), so the role the request runs as must be loaded, as it is on a real server.
        app_state.roles = {
            "org_admin": {
                "description": "Test role.",
                "id": "org_admin",
                "capabilities": ["full_results"],
                "domain_access": ["*"],
            }
        }
        app_state.source_pools = source_pool
        app_state.source_types = {"test-pg": "postgresql"}
        app_state.source_dialects = {"test-pg": "postgres"}
        app_state.masking_rules = {}
        app_state.tenant_db = rest_tenant_db
        app_state.record_db = app_state.tenant_db
        app_state.model_db = app_state.tenant_db
        # REST routes are domain-scoped (/data/rest/{domain_id}/{table_name}); the handler resolves
        # the GraphQL field via this path map (REQ-256).
        path_map = {
            "orders": {"domain_id": "default", "table_name": "orders", "path_name": "orders"}
        }
        if with_customers:
            path_map["customers"] = {
                "domain_id": "default",
                "table_name": "customers",
                "path_name": "customers",
            }
        app_state.table_path_maps = {"org_admin": path_map}

        app = FastAPI()
        rest_router = create_rest_router(app_state)
        app.include_router(rest_router)
        # REST handlers read the caller's role from request.state.role, which the
        # AuthMiddleware populates. In unsecured mode (provider=None) it honors
        # x-provisa-role, defaulting to admin — the role this schema is keyed under
        # (REQ-273). Without the middleware installed, request.state.role is unset
        # and every governed REST route hard-fails 401 (REQ per commit 935589f0).
        from provisa.auth.middleware import AuthMiddleware

        # The deployment org is the one this state serves, as the server's resolver names it: the
        # middleware binds it to read the platform plane, and only its runtime is built here.
        app.add_middleware(AuthMiddleware, default_org_id=app_state.org_id)

        transport = httpx.ASGITransport(app=app)
        client = httpx.AsyncClient(transport=transport, base_url="http://test")
        return client, source_pool

    async def test_get_list_endpoint_returns_rows(self, rest_tenant_db):
        """GET /data/rest/orders returns array of objects."""
        client, pool = await self._make_client(rest_tenant_db)

        try:
            async with client:
                response = await client.get("/data/rest/default/orders")
            assert response.status_code == 200
            body = response.json()
            assert "data" in body
            assert isinstance(body["data"], list)
        finally:
            await pool.close_all()

    async def test_fields_dot_paths_return_relationships_nested(self, rest_tenant_db):
        """REQ-1929: ?fields= dot-paths through relationships return the related row nested --
        a many-to-one as an object, a one-to-many as a list -- read from the live database."""
        client, pool = await self._make_client(rest_tenant_db, with_customers=True)

        try:
            async with client:
                orders = await client.get(
                    "/data/rest/default/orders",
                    params={"fields": "id,customer.name", "limit": "5"},
                )
                customers = await client.get(
                    "/data/rest/default/customers",
                    params={"fields": "id,orders.amount", "limit": "5"},
                )
                hidden = await client.get(
                    "/data/rest/default/orders", params={"fields": "id,customer.email"}
                )
            assert orders.status_code == 200, orders.text
            order_rows = orders.json()["data"]
            assert order_rows
            for row in order_rows:
                assert set(row) == {"id", "customer"}
                assert set(row["customer"]) == {"name"}
                assert isinstance(row["customer"]["name"], str)
            assert customers.status_code == 200, customers.text
            customer_rows = customers.json()["data"]
            assert customer_rows
            assert any(row["orders"] for row in customer_rows)
            for row in customer_rows:
                assert isinstance(row["orders"], list)
                for order in row["orders"]:
                    assert set(order) == {"amount"}
            assert hidden.status_code == 400
            assert "'customer.email'" in hidden.text
        finally:
            await pool.close_all()

    async def test_get_list_with_filter(self, rest_tenant_db):
        """GET /data/rest/orders?where.region.eq=us-east filters results."""
        client, pool = await self._make_client(rest_tenant_db)

        try:
            async with client:
                response = await client.get(
                    "/data/rest/default/orders",
                    params={
                        "filter": json.dumps(
                            [{"field": "region", "comparator": "eq", "value": "us-east"}]
                        )
                    },
                )
            assert response.status_code == 200
            body = response.json()
            rows = body.get("data", [])
            for row in rows:
                assert row.get("region") == "us-east"
        finally:
            await pool.close_all()

    async def test_get_list_with_limit(self, rest_tenant_db):
        """GET /data/rest/orders?limit=3 returns at most 3 items."""
        client, pool = await self._make_client(rest_tenant_db)

        try:
            async with client:
                response = await client.get("/data/rest/default/orders", params={"limit": "3"})
            assert response.status_code == 200
            rows = response.json().get("data", [])
            assert len(rows) <= 3
        finally:
            await pool.close_all()

    async def test_get_by_id_not_found(self, rest_tenant_db):
        """GET /data/rest/orders?where.id.eq=99999 returns empty data."""
        client, pool = await self._make_client(rest_tenant_db)

        try:
            async with client:
                response = await client.get(
                    "/data/rest/default/orders",
                    params={
                        "filter": json.dumps([{"field": "id", "comparator": "eq", "value": 99999}])
                    },
                )
            assert response.status_code == 200
            rows = response.json().get("data", [])
            assert rows == []
        finally:
            await pool.close_all()

    async def test_get_list_rls_applied(self, rest_tenant_db):
        """REST endpoint applies RLS for the requesting role (no crash)."""
        client, pool = await self._make_client(rest_tenant_db)

        try:
            async with client:
                response = await client.get("/data/rest/default/orders")
            # RLS may restrict rows but should not cause a 500 error
            assert response.status_code in (200, 403)
        finally:
            await pool.close_all()

    async def test_response_content_type(self, rest_tenant_db):
        """REST response Content-Type is application/json."""
        client, pool = await self._make_client(rest_tenant_db)

        try:
            async with client:
                response = await client.get("/data/rest/default/orders")
            ct = response.headers.get("content-type", "")
            assert "application/json" in ct
        finally:
            await pool.close_all()

    async def test_unknown_table_returns_404(self):
        """GET /data/rest/nonexistent_table returns 404 without PG."""
        httpx = pytest.importorskip("httpx")
        from provisa.api.rest.generator import create_rest_router
        from provisa.api.app import AppState
        from provisa.compiler.rls import RLSContext
        from graphql import (
            GraphQLField,
            GraphQLInt,
            GraphQLList,
            GraphQLObjectType,
            GraphQLSchema,
        )
        from fastapi import FastAPI

        order_type = GraphQLObjectType("Order", {"id": GraphQLField(GraphQLInt)})  # type: ignore[arg-type]
        query_type = GraphQLObjectType("Query", {"orders": GraphQLField(GraphQLList(order_type))})
        schema = GraphQLSchema(query=query_type)  # type: ignore[arg-type]

        from provisa.compiler.sql_gen import CompilationContext

        try:
            ctx = CompilationContext()
        except Exception:
            raise

        app_state = AppState()
        app_state.schemas = {"org_admin": schema}
        app_state.contexts = {"org_admin": ctx}
        app_state.rls_contexts = {"org_admin": RLSContext.empty()}
        # A built surface always has a path map (app_loaders.register_role_surface); this role's
        # has no tables, so the one asked for is unknown.
        app_state.table_path_maps = {"org_admin": {}}

        app = FastAPI()
        app.include_router(create_rest_router(app_state))
        # Unsecured AuthMiddleware sets request.state.role=admin so the request
        # reaches table resolution (404) instead of hard-failing 401 at auth.
        from provisa.auth.middleware import AuthMiddleware

        app.add_middleware(AuthMiddleware, default_org_id=app_state.org_id)

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/data/rest/default/nonexistent_table")
        assert response.status_code == 404
