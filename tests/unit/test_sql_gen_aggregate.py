# Copyright (c) 2026 Kenneth Stott
# Canary: 9b628d9b-6618-4ce0-b4a3-44461e8b3106
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Aggregate and alias tests for sql_gen — split from test_sql_gen.py for size."""

import pytest
import sqlglot
from graphql import parse, validate

from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler import naming as _naming
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.context import build_context


def _col(name: str, data_type: str = "varchar(100)", nullable: bool = False) -> ColumnMetadata:
    return ColumnMetadata(column_name=name, data_type=data_type, is_nullable=nullable)


def _build_schema_and_ctx(
    tables=None,
    relationships=None,
    role_id="admin",
    naming_rules=None,
    role_extra=None,
    metrics=None,
    column_types=None,
):
    _naming.configure(gql="snake")
    if tables is None:
        tables = [
            {
                "id": 1,
                "source_id": "sales-pg",
                "domain_id": "sales",
                "schema_name": "public",
                "table_name": "orders",
                "enable_aggregates": True,
                "columns": [
                    {"column_name": "id", "visible_to": ["admin", "analyst"]},
                    {"column_name": "customer_id", "visible_to": ["admin", "analyst"]},
                    {"column_name": "amount", "visible_to": ["admin"]},
                    {"column_name": "region", "visible_to": ["admin"]},
                    {"column_name": "status", "visible_to": ["admin"]},
                    {"column_name": "created_at", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
            {
                "id": 2,
                "source_id": "sales-pg",
                "domain_id": "sales",
                "schema_name": "public",
                "table_name": "customers",
                "columns": [
                    {"column_name": "id", "visible_to": ["admin"]},
                    {"column_name": "name", "visible_to": ["admin"]},
                    {"column_name": "email", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
        ]
    if relationships is None:
        relationships = [
            {
                "id": "r1",
                "source_table_id": 1,
                "target_table_id": 2,
                "source_column": "customer_id",
                "target_column": "id",
                "cardinality": "many-to-one",
            }
        ]
    if column_types is None:
        column_types = {
            1: [
                _col("id", "integer"),
                _col("customer_id", "integer"),
                _col("amount", "decimal(10,2)"),
                _col("region", "varchar(20)"),
                _col("status", "varchar(20)"),
                _col("created_at", "timestamp"),
            ],
            2: [
                _col("id", "integer"),
                _col("name", "varchar(100)"),
                _col("email", "varchar(200)"),
            ],
        }
    role = {"id": role_id, "capabilities": [], "domain_access": ["*"], **(role_extra or {})}
    domains = [{"id": "sales", "description": "Sales"}]
    si = SchemaInput(
        tables=tables,
        relationships=relationships,
        column_types=column_types,
        naming_rules=naming_rules or [],
        role=role,
        domains=domains,
        metrics=metrics or [],
    )
    schema = generate_schema(si)
    ctx = build_context(si)
    return schema, ctx


@pytest.fixture
def schema_and_ctx():
    return _build_schema_and_ctx()


class TestAggregate:
    def test_aggregate_schema_generated(self, schema_and_ctx):
        """orders_aggregate root field exists in the schema."""
        schema, ctx = schema_and_ctx
        query_type = schema.query_type
        assert "orders_aggregate" in query_type.fields

    def test_aggregate_count_compiles(self, schema_and_ctx):
        schema, ctx = schema_and_ctx
        doc = parse("""
            { orders_aggregate {
                aggregate { count }
            } }
        """)
        errors = validate(schema, doc)
        assert not errors
        results = compile_query(doc, ctx)
        assert len(results) == 1
        q = results[0]
        assert q.root_field == "orders_aggregate"
        assert "COUNT(*)" in q.sql
        assert 'FROM "public"."orders"' in q.sql
        # REQ-826: an aggregate carries the registered tables it reads, like any statement
        assert q.table_ids and all(isinstance(t, int) for t in q.table_ids)
        assert q.table_ids == frozenset({ctx.tables["orders"].table_id})

    def test_aggregate_sum_only_numeric(self, schema_and_ctx):
        """sum fields should only include numeric columns (amount), not varchar (region)."""
        schema, ctx = schema_and_ctx
        agg_type = schema.query_type.fields["orders_aggregate"].type
        agg_fields_type = agg_type.fields["aggregate"].type
        sum_type = agg_fields_type.fields["sum"].type
        sum_field_names = set(sum_type.fields.keys())
        assert "amount" in sum_field_names
        assert "id" in sum_field_names
        assert "region" not in sum_field_names
        assert "status" not in sum_field_names

    def test_aggregate_avg_only_numeric(self, schema_and_ctx):
        schema, ctx = schema_and_ctx
        agg_type = schema.query_type.fields["orders_aggregate"].type
        agg_fields_type = agg_type.fields["aggregate"].type
        avg_type = agg_fields_type.fields["avg"].type
        avg_field_names = set(avg_type.fields.keys())
        assert "amount" in avg_field_names
        assert "region" not in avg_field_names

    def test_aggregate_min_max_include_comparable(self, schema_and_ctx):
        schema, ctx = schema_and_ctx
        agg_type = schema.query_type.fields["orders_aggregate"].type
        agg_fields_type = agg_type.fields["aggregate"].type
        min_type = agg_fields_type.fields["min"].type
        min_field_names = set(min_type.fields.keys())
        assert "amount" in min_field_names
        assert "region" in min_field_names
        assert "created_at" in min_field_names

    def test_aggregate_sum_avg_sql(self, schema_and_ctx):
        schema, ctx = schema_and_ctx
        doc = parse("""
            { orders_aggregate {
                aggregate {
                    count
                    sum { amount }
                    avg { amount }
                }
            } }
        """)
        errors = validate(schema, doc)
        assert not errors
        results = compile_query(doc, ctx)
        q = results[0]
        assert "COUNT(*)" in q.sql
        assert 'SUM("amount")' in q.sql
        assert 'AVG("amount")' in q.sql

    def test_aggregate_min_max_sql(self, schema_and_ctx):
        schema, ctx = schema_and_ctx
        doc = parse("""
            { orders_aggregate {
                aggregate {
                    min { amount region }
                    max { amount region }
                }
            } }
        """)
        errors = validate(schema, doc)
        assert not errors
        results = compile_query(doc, ctx)
        q = results[0]
        assert 'MIN("amount")' in q.sql
        assert 'MIN("region")' in q.sql
        assert 'MAX("amount")' in q.sql
        assert 'MAX("region")' in q.sql

    def test_aggregate_where_clause(self, schema_and_ctx):
        schema, ctx = schema_and_ctx
        doc = parse("""
            { orders_aggregate(where: { region: { eq: "us-east" } }) {
                aggregate { count }
            } }
        """)
        errors = validate(schema, doc)
        assert not errors
        results = compile_query(doc, ctx)
        q = results[0]
        assert "COUNT(*)" in q.sql
        assert 'WHERE "region" = $1' in q.sql
        assert q.params == ["us-east"]

    def test_aggregate_nodes_field(self, schema_and_ctx):
        schema, ctx = schema_and_ctx
        agg_type = schema.query_type.fields["orders_aggregate"].type
        assert "nodes" in agg_type.fields

    def test_aggregate_role_gating(self):
        _naming.configure(gql="snake")
        tables = [
            {
                "id": 1,
                "source_id": "pg",
                "domain_id": "d",
                "schema_name": "public",
                "table_name": "orders",
                "enable_aggregates": True,
                "columns": [
                    {"column_name": "id", "visible_to": ["admin", "limited"]},
                    {"column_name": "amount", "visible_to": ["admin"]},
                    {"column_name": "status", "visible_to": ["admin", "limited"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
        ]
        col_types = {
            1: [_col("id", "integer"), _col("amount", "decimal(10,2)"), _col("status", "varchar")],
        }
        si = SchemaInput(
            tables=tables,
            relationships=[],
            column_types=col_types,
            naming_rules=[],
            role={"id": "limited", "capabilities": [], "domain_access": ["*"]},
            domains=[{"id": "d", "description": "D"}],
        )
        schema = generate_schema(si)
        agg_type = schema.query_type.fields["orders_aggregate"].type
        agg_fields_type = agg_type.fields["aggregate"].type
        sum_type = agg_fields_type.fields["sum"].type
        assert "id" in sum_type.fields
        assert "amount" not in sum_type.fields

    def test_aggregate_where_compiles_correct_sql(self, schema_and_ctx):
        schema, ctx = schema_and_ctx
        doc = parse("""
            { orders_aggregate(where: { status: { eq: "shipped" }, region: { eq: "eu" } }) {
                aggregate { count sum { amount } }
            } }
        """)
        errors = validate(schema, doc)
        assert not errors
        results = compile_query(doc, ctx)
        q = results[0]
        assert "COUNT(*)" in q.sql
        assert 'SUM("amount")' in q.sql
        assert "$1" in q.sql
        assert "$2" in q.sql
        assert len(q.params) == 2
        assert "shipped" in q.params
        assert "eu" in q.params

    def test_aggregate_no_numeric_columns_only_count(self):
        _naming.configure(gql="snake")
        tables = [
            {
                "id": 1,
                "source_id": "pg",
                "domain_id": "d",
                "schema_name": "public",
                "table_name": "tags",
                "enable_aggregates": True,
                "columns": [
                    {"column_name": "name", "visible_to": ["admin"]},
                    {"column_name": "category", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
        ]
        col_types = {
            1: [_col("name", "varchar(50)"), _col("category", "varchar(50)")],
        }
        si = SchemaInput(
            tables=tables,
            relationships=[],
            column_types=col_types,
            naming_rules=[],
            role={"id": "admin", "capabilities": [], "domain_access": ["*"]},
            domains=[{"id": "d", "description": "D"}],
        )
        schema = generate_schema(si)
        agg_type = schema.query_type.fields["tags_aggregate"].type
        agg_fields_type = agg_type.fields["aggregate"].type
        assert "count" in agg_fields_type.fields
        assert "sum" not in agg_fields_type.fields
        assert "avg" not in agg_fields_type.fields
        assert "min" in agg_fields_type.fields
        assert "max" in agg_fields_type.fields
        ctx = build_context(si)
        doc = parse("{ tags_aggregate { aggregate { count } } }")
        errors = validate(schema, doc)
        assert not errors
        results = compile_query(doc, ctx)
        assert "COUNT(*)" in results[0].sql

    def test_aggregate_nodes_returns_rows_alongside_aggregate(self, schema_and_ctx):
        schema, ctx = schema_and_ctx
        doc = parse("""
            { orders_aggregate {
                aggregate { count sum { amount } }
                nodes { id amount region }
            } }
        """)
        errors = validate(schema, doc)
        assert not errors
        results = compile_query(doc, ctx)
        q = results[0]
        assert "COUNT(*)" in q.sql
        assert 'SUM("amount")' in q.sql
        agg_cols = [c for c in q.columns if c.nested_in and c.nested_in.startswith("aggregate")]
        assert len(agg_cols) >= 2

    def test_aggregate_multiple_functions_in_one_query(self, schema_and_ctx):
        schema, ctx = schema_and_ctx
        doc = parse("""
            { orders_aggregate {
                aggregate {
                    count
                    sum { amount id }
                    avg { amount }
                }
            } }
        """)
        errors = validate(schema, doc)
        assert not errors
        results = compile_query(doc, ctx)
        q = results[0]
        assert "COUNT(*)" in q.sql
        assert 'SUM("amount")' in q.sql
        assert 'SUM("id")' in q.sql
        assert 'AVG("amount")' in q.sql
        select_part = q.sql.split("FROM")[0]
        assert select_part.count(",") >= 3

    def test_aggregate_excludes_relationship_fields_from_sum_avg(self):
        _naming.configure(gql="snake")
        tables = [
            {
                "id": 1,
                "source_id": "pg",
                "domain_id": "d",
                "schema_name": "public",
                "table_name": "orders",
                "enable_aggregates": True,
                "columns": [
                    {"column_name": "id", "visible_to": ["admin"]},
                    {"column_name": "customer_id", "visible_to": ["admin"]},
                    {"column_name": "amount", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
            {
                "id": 2,
                "source_id": "pg",
                "domain_id": "d",
                "schema_name": "public",
                "table_name": "customers",
                "columns": [
                    {"column_name": "id", "visible_to": ["admin"]},
                    {"column_name": "name", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
        ]
        rels = [
            {
                "id": "r1",
                "source_table_id": 1,
                "target_table_id": 2,
                "source_column": "customer_id",
                "target_column": "id",
                "cardinality": "many-to-one",
            }
        ]
        col_types = {
            1: [
                _col("id", "integer"),
                _col("customer_id", "integer"),
                _col("amount", "decimal(10,2)"),
            ],
            2: [_col("id", "integer"), _col("name", "varchar")],
        }
        si = SchemaInput(
            tables=tables,
            relationships=rels,
            column_types=col_types,
            naming_rules=[],
            role={"id": "admin", "capabilities": [], "domain_access": ["*"]},
            domains=[{"id": "d", "description": "D"}],
        )
        schema = generate_schema(si)
        agg_type = schema.query_type.fields["orders_aggregate"].type
        agg_fields_type = agg_type.fields["aggregate"].type
        sum_type = agg_fields_type.fields["sum"].type
        sum_field_names = set(sum_type.fields.keys())
        assert "customers" not in sum_field_names
        assert "id" in sum_field_names
        assert "customer_id" in sum_field_names
        assert "amount" in sum_field_names

    def test_aggregate_nodes_are_a_column_of_its_one_statement(self, schema_and_ctx):
        # Its one row holds the rows it aggregates beside the aggregates: no second statement.
        schema, ctx = schema_and_ctx
        doc = parse("""
            { orders_aggregate {
                aggregate { count max { rating: amount } }
                nodes { id amount region }
            } }
        """)
        assert not validate(schema, doc)
        q = compile_query(doc, ctx.with_exact_decimals())[0]
        assert q.has_nodes
        assert "COUNT(*)" in q.sql and 'FROM "public"."orders"' in q.sql
        assert (
            "JSON_AGG(JSON_OBJECT('id': \"id\", "
            "'amount': PROVISA_JSON_MEMBER(\"amount\", 'numeric'), 'region': \"region\"))"
        ) in q.sql
        assert [c.field_name for c in q.columns if c.nested_in is None] == ["nodes"]

    def test_aggregate_nodes_read_its_where(self, schema_and_ctx):
        schema, ctx = schema_and_ctx
        doc = parse("""
            { orders_aggregate(where: { region: { eq: "us-east" } }) {
                aggregate { count }
                nodes { id region }
            } }
        """)
        assert not validate(schema, doc)
        q = compile_query(doc, ctx)[0]
        assert 'WHERE "region" = $1' in q.sql and q.params == ["us-east"]

    def test_aggregate_only_no_nodes(self, schema_and_ctx):
        schema, ctx = schema_and_ctx
        doc = parse("""
            { orders_aggregate {
                aggregate { count }
            } }
        """)
        q = compile_query(doc, ctx)[0]
        assert not q.has_nodes and "JSON_AGG" not in q.sql.upper()

    def test_aggregate_per_role_gating_admin_vs_analyst(self):
        _naming.configure(gql="snake")
        tables = [
            {
                "id": 1,
                "source_id": "pg",
                "domain_id": "d",
                "schema_name": "public",
                "table_name": "orders",
                "enable_aggregates": True,
                "columns": [
                    {"column_name": "id", "visible_to": ["admin", "analyst"]},
                    {"column_name": "amount", "visible_to": ["admin"]},
                    {"column_name": "cost", "visible_to": ["admin"]},
                    {"column_name": "region", "visible_to": ["admin", "analyst"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
        ]
        col_types = {
            1: [
                _col("id", "integer"),
                _col("amount", "decimal(10,2)"),
                _col("cost", "decimal(10,2)"),
                _col("region", "varchar(50)"),
            ],
        }
        si_admin = SchemaInput(
            tables=tables,
            relationships=[],
            column_types=col_types,
            naming_rules=[],
            role={"id": "admin", "capabilities": [], "domain_access": ["*"]},
            domains=[{"id": "d", "description": "D"}],
        )
        schema_admin = generate_schema(si_admin)
        agg_admin = schema_admin.query_type.fields["orders_aggregate"].type
        sum_admin = agg_admin.fields["aggregate"].type.fields["sum"].type
        admin_sum_fields = set(sum_admin.fields.keys())
        assert "id" in admin_sum_fields
        assert "amount" in admin_sum_fields
        assert "cost" in admin_sum_fields

        si_analyst = SchemaInput(
            tables=tables,
            relationships=[],
            column_types=col_types,
            naming_rules=[],
            role={"id": "analyst", "capabilities": [], "domain_access": ["*"]},
            domains=[{"id": "d", "description": "D"}],
        )
        schema_analyst = generate_schema(si_analyst)
        agg_analyst = schema_analyst.query_type.fields["orders_aggregate"].type
        agg_fields_analyst = agg_analyst.fields["aggregate"].type
        sum_analyst = agg_fields_analyst.fields["sum"].type
        analyst_sum_fields = set(sum_analyst.fields.keys())
        assert "id" in analyst_sum_fields
        assert "amount" not in analyst_sum_fields
        assert "cost" not in analyst_sum_fields
        assert len(analyst_sum_fields) < len(admin_sum_fields)


def test_canonical_field_no_alias():
    """canonical_field equals root_field when no alias is used."""
    schema, ctx = _build_schema_and_ctx()
    doc = parse("{ orders { id } }")
    results = compile_query(doc, ctx)
    q = results[0]
    assert q.root_field == "orders"
    assert q.canonical_field == "orders"


def test_canonical_field_with_alias():
    """canonical_field is the schema name; root_field is the alias."""
    schema, ctx = _build_schema_and_ctx()
    doc = parse("{ my_alias: orders { id } }")
    results = compile_query(doc, ctx)
    q = results[0]
    assert q.root_field == "my_alias"
    assert q.canonical_field == "orders"


def test_canonical_field_aggregate_with_alias():
    """canonical_field is the schema name on aggregate queries."""
    schema, ctx = _build_schema_and_ctx()
    doc = parse("{ my_agg: orders_aggregate { aggregate { count } } }")
    results = compile_query(doc, ctx)
    q = results[0]
    assert q.root_field == "my_agg"
    assert q.canonical_field == "orders_aggregate"


def test_aggregate_column_alias_appears_as_sql_alias():
    """SUM col alias produces AS in the SQL."""
    schema, ctx = _build_schema_and_ctx()
    doc = parse("""
        {
            orders_aggregate {
                aggregate {
                    total: sum { rev: amount }
                }
            }
        }
    """)
    results = compile_query(doc, ctx)
    q = results[0]
    assert 'SUM("amount") AS "rev"' in q.sql


def test_aggregate_unaliased_column_no_sql_alias():
    """Unaliased column produces no AS in the SQL."""
    schema, ctx = _build_schema_and_ctx()
    doc = parse("{ orders_aggregate { aggregate { sum { amount } } } }")
    results = compile_query(doc, ctx)
    q = results[0]
    assert 'SUM("amount")' in q.sql
    assert "AS" not in q.sql


def test_field_alias_used_as_response_key():
    """root_field on CompiledQuery must equal the alias when one is present."""
    schema, ctx = _build_schema_and_ctx()
    doc = parse("{ my_alias: orders { id } }")
    results = compile_query(doc, ctx)
    assert len(results) == 1
    assert results[0].root_field == "my_alias"


def test_aggregate_alias_used_as_response_key():
    """_aggregate root_field must equal the alias when one is present."""
    schema, ctx = _build_schema_and_ctx()
    doc = parse("{ my_agg: orders_aggregate { aggregate { count } } }")
    results = compile_query(doc, ctx)
    assert len(results) == 1
    assert results[0].root_field == "my_agg"


def test_aggregate_aliases_at_all_levels():
    """Aliases on aggregate/func/column keys propagate to ColumnRef nested_in and field_name."""
    schema, ctx = _build_schema_and_ctx()
    doc = parse("""
        {
            test: orders_aggregate {
                derived: aggregate {
                    total: sum {
                        rev: amount
                    }
                }
            }
        }
    """)
    results = compile_query(doc, ctx)
    assert len(results) == 1
    q = results[0]
    assert q.root_field == "test"
    assert q.agg_alias == "derived"
    sum_cols = [c for c in q.columns if c.nested_in and "total" in c.nested_in]
    assert len(sum_cols) == 1
    assert sum_cols[0].field_name == "rev"
    assert sum_cols[0].nested_in == "derived.total"


class TestStddevVariance:
    """REQ-196: numeric columns also get stddev/variance aggregate fields."""

    def test_stddev_variance_fields_in_schema(self):
        schema, _ = _build_schema_and_ctx()
        agg_fields_type = schema.query_type.fields["orders_aggregate"].type.fields["aggregate"].type
        assert "stddev" in agg_fields_type.fields
        assert "variance" in agg_fields_type.fields

    def test_stddev_only_numeric(self):
        schema, _ = _build_schema_and_ctx()
        agg_fields_type = schema.query_type.fields["orders_aggregate"].type.fields["aggregate"].type
        stddev_fields = set(agg_fields_type.fields["stddev"].type.fields.keys())
        assert "amount" in stddev_fields
        assert "region" not in stddev_fields

    def test_stddev_compiles_to_sql(self):
        schema, ctx = _build_schema_and_ctx()
        doc = parse("""
            { orders_aggregate {
                aggregate { stddev { amount } }
            } }
        """)
        assert not validate(schema, doc)
        q = compile_query(doc, ctx)[0]
        assert "STDDEV(" in q.sql.upper()

    def test_variance_compiles_to_sql(self):
        schema, ctx = _build_schema_and_ctx()
        doc = parse("""
            { orders_aggregate {
                aggregate { variance { amount } }
            } }
        """)
        assert not validate(schema, doc)
        q = compile_query(doc, ctx)[0]
        # REQ-913: built as a tree; PostgreSQL writes VARIANCE as VAR_SAMP, its other name.
        assert q.statement_tree.find(sqlglot.exp.Variance) is not None
        assert "VAR_SAMP(" in q.sql.upper()


class TestAggregateGating:
    """REQ-197: the "no_aggregations" capability gates the <table>_aggregate root field."""

    def test_aggregate_present_by_default(self):
        schema, _ = _build_schema_and_ctx()
        assert "orders_aggregate" in schema.query_type.fields

    def test_aggregate_absent_when_capability_denies(self):
        schema, _ = _build_schema_and_ctx(role_extra={"capabilities": ["no_aggregations"]})
        assert "orders_aggregate" not in schema.query_type.fields
        # plain table field is still present
        assert "orders" in schema.query_type.fields

    def test_aggregate_present_with_unrelated_capabilities(self):
        schema, _ = _build_schema_and_ctx(role_extra={"capabilities": ["table_registration"]})
        assert "orders_aggregate" in schema.query_type.fields


# ---------------------------------------------------------------------------
# REQ-1319/REQ-1320: metrics block inside _aggregate + fact-table defaults
# ---------------------------------------------------------------------------

_FACT_TABLES = [
    {
        "id": 1,
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema_name": "public",
        "table_name": "orders",
        "modeling_role": "fact",  # REQ-1320: no explicit enable_aggregates
        "description": "Order fact rows",
        "columns": [
            {"column_name": "id", "visible_to": ["admin", "analyst"]},
            {"column_name": "customer_id", "visible_to": ["admin", "analyst"]},
            {"column_name": "amount", "visible_to": ["admin", "analyst"]},
            {"column_name": "refunds", "visible_to": ["admin", "analyst"]},
            {"column_name": "region", "visible_to": ["admin", "analyst"]},
        ],
        "write_ops": ["delete", "insert", "update"],
        "write_returns_rows": True,
        "write_refused_forms": [],
    },
    {
        "id": 2,
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema_name": "public",
        "table_name": "customers",
        "modeling_role": "dimension",
        "modeling_history": "scd2",
        "description": "Customer dimension",
        "columns": [
            {"column_name": "id", "visible_to": ["admin"]},
            {"column_name": "name", "visible_to": ["admin"]},
        ],
        "write_ops": ["delete", "insert", "update"],
        "write_returns_rows": True,
        "write_refused_forms": [],
    },
]

_METRICS = [
    {
        "name": "net_revenue",
        "expression": "SUM(orders.amount) - SUM(orders.refunds)",
        "datatype": None,
        "description": "Gross minus refunds.",
        "ai_context": "Use for revenue questions; excludes tax.",
        "visible_to": ["admin", "analyst", "limited"],
    },
    {
        "name": "customer_count",
        "expression": "COUNT(customers.id)",
        "datatype": None,
        "description": None,
        "ai_context": None,
        "visible_to": ["admin", "analyst", "limited"],
    },
    {
        "name": "admin_only_margin",
        "expression": "AVG(orders.amount)",
        "datatype": None,
        "description": None,
        "ai_context": None,
        "visible_to": ["admin"],
    },
    {
        # Multi-table metric: no single-table aggregate can inline it — never projected.
        "name": "blend",
        "expression": "SUM(orders.amount) / COUNT(customers.id)",
        "datatype": None,
        "description": None,
        "ai_context": None,
        "visible_to": ["admin", "analyst", "limited"],
    },
]


_FACT_COL_TYPES = {
    1: [
        _col("id", "integer"),
        _col("customer_id", "integer"),
        _col("amount", "decimal(10,2)"),
        _col("refunds", "decimal(10,2)"),
        _col("region", "varchar(20)"),
    ],
    2: [_col("id", "integer"), _col("name", "varchar(100)")],
}


def _fact_schema_and_ctx(role_id="admin", tables=None):
    return _build_schema_and_ctx(
        tables=tables or _FACT_TABLES,
        relationships=[],
        role_id=role_id,
        metrics=_METRICS,
        column_types=_FACT_COL_TYPES,
    )


class TestMetricsBlock:
    """REQ-1319: the _aggregate metrics block; REQ-1320: fact defaults + role suffix."""

    def test_fact_table_exposes_aggregate_without_flag(self):
        """REQ-1320: modeling_role=fact defaults enable_aggregates ON."""
        schema, _ = _fact_schema_and_ctx()
        assert "orders_aggregate" in schema.query_type.fields
        # dimension table without the flag stays opt-in
        assert "customers_aggregate" not in schema.query_type.fields

    def test_metrics_block_lists_only_single_table_metrics_for_table(self):
        schema, _ = _fact_schema_and_ctx()
        agg_fields = schema.query_type.fields["orders_aggregate"].type.fields["aggregate"].type
        metric_names = set(agg_fields.fields["metrics"].type.fields.keys())
        assert metric_names == {"net_revenue", "admin_only_margin"}
        assert "customer_count" not in metric_names  # references customers, not orders
        assert "blend" not in metric_names  # multi-table: not inlinable

    def test_metrics_block_filtered_by_role_visibility(self):
        schema, _ = _fact_schema_and_ctx(role_id="analyst")
        agg_fields = schema.query_type.fields["orders_aggregate"].type.fields["aggregate"].type
        metric_names = set(agg_fields.fields["metrics"].type.fields.keys())
        assert metric_names == {"net_revenue"}  # admin_only_margin hidden from analyst

    def test_metric_field_description_carries_description_and_ai_context(self):
        schema, _ = _fact_schema_and_ctx()
        agg_fields = schema.query_type.fields["orders_aggregate"].type.fields["aggregate"].type
        field = agg_fields.fields["metrics"].type.fields["net_revenue"]
        assert field.description is not None
        assert "Gross minus refunds." in field.description
        assert "Use for revenue questions; excludes tax." in field.description

    def test_type_description_carries_modeling_role_suffix(self):
        """REQ-1320: role/SCD suffix in the GraphQL type description."""
        schema, _ = _fact_schema_and_ctx()
        orders_type = schema.type_map["Orders"]
        customers_type = schema.type_map["Customers"]
        assert orders_type.description == "Order fact rows [fact]"
        assert customers_type.description == "Customer dimension [dimension, scd2]"

    def test_metric_field_compiles_inlined_expression(self):
        schema, ctx = _fact_schema_and_ctx()
        doc = parse("""
            { orders_aggregate {
                aggregate { count metrics { net_revenue } }
            } }
        """)
        assert not validate(schema, doc)
        q = compile_query(doc, ctx)[0]
        assert 'SUM("amount") - SUM("refunds")' in q.sql
        assert 'FROM "public"."orders"' in q.sql
        metric_cols = [c for c in q.columns if c.nested_in == "aggregate.metrics"]
        assert len(metric_cols) == 1
        assert metric_cols[0].field_name == "net_revenue"

    def test_metric_field_alias_produces_sql_alias(self):
        schema, ctx = _fact_schema_and_ctx()
        doc = parse("""
            { orders_aggregate {
                aggregate { metrics { rev: net_revenue } }
            } }
        """)
        assert not validate(schema, doc)
        q = compile_query(doc, ctx)[0]
        assert 'SUM("amount") - SUM("refunds") AS "rev"' in q.sql

    def test_metric_respects_where_argument(self):
        schema, ctx = _fact_schema_and_ctx()
        doc = parse("""
            { orders_aggregate(where: { region: { eq: "east" } }) {
                aggregate { metrics { net_revenue } }
            } }
        """)
        assert not validate(schema, doc)
        q = compile_query(doc, ctx)[0]
        assert 'WHERE "region" = $1' in q.sql
        assert q.params == ["east"]

    def test_metric_sql_executes_correct_value(self):
        """Execution-shaped: the compiled metric SQL computes the metric's value."""
        import duckdb

        schema, ctx = _fact_schema_and_ctx()
        doc = parse("""
            { orders_aggregate {
                aggregate { metrics { net_revenue } }
            } }
        """)
        assert not validate(schema, doc)
        q = compile_query(doc, ctx)[0]
        conn = duckdb.connect()
        conn.execute("CREATE SCHEMA public")
        conn.execute(
            "CREATE TABLE public.orders (id INT, customer_id INT, amount DOUBLE, "
            "refunds DOUBLE, region VARCHAR)"
        )
        conn.execute(
            "INSERT INTO public.orders VALUES "
            "(1, 10, 100, 5, 'east'), (2, 10, 200, 0, 'east'), (3, 20, 50, 10, 'west')"
        )
        (value,) = conn.execute(q.sql).fetchone()
        assert value == 335.0  # (100+200+50) - (5+0+10)

    def test_group_by_metrics_compile(self):
        tables = [dict(_FACT_TABLES[0], enable_group_by=True), _FACT_TABLES[1]]
        schema, ctx = _fact_schema_and_ctx(tables=tables)
        doc = parse("""
            { orders_group_by(by: [region]) {
                groupKey
                aggregate { metrics { net_revenue } }
            } }
        """)
        assert not validate(schema, doc)
        q = compile_query(doc, ctx)[0]
        assert 'SUM("amount") - SUM("refunds")' in q.sql
        assert 'GROUP BY "region"' in q.sql

    def test_metrics_absent_when_no_metric_references_table(self):
        """A table no visible metric references gets no metrics block."""
        schema, _ = _fact_schema_and_ctx()
        # customers has no _aggregate (dimension, flag off) — enable it via group_by-free
        # check on the type map instead: no CustomersMetricsFields type exists.
        assert "CustomersMetricsFields" not in schema.type_map
        assert "OrdersMetricsFields" in schema.type_map

    def test_group_by_metric_with_filter_where_is_hard_error(self):
        """REQ-1319: FILTER (WHERE ...) cannot wrap a compound metric expression —
        requesting both is a named error, never a silently-unfiltered result."""
        tables = [dict(_FACT_TABLES[0], enable_group_by=True), _FACT_TABLES[1]]
        schema, ctx = _fact_schema_and_ctx(tables=tables)
        doc = parse("""
            { orders_group_by(by: [region]) {
                aggregate(where: { region: { eq: "east" } }) { metrics { net_revenue } }
            } }
        """)
        assert not validate(schema, doc)
        with pytest.raises(ValueError, match="FILTER"):
            compile_query(doc, ctx)


