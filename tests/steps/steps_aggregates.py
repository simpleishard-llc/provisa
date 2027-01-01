# Copyright (c) 2026 Kenneth Stott
# Canary: f27ff6ef-d1c7-4647-8e6e-8ceef795f283
# Canary: {canary}
#
# This source code is licensed under the Business Source License 1.1

"""Step definitions for REQ-196 / REQ-197 / REQ-198 / REQ-199 — aggregate root fields, per-role gating, aggregate MV routing, and view auto-materialization."""

from __future__ import annotations

import asyncio
import time

import pytest

from graphql import GraphQLObjectType
from pytest_bdd import given, when, then, scenarios

from tests.helpers import registry_write_ops, registry_write_returns_rows
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler import naming as _naming
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.context import build_context
from provisa.mv.models import MVDefinition, MVStatus
from tests.unit.test_materialized_view_own_rules import _publish
from tests.unit.test_stored_view_readers import STORED, model  # noqa: F401


scenarios("../features/REQ-196.feature")
scenarios("../features/REQ-197.feature")
scenarios("../features/REQ-198.feature")
scenarios("../features/REQ-199.feature")


@pytest.fixture
def shared_data() -> dict:
    return {}


def _col(name: str, data_type: str = "varchar(100)", nullable: bool = False) -> ColumnMetadata:
    return ColumnMetadata(column_name=name, data_type=data_type, is_nullable=nullable)


@given("a registered table with numeric and comparable columns")
def _registered_table(shared_data):
    _naming.configure(gql="snake")
    tables = [
        {
            "id": 1,
            "source_id": "sales-pg",
            "domain_id": "sales",
            "schema_name": "public",
            "table_name": "orders",
            "write_ops": registry_write_ops("postgresql"),
            "write_returns_rows": registry_write_returns_rows("postgresql"),
            "write_refused_forms": [],
            "enable_aggregates": True,
            "columns": [
                {"column_name": "id", "visible_to": ["admin"]},
                {"column_name": "amount", "visible_to": ["admin"]},
                {"column_name": "qty", "visible_to": ["admin"]},
                {"column_name": "region", "visible_to": ["admin"]},
                {"column_name": "created_at", "visible_to": ["admin"]},
            ],
        }
    ]
    column_types = {
        1: [
            _col("id", "integer"),
            _col("amount", "decimal(10,2)"),
            _col("qty", "integer"),
            _col("region", "varchar(20)"),
            _col("created_at", "timestamp"),
        ],
    }
    role = {"description": "Test role.", "id": "admin", "capabilities": [], "domain_access": ["*"]}
    domains = [{"id": "sales", "description": "Sales"}]
    si = SchemaInput(
        tables=tables,
        relationships=[],
        column_types=column_types,
        naming_rules=[],
        role=role,
        domains=domains,
    )
    shared_data["schema_input"] = si
    # numeric columns (sum/avg/stddev/variance eligible)
    shared_data["numeric_cols"] = {"id", "amount", "qty"}
    # comparable columns (min/max eligible) — numeric + ordered types
    shared_data["comparable_cols"] = {"id", "amount", "qty", "region", "created_at"}
    shared_data["all_cols"] = {"id", "amount", "qty", "region", "created_at"}


@when("the schema compiler runs")
def _compile_schema(shared_data):
    si = shared_data["schema_input"]
    schema = generate_schema(si)
    ctx = build_context(si)
    assert schema is not None, "schema generation returned None"
    assert ctx is not None, "build_context returned None"
    shared_data["schema"] = schema
    shared_data["ctx"] = ctx


