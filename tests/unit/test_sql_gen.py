# Copyright (c) 2026 Kenneth Stott
# Canary: 6befc172-96f9-4237-be6b-e5f8a2849346
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Unit tests for sql_gen — GraphQL AST → PG-style SQL compilation.

Uses fixture-based pairs from tests/fixtures/graphql_queries.py where possible,
plus direct tests for WHERE operators, variables, and edge cases.
"""

import pytest
from graphql import parse, validate

from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.context import build_context
from tests.unit.json_encoder.rows import serialize_rows


def _col(name: str, data_type: str = "varchar(100)", nullable: bool = False) -> ColumnMetadata:
    return ColumnMetadata(column_name=name, data_type=data_type, is_nullable=nullable)


def _build_schema_and_ctx(
    tables=None, relationships=None, role_id="admin", naming_rules=None, column_types=None
):
    """Build a schema + compilation context from minimal test data."""
    if tables is None:
        tables = [
            {
                "id": 1,
                "source_id": "sales-pg",
                "domain_id": "sales",
                "schema_name": "public",
                "table_name": "orders",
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
                    {"column_name": "id", "visible_to": ["admin", "analyst"]},
                    {"column_name": "name", "visible_to": ["admin", "analyst"]},
                    {"column_name": "email", "visible_to": ["admin", "analyst"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
        ]
    if relationships is None:
        relationships = [
            {
                "id": "ord-cust",
                "source_table_id": 1,
                "target_table_id": 2,
                "source_column": "customer_id",
                "target_column": "id",
                "cardinality": "many-to-one",
            },
        ]

    if column_types is None:
        column_types = {
            1: [
                _col("id", "integer"),
                _col("customer_id", "integer"),
                _col("amount", "decimal(10,2)"),
                _col("region", "varchar(50)"),
                _col("status", "varchar(20)"),
                _col("created_at", "timestamp"),
            ],
            2: [
                _col("id", "integer"),
                _col("name", "varchar(100)"),
                _col("email", "varchar(200)"),
            ],
        }

    role = {
        "id": role_id,
        "capabilities": ["query_development"],
        "domain_access": ["*", "meta", "ontology", "ops"],
    }
    domains = [{"id": "sales", "description": "Sales"}]

    si = SchemaInput(
        tables=tables,
        relationships=relationships,
        column_types=column_types,
        naming_rules=naming_rules or [],
        role=role,
        domains=domains,
    )
    schema = generate_schema(si)
    ctx = build_context(si)
    return schema, ctx


@pytest.fixture
def schema_and_ctx():
    return _build_schema_and_ctx()


class TestViewSqlPhysicalRewrite:
    """Regression: user-authored view SQL uses UNQUOTED semantic refs (domain.table).

    view_sql_map is compiled with rewrite_semantic_to_catalog_physical. It once literal-matched
    QUOTED refs only, so an unquoted `sales.orders` survived into the executed SQL → Trino
    'Schema sales does not exist'. It renames on the syntax tree now (REQ-913), by the name an
    unquoted ref folds to; normalizing first still resolves the domain-qualified ref.
    """

    def test_plain_rewrite_resolves_unquoted_semantic_ref(self, schema_and_ctx):
        from tests.sql_text import rewrite_semantic_to_catalog_physical

        _, ctx = schema_and_ctx
        sql = "SELECT id FROM sales.orders"
        out = rewrite_semantic_to_catalog_physical(sql, ctx)
        assert "sales.orders" not in out
        assert '"sales_pg"."public"."orders"' in out

    def test_normalize_then_rewrite_resolves_unquoted_ref(self, schema_and_ctx):
        from tests.sql_text import normalize_table_refs, rewrite_semantic_to_catalog_physical

        _, ctx = schema_and_ctx
        sql = "SELECT id FROM sales.orders"
        out = rewrite_semantic_to_catalog_physical(normalize_table_refs(sql, ctx), ctx)
        assert "sales.orders" not in out
        assert '"sales_pg"."public"."orders"' in out

    def test_quoted_physical_ref_still_catalog_qualified(self, schema_and_ctx):
        from tests.sql_text import normalize_table_refs, rewrite_semantic_to_catalog_physical

        _, ctx = schema_and_ctx
        sql = 'SELECT id FROM "public"."orders"'
        out = rewrite_semantic_to_catalog_physical(normalize_table_refs(sql, ctx), ctx)
        assert '"sales_pg"."public"."orders"' in out

    def test_mixed_case_alias_column_qualifiers_match_quoted_from_alias(self, schema_and_ctx):
        """A mixed-case alias (e.g. auto-generated Cypher variable names like `mRegisteredTa`)
        must have its column qualifiers quoted the same way as its FROM/JOIN alias — else
        Postgres folds the unquoted qualifier to lowercase and it no longer matches the
        quoted, case-preserved alias ("missing FROM-clause entry for table ...").
        """
        from tests.sql_text import normalize_table_refs

        _, ctx = schema_and_ctx
        sql = 'SELECT custRef."id" FROM customers AS custRef'
        out = normalize_table_refs(sql, ctx)
        assert '"custRef"."id"' in out
        assert 'AS "custRef"' in out

    def test_mixed_case_governed_relation_alias_is_quoted_with_its_qualifiers(self, schema_and_ctx):
        """Governance puts a derived table in a table's place under the statement's alias, its
        inner table aliased the same name. Once that inner alias is quoted, every column qualifier
        of the name is quoted, so the derived table's own alias must be too: an unquoted
        ``AS mRegisteredTa`` folds to ``mregisteredta`` and ``"mRegisteredTa"."id"`` outside it
        names nothing (Cypher explorer, 2026-11-28: "missing FROM-clause entry for table").
        """
        import sqlglot

        from tests.sql_text import normalize_table_refs

        _, ctx = schema_and_ctx
        sql = (
            'SELECT mRegisteredTa."id" FROM customers AS n LEFT JOIN '
            '(SELECT "mRegisteredTa"."id" AS "id" FROM orders AS "mRegisteredTa") AS mRegisteredTa '
            'ON mRegisteredTa."id" = n."id"'
        )
        out = normalize_table_refs(sql, ctx)
        assert ') AS "mRegisteredTa"' in out
        assert '"mRegisteredTa"."id" = "n"."id"' in out
        # Every alias of the name and every qualifier read it in one case, as PostgreSQL binds.
        tree = sqlglot.parse_one(out, read="postgres")
        names = {
            (a.this.this, a.this.quoted)
            for a in tree.find_all(sqlglot.exp.TableAlias)
            if a.this.this.lower() == "mregisteredta"
        }
        assert names == {("mRegisteredTa", True)}


class TestMaterializedViewPhysicalCompile:
    """Regression: a materialized user-view MV must have its semantic SQL compiled to a
    physical plan at schema-rebuild, else refresh_mv runs the semantic SQL straight at
    the federation engine and fails with "schema <domain> does not exist" — the observed
    Materialized-Store bug where an MV over `pet_store.users` stayed STALE with
    'schema "pet_store" does not exist'. Guards compile_registry_mvs_to_physical.
    """

    def _reg_with(self, **kwargs):
        from provisa.mv.registry import MVRegistry
        from provisa.mv.models import MVDefinition, MVStatus

        reg = MVRegistry()
        reg.register(
            MVDefinition(
                id=kwargs.pop("id", "view-test"),
                source_tables=[],
                target_catalog="postgresql",
                target_schema="org_x_mv_cache",
                target_table="mv_test",
                status=MVStatus.STALE,
                **kwargs,
            )
        )
        return reg

    def test_custom_sql_mv_compiled_to_physical(self, schema_and_ctx):
        from provisa.api.app_rebuild import compile_registry_mvs_to_physical

        _, ctx = schema_and_ctx
        reg = self._reg_with(sql="SELECT id FROM sales.orders")
        compile_registry_mvs_to_physical(reg, ctx)
        mv = reg.get("view-test")
        assert mv is not None and mv.sql is not None
        # Semantic schema ref must be gone; catalog-qualified physical ref present.
        assert "sales.orders" not in mv.sql
        assert '"sales_pg"."public"."orders"' in mv.sql
        # REQ-913: the view keeps the lowered plan's tree, the form its readers read it in.
        assert mv.tree.sql(dialect="postgres") == mv.sql

    def test_compile_is_idempotent(self, schema_and_ctx):
        from provisa.api.app_rebuild import compile_registry_mvs_to_physical

        _, ctx = schema_and_ctx
        reg = self._reg_with(sql="SELECT id FROM sales.orders")
        compile_registry_mvs_to_physical(reg, ctx)
        first = reg.get("view-test")
        assert first is not None
        once = first.sql
        compile_registry_mvs_to_physical(reg, ctx)  # second rebuild pass
        second = reg.get("view-test")
        assert second is not None and second.sql == once

    def test_join_pattern_mv_sql_untouched(self, schema_and_ctx):
        from provisa.api.app_rebuild import compile_registry_mvs_to_physical
        from provisa.mv.models import JoinPattern

        _, ctx = schema_and_ctx
        reg = self._reg_with(
            id="jp-mv",
            sql=None,
            join_pattern=JoinPattern(
                left_table="orders",
                left_column="customer_id",
                right_table="customers",
                right_column="id",
            ),
        )
        compile_registry_mvs_to_physical(reg, ctx)
        # sql is None → nothing to compile; must stay None so refresh builds it from the join.
        jp = reg.get("jp-mv")
        assert jp is not None and jp.sql is None


class TestSimpleSelect:
    def test_select_fields(self, schema_and_ctx):
        schema, ctx = schema_and_ctx
        doc = parse("{ orders { id amount status } }")
        assert not validate(schema, doc)
        results = compile_query(doc, ctx)
        assert len(results) == 1
        q = results[0]
        assert q.root_field == "orders"
        # No compile-time default LIMIT — the row cap is applied by governance
        # (role-aware: FULL_RESULTS uncapped, others capped at default_row_limit).
        assert q.sql == 'SELECT "id", "amount", "status" FROM "public"."orders"'
        assert q.params == []

    def test_single_field(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("{ orders { id } }")
        results = compile_query(doc, ctx)
        assert results[0].sql == 'SELECT "id" FROM "public"."orders"'

    def test_a_selection_of_only_its_type_name_reads_no_column(self, schema_and_ctx):
        # __typename is the object's GraphQL type, never a column of its table: alone in a
        # selection it was emitted as SELECT "__typename" and the engine refused it.
        schema, ctx = schema_and_ctx
        doc = parse("{ orders { __typename } }")
        assert not validate(schema, doc)
        q = compile_query(doc, ctx)[0]
        assert q.sql == 'SELECT CAST(\'Orders\' AS VARCHAR) AS "__typename" FROM "public"."orders"'
        assert serialize_rows([("Orders",)], q.columns, "orders") == {
            "data": {"orders": [{"__typename": "Orders"}]}
        }

    def test_the_type_name_beside_columns_and_in_a_relationship(self, schema_and_ctx):
        schema, ctx = schema_and_ctx
        doc = parse("{ orders { id kind: __typename customer { __typename name } } }")
        assert not validate(schema, doc)
        sql = compile_query(doc, ctx)[0].sql
        assert "CAST('Orders' AS VARCHAR) AS \"kind\"" in sql
        assert "'__typename': CAST('Customers' AS VARCHAR)" in sql
        assert '"__typename"' not in sql.replace('AS "__typename"', "")

    def test_the_type_name_of_a_connections_node(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("{ orders_connection { edges { node { id __typename } } } }")
        sql = compile_query(doc, ctx)[0].sql
        assert sql.startswith('SELECT "id", CAST(\'Orders\' AS VARCHAR) AS "__typename" FROM')

    def test_sources_tracked(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("{ orders { id } }")
        results = compile_query(doc, ctx)
        assert results[0].sources == {"sales-pg"}

    def test_the_tables_a_statement_reads_are_tracked(self, schema_and_ctx):
        # REQ-826: the operator's floor and the replica refresh are judged by the registered
        # tables a statement reads; the compiler records each as it emits it.
        _, ctx = schema_and_ctx
        root_only = compile_query(parse("{ orders { id } }"), ctx)[0]
        assert root_only.table_ids == frozenset({1})
        joined = compile_query(parse("{ orders { id customer { name } } }"), ctx)[0]
        assert joined.table_ids == frozenset({1, 2})
        assert joined.sources == {"sales-pg"}

    def test_a_compiled_query_copies_as_plain_data(self, schema_and_ctx):
        # A kept GraphQL plan is a deep copy of its compiled queries (graphql_plan.record), and
        # an aggregate is compiled on its own path: neither may carry the compile-time
        # accumulator, which cannot be rebuilt from its members.
        import copy
        import pickle

        _, ctx = schema_and_ctx
        # The aggregate is named as the schema serves it under the convention (REQ-194, REQ-467).
        for query in ("{ orders { id customer { name } } }", "{ ordersAggregate { count } }"):
            for compiled in compile_query(parse(query), ctx):
                assert type(compiled.sources) is set
                assert type(compiled.table_ids) is frozenset
                for clone in (copy.deepcopy(compiled), pickle.loads(pickle.dumps(compiled))):
                    assert clone.sources == compiled.sources
                    assert clone.table_ids == compiled.table_ids


class TestWhereClause:
    def test_eq_filter(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse('{ orders(where: { region: { eq: "us-east" } }) { id amount } }')
        results = compile_query(doc, ctx)
        q = results[0]
        assert 'WHERE "region" = $1' in q.sql
        assert q.params == ["us-east"]

    def test_multiple_filters(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse('{ orders(where: { region: { eq: "us" }, status: { eq: "done" } }) { id } }')
        results = compile_query(doc, ctx)
        q = results[0]
        assert "$1" in q.sql
        assert "$2" in q.sql
        assert len(q.params) == 2

    def test_in_filter(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse('{ orders(where: { region: { in: ["us", "eu"] } }) { id } }')
        results = compile_query(doc, ctx)
        q = results[0]
        assert "IN ($1, $2)" in q.sql
        assert q.params == ["us", "eu"]

    def test_is_null_filter(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("{ orders(where: { region: { is_null: true } }) { id } }")
        results = compile_query(doc, ctx)
        assert "IS NULL" in results[0].sql

    def test_neq_filter(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse('{ orders(where: { status: { neq: "cancelled" } }) { id } }')
        results = compile_query(doc, ctx)
        assert '"status" <> $1' in results[0].sql

    def test_like_filter(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse('{ orders(where: { region: { like: "%east%" } }) { id } }')
        results = compile_query(doc, ctx)
        assert "LIKE $1" in results[0].sql


class TestPagination:
    def test_limit(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("{ orders(limit: 10) { id } }")
        results = compile_query(doc, ctx)
        assert results[0].sql.endswith("LIMIT $1")
        assert results[0].params == [10]

    def test_offset(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("{ orders(limit: 10, offset: 20) { id } }")
        results = compile_query(doc, ctx)
        assert "LIMIT $1 OFFSET $2" in results[0].sql
        assert results[0].params == [10, 20]

    def test_order_by(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("{ orders(order_by: [{ created_at: desc }]) { id } }")
        results = compile_query(doc, ctx)
        sql = results[0].sql
        assert "ORDER BY" in sql
        assert '"created_at" DESC' in sql

    def test_order_by_asc(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("{ orders(order_by: [{ id: asc }]) { id } }")
        results = compile_query(doc, ctx)
        assert '"id" ASC' in results[0].sql

    def test_order_by_nulls_first(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("{ orders(order_by: [{ amount: asc_nulls_first }]) { id } }")
        results = compile_query(doc, ctx)
        assert '"amount" ASC NULLS FIRST' in results[0].sql

    def test_synthetic_ops_queries_path_accepts_limit(self):
        tables = [
            {
                "id": 1,
                "source_id": "sales-pg",
                "domain_id": "sales",
                "schema_name": "public",
                "table_name": "orders",
                "columns": [{"column_name": "id", "visible_to": ["admin"]}],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
            {
                "id": 2,
                "source_id": "provisa-meta",
                "domain_id": "meta",
                "schema_name": "public",
                "table_name": "registered_tables",
                "columns": [
                    {"column_name": "id", "visible_to": ["admin"]},
                    {"column_name": "domain_id", "visible_to": ["admin"]},
                    {"column_name": "table_name", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
            {
                "id": 3,
                "source_id": "provisa-otel",
                "domain_id": "ops",
                "schema_name": "public",
                "table_name": "queries",
                "columns": [
                    {"column_name": "domain_id", "visible_to": ["admin"]},
                    {"column_name": "table_name", "visible_to": ["admin"]},
                    {"column_name": "query", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
        ]
        column_types = {
            1: [_col("id", "integer")],
            2: [_col("id", "integer"), _col("domain_id"), _col("table_name")],
            3: [_col("domain_id"), _col("table_name"), _col("query")],
        }
        schema, ctx = _build_schema_and_ctx(
            tables=tables,
            relationships=[],
            column_types=column_types,
        )
        doc = parse("{ orders { id _meta { _queries(limit: 2) { query } } } }")
        assert not validate(schema, doc)
        results = compile_query(doc, ctx, flat=True)
        assert '"queries"' in results[0].sql
        assert "LIMIT $1" in results[0].sql
        assert results[0].params == [2]

    def test_synthetic_ops_traces_path_accepts_limit(self):
        tables = [
            {
                "id": 1,
                "source_id": "sales-pg",
                "domain_id": "sales",
                "schema_name": "public",
                "table_name": "orders",
                "columns": [{"column_name": "id", "visible_to": ["admin"]}],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
            {
                "id": 2,
                "source_id": "provisa-meta",
                "domain_id": "meta",
                "schema_name": "public",
                "table_name": "registered_tables",
                "columns": [
                    {"column_name": "id", "visible_to": ["admin"]},
                    {"column_name": "domain_id", "visible_to": ["admin"]},
                    {"column_name": "table_name", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
            {
                "id": 4,
                "source_id": "provisa-otel",
                "domain_id": "ops",
                "schema_name": "public",
                "table_name": "traces",
                "columns": [
                    {"column_name": "domain_id", "visible_to": ["admin"]},
                    {"column_name": "table_name", "visible_to": ["admin"]},
                    {"column_name": "trace_id", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
        ]
        column_types = {
            1: [_col("id", "integer")],
            2: [_col("id", "integer"), _col("domain_id"), _col("table_name")],
            4: [_col("domain_id"), _col("table_name"), _col("trace_id")],
        }
        schema, ctx = _build_schema_and_ctx(
            tables=tables,
            relationships=[],
            column_types=column_types,
        )
        doc = parse("{ orders { id _meta { _traces(limit: 3) { traceId } } } }")
        assert not validate(schema, doc)
        results = compile_query(doc, ctx, flat=True)
        assert '"traces"' in results[0].sql
        assert "LIMIT $1" in results[0].sql
        assert results[0].params == [3]

    def test_synthetic_ops_path_rejects_negative_limit(self):
        tables = [
            {
                "id": 1,
                "source_id": "sales-pg",
                "domain_id": "sales",
                "schema_name": "public",
                "table_name": "orders",
                "columns": [{"column_name": "id", "visible_to": ["admin"]}],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
            {
                "id": 2,
                "source_id": "provisa-meta",
                "domain_id": "meta",
                "schema_name": "public",
                "table_name": "registered_tables",
                "columns": [
                    {"column_name": "id", "visible_to": ["admin"]},
                    {"column_name": "domain_id", "visible_to": ["admin"]},
                    {"column_name": "table_name", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
            {
                "id": 3,
                "source_id": "provisa-otel",
                "domain_id": "ops",
                "schema_name": "public",
                "table_name": "queries",
                "columns": [
                    {"column_name": "domain_id", "visible_to": ["admin"]},
                    {"column_name": "table_name", "visible_to": ["admin"]},
                    {"column_name": "query", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
        ]
        column_types = {
            1: [_col("id", "integer")],
            2: [_col("id", "integer"), _col("domain_id"), _col("table_name")],
            3: [_col("domain_id"), _col("table_name"), _col("query")],
        }
        schema, ctx = _build_schema_and_ctx(
            tables=tables,
            relationships=[],
            column_types=column_types,
        )
        doc = parse("{ orders { id _meta { _queries(limit: -1) { query } } } }")
        assert not validate(schema, doc)
        with pytest.raises(ValueError, match="limit must be non-negative"):
            compile_query(doc, ctx, flat=True)

    def test_order_by_nulls_last(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("{ orders(order_by: [{ amount: desc_nulls_last }]) { id } }")
        results = compile_query(doc, ctx)
        assert '"amount" DESC NULLS LAST' in results[0].sql

    def test_order_by_desc_nulls_first(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("{ orders(order_by: [{ region: desc_nulls_first }]) { id } }")
        results = compile_query(doc, ctx)
        # PostgreSQL's own order for DESC: the statement's tree says so, and its text needs no
        # NULLS clause to (REQ-913: the SQL is the tree's rendering).
        [ordered] = results[0].statement_tree.args["order"].expressions
        assert (ordered.name, ordered.args["desc"], ordered.args["nulls_first"]) == (
            "region",
            True,
            True,
        )
        assert '"region" DESC' in results[0].sql

    def test_order_by_asc_nulls_last(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("{ orders(order_by: [{ status: asc_nulls_last }]) { id } }")
        results = compile_query(doc, ctx)
        [ordered] = results[0].statement_tree.args["order"].expressions
        assert (ordered.name, ordered.args["desc"], ordered.args["nulls_first"]) == (
            "status",
            False,
            False,
        )
        assert '"status" ASC' in results[0].sql

    def test_order_by_multiple_columns(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("{ orders(order_by: [{ region: asc }, { amount: desc }]) { id } }")
        results = compile_query(doc, ctx)
        sql = results[0].sql
        assert '"region" ASC' in sql
        assert '"amount" DESC' in sql

    def test_full_pagination(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("{ orders(order_by: [{ id: asc }], limit: 5, offset: 10) { id amount } }")
        results = compile_query(doc, ctx)
        sql = results[0].sql
        assert "ORDER BY" in sql
        assert '"id" ASC' in sql
        assert "LIMIT $1" in sql
        assert "OFFSET $2" in sql
        assert results[0].params == [5, 10]


class TestSampling:
    def test_sample_emits_tablesample(self, schema_and_ctx):
        schema, ctx = schema_and_ctx
        doc = parse("{ orders(sample: 10) { id amount } }")
        assert not validate(schema, doc)
        results = compile_query(doc, ctx)
        sql = results[0].sql
        assert "TABLESAMPLE BERNOULLI (10" in sql

    def test_sample_with_where_and_limit(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("{ orders(sample: 25.5, limit: 5) { id } }")
        results = compile_query(doc, ctx)
        sql = results[0].sql
        assert "TABLESAMPLE BERNOULLI (25.5)" in sql
        assert "LIMIT" in sql

    def test_sample_out_of_range_rejected(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("{ orders(sample: 150) { id } }")
        import pytest

        with pytest.raises(ValueError, match="percentage"):
            compile_query(doc, ctx)

    @pytest.mark.parametrize("value", ["0", "-5", "100.5", "150"])
    def test_sample_out_of_range_is_refused_by_name(self, schema_and_ctx, value):
        # REQ-478: a value outside (0, 100] is the argument's fault, refused naming it: a
        # SampleRefused, which the GraphQL endpoint answers as a GraphQL error, never a 500.
        from provisa.compiler.sql_gen import SampleRefused

        _, ctx = schema_and_ctx
        doc = parse("{ orders(sample: %s) { id } }" % value)
        with pytest.raises(SampleRefused, match=r"sample is a percentage .* got " + value):
            compile_query(doc, ctx)

    @pytest.mark.parametrize("value", ["0.001", "50", "100"])
    def test_sample_in_range_is_the_percentage(self, schema_and_ctx, value):
        _, ctx = schema_and_ctx
        doc = parse("{ orders(sample: %s) { id } }" % value)
        sql = compile_query(doc, ctx)[0].sql
        assert f"TABLESAMPLE BERNOULLI ({float(value)})" in sql

    def test_sample_from_a_variable_is_its_value(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("query($s: Float) { orders(sample: $s) { id } }")
        sql = compile_query(doc, ctx, {"s": 21.5})[0].sql
        assert "TABLESAMPLE BERNOULLI (21.5)" in sql

    def test_no_sample_no_tablesample(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("{ orders { id } }")
        results = compile_query(doc, ctx)
        assert "TABLESAMPLE" not in results[0].sql


class TestDistinctOn:
    def test_distinct_on_single_column(self, schema_and_ctx):
        schema, ctx = schema_and_ctx
        doc = parse("{ orders(distinct_on: [customerId]) { id customerId amount } }")
        assert not validate(schema, doc)
        results = compile_query(doc, ctx)
        sql = results[0].sql
        assert sql.startswith('SELECT DISTINCT ON ("customer_id")')
        assert '"id"' in sql
        assert '"amount"' in sql

    def test_distinct_on_multiple_columns(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("{ orders(distinct_on: [customer_id, region]) { id customerId region } }")
        results = compile_query(doc, ctx)
        sql = results[0].sql
        assert 'DISTINCT ON ("customer_id", "region")' in sql

    def test_distinct_on_with_order_by(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("""
            { orders(
                distinct_on: [customer_id]
                order_by: [{ customer_id: asc }]
            ) { id customerId } }
        """)
        results = compile_query(doc, ctx)
        sql = results[0].sql
        assert "DISTINCT ON" in sql
        assert "ORDER BY" in sql


class TestNestedRelationship:
    def test_many_to_one_join(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("{ orders { id amount customer { name email } } }")
        results = compile_query(doc, ctx)
        q = results[0]
        assert '"t0"."id"' in q.sql
        assert '"t0"."amount"' in q.sql
        # many-to-one is a grouped read of customers joined back by key (#362): no flat join of
        # the table, no ARRAY_AGG
        assert "JSON_OBJECT" in q.sql
        assert "ARRAY_AGG" not in q.sql
        assert 'LEFT JOIN "public"."customers"' not in q.sql
        assert 'SELECT "t1"."id" AS "_key0"' in q.sql
        assert '"t1_read"."_key0" = "t0"."customer_id"' in q.sql
        # single ColumnRef for the relationship, nested_in=None, is_agg=True
        cust_cols = [c for c in q.columns if c.field_name == "customer"]
        assert len(cust_cols) == 1
        assert cust_cols[0].is_agg
        assert cust_cols[0].nested_in is None

    def test_many_to_one_path_rejects_args(self, schema_and_ctx):
        schema, _ = schema_and_ctx
        doc = parse("""
            {
                orders {
                    id
                    customer(
                        where: { name: { like: "A%" } }
                        order_by: [{ name: asc }]
                        limit: 1
                        offset: 0
                        distinct_on: [id]
                    ) { name }
                }
            }
        """)
        errors = validate(schema, doc)
        assert errors
        assert "Unknown argument" in errors[0].message

    def test_one_to_many_path_args(self):
        tables = [
            {
                "id": 1,
                "source_id": "sales-pg",
                "domain_id": "sales",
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
            {
                "id": 2,
                "source_id": "sales-pg",
                "domain_id": "sales",
                "schema_name": "public",
                "table_name": "orders",
                "columns": [
                    {"column_name": "id", "visible_to": ["admin"]},
                    {"column_name": "customer_id", "visible_to": ["admin"]},
                    {"column_name": "amount", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
        ]
        relationships = [
            {
                "id": "cust-orders",
                "source_table_id": 1,
                "target_table_id": 2,
                "source_column": "id",
                "target_column": "customer_id",
                "cardinality": "one-to-many",
            },
        ]
        column_types = {
            1: [_col("id", "integer"), _col("name")],
            2: [_col("id", "integer"), _col("customer_id", "integer"), _col("amount", "integer")],
        }
        schema, ctx = _build_schema_and_ctx(
            tables=tables,
            relationships=relationships,
            column_types=column_types,
        )
        doc = parse("""
            {
                customers {
                    id
                    orders(
                        where: { amount: { gt: 100 } }
                        order_by: [{ amount: desc }]
                        limit: 2
                        offset: 1
                    ) { id amount }
                }
            }
        """)
        assert not validate(schema, doc)
        results = compile_query(doc, ctx)
        sql = results[0].sql
        # REQ-2404: one list per customer, its rows numbered in the order asked for.
        assert (
            'ROW_NUMBER() OVER (PARTITION BY "t1"."customer_id" ORDER BY "t1"."amount" DESC)'
            in (sql)
        )
        assert '"t1"."amount" > $1' in sql
        assert 'WHERE "_row" - $2 <= $3 AND "_row" > $2 GROUP BY "_key0"' in sql
        assert results[0].params == [100, 1, 2]

    def test_a_root_limit_counts_root_rows_over_a_lateral_join(self):
        """A lateral join repeats each root row once per joined row, so the root's WHERE, ORDER BY
        and LIMIT choose the root rows in a subquery before it, and the expanded rows are not
        limited: two customers each with three orders are six rows, not the first two."""
        tables = [
            {
                "id": 1,
                "source_id": "sales-pg",
                "domain_id": "sales",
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
            {
                "id": 2,
                "source_id": "sales-pg",
                "domain_id": "sales",
                "schema_name": "public",
                "table_name": "orders",
                "columns": [
                    {"column_name": "id", "visible_to": ["admin"]},
                    {"column_name": "customer_id", "visible_to": ["admin"]},
                    {"column_name": "amount", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
        ]
        relationships = [
            {
                "id": "cust-orders",
                "source_table_id": 1,
                "target_table_id": 2,
                "source_column": "id",
                "target_column": "customer_id",
                "cardinality": "one-to-many",
            },
        ]
        column_types = {
            1: [_col("id", "integer"), _col("name")],
            2: [_col("id", "integer"), _col("customer_id", "integer"), _col("amount", "integer")],
        }
        schema, ctx = _build_schema_and_ctx(
            tables=tables,
            relationships=relationships,
            column_types=column_types,
        )
        doc = parse("""
            {
                customers(where: { name: { eq: "a" } }, order_by: [{ id: asc }], limit: 2) {
                    id
                    orders(order_by: [{ amount: desc }], limit: 3) { id amount }
                }
            }
        """)
        assert not validate(schema, doc)
        [compiled] = compile_query(doc, ctx, flat=True)
        assert (
            'FROM (SELECT * FROM "public"."customers" AS "t0" WHERE "t0"."name" = $2 '
            'ORDER BY "t0"."id" ASC LIMIT 2) AS "t0" LEFT JOIN LATERAL'
        ) in compiled.sql
        assert compiled.sql.endswith('ON TRUE ORDER BY "t0"."id" ASC, "t1"."amount" DESC')
        assert compiled.result_limit == 2
        # Where the answer holds a list per customer no root row is repeated (REQ-2404).
        [listed] = compile_query(doc, ctx)
        assert "LATERAL" not in listed.sql
        # The short child list's limit is written in the statement; the root's is bound, after the
        # WHERE value, and is the statement's own LIMIT.
        assert '"_row" <= 3 GROUP BY "_key0"' in listed.sql
        assert listed.sql.endswith('WHERE "t0"."name" = $1 ORDER BY "t0"."id" ASC LIMIT $2')
        assert listed.params == ["a", 2]

    def test_one_to_many_flat_false_uses_array_agg(self):
        """flat=False on a one-to-many join (no args, no default_limit) → ARRAY_AGG subquery."""
        tables = [
            {
                "id": 1,
                "source_id": "sales-pg",
                "domain_id": "sales",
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
            {
                "id": 2,
                "source_id": "sales-pg",
                "domain_id": "sales",
                "schema_name": "public",
                "table_name": "orders",
                "columns": [
                    {"column_name": "id", "visible_to": ["admin"]},
                    {"column_name": "customer_id", "visible_to": ["admin"]},
                    {"column_name": "amount", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
        ]
        relationships = [
            {
                "id": "cust-orders",
                "source_table_id": 1,
                "target_table_id": 2,
                "source_column": "id",
                "target_column": "customer_id",
                "cardinality": "one-to-many",
            },
        ]
        column_types = {
            1: [_col("id", "integer"), _col("name")],
            2: [_col("id", "integer"), _col("customer_id", "integer"), _col("amount", "integer")],
        }
        schema, ctx = _build_schema_and_ctx(
            tables=tables,
            relationships=relationships,
            column_types=column_types,
        )
        doc = parse("{ customers { id orders { amount } } }")
        assert not validate(schema, doc)
        results = compile_query(doc, ctx, flat=False)
        sql = results[0].sql
        assert "JSON_AGG" in sql, f"Expected json_agg in non-flat SQL: {sql}"
        # The list is one grouped read joined by key (#362), not the table's rows joined flat.
        assert 'LEFT JOIN "public"."orders"' not in sql, f"Expected no flat join: {sql}"
        assert 'GROUP BY "t1"."customer_id"' in sql, sql

    def test_one_to_many_flat_true_uses_left_join(self):
        """flat=True on a one-to-many join (no args) → LEFT JOIN."""
        tables = [
            {
                "id": 1,
                "source_id": "sales-pg",
                "domain_id": "sales",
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
            {
                "id": 2,
                "source_id": "sales-pg",
                "domain_id": "sales",
                "schema_name": "public",
                "table_name": "orders",
                "columns": [
                    {"column_name": "id", "visible_to": ["admin"]},
                    {"column_name": "customer_id", "visible_to": ["admin"]},
                    {"column_name": "amount", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
        ]
        relationships = [
            {
                "id": "cust-orders",
                "source_table_id": 1,
                "target_table_id": 2,
                "source_column": "id",
                "target_column": "customer_id",
                "cardinality": "one-to-many",
            },
        ]
        column_types = {
            1: [_col("id", "integer"), _col("name")],
            2: [_col("id", "integer"), _col("customer_id", "integer"), _col("amount", "integer")],
        }
        schema, ctx = _build_schema_and_ctx(
            tables=tables,
            relationships=relationships,
            column_types=column_types,
        )
        doc = parse("{ customers { id orders { amount } } }")
        assert not validate(schema, doc)
        results = compile_query(doc, ctx, flat=True)
        sql = results[0].sql
        assert "LEFT JOIN" in sql, f"Expected LEFT JOIN in flat SQL: {sql}"
        assert "ARRAY_AGG" not in sql, f"Expected no ARRAY_AGG in flat SQL: {sql}"

    def test_deeply_nested_one_to_many_flat_false_uses_array_agg(self):
        """flat=False on a one-to-many join nested inside another join → ARRAY_AGG in nested position."""
        tables = [
            {
                "id": 1,
                "source_id": "pg",
                "domain_id": "sales",
                "schema_name": "public",
                "table_name": "departments",
                "columns": [
                    {"column_name": "id", "visible_to": ["admin"]},
                    {"column_name": "name", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
            {
                "id": 2,
                "source_id": "pg",
                "domain_id": "sales",
                "schema_name": "public",
                "table_name": "employees",
                "columns": [
                    {"column_name": "id", "visible_to": ["admin"]},
                    {"column_name": "dept_id", "visible_to": ["admin"]},
                    {"column_name": "name", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
            {
                "id": 3,
                "source_id": "pg",
                "domain_id": "sales",
                "schema_name": "public",
                "table_name": "orders",
                "columns": [
                    {"column_name": "id", "visible_to": ["admin"]},
                    {"column_name": "emp_id", "visible_to": ["admin"]},
                    {"column_name": "amount", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
        ]
        relationships = [
            {
                "id": "dept-emps",
                "source_table_id": 1,
                "target_table_id": 2,
                "source_column": "id",
                "target_column": "dept_id",
                "cardinality": "one-to-many",
            },
            {
                "id": "emp-orders",
                "source_table_id": 2,
                "target_table_id": 3,
                "source_column": "id",
                "target_column": "emp_id",
                "cardinality": "one-to-many",
            },
        ]
        column_types = {
            1: [_col("id", "integer"), _col("name")],
            2: [_col("id", "integer"), _col("dept_id", "integer"), _col("name")],
            3: [_col("id", "integer"), _col("emp_id", "integer"), _col("amount", "integer")],
        }
        schema, ctx = _build_schema_and_ctx(
            tables=tables,
            relationships=relationships,
            column_types=column_types,
        )
        doc = parse("{ departments { id employees { id orders { amount } } } }")
        assert not validate(schema, doc)
        results = compile_query(doc, ctx, flat=False)
        sql = results[0].sql
        assert "JSON_AGG" in sql, f"Expected json_agg in non-flat deeply nested SQL: {sql}"

    def test_join_tracks_multiple_sources(self):
        """When join crosses sources, both source_ids are tracked."""
        tables = [
            {
                "id": 1,
                "source_id": "src-a",
                "domain_id": "d",
                "schema_name": "public",
                "table_name": "orders",
                "columns": [
                    {"column_name": "id", "visible_to": ["admin"]},
                    {"column_name": "cust_id", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
            {
                "id": 2,
                "source_id": "src-b",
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
                "source_column": "cust_id",
                "target_column": "id",
                "cardinality": "many-to-one",
            }
        ]
        col_types = {
            1: [_col("id", "integer"), _col("cust_id", "integer")],
            2: [_col("id", "integer"), _col("name", "varchar")],
        }

        si = SchemaInput(
            tables=tables,
            relationships=rels,
            column_types=col_types,
            naming_rules=[],
            role={
                "id": "admin",
                "capabilities": [],
                "domain_access": ["*", "meta", "ontology", "ops"],
            },
            domains=[{"id": "d", "description": "D"}],
        )
        ctx = build_context(si)
        doc = parse("{ orders { id customer { name } } }")
        results = compile_query(doc, ctx)
        assert results[0].sources == {"src-a", "src-b"}

    def test_columns_metadata_for_nested(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("{ orders { id customer { name } } }")
        results = compile_query(doc, ctx)
        cols = results[0].columns
        root_cols = [c for c in cols if c.nested_in is None]
        nested_cols = [c for c in cols if c.nested_in == "customer"]
        # json subquery: relationship emits one root-level ColumnRef, not nested
        assert len(root_cols) == 2
        assert {c.field_name for c in root_cols} == {"id", "customer"}
        assert len(nested_cols) == 0


class TestJoinTypeCast:
    """CAST is added to JOIN ON only when column types are incompatible."""

    def test_no_cast_for_same_types(self, schema_and_ctx):
        """integer = integer → no CAST."""
        _, ctx = schema_and_ctx
        doc = parse("{ orders { id customer { name } } }")
        results = compile_query(doc, ctx)
        sql = results[0].sql
        # Should be plain column refs, no CAST
        assert "CAST" not in sql
        # the read's key is the target's column, joined to the source's (#362)
        assert 'SELECT "t1"."id" AS "_key0"' in sql
        assert '"t1_read"."_key0" = "t0"."customer_id"' in sql

    def test_no_cast_for_compatible_numeric_types(self):
        """integer JOIN bigint → no CAST (same numeric group)."""
        tables = [
            {
                "id": 1,
                "source_id": "s1",
                "domain_id": "d",
                "schema_name": "public",
                "table_name": "orders",
                "columns": [
                    {"column_name": "id", "visible_to": ["admin"]},
                    {"column_name": "product_id", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
            {
                "id": 2,
                "source_id": "s2",
                "domain_id": "d",
                "schema_name": "public",
                "table_name": "reviews",
                "columns": [
                    {"column_name": "product_id", "visible_to": ["admin"]},
                    {"column_name": "rating", "visible_to": ["admin"]},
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
                "source_column": "product_id",
                "target_column": "product_id",
                "cardinality": "many-to-one",
            }
        ]
        col_types = {
            1: [_col("id", "integer"), _col("product_id", "integer")],
            2: [_col("product_id", "bigint"), _col("rating", "integer")],
        }
        si = SchemaInput(
            tables=tables,
            relationships=rels,
            column_types=col_types,
            naming_rules=[],
            role={
                "id": "admin",
                "capabilities": [],
                "domain_access": ["*", "meta", "ontology", "ops"],
            },
            domains=[{"id": "d", "description": "D"}],
        )
        ctx = build_context(si)
        doc = parse("{ orders { id review { rating } } }")
        results = compile_query(doc, ctx)
        assert "CAST" not in results[0].sql

    def test_cast_for_incompatible_types(self):
        """varchar JOIN integer → CAST both to VARCHAR."""
        tables = [
            {
                "id": 1,
                "source_id": "s1",
                "domain_id": "d",
                "schema_name": "public",
                "table_name": "orders",
                "columns": [
                    {"column_name": "id", "visible_to": ["admin"]},
                    {"column_name": "ext_ref", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
            {
                "id": 2,
                "source_id": "s2",
                "domain_id": "d",
                "schema_name": "public",
                "table_name": "externals",
                "columns": [
                    {"column_name": "ref_id", "visible_to": ["admin"]},
                    {"column_name": "label", "visible_to": ["admin"]},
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
                "source_column": "ext_ref",
                "target_column": "ref_id",
                "cardinality": "many-to-one",
            }
        ]
        col_types = {
            1: [_col("id", "integer"), _col("ext_ref", "varchar(50)")],
            2: [_col("ref_id", "integer"), _col("label", "varchar")],
        }
        si = SchemaInput(
            tables=tables,
            relationships=rels,
            column_types=col_types,
            naming_rules=[],
            role={
                "id": "admin",
                "capabilities": [],
                "domain_access": ["*", "meta", "ontology", "ops"],
            },
            domains=[{"id": "d", "description": "D"}],
        )
        ctx = build_context(si)
        doc = parse("{ orders { id external { label } } }")
        results = compile_query(doc, ctx)
        sql = results[0].sql
        # varchar side stays as-is, integer side gets CAST
        assert "CAST" in sql
        assert "VARCHAR" in sql


class TestVariables:
    def test_variable_in_where(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("query Q($r: String) { orders(where: { region: { eq: $r } }) { id } }")
        results = compile_query(doc, ctx, variables={"r": "us-west"})
        assert results[0].params == ["us-west"]

    def test_missing_variable_raises(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("query Q($r: String) { orders(where: { region: { eq: $r } }) { id } }")
        with pytest.raises(ValueError, match="Variable"):
            compile_query(doc, ctx, variables={})


class TestUnknownField:
    def test_unknown_root_field(self, schema_and_ctx):
        schema, _ = schema_and_ctx
        # Parse against a schema that doesn't have "bogus" — validation catches it
        doc = parse("{ bogus { id } }")
        errors = validate(schema, doc)
        assert errors  # GraphQL validation catches unknown root fields


class TestMultipleRootFields:
    def test_two_root_fields(self, schema_and_ctx):
        _, ctx = schema_and_ctx
        doc = parse("{ orders { id } customers { id name } }")
        results = compile_query(doc, ctx)
        assert len(results) == 2
        assert results[0].root_field == "orders"
        assert results[1].root_field == "customers"


class TestRelationshipVisibility:
    def test_relationship_offered_when_join_column_not_visible(self):
        """A relationship is offered to a role that sees both tables, whether or not it can
        select the join column (customer_id): the engine reads the key to join, it is not
        returned. A role that does not see the target table is not offered it."""
        tables = [
            {
                "id": 1,
                "source_id": "pg",
                "domain_id": "d",
                "schema_name": "public",
                "table_name": "orders",
                "columns": [
                    {"column_name": "id", "visible_to": ["admin", "limited"]},
                    {
                        "column_name": "customer_id",
                        "visible_to": ["admin"],
                    },  # NOT visible to 'limited'
                    {"column_name": "amount", "visible_to": ["admin", "limited"]},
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
                    {"column_name": "id", "visible_to": ["admin", "limited"]},
                    {"column_name": "name", "visible_to": ["admin", "limited"]},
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
            1: [_col("id", "integer"), _col("customer_id", "integer"), _col("amount", "decimal")],
            2: [_col("id", "integer"), _col("name", "varchar")],
        }

        # Admin can see customer_id → relationship visible
        si_admin = SchemaInput(
            tables=tables,
            relationships=rels,
            column_types=col_types,
            naming_rules=[],
            role={
                "id": "admin",
                "capabilities": [],
                "domain_access": ["*", "meta", "ontology", "ops"],
            },
            domains=[{"id": "d", "description": "D"}],
        )
        schema_admin = generate_schema(si_admin)
        doc = parse("{ orders { id customer { name } } }")
        errors = validate(schema_admin, doc)
        assert not errors  # admin can traverse the relationship (many-to-one → singular 'customer')

        # Limited cannot see customer_id → relationship still offered, the column is not
        si_limited = SchemaInput(
            tables=tables,
            relationships=rels,
            column_types=col_types,
            naming_rules=[],
            role={
                "id": "limited",
                "capabilities": [],
                "domain_access": ["*", "meta", "ontology", "ops"],
            },
            domains=[{"id": "d", "description": "D"}],
        )
        schema_limited = generate_schema(si_limited)
        doc2 = parse("{ orders { id customer { name } } }")
        assert not validate(schema_limited, doc2)
        assert validate(schema_limited, parse("{ orders { customerId } }"))
        assert not validate(schema_admin, parse("{ orders { customerId } }"))

        # A role that sees no column of customers sees no table to reach → relationship hidden
        hidden_target = [
            tables[0],
            {
                **tables[1],
                "columns": [{**c, "visible_to": ["admin"]} for c in tables[1]["columns"]],
            },
        ]
        si_no_target = SchemaInput(
            tables=hidden_target,
            relationships=rels,
            column_types=col_types,
            naming_rules=[],
            role={
                "id": "limited",
                "capabilities": [],
                "domain_access": ["*", "meta", "ontology", "ops"],
            },
            domains=[{"id": "d", "description": "D"}],
        )
        assert validate(generate_schema(si_no_target), parse("{ orders { id customer { name } } }"))


class TestColumnAlias:
    """GraphQL field aliases on scalar columns → SQL AS + response key."""

    def test_simple_alias_in_sql(self, schema_and_ctx):
        schema, ctx = schema_and_ctx
        doc = parse("{ orders { q: amount status } }")
        assert not validate(schema, doc)
        results = compile_query(doc, ctx)
        q = results[0]
        assert '"amount" AS "q"' in q.sql
        assert '"status"' in q.sql

    def test_alias_field_name_in_columns(self, schema_and_ctx):
        schema, ctx = schema_and_ctx
        doc = parse("{ orders { q: amount } }")
        assert not validate(schema, doc)
        results = compile_query(doc, ctx)
        col = results[0].columns[0]
        assert col.column == "amount"
        assert col.field_name == "q"

    def test_no_alias_unchanged(self, schema_and_ctx):
        schema, ctx = schema_and_ctx
        doc = parse("{ orders { amount } }")
        assert not validate(schema, doc)
        results = compile_query(doc, ctx)
        q = results[0]
        assert '"amount"' in q.sql
        assert "AS" not in q.sql
        assert results[0].columns[0].field_name == "amount"

    def test_alias_with_join(self, schema_and_ctx):
        # alias on a scalar when JOINs are present (use_aliases=True path)
        schema, ctx = schema_and_ctx
        doc = parse("{ orders { q: amount customer { name } } }")
        assert not validate(schema, doc)
        results = compile_query(doc, ctx)
        q = results[0]
        assert '"amount" AS "q"' in q.sql


class TestOpsDefaultLimit:
    """Verify that joins with default_limit use ARRAY_AGG with an inner LIMIT subquery (flat=False)
    and LATERAL JOIN with LIMIT (flat=True)."""

    def _build_ops_schema_and_ctx(self):
        tables = [
            {
                "id": 1,
                "source_id": "sales-pg",
                "domain_id": "sales",
                "schema_name": "public",
                "table_name": "orders",
                "columns": [{"column_name": "id", "visible_to": ["admin"]}],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
            {
                "id": 2,
                "source_id": "provisa-meta",
                "domain_id": "meta",
                "schema_name": "public",
                "table_name": "registered_tables",
                "columns": [
                    {"column_name": "id", "visible_to": ["admin"]},
                    {"column_name": "domain_id", "visible_to": ["admin"]},
                    {"column_name": "table_name", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
            {
                "id": 3,
                "source_id": "provisa-otel",
                "domain_id": "ops",
                "schema_name": "public",
                "table_name": "queries",
                "columns": [
                    {"column_name": "domain_id", "visible_to": ["admin"]},
                    {"column_name": "table_name", "visible_to": ["admin"]},
                    {"column_name": "query", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
        ]
        column_types = {
            1: [_col("id", "integer")],
            2: [_col("id", "integer"), _col("domain_id"), _col("table_name")],
            3: [_col("domain_id"), _col("table_name"), _col("query")],
        }
        return _build_schema_and_ctx(
            tables=tables,
            relationships=[],
            column_types=column_types,
        )

    def test_ops_queries_flat_false_uses_array_agg_with_limit(self):
        """flat=False with default_limit=10 must use json_agg of each key's first 10 rows
        (#362: ROW_NUMBER per key), not a bare LATERAL JOIN — to avoid fan-out rows."""
        schema, ctx = self._build_ops_schema_and_ctx()
        doc = parse("{ orders { id _meta { _queries { query } } } }")
        assert not validate(schema, doc)
        results = compile_query(doc, ctx, flat=False)
        sql = results[0].sql
        assert "JSON_AGG" in sql, "Expected json_agg in non-flat SQL: " + sql
        assert '"_row" <= 10' in sql, "Expected the cap on each key's rows: " + sql
        assert "LATERAL" not in sql, sql

    def test_ops_queries_flat_true_uses_lateral_join(self):
        """flat=True with default_limit=10 must use LATERAL JOIN with LIMIT."""
        schema, ctx = self._build_ops_schema_and_ctx()
        doc = parse("{ orders { id _meta { _queries { query } } } }")
        assert not validate(schema, doc)
        results = compile_query(doc, ctx, flat=True)
        sql = results[0].sql
        assert "ARRAY_AGG" not in sql, "Expected no ARRAY_AGG in flat SQL: " + sql
        assert "LIMIT" in sql, "Expected LIMIT in flat SQL from default_limit=10: " + sql

    def test_ops_queries_explicit_limit_flat_false_uses_array_agg(self):
        """_queries(limit: 2) with flat=False must use json_agg with LIMIT 2,
        not LATERAL JOIN — explicit limit arg must not force LATERAL."""
        schema, ctx = self._build_ops_schema_and_ctx()
        doc = parse("{ orders { id _meta { _queries(limit: 2) { query } } } }")
        assert not validate(schema, doc)
        results = compile_query(doc, ctx, flat=False)
        sql = results[0].sql
        assert "JSON_AGG" in sql, "Expected json_agg with explicit limit: " + sql
        assert '"_row" <= 2' in sql, "Expected the cap of 2 from the explicit arg: " + sql
        assert "LATERAL" not in sql, "Expected no LATERAL with flat=False: " + sql


class TestGqlJsonBlobExtraction:
    """When a field is in ctx.gql_json_columns and has a selection_set but no registered
    FK join, SQL must extract sub-fields from the JSON blob rather than selecting the
    raw blob column."""

    def _build_ctx(self):
        tables = [
            {
                "id": 1,
                "source_id": "pg",
                "domain_id": "shelter",
                "schema_name": "public",
                "table_name": "departments",
                "columns": [
                    {"column_name": "id", "visible_to": ["admin"]},
                    {"column_name": "name", "visible_to": ["admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
            {
                "id": 2,
                "source_id": "pg",
                "domain_id": "shelter",
                "schema_name": "public",
                "table_name": "assignments",
                "columns": [
                    {"column_name": "id", "visible_to": ["admin"]},
                    {"column_name": "dept_id", "visible_to": ["admin"]},
                    {
                        "column_name": "employee",
                        "visible_to": ["admin"],
                        "object_fields": [
                            {"name": "employeeId", "type": "string"},
                            {"name": "name", "type": "string"},
                        ],
                    },
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
        ]
        relationships = [
            {
                "id": "dept-assigns",
                "source_table_id": 1,
                "target_table_id": 2,
                "source_column": "id",
                "target_column": "dept_id",
                "cardinality": "one-to-many",
            },
            # assignments.employee has NO FK — source_column="" → skipped from ctx.joins
            # so it remains a gql_json_column blob
        ]
        column_types = {
            1: [_col("id", "integer"), _col("name")],
            2: [_col("id", "integer"), _col("dept_id", "integer"), _col("employee", "jsonb")],
        }
        role = {
            "id": "admin",
            "capabilities": ["query_development"],
            "domain_access": ["*", "meta", "ontology", "ops"],
        }
        domains = [{"id": "shelter", "description": "Shelter"}]
        from provisa.compiler.schema_gen import SchemaInput, generate_schema
        from provisa.compiler.context import build_context

        si = SchemaInput(
            tables=tables,
            relationships=relationships,
            column_types=column_types,
            naming_rules=[],
            role=role,
            domains=domains,
            gql_object_columns={"assignments": {"employee": ["employeeId", "name"]}},
        )
        schema = generate_schema(si)
        ctx = build_context(si)
        return schema, ctx

    def test_json_blob_field_extracted_in_agg_subquery(self):
        """In flat=False mode, assignments.employee (gql_json_column, no FK join)
        must produce JSON extraction (->>) not a raw column reference."""
        from graphql import parse, validate
        from provisa.compiler.sql_gen import compile_query

        schema, ctx = self._build_ctx()
        doc = parse("{ departments { id assignments { id employee { employeeId name } } } }")
        assert not validate(schema, doc)
        results = compile_query(doc, ctx, flat=False)
        sql = results[0].sql
        assert "->>" in sql, f"Expected JSON extraction (->>) for blob field, got: {sql}"
        # employee blob must be expanded into a json_object with extracted sub-fields, null where
        # the blob is
        assert (
            '\'employee\': CASE WHEN "t1"."employee" IS NULL THEN NULL ELSE JSON_OBJECT(' in sql
        ), f"Expected employee to produce nested json_object, got: {sql}"

    def test_json_blob_raw_column_not_selected_in_agg(self):
        """The raw 'employee' blob column must not appear as a bare VALUE in the
        generated SQL — only JSON-extracted sub-fields should appear."""
        from graphql import parse, validate
        from provisa.compiler.sql_gen import compile_query

        schema, ctx = self._build_ctx()
        doc = parse("{ departments { id assignments { id employee { employeeId name } } } }")
        assert not validate(schema, doc)
        results = compile_query(doc, ctx, flat=False)
        sql = results[0].sql
        # Pattern: KEY 'employee' VALUE "t1"."employee" with no -> following — indicates raw blob
        import re

        bare_blob = re.search(r"KEY 'employee' VALUE \"[^\"]+\"\.\"employee\"(?!->)", sql)
        assert bare_blob is None, f"Raw blob column 'employee' selected as bare VALUE: {sql}"


# Aggregate and alias tests moved to test_sql_gen_aggregate.py