class TestMetricConditionWhere:
    """REQ-2462: the _aggregate metrics block sends a metric's condition as the WHERE where the
    result cannot change, and leaves the statement as it is beside an unconditioned count."""

    _PAID = {
        "name": "paid_total",
        "expression": "SUM(CASE WHEN orders.region = 'east' THEN orders.amount END)",
        "datatype": None,
        "description": None,
        "ai_context": None,
        "visible_to": ["admin"],
    }

    def _compile(self, selection: str):
        schema, ctx = _build_schema_and_ctx(
            tables=_FACT_TABLES,
            relationships=[],
            role_id="admin",
            metrics=[*_METRICS, self._PAID],
            column_types=_FACT_COL_TYPES,
        )
        doc = parse(
            "{ orders_aggregate(where: { id: { gt: 0 } }) { aggregate { %s } } }" % selection
        )
        assert not validate(schema, doc)
        return compile_query(doc, ctx)[0]

    def test_metric_alone_adds_its_condition(self):
        import duckdb

        q = self._compile("metrics { paid_total }")
        assert 'WHERE ("id" > $1) AND ("region" = \'east\')' in q.sql
        conn = duckdb.connect()
        conn.execute("CREATE SCHEMA public")
        conn.execute(
            "CREATE TABLE public.orders (id INT, customer_id INT, amount DOUBLE, "
            "refunds DOUBLE, region VARCHAR)"
        )
        conn.execute(
            "INSERT INTO public.orders VALUES "
            "(1, 10, 100, 5, 'east'), (2, 10, 200, 0, 'east'), (3, 20, 50, 10, 'west')"
        )
        (value,) = conn.execute(q.sql, q.params).fetchone()
        assert value == 300.0

    def test_metric_beside_count_adds_nothing(self):
        q = self._compile("count metrics { paid_total }")
        assert "'east'" not in q.sql.split("WHERE", 1)[1]

    def test_metric_beside_nodes_adds_nothing(self):
        schema, ctx = _build_schema_and_ctx(
            tables=_FACT_TABLES,
            relationships=[],
            role_id="admin",
            metrics=[*_METRICS, self._PAID],
            column_types=_FACT_COL_TYPES,
        )
        doc = parse("{ orders_aggregate { aggregate { metrics { paid_total } } nodes { id } } }")
        assert not validate(schema, doc)
        q = compile_query(doc, ctx)[0]
        # The nodes are a JSON_AGG of every row: the rows the condition leaves out are read.
        assert "WHERE" not in q.sql