@then(
    "a <table>_aggregate root field is generated with sum/avg/stddev/variance on numeric columns, min/max on comparable columns, and count on all columns"
)
def _verify_aggregate_field(shared_data):
    schema = shared_data["schema"]
    query_type = schema.query_type
    assert query_type is not None, "schema has no query type"

    # 1. The orders_aggregate root field must exist
    fields = query_type.fields
    assert "orders_aggregate" in fields, (
        f"orders_aggregate root field missing; got {sorted(fields)}"
    )

    agg_field = fields["orders_aggregate"]
    agg_type = agg_field.type
    # unwrap NonNull/List wrappers down to the named object type
    while hasattr(agg_type, "of_type"):
        agg_type = agg_type.of_type
    assert isinstance(agg_type, GraphQLObjectType), (
        f"aggregate root field type is not an object: {agg_type}"
    )

    # 2. The aggregate type exposes an 'aggregate' sub-field (Hasura v2 pattern)
    assert "aggregate" in agg_type.fields, (
        f"aggregate object missing 'aggregate' field; got {sorted(agg_type.fields)}"
    )
    inner = agg_type.fields["aggregate"].type
    while hasattr(inner, "of_type"):
        inner = inner.of_type
    assert isinstance(inner, GraphQLObjectType), f"inner aggregate type is not an object: {inner}"
    agg_fields = inner.fields

    # 3. count must be present on all columns (root-level count field)
    assert "count" in agg_fields, f"aggregate type missing 'count'; got {sorted(agg_fields)}"

    def _agg_op_columns(op_name: str) -> set[str]:
        assert op_name in agg_fields, (
            f"aggregate type missing '{op_name}'; got {sorted(agg_fields)}"
        )
        op_type = agg_fields[op_name].type
        while hasattr(op_type, "of_type"):
            op_type = op_type.of_type
        assert isinstance(op_type, GraphQLObjectType), (
            f"'{op_name}' field type is not an object: {op_type}"
        )
        return set(op_type.fields)

    # 4. sum/avg/stddev/variance must expose exactly the numeric columns
    numeric = shared_data["numeric_cols"]
    for op in ("sum", "avg", "stddev", "variance"):
        cols = _agg_op_columns(op)
        assert numeric.issubset(cols), (
            f"'{op}' missing numeric columns: expected {numeric}, got {cols}"
        )
        # non-numeric columns must not appear under numeric ops
        assert "region" not in cols, f"'{op}' wrongly includes non-numeric column 'region'"
        assert "created_at" not in cols, f"'{op}' wrongly includes non-numeric column 'created_at'"

    # 5. min/max must expose all comparable columns (numeric + ordered types)
    comparable = shared_data["comparable_cols"]
    for op in ("min", "max"):
        cols = _agg_op_columns(op)
        assert comparable.issubset(cols), (
            f"'{op}' missing comparable columns: expected {comparable}, got {cols}"
        )

    # 6. No steward configuration was supplied beyond enable_aggregates — default behaviour
    si = shared_data["schema_input"]
    orders_table = next(t for t in si.tables if t["table_name"] == "orders")
    assert "aggregate_config" not in orders_table, (
        "default behaviour must not require explicit aggregate_config"
    )


# ---------------------------------------------------------------------------
# REQ-197 — per-role aggregate gating via allow_aggregations
# ---------------------------------------------------------------------------


@given("a role without allow_aggregations permission")
def _role_without_aggregations(shared_data):
    _naming.configure(gql="snake")
    tables = [
        {
            "id": 1,
            "source_id": "sales-pg",
            "domain_id": "sales",
            "schema_name": "public",
            "table_name": "orders",
            "write_ops": registry_write_ops("postgresql"),
            "write_returns_rows": registry_write_returns_rows("postgresql"),
            "write_refused_forms": [],
            # Table-level aggregates auto-detection is enabled; gating must be per-role.
            "enable_aggregates": True,
            "columns": [
                {"column_name": "id", "visible_to": ["analyst"]},
                {"column_name": "amount", "visible_to": ["analyst"]},
                {"column_name": "region", "visible_to": ["analyst"]},
            ],
        }
    ]
    column_types = {
        1: [
            _col("id", "integer"),
            _col("amount", "decimal(10,2)"),
            _col("region", "varchar(20)"),
        ],
    }
    # The analyst role can see all columns (so the base table IS exposed) but has
    # allow_aggregations explicitly withheld (default v2 behaviour).
    role = {
        "description": "Test role.",
        "id": "analyst",
        "capabilities": [],
        "domain_access": ["*"],
        "allow_aggregations": False,
    }
    domains = [{"id": "sales", "description": "Sales"}]
    si = SchemaInput(
        tables=tables,
        relationships=[],
        column_types=column_types,
        naming_rules=[],
        role=role,
        domains=domains,
    )
    shared_data["schema_input"] = si


@when("the schema is generated")
def _generate_schema_for_role(shared_data):
    si = shared_data["schema_input"]
    schema = generate_schema(si)
    assert schema is not None, "schema generation returned None"
    shared_data["schema"] = schema


@then("aggregate root fields are not exposed to that role")
def _verify_no_aggregate_for_role(shared_data):
    schema = shared_data["schema"]
    query_type = schema.query_type
    assert query_type is not None, "schema has no query type"

    fields = query_type.fields

    # The base table must still be exposed — the role can read the columns.
    assert "orders" in fields, (
        f"base 'orders' root field should be exposed to the role; got {sorted(fields)}"
    )

    # The aggregate root field must NOT be exposed to a role lacking allow_aggregations.
    assert "orders_aggregate" not in fields, (
        "aggregate root field 'orders_aggregate' must not be exposed to a role "
        f"without allow_aggregations; got {sorted(fields)}"
    )

    # No aggregate-style root field of any kind should leak through.
    agg_leaks = [name for name in fields if name.endswith("_aggregate")]
    assert not agg_leaks, f"unexpected aggregate root fields exposed to gated role: {agg_leaks}"


