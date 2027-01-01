# Copyright (c) 2026 Kenneth Stott
# Canary: 6a38e7bb-28a0-42f2-8282-0771bd127040
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration tests for GraphQL schema generation from real Trino metadata."""

from pathlib import Path

import pytest
import pytest_asyncio
from graphql import (
    GraphQLEnumType,
    GraphQLField,
    GraphQLInputObjectType,
    GraphQLObjectType,
    assert_valid_schema,
)

from provisa.compiler.introspect import introspect_table_columns
from provisa.compiler.naming import source_to_catalog
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.core import config_stamp
from provisa.core.config_loader import apply_config, parse_config_dict, register_sources
from provisa.core.db import init_schema
from provisa.core.repositories import (
    domain as domain_repo,
    relationship as rel_repo,
    role as role_repo,
    source as source_repo,
    table as table_repo,
)

pytestmark = [pytest.mark.requires_trino, pytest.mark.integration]

SCHEMA_SQL = (Path(__file__).parent.parent.parent / "provisa" / "core" / "schema.sql").read_text()
FIXTURE_CONFIG = Path(__file__).parent.parent / "fixtures" / "sample_config.yaml"


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def _init_schema(tenant_db):
    await init_schema(tenant_db, SCHEMA_SQL)


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def _load_config(tenant_db, _init_schema, platform_admin_db):
    """Load sample config into PG once per module.

    platform_admin_db: apply_config binds the org vault (REQ-1580/REQ-1730), read off
    state.admin_db — this module brings its own rather than inheriting another module's."""
    async with tenant_db.acquire() as conn:
        await conn.execute("SET search_path TO org_default")
        await conn.execute("""
            TRUNCATE rls_rules, relationships, table_columns,
                     registered_tables, naming_rules, roles, domains, sources
            CASCADE
        """)
        # Load exactly as the server does (parse_config_dict resolves ${env:...}
        # so the sample config's ephemeral ${env:PG_PORT} survives int validation).
        import yaml

        raw = yaml.safe_load(FIXTURE_CONFIG.read_text())
        config = parse_config_dict(raw)
    # The TRUNCATE above also wipes the system-seeded roles (org_admin, platform_admin, ...).
    # Those are schema.sql's rows, not this config's — role_repo.upsert refuses to (re)write
    # org_admin/platform_admin from any config (REQ-1349), so a real deployment never TRUNCATEs
    # them either. Re-run the (idempotent, ON CONFLICT DO NOTHING) seed to restore them before
    # apply_config adds the config-only roles (analyst).
    await init_schema(tenant_db, SCHEMA_SQL)

    # An engine binding is mandatory (not just fidelity to the server): schema_input
    # introspects sales-pg's columns off the live Trino catalog, and apply_config only
    # provisions that catalog when given an engine. Without one, this module's tests
    # depend on some other group_protocols module having registered sales_pg first —
    # a hidden cross-file ordering dependency, and CATALOG_NOT_FOUND whenever this
    # module happens to run before one that does the registration.
    #
    # A bare scaffold state is not enough: apply_config's column introspection
    # (config_loader._upsert_single_table -> engine.introspect_columns) calls
    # state.catalog_for(source.id) (backend.py TrinoBackend.introspect_columns), which
    # only exists on the real provisa.api.app.AppState, backed by state.source_catalogs.
    # That map is populated by _populate_source_catalog_names(config), which must run
    # BEFORE apply_config (app.py:709-714, REQ-1266) so both steps agree on the catalog
    # name. So this binds the engine onto the real app state singleton, exactly as
    # connector_source_harness.py's connector_client fixture does, restoring it after.
    import os

    from provisa.api.app_loaders import _populate_source_catalog_names
    from provisa.federation.engine import build_engine
    from provisa.federation.runtime import EngineRuntime

    import provisa.api.app as app_mod

    import trino

    prior_env = os.environ.get("PROVISA_ENGINE")
    os.environ["PROVISA_ENGINE"] = "trino"
    os.environ.setdefault("PG_PASSWORD", "provisa")
    from tests.conftest import as_deployment_org

    # The module's config load is the deployment org's work, bound like the boot's (REQ-1266).
    from provisa.core.environments import PROD, org_schema
    from provisa.core.model_change import ModelPlane
    from provisa.core.region_stores import open_org_stores

    with as_deployment_org():
        prior_engine = app_mod.state.federation_engine
        prior_conn = app_mod.state.engine_conn
        prior_stores = (app_mod.state.model_db, app_mod.state.tenant_db, app_mod.state.record_db)
        # The org's stores are opened before its source state is built, as boot opens them
        # (startup_seed: open_org_stores over the tenant engine) — never inherited from a module
        # that ran an in-process boot before this one.
        org_id = app_mod.state.org_id
        app_mod.state.model_db, app_mod.state.tenant_db, app_mod.state.record_db = open_org_stores(
            org_schema(org_id, PROD), ModelPlane(org_id, PROD), model_engine=tenant_db.engine
        )
        app_mod.state.federation_engine = EngineRuntime(build_engine(), app_mod.state)
        # bind_terminal only stores connection kwargs (wake-on-traffic, REQ-1043) — it does NOT
        # connect. register_source/introspect_columns both no-op when state.engine_conn is None
        # (backend.py:569, 613), so a real boot's blocking provision()/connect_infra() path is
        # what actually populates it. Connect directly here instead of pulling in that whole path.
        app_mod.state.engine_conn = trino.dbapi.connect(
            host=os.environ.get("TRINO_HOST", "localhost"),
            port=int(os.environ.get("TRINO_PORT", "8080")),
            user="test",
        )
        try:
            # The operator settings resolve from this config, as boot binds them (REQ-1913): its
            # server.commands.allow_host_code admits the python command it declares (REQ-2134).
            # _operator_settings_do_not_cross_modules puts back the prior binding.
            from provisa.core import settings_registry

            settings_registry.bind_config(raw)
            _populate_source_catalog_names(config)
            async with tenant_db.acquire() as conn:
                await conn.execute("SET search_path TO org_default")
                await apply_config(config, conn, app_mod.state.federation_engine)
            # The engine catalogs of the applied sources, as boot issues them (REQ-1919).
            async with tenant_db.acquire() as conn:
                await conn.execute("SET search_path TO org_default")
                # REQ-1914: the stamp the applied sources are no older than.
                made_at = (await config_stamp.read_on(conn))[config_stamp.MODEL]
            register_sources(app_mod.state.federation_engine, list(config.sources), made_at=made_at)
            # And the Kafka sources' catalogs: their topics are registered tables of the model
            # (REQ-1919), introspected off the engine like every other table.
            for kafka_source in raw.get("kafka_sources", []):
                from provisa.api.app_loaders import catalog_name_for_source

                app_mod.state.federation_engine.register_kafka_catalog(
                    kafka_source,
                    catalog_name_for_source(app_mod.state, "kafka", kafka_source["id"], None),
                )
        finally:
            app_mod.state.federation_engine = prior_engine
            app_mod.state.engine_conn = prior_conn
            app_mod.state.model_db, app_mod.state.tenant_db, app_mod.state.record_db = prior_stores
            if prior_env is None:
                os.environ.pop("PROVISA_ENGINE", None)
            else:
                os.environ["PROVISA_ENGINE"] = prior_env


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def schema_input(tenant_db, trino_conn, _load_config) -> dict:
    """Build SchemaInput from loaded config + real Trino metadata."""
    async with tenant_db.acquire() as conn:
        await conn.execute("SET search_path TO org_default")
        tables = await table_repo.list_all(conn)
        rels = await rel_repo.list_all(conn)
        roles = await role_repo.list_all(conn)
        domains = await domain_repo.list_all(conn)
        sources = await source_repo.list_all(conn)
        naming_rules = [
            dict(r) for r in await conn.fetch("SELECT pattern, replacement FROM naming_rules")
        ]

    column_types = {}
    for table in tables:
        catalog = source_to_catalog(table["source_id"])
        cols = introspect_table_columns(
            trino_conn, catalog, table["schema_name"], table["table_name"]
        )
        column_types[table["id"]] = cols

    # What each table's source can take, as the model load stamps it (executor/write_capability.py).
    from provisa.executor.write_capability import table_write_ops, table_write_returns_rows

    source_types = {s["id"]: s["type"] for s in sources}
    for table in tables:
        stype = None if table.get("view_sql") else source_types[table["source_id"]]
        table["write_ops"] = sorted(table_write_ops(table, stype, None, source_path=None))
        table["write_returns_rows"] = table_write_returns_rows(table, stype, None, source_path=None)
        table["write_refused_forms"] = []

    # REQ-2155: as the build registers them -- each grant held by the roles that inherit it, each
    # role with its ancestors' rights folded in.
    from provisa.security.inheritance import expand_column_grants, flatten_role_dicts, role_chains

    expand_column_grants(tables, role_chains(roles))
    return {
        "tables": tables,
        "rels": rels,
        "roles": {r["id"]: r for r in flatten_role_dicts(roles)},
        "domains": domains,
        "column_types": column_types,
        "naming_rules": naming_rules,
    }