# ---------------------------------------------------------------------------
# REQ-198 — aggregate MV routing (query rewrite to use a covering MV)
# ---------------------------------------------------------------------------


@given("an aggregate query whose pattern matches a materialized view")
def _aggregate_query_matching_mv(shared_data):
    # A fresh view pre-aggregating sales.public.orders by region; its id names no base table so
    # base-table absence can be checked after the rewrite.
    shared_data["mv"] = MVDefinition(
        id="aggmv1",
        source_tables=["orders"],
        target_catalog="mat",
        target_schema="sales_mv",
        sql=(
            'SELECT "region", SUM("amount") AS "total_amount", SUM("qty") AS "total_qty" '
            'FROM "sales_pg"."public"."orders" GROUP BY "region"'
        ),
        status=MVStatus.FRESH,
    )
    # The statement as the pipeline's optimize stage sees it: governed, catalog-physical.
    shared_data["base_sql"] = (
        'SELECT "region", SUM("amount"), SUM("qty") FROM "sales_pg"."public"."orders" '
        'GROUP BY "region"'
    )


@when("the compiler processes the query")
def _compiler_processes_query(shared_data):
    from provisa.compiler.sql_types import CompilationContext
    from tests.sql_text import reinject

    shared_data["routed"] = reinject(
        shared_data["base_sql"], [shared_data["mv"]], CompilationContext()
    )


@then("it rewrites the query to use the MV instead of the base table")
def _verify_query_rewritten_to_mv(shared_data):
    routed = shared_data["routed"]
    mv: MVDefinition = shared_data["mv"]
    assert routed is not None and routed.mv.id == mv.id, "no view answered"
    assert mv.target_table in routed.sql, routed.sql
    assert '"orders"' not in routed.sql, f"still reads the base table: {routed.sql}"
    # Each aggregate is re-aggregated over the view's stored sums, grouped as asked.
    assert 'SUM("total_amount")' in routed.sql and 'SUM("total_qty")' in routed.sql, routed.sql
    assert "GROUP BY" in routed.sql.upper(), routed.sql


# ---------------------------------------------------------------------------
# REQ-199 — view auto-materialization: a stale view is served from its stored rows (REQ-1922)
# ---------------------------------------------------------------------------

_VIEW_READ = "SELECT id, customer_name FROM sales.customer"


def _read_view(model, shared_data) -> list[tuple]:  # noqa: F811
    """The analyst's read of the view through the one pipeline, on DuckDB: its rows, with the
    statement that ran kept in ``shared_data["ran"]``."""
    from provisa.pgwire import _pipeline

    async def _go() -> list[tuple]:
        plan = await _pipeline._govern_and_route(_VIEW_READ, "analyst")
        shared_data["ran"] = plan.physical_sql
        return sorted((await model.engine.read(plan)).rows)

    return asyncio.run(_go())


@given("an expensive view eligible for auto-materialization")
def _expensive_view_eligible(model, shared_data, monkeypatch):  # noqa: F811
    # Each of the view's stored names ends in "(stored)", so its rows say where they came from.
    mv = _publish(model, monkeypatch)
    mv.refresh_interval = 3600  # materialized_views.default_ttl
    mv.status = MVStatus.STALE
    assert [m.id for m in model.state.mv_registry.get_due_for_refresh()] == [mv.id]
    shared_data["mv"] = mv


@when("the background loop refreshes it and a query targets that view")
def _background_loop_refresh_and_query(model, shared_data):  # noqa: F811
    mv = shared_data["mv"]
    model.state.mv_registry.mark_refreshed(mv.id, 2, mv.definition)
    assert mv.is_fresh_at(time.time())
    shared_data["fresh_rows"] = _read_view(model, shared_data)


@then(
    "the query uses the MV; if the MV is stale, it is served from its stored rows as they are, "
    "never from a live read (REQ-1922, amended 2026-12-27)"
)
def _verify_stale_view_served_from_stored_rows(model, shared_data):  # noqa: F811
    mv = shared_data["mv"]
    assert shared_data["fresh_rows"] == STORED
    # The source moves on, so a live read would answer otherwise than the stored rows.
    model.engine.con.execute("INSERT INTO pg.public.people VALUES (9, 'Cy')")

    def _expired() -> None:
        mv.last_refresh_at = time.time() - mv.refresh_interval - 1

    def _marked_stale() -> None:
        mv.status = MVStatus.STALE

    for went_stale in (_expired, _marked_stale):
        went_stale()
        assert not mv.is_fresh_at(time.time())
        assert _read_view(model, shared_data) == STORED, shared_data["ran"]
        assert "people" not in shared_data["ran"], shared_data["ran"]