def _unwrap_list_type(field: GraphQLField) -> GraphQLObjectType:
    """Unwrap List(NonNull(T)) → T."""
    return field.type.of_type.of_type


def _make_schema_input(schema_input: dict, role_id: str) -> SchemaInput:
    return SchemaInput(
        tables=schema_input["tables"],
        relationships=schema_input["rels"],
        column_types=schema_input["column_types"],
        naming_rules=schema_input["naming_rules"],
        role=schema_input["roles"][role_id],
        domains=schema_input["domains"],
    )


class TestSchemaGenValid:
    def test_admin_schema_validates(self, schema_input):
        si = _make_schema_input(schema_input, "org_admin")
        schema = generate_schema(si)
        assert_valid_schema(schema)  # raises if invalid
        assert schema.query_type is not None

    def test_analyst_schema_validates(self, schema_input):
        si = _make_schema_input(schema_input, "sales_analytics_analyst")
        schema = generate_schema(si)
        assert_valid_schema(schema)  # raises if invalid
        assert schema.query_type is not None


class TestSchemaGenObjectTypes:
    def test_admin_sees_all_three_tables(self, schema_input):
        si = _make_schema_input(schema_input, "org_admin")
        schema = generate_schema(si)
        query = schema.query_type
        assert query is not None
        field_names = set(query.fields.keys())
        assert "orders" in field_names
        assert "customers" in field_names
        assert "products" in field_names

    def test_analyst_sees_only_sales_analytics_domain(self, schema_input):
        """Analyst has access to sales-analytics domain only, not product-catalog."""
        si = _make_schema_input(schema_input, "sales_analytics_analyst")
        schema = generate_schema(si)
        query = schema.query_type
        field_names = set(query.fields.keys())
        assert "orders" in field_names
        assert "customers" in field_names
        # products is in product-catalog domain — analyst can't see it
        assert "products" not in field_names

    def test_orders_type_has_correct_fields(self, schema_input):
        si = _make_schema_input(schema_input, "org_admin")
        schema = generate_schema(si)
        orders_field = schema.query_type.fields["orders"]
        orders_type = _unwrap_list_type(orders_field)
        assert isinstance(orders_type, GraphQLObjectType)
        field_names = set(orders_type.fields.keys())
        assert "id" in field_names
        assert "customerId" in field_names
        assert "amount" in field_names
        assert "region" in field_names


class TestSchemaGenColumnVisibility:
    def test_admin_sees_amount_column(self, schema_input):
        si = _make_schema_input(schema_input, "org_admin")
        schema = generate_schema(si)
        orders_type = _unwrap_list_type(schema.query_type.fields["orders"])
        assert "amount" in orders_type.fields

    def test_analyst_cannot_see_amount_column(self, schema_input):
        """Amount is visible_to [admin] only, not analyst."""
        si = _make_schema_input(schema_input, "sales_analytics_analyst")
        schema = generate_schema(si)
        orders_type = _unwrap_list_type(schema.query_type.fields["orders"])
        assert "amount" not in orders_type.fields

    def test_analyst_can_see_region_column(self, schema_input):
        si = _make_schema_input(schema_input, "sales_analytics_analyst")
        schema = generate_schema(si)
        orders_type = _unwrap_list_type(schema.query_type.fields["orders"])
        assert "region" in orders_type.fields

    def test_admin_sees_email_on_customers(self, schema_input):
        si = _make_schema_input(schema_input, "org_admin")
        schema = generate_schema(si)
        customers_type = _unwrap_list_type(schema.query_type.fields["customers"])
        assert "email" in customers_type.fields

    def test_analyst_cannot_see_email_on_customers(self, schema_input):
        """Email is visible_to [admin] only."""
        si = _make_schema_input(schema_input, "sales_analytics_analyst")
        schema = generate_schema(si)
        customers_type = _unwrap_list_type(schema.query_type.fields["customers"])
        assert "email" not in customers_type.fields


class TestSchemaGenRelationships:
    def test_orders_has_customers_relationship(self, schema_input):
        """orders → customers (many-to-one) should produce a singular 'customer' field."""
        si = _make_schema_input(schema_input, "org_admin")
        schema = generate_schema(si)
        orders_type = _unwrap_list_type(schema.query_type.fields["orders"])
        assert "customer" in orders_type.fields
        customers_field = orders_type.fields["customer"]
        # many-to-one: single object, not a list
        assert isinstance(customers_field.type, GraphQLObjectType)

    def test_relationship_visible_when_both_domains_accessible(self, schema_input):
        """Admin has '*' domain access — should see the relationship."""
        si = _make_schema_input(schema_input, "org_admin")
        schema = generate_schema(si)
        orders_type = _unwrap_list_type(schema.query_type.fields["orders"])
        assert "customer" in orders_type.fields

    def test_analyst_sees_relationship_within_domain(self, schema_input):
        """Both orders and customers are in sales-analytics — analyst should see it."""
        si = _make_schema_input(schema_input, "sales_analytics_analyst")
        schema = generate_schema(si)
        orders_type = _unwrap_list_type(schema.query_type.fields["orders"])
        assert "customer" in orders_type.fields


class TestSchemaGenQueryArgs:
    def test_query_field_has_limit_offset(self, schema_input):
        si = _make_schema_input(schema_input, "org_admin")
        schema = generate_schema(si)
        orders_field = schema.query_type.fields["orders"]
        assert "limit" in orders_field.args
        assert "offset" in orders_field.args

    def test_query_field_has_where_arg(self, schema_input):
        si = _make_schema_input(schema_input, "org_admin")
        schema = generate_schema(si)
        orders_field = schema.query_type.fields["orders"]
        assert "where" in orders_field.args
        where_type = orders_field.args["where"].type
        assert isinstance(where_type, GraphQLInputObjectType)

    def test_where_has_column_filters(self, schema_input):
        si = _make_schema_input(schema_input, "org_admin")
        schema = generate_schema(si)
        orders_field = schema.query_type.fields["orders"]
        where_type = orders_field.args["where"].type
        assert "id" in where_type.fields
        assert "region" in where_type.fields

    def test_where_has_and_or_combinators(self, schema_input):
        si = _make_schema_input(schema_input, "org_admin")
        schema = generate_schema(si)
        orders_field = schema.query_type.fields["orders"]
        where_type = orders_field.args["where"].type
        assert "_and" in where_type.fields
        assert "_or" in where_type.fields

    def test_query_field_has_order_by(self, schema_input):
        si = _make_schema_input(schema_input, "org_admin")
        schema = generate_schema(si)
        orders_field = schema.query_type.fields["orders"]
        assert "order_by" in orders_field.args

    def test_order_by_has_column_fields(self, schema_input):
        """Hasura v2 pattern: each column is a field with OrderDirection type."""
        si = _make_schema_input(schema_input, "org_admin")
        schema = generate_schema(si)
        orders_field = schema.query_type.fields["orders"]
        order_by_list_type = orders_field.args["order_by"].type
        # List(NonNull(OrdersOrderBy))
        order_by_type = order_by_list_type.of_type.of_type
        # At least one column field should exist with OrderDirection enum type
        assert len(order_by_type.fields) > 0
        enum_fields = [
            (name, f)
            for name, f in order_by_type.fields.items()
            if isinstance(f.type, GraphQLEnumType)
        ]
        assert len(enum_fields) > 0
        for field_name, field_def in enum_fields:
            assert "asc" in field_def.type.values
            assert "desc" in field_def.type.values
            assert "asc_nulls_first" in field_def.type.values


class TestSchemaGenNaming:
    def test_naming_rules_applied(self, schema_input):
        """Sample config has rule ^prod_pg_ → ''. Since table names don't match,
        names should remain unchanged."""
        si = _make_schema_input(schema_input, "org_admin")
        schema = generate_schema(si)
        # Table names are 'orders', 'customers', 'products' — no prefix match
        assert "orders" in schema.query_type.fields

    def test_type_names_are_pascal_case(self, schema_input):
        si = _make_schema_input(schema_input, "org_admin")
        schema = generate_schema(si)
        orders_type = _unwrap_list_type(schema.query_type.fields["orders"])
        assert orders_type.name == "Orders"
