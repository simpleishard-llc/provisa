# Copyright (c) 2026 Kenneth Stott
# Canary: eea232ed-8ab8-4723-9703-0485141e62ac
# Canary: PLACEHOLDER
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Unit tests for provisa/cypher/sql_to_cypher.py — semantic SQL → Cypher."""

from dataclasses import dataclass, field

import pytest

from provisa.gql.label_map import CypherLabelMap, NodeMapping, RelationshipMapping
from provisa.cypher.sql_to_cypher import semantic_sql_to_cypher
from provisa.cypher.sql_to_cypher_helpers import UnresolvedRelationship


# ---------------------------------------------------------------------------
# Minimal stubs for CompilationContext / TableMeta
# ---------------------------------------------------------------------------


@dataclass
class _TableMeta:
    table_id: int
    field_name: str
    type_name: str
    source_id: str
    catalog_name: str
    schema_name: str
    table_name: str
    domain_id: str = ""
    column_presets: list = field(default_factory=list)
    source_type: str = ""
    original_table_name: str = ""  # as TableMeta: the name before a physical alias
    display_name: str | None = None  # as TableMeta


@dataclass
class _Ctx:
    tables: dict = field(default_factory=dict)
    joins: dict = field(default_factory=dict)
    aggregate_columns: dict = field(default_factory=dict)
    pk_columns: dict = field(default_factory=dict)


def _make_simple_ctx_and_label_map():
    """Single table, no domain prefix in field_name."""
    meta = _TableMeta(
        table_id=1,
        field_name="persons",
        type_name="Person",
        source_id="pg-main",
        catalog_name="postgresql",
        schema_name="public",
        table_name="persons",
        domain_id="public",
    )
    ctx = _Ctx(
        tables={"persons": meta},
        aggregate_columns={1: [("id", "integer"), ("name", "varchar")]},
    )
    node = NodeMapping(
        label="Person",
        type_name="Person",
        domain_label=None,
        table_label="Person",
        table_id=1,
        source_id="pg-main",
        id_column="id",
        pk_columns=[],
        catalog_name="postgresql",
        schema_name="public",
        table_name="persons",
        properties={"id": "id", "name": "name"},
    )
    lm = CypherLabelMap(nodes={"Person": node}, relationships={})
    return ctx, lm


def _make_prefixed_ctx_and_label_map():
    """Single table where field_name has domain prefix (sa__orders style).

    semantic_ref strips the prefix: "sales_analytics"."orders"
    domain_to_label must look up ("sales_analytics", "orders") not
    ("sales_analytics", "sa__orders").
    """
    meta = _TableMeta(
        table_id=2,
        field_name="sa__orders",
        type_name="Sa_Orders",
        source_id="pg-main",
        catalog_name="postgresql",
        schema_name="sales_analytics",
        table_name="sa_orders",
        domain_id="sales_analytics",
    )
    ctx = _Ctx(
        tables={"sa__orders": meta},
        aggregate_columns={2: [("id", "integer"), ("amount", "float")]},
    )
    node = NodeMapping(
        label="SalesAnalytics:Orders",
        type_name="Sa_Orders",
        domain_label="SalesAnalytics",
        table_label="Orders",
        table_id=2,
        source_id="pg-main",
        id_column="id",
        pk_columns=[],
        catalog_name="postgresql",
        schema_name="sales_analytics",
        table_name="orders",
        properties={"id": "id", "amount": "amount"},
    )
    lm = CypherLabelMap(nodes={"Sa_Orders": node}, relationships={})
    return ctx, lm


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestSimpleTable:
    def test_simple_select_produces_match(self):
        ctx, lm = _make_simple_ctx_and_label_map()
        sql = 'SELECT "persons"."name" FROM "public"."persons"'
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        assert "MATCH" in result
        assert "Person" in result
        assert "RETURN" in result

    def test_returns_none_for_non_select(self):
        ctx, lm = _make_simple_ctx_and_label_map()
        result = semantic_sql_to_cypher("UPDATE persons SET name = 'x'", lm, ctx)
        assert result is None

    def test_where_clause_translated(self):
        ctx, lm = _make_simple_ctx_and_label_map()
        sql = 'SELECT "persons"."name" FROM "public"."persons" WHERE "persons"."id" = 1'
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        assert "WHERE" in result

    def test_limit_produces_cypher_limit(self):
        """Regression: LIMIT in semantic SQL must emit LIMIT in Cypher (not crash)."""
        ctx, lm = _make_simple_ctx_and_label_map()
        sql = 'SELECT "id", "name" FROM "public"."persons" LIMIT 10000'
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        assert "LIMIT 10000" in result

    def test_limit_and_offset(self):
        ctx, lm = _make_simple_ctx_and_label_map()
        sql = 'SELECT "id" FROM "public"."persons" LIMIT 50 OFFSET 10'
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        assert "LIMIT 50" in result
        assert "SKIP 10" in result

    def test_override_limit_replaces_sql_cap(self):
        """Regression #42: override_limit must replace the SQL safety-cap LIMIT."""
        ctx, lm = _make_simple_ctx_and_label_map()
        # SQL has the default safety cap (10000), but user supplied limit=1
        sql = 'SELECT "id", "name" FROM "public"."persons" LIMIT 10000'
        result = semantic_sql_to_cypher(sql, lm, ctx, override_limit=1)
        assert result is not None
        assert "LIMIT 1" in result
        assert "LIMIT 10000" not in result

    def test_a_column_named_as_its_table_alias_is_read_as_the_column(self):
        # REQ-913: a column is read from the tree, so an alias that is also a column's name
        # renames only the table it qualifies.
        ctx, lm = _make_simple_ctx_and_label_map()
        sql = 'SELECT "name"."id" FROM "public"."persons" AS "name" WHERE "name"."name" = \'x\''
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        assert "WHERE a.name = 'x'" in result, result

    def test_a_string_literal_naming_a_column_stays_the_string(self):
        ctx, lm = _make_simple_ctx_and_label_map()
        sql = (
            'SELECT "persons"."name" FROM "public"."persons" '
            'WHERE "persons"."name" = \'persons.id\''
        )
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        assert "WHERE a.name = 'persons.id'" in result, result

    def test_a_not_like_condition_is_the_negated_match(self):
        ctx, lm = _make_simple_ctx_and_label_map()
        sql = (
            'SELECT "persons"."name" FROM "public"."persons" WHERE "persons"."name" NOT LIKE \'A%\''
        )
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        assert "WHERE NOT a.name =~ '(?s)^A.*$'" in result, result

    def test_a_computed_return_item_reads_its_columns_by_variable(self):
        ctx, lm = _make_simple_ctx_and_label_map()
        sql = 'SELECT UPPER("persons"."name") AS loud FROM "public"."persons"'
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        assert "RETURN UPPER(a.name) AS loud" in result, result


class TestDomainPrefixedFieldName:
    """Regression: field_name with __ prefix must still resolve in domain_to_label."""

    def test_prefixed_field_name_resolves(self):
        """semantic_sql_to_cypher must not return None when field_name has domain prefix.

        The semantic SQL for sa__orders uses "sales_analytics"."orders" as the table
        reference (domain prefix stripped by semantic_ref). The domain_to_label
        dict must be keyed on "orders", not "sa__orders".
        """
        ctx, lm = _make_prefixed_ctx_and_label_map()
        # Semantic SQL uses the stripped name ("orders"), not "sa__orders"
        sql = 'SELECT "sa_orders"."amount" FROM "sales_analytics"."orders"'
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None, (
            "semantic_sql_to_cypher returned None for domain-prefixed field_name — "
            "domain_to_label key mismatch between '__'-prefixed field_name and "
            "stripped semantic SQL table name"
        )
        assert "SalesAnalytics" in result or "Orders" in result

    def test_prefixed_field_name_cypher_has_match(self):
        ctx, lm = _make_prefixed_ctx_and_label_map()
        sql = 'SELECT "sa_orders"."amount" FROM "sales_analytics"."orders"'
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        assert "MATCH" in result
        assert "RETURN" in result


class TestTraversalOnlyNode:
    """Regression: traversal-only nodes (in label_map.nodes but NOT in ctx.tables) must resolve."""

    def _make_ctx_and_label_map(self):
        # ctx only contains the 'pets' table — user has access to it
        pets_meta = _TableMeta(
            table_id=1,
            field_name="pets",
            type_name="Pets",
            source_id="pg-main",
            catalog_name="postgresql",
            schema_name="public",
            table_name="pets",
            domain_id="public",
        )
        ctx = _Ctx(
            tables={"pets": pets_meta},
            aggregate_columns={1: [("id", "integer"), ("name", "varchar")]},
        )
        pets_node = NodeMapping(
            label="Pets",
            type_name="Pets",
            domain_label=None,
            table_label="Pets",
            table_id=1,
            source_id="pg-main",
            id_column="id",
            pk_columns=[],
            catalog_name="postgresql",
            schema_name="public",
            table_name="pets",
            properties={"id": "id", "name": "name"},
        )
        # Traversal-only node for ops.spans — not in ctx.tables
        spans_node = NodeMapping(
            label="Ops:Traces",
            type_name="Ops_Traces",
            domain_label="Ops",
            table_label="Traces",
            table_id=99,
            source_id="ops",
            id_column="span_id",
            pk_columns=[],
            catalog_name="ops",
            schema_name="ops",
            table_name="spans",
            properties={"serviceName": "service_name", "spanId": "span_id"},
            traversal_only=True,
            domain_id="ops",
        )
        rel = RelationshipMapping(
            rel_type="HAS_TRACES",
            source_label="Pets",
            target_label="Ops_Traces",
            join_source_column="id",
            join_target_column="pet_id",
            field_name="_traces",
        )
        lm = CypherLabelMap(
            nodes={"Pets": pets_node, "Ops_Traces": spans_node},
            relationships={"HAS_TRACES::Pets→Ops_Traces": rel},
            nodes_by_table={"Pets": ["Pets"], "Traces": ["Ops_Traces"]},
        )
        return ctx, lm

    def test_lateral_join_to_traversal_node_does_not_return_none(self):
        """LATERAL join to a traversal-only node must not produce None (no crash)."""
        ctx, lm = self._make_ctx_and_label_map()
        sql = (
            'SELECT "pets"."name", "t3"."service_name", "t3"."span_id" '
            'FROM "public"."pets" '
            'LEFT JOIN LATERAL (SELECT * FROM "ops"."spans" WHERE "ops"."spans"."pet_id" = "pets"."id" LIMIT 10) "t3" ON TRUE'
        )
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None, (
            "semantic_sql_to_cypher returned None for LATERAL join to traversal-only node — "
            "traversal-only nodes must be added to domain_to_label even if not in ctx.tables"
        )
        assert "MATCH" in result
        assert "OPTIONAL MATCH" in result
        assert "RETURN" in result

    def test_lateral_join_return_uses_camel_case(self):
        """Properties from traversal-only nodes must use camelCase in RETURN."""
        ctx, lm = self._make_ctx_and_label_map()
        sql = (
            'SELECT "pets"."name", "t3"."service_name" '
            'FROM "public"."pets" '
            'LEFT JOIN LATERAL (SELECT * FROM "ops"."spans" WHERE "ops"."spans"."pet_id" = "pets"."id" LIMIT 10) "t3" ON TRUE'
        )
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        assert "serviceName" in result
        assert "service_name" not in result

    def test_lateral_join_emits_typed_relationship(self):
        """Regression #41: OPTIONAL MATCH must emit [:HAS_TRACES], not anonymous []."""
        ctx, lm = self._make_ctx_and_label_map()
        sql = (
            'SELECT "pets"."name", "t3"."service_name", "t3"."span_id" '
            'FROM "public"."pets" '
            'LEFT JOIN LATERAL (SELECT * FROM "ops"."spans" WHERE "ops"."spans"."pet_id" = "pets"."id" LIMIT 10) "t3" ON TRUE'
        )
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        assert "[:HAS_TRACES]" in result, (
            f"Expected [:HAS_TRACES] in Cypher but got anonymous []: {result}"
        )
        assert "-[]->" not in result, f"Anonymous relationship emitted: {result}"

    def test_lateral_join_with_limit_emits_call_subquery(self):
        """Regression #43: LATERAL join with LIMIT N must emit CALL {} with inner LIMIT N."""
        ctx, lm = self._make_ctx_and_label_map()
        sql = (
            'SELECT "pets"."name", "t3"."service_name" '
            'FROM "public"."pets" '
            'LEFT JOIN LATERAL (SELECT * FROM "ops"."spans" WHERE "ops"."spans"."pet_id" = "pets"."id" LIMIT 2) "t3" ON TRUE'
        )
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None, f"Got None: {result}"
        assert "CALL {" in result, f"Expected CALL subquery for per-relationship LIMIT: {result}"
        # Each parent's own rows, cut in the CALL (a row per child, as the LATERAL answers).
        assert "LIMIT 2\n}" in result, f"Per-relationship LIMIT 2 missing: {result}"
        assert "WITH " in result, f"CALL subquery must include WITH clause: {result}"

    def test_lateral_join_parameterized_limit_resolves_call_subquery(self):
        """Regression: LATERAL LIMIT emitted as $N placeholder must resolve via params list."""
        ctx, lm = self._make_ctx_and_label_map()
        # sql_gen emits LIMIT $N (parameterized), not LIMIT 3 (literal)
        sql = (
            'SELECT "pets"."name", "t3"."service_name" '
            'FROM "public"."pets" '
            'LEFT JOIN LATERAL (SELECT * FROM "ops"."spans" WHERE "ops"."spans"."pet_id" = "pets"."id" LIMIT $1) "t3" ON TRUE'
        )
        result = semantic_sql_to_cypher(sql, lm, ctx, params=[3])
        assert result is not None, f"Got None: {result}"
        assert "CALL {" in result, f"Expected CALL subquery: {result}"
        assert "LIMIT 3\n}" in result, f"Expected resolved limit 3: {result}"

    def test_lateral_join_collect_avoids_cartesian_product(self):
        """Regression #44: multiple LATERAL joins must use collect() + list comprehension, not flat OPTIONAL MATCH."""
        ctx, lm = self._make_ctx_and_label_map()
        sql = (
            'SELECT "pets"."name", "t3"."service_name" '
            'FROM "public"."pets" '
            'LEFT JOIN LATERAL (SELECT * FROM "ops"."spans" WHERE "ops"."spans"."pet_id" = "pets"."id" LIMIT 5) "t3" ON TRUE'
        )
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        # The limited field's rows are each parent's own, picked in its CALL by value.
        assert "CALL {" in result and "LIMIT 5\n}" in result, result
        assert "OPTIONAL MATCH" not in result.split("CALL")[0].lstrip("MATCH"), (
            f"OPTIONAL MATCH outside CALL block would cause cartesian product: {result}"
        )

    def test_collect_uses_property_not_node_alias(self):
        """Regression #49: collect() must target a property (e.g. b.serviceName), never a bare
        node alias (e.g. collect(b)), which Trino rejects as ARRAY_AGG(table_alias)."""
        ctx, lm = self._make_ctx_and_label_map()
        sql = (
            'SELECT "pets"."name", "t3"."service_name" '
            'FROM "public"."pets" '
            'LEFT JOIN LATERAL (SELECT * FROM "ops"."spans" WHERE "ops"."spans"."pet_id" = "pets"."id" LIMIT 2) "t3" ON TRUE'
        )
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        # A bare node alias would be a table alias in SQL -- invalid in Trino: the CALL returns
        # the field's properties by name.
        import re

        assert re.search(r"RETURN [a-z]\.\w+ AS [a-z]_\w+", result), (
            f"Regression #49: the CALL must return properties, not a bare node: {result}"
        )


class TestOneManyNonLateralJoin:
    """Regression #50: non-LATERAL one-to-many optional JOIN must use CALL+collect, not flat OPTIONAL MATCH."""

    def _make_ctx_and_label_map(self):
        pets_meta = _TableMeta(
            table_id=1,
            field_name="pets",
            type_name="Pets",
            source_id="pg-main",
            catalog_name="postgresql",
            schema_name="public",
            table_name="pets",
            domain_id="public",
        )
        reg_tables_meta = _TableMeta(
            table_id=2,
            field_name="registered_tables",
            type_name="RegisteredTables",
            source_id="pg-main",
            catalog_name="postgresql",
            schema_name="public",
            table_name="registered_tables",
            domain_id="public",
        )
        table_cols_meta = _TableMeta(
            table_id=3,
            field_name="table_columns",
            type_name="TableColumns",
            source_id="pg-main",
            catalog_name="postgresql",
            schema_name="public",
            table_name="table_columns",
            domain_id="public",
        )
        ctx = _Ctx(
            tables={
                "pets": pets_meta,
                "registered_tables": reg_tables_meta,
                "table_columns": table_cols_meta,
            },
            aggregate_columns={
                1: [("id", "integer"), ("name", "varchar")],
                2: [("id", "integer"), ("alias", "varchar"), ("schema_name", "varchar")],
                3: [("id", "integer"), ("column_name", "varchar"), ("is_foreign_key", "boolean")],
            },
        )
        pets_node = NodeMapping(
            label="Pets",
            type_name="Pets",
            domain_label=None,
            table_label="Pets",
            table_id=1,
            source_id="pg-main",
            id_column="id",
            pk_columns=[],
            catalog_name="postgresql",
            schema_name="public",
            table_name="pets",
            properties={"id": "id", "name": "name"},
        )
        reg_node = NodeMapping(
            label="RegisteredTables",
            type_name="RegisteredTables",
            domain_label=None,
            table_label="RegisteredTables",
            table_id=2,
            source_id="pg-main",
            id_column="id",
            pk_columns=[],
            catalog_name="postgresql",
            schema_name="public",
            table_name="registered_tables",
            properties={"id": "id", "alias": "alias", "schemaName": "schema_name"},
        )
        col_node = NodeMapping(
            label="TableColumns",
            type_name="TableColumns",
            domain_label=None,
            table_label="TableColumns",
            table_id=3,
            source_id="pg-main",
            id_column="id",
            pk_columns=[],
            catalog_name="postgresql",
            schema_name="public",
            table_name="table_columns",
            properties={"id": "id", "columnName": "column_name", "isForeignKey": "is_foreign_key"},
        )
        has_table_rel = RelationshipMapping(
            rel_type="HAS_TABLE",
            source_label="Pets",
            target_label="RegisteredTables",
            join_source_column="id",
            join_target_column="table_id",
            field_name="_table",
            many=False,
        )
        has_cols_rel = RelationshipMapping(
            rel_type="HAS_TABLE_COLUMNS",
            source_label="RegisteredTables",
            target_label="TableColumns",
            join_source_column="id",
            join_target_column="table_id",
            field_name="tableColumns",
            many=True,
        )
        lm = CypherLabelMap(
            nodes={"Pets": pets_node, "RegisteredTables": reg_node, "TableColumns": col_node},
            relationships={
                "HAS_TABLE::Pets→RegisteredTables": has_table_rel,
                "HAS_TABLE_COLUMNS::RegisteredTables→TableColumns": has_cols_rel,
            },
        )
        return ctx, lm

    def test_one_to_many_join_emits_call_subquery(self):
        """Regression #50: one-to-many non-LATERAL JOIN must use CALL+collect, not flat OPTIONAL MATCH."""
        ctx, lm = self._make_ctx_and_label_map()
        sql = (
            'SELECT "pets"."name", "registered_tables"."alias", "table_columns"."column_name" '
            'FROM "public"."pets" '
            'LEFT JOIN "public"."registered_tables" ON "registered_tables"."table_id" = "pets"."id" '
            'LEFT JOIN "public"."table_columns" ON "table_columns"."table_id" = "registered_tables"."id" '
            "LIMIT 1"
        )
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        assert "CALL {" in result, f"Expected CALL subquery for one-to-many join: {result}"
        assert "collect(" in result, f"Expected collect() for TableColumns: {result}"
        assert "HAS_TABLE_COLUMNS" in result

    def test_many_to_one_join_stays_flat(self):
        """Regression #50: many-to-one JOIN (HAS_TABLE) must NOT use CALL+collect."""
        ctx, lm = self._make_ctx_and_label_map()
        sql = (
            'SELECT "pets"."name", "registered_tables"."alias" '
            'FROM "public"."pets" '
            'LEFT JOIN "public"."registered_tables" ON "registered_tables"."table_id" = "pets"."id" '
            "LIMIT 1"
        )
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        assert "OPTIONAL MATCH" in result, f"Expected flat OPTIONAL MATCH for many-to-one: {result}"
        assert "collect(" not in result, f"Unexpected collect() for many-to-one join: {result}"

    def test_one_to_many_return_uses_list_var(self):
        """Regression #50: RETURN for one-to-many must reference per-property list var, not scalar."""
        ctx, lm = self._make_ctx_and_label_map()
        sql = (
            'SELECT "pets"."name", "table_columns"."column_name" '
            'FROM "public"."pets" '
            'LEFT JOIN "public"."registered_tables" ON "registered_tables"."table_id" = "pets"."id" '
            'LEFT JOIN "public"."table_columns" ON "table_columns"."table_id" = "registered_tables"."id" '
            "LIMIT 1"
        )
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        assert "_list AS " in result, f"Expected list var in RETURN: {result}"


class TestArrayAggChainedJoin:
    """Regression: ARRAY_AGG subquery with inner JOIN (col from JOIN target, not FROM table).

    Query shape:
      ps__pets { assignment { breedName employee { lastName } } name }
    Generates SQL like:
      (SELECT ARRAY_AGG(t1.breedName) FROM shelter__assignments AS t1 WHERE t1.petId = t0.id)
      (SELECT ARRAY_AGG(t2.lastName) FROM shelter__assignments AS t1
         JOIN shelter__employees AS t2 ON t2.id = t1.employeeId WHERE t1.petId = t0.id)

    Expected Cypher must include OPTIONAL MATCHes for both assignments and employees.
    """

    def _make_ctx_and_label_map(self):
        pets_meta = _TableMeta(
            table_id=1,
            field_name="shelter__pets",
            type_name="Pets",
            source_id="shelter-db",
            catalog_name="shelter",
            schema_name="shelter",
            table_name="pets",
            domain_id="shelter",
        )
        assignments_meta = _TableMeta(
            table_id=2,
            field_name="shelter__assignments",
            type_name="Assignments",
            source_id="shelter-db",
            catalog_name="shelter",
            schema_name="shelter",
            table_name="assignments",
            domain_id="shelter",
        )
        employees_meta = _TableMeta(
            table_id=3,
            field_name="shelter__employees",
            type_name="Employees",
            source_id="shelter-db",
            catalog_name="shelter",
            schema_name="shelter",
            table_name="employees",
            domain_id="shelter",
        )
        ctx = _Ctx(
            tables={
                "shelter__pets": pets_meta,
                "shelter__assignments": assignments_meta,
                "shelter__employees": employees_meta,
            },
            aggregate_columns={
                1: [("id", "integer"), ("name", "varchar"), ("breed_name", "varchar")],
                2: [
                    ("id", "integer"),
                    ("pet_id", "integer"),
                    ("employee_id", "integer"),
                    ("breed_name", "varchar"),
                ],
                3: [("id", "integer"), ("last_name", "varchar")],
            },
        )
        pets_node = NodeMapping(
            label="Pets",
            type_name="Pets",
            domain_label=None,
            table_label="Pets",
            table_id=1,
            source_id="shelter-db",
            id_column="id",
            pk_columns=[],
            catalog_name="shelter",
            schema_name="shelter",
            table_name="pets",
            properties={"id": "id", "name": "name", "breedName": "breed_name"},
        )
        assignments_node = NodeMapping(
            label="Assignments",
            type_name="Assignments",
            domain_label=None,
            table_label="Assignments",
            table_id=2,
            source_id="shelter-db",
            id_column="id",
            pk_columns=[],
            catalog_name="shelter",
            schema_name="shelter",
            table_name="assignments",
            properties={"id": "id", "breedName": "breed_name"},
        )
        employees_node = NodeMapping(
            label="Employees",
            type_name="Employees",
            domain_label=None,
            table_label="Employees",
            table_id=3,
            source_id="shelter-db",
            id_column="id",
            pk_columns=[],
            catalog_name="shelter",
            schema_name="shelter",
            table_name="employees",
            properties={"id": "id", "lastName": "last_name"},
        )
        is_assignment_rel = RelationshipMapping(
            rel_type="IS_ASSIGNMENT",
            source_label="Pets",
            target_label="Assignments",
            join_source_column="id",
            join_target_column="pet_id",
            field_name="assignment",
            many=True,
        )
        has_employee_rel = RelationshipMapping(
            rel_type="HAS_EMPLOYEE",
            source_label="Assignments",
            target_label="Employees",
            join_source_column="employee_id",
            join_target_column="id",
            field_name="employee",
            many=False,
        )
        lm = CypherLabelMap(
            nodes={"Pets": pets_node, "Assignments": assignments_node, "Employees": employees_node},
            relationships={
                "IS_ASSIGNMENT::Pets→Assignments": is_assignment_rel,
                "HAS_EMPLOYEE::Assignments→Employees": has_employee_rel,
            },
        )
        return ctx, lm

    def test_chained_array_agg_emits_two_optional_matches(self):
        """ARRAY_AGG(t2.col) FROM t1 JOIN t2 must emit OPTIONAL MATCH for t1 and t2."""
        ctx, lm = self._make_ctx_and_label_map()
        sql = (
            "SELECT t0.name, "
            '(SELECT ARRAY_AGG(t1.breed_name) FROM "shelter"."assignments" AS t1 WHERE t1.pet_id = t0.id) AS "assignment__breedName", '
            '(SELECT ARRAY_AGG(t2.last_name) FROM "shelter"."assignments" AS t1 JOIN "shelter"."employees" AS t2 ON t2.id = t1.employee_id WHERE t1.pet_id = t0.id) AS "assignment__employee__lastName" '
            'FROM "shelter"."pets" AS t0 LIMIT 100'
        )
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None, f"Got None — chained ARRAY_AGG subquery not handled: {result}"
        assert result.count("OPTIONAL MATCH") == 2, (
            f"Expected 2 OPTIONAL MATCHes (Assignments, Employees), got:\n{result}"
        )
        assert "Assignments" in result
        assert "Employees" in result

    def test_chained_array_agg_emits_relationship_types(self):
        """Both [:IS_ASSIGNMENT] and [:HAS_EMPLOYEE] must appear in the Cypher."""
        ctx, lm = self._make_ctx_and_label_map()
        sql = (
            "SELECT t0.name, "
            '(SELECT ARRAY_AGG(t2.last_name) FROM "shelter"."assignments" AS t1 JOIN "shelter"."employees" AS t2 ON t2.id = t1.employee_id WHERE t1.pet_id = t0.id) AS "assignment__employee__lastName" '
            'FROM "shelter"."pets" AS t0 LIMIT 100'
        )
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None, f"Got None: {result}"
        assert "[:IS_ASSIGNMENT]" in result, f"Missing [:IS_ASSIGNMENT]: {result}"
        assert "[:HAS_EMPLOYEE]" in result, f"Missing [:HAS_EMPLOYEE]: {result}"

    def test_assignments_optional_match_emitted_once(self):
        """When both breedName and employee.lastName appear, Assignments OPTIONAL MATCH must appear once only."""
        ctx, lm = self._make_ctx_and_label_map()
        sql = (
            "SELECT t0.name, "
            '(SELECT ARRAY_AGG(t1.breed_name) FROM "shelter"."assignments" AS t1 WHERE t1.pet_id = t0.id) AS "assignment__breedName", '
            '(SELECT ARRAY_AGG(t2.last_name) FROM "shelter"."assignments" AS t1 JOIN "shelter"."employees" AS t2 ON t2.id = t1.employee_id WHERE t1.pet_id = t0.id) AS "assignment__employee__lastName" '
            'FROM "shelter"."pets" AS t0 LIMIT 100'
        )
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        assert result.count("Assignments") == 2, (
            f"Assignments must appear in exactly 2 OPTIONAL MATCHes, got:\n{result}"
        )

    def test_node_only_mode_includes_chained_aliases(self):
        """node_only=True must include the chained JOIN alias in RETURN."""
        ctx, lm = self._make_ctx_and_label_map()
        sql = (
            "SELECT t0.name, "
            '(SELECT ARRAY_AGG(t2.last_name) FROM "shelter"."assignments" AS t1 JOIN "shelter"."employees" AS t2 ON t2.id = t1.employee_id WHERE t1.pet_id = t0.id) AS "assignment__employee__lastName" '
            'FROM "shelter"."pets" AS t0 LIMIT 100'
        )
        result = semantic_sql_to_cypher(sql, lm, ctx, node_only=True)
        assert result is not None
        # node_only RETURN must include the employees alias (c or similar)
        lines = result.splitlines()
        return_line = next((ln for ln in lines if ln.startswith("RETURN")), "")
        # Should have at least 3 aliases: base (a), assignments (b), employees (c)
        aliases_in_return = [p.strip() for p in return_line.replace("RETURN", "").split(",")]
        assert len(aliases_in_return) >= 3, (
            f"Expected 3 aliases in RETURN for pets+assignments+employees: {return_line}"
        )


class TestJsonAggChainedSubquery:
    """Regression: json_agg(json_object(...)) with nested json_object subquery.

    Query shape:
      ps__pets { assignment { breedName employee { lastName } } name }
    _build_rel_json_expr generates:
      (SELECT json_agg(_t) FROM
        (SELECT json_object(KEY 'breedName' VALUE t1."breed_name",
                            KEY 'employee' VALUE
                              (SELECT json_object(KEY 'lastName' VALUE t2."last_name")
                               FROM "shelter"."employees" AS t2
                               WHERE t2."id" = t1."employee_id" LIMIT 1))
         AS _t FROM "shelter"."assignments" AS t1
         WHERE t1."pet_id" = t0."id" LIMIT 10000) _sub)
    Expected: OPTIONAL MATCH (a:Pets)->[...]->(b:Assignments)
              OPTIONAL MATCH (b:Assignments)->[...]->(c:Employees)
    Bug (before fix): source node for Employees was (a:Pets) because t1 was not in alias_map.
    """

    def _make_ctx_and_label_map(self):
        pets_meta = _TableMeta(
            table_id=1,
            field_name="shelter__pets",
            type_name="Pets",
            source_id="shelter-db",
            catalog_name="shelter",
            schema_name="shelter",
            table_name="pets",
            domain_id="shelter",
        )
        assignments_meta = _TableMeta(
            table_id=2,
            field_name="shelter__assignments",
            type_name="Assignments",
            source_id="shelter-db",
            catalog_name="shelter",
            schema_name="shelter",
            table_name="assignments",
            domain_id="shelter",
        )
        employees_meta = _TableMeta(
            table_id=3,
            field_name="shelter__employees",
            type_name="Employees",
            source_id="shelter-db",
            catalog_name="shelter",
            schema_name="shelter",
            table_name="employees",
            domain_id="shelter",
        )
        ctx = _Ctx(
            tables={
                "shelter__pets": pets_meta,
                "shelter__assignments": assignments_meta,
                "shelter__employees": employees_meta,
            },
            aggregate_columns={
                1: [("id", "integer"), ("name", "varchar")],
                2: [
                    ("id", "integer"),
                    ("pet_id", "integer"),
                    ("employee_id", "integer"),
                    ("breed_name", "varchar"),
                ],
                3: [("id", "integer"), ("last_name", "varchar")],
            },
        )
        pets_node = NodeMapping(
            label="Pets",
            type_name="Pets",
            domain_label=None,
            table_label="Pets",
            table_id=1,
            source_id="shelter-db",
            id_column="id",
            pk_columns=[],
            catalog_name="shelter",
            schema_name="shelter",
            table_name="pets",
            properties={"id": "id", "name": "name"},
        )
        assignments_node = NodeMapping(
            label="Assignments",
            type_name="Assignments",
            domain_label=None,
            table_label="Assignments",
            table_id=2,
            source_id="shelter-db",
            id_column="id",
            pk_columns=[],
            catalog_name="shelter",
            schema_name="shelter",
            table_name="assignments",
            properties={"id": "id", "breedName": "breed_name"},
        )
        employees_node = NodeMapping(
            label="Employees",
            type_name="Employees",
            domain_label=None,
            table_label="Employees",
            table_id=3,
            source_id="shelter-db",
            id_column="id",
            pk_columns=[],
            catalog_name="shelter",
            schema_name="shelter",
            table_name="employees",
            properties={"id": "id", "lastName": "last_name"},
        )
        is_assignment_rel = RelationshipMapping(
            rel_type="IS_ASSIGNMENT",
            source_label="Pets",
            target_label="Assignments",
            join_source_column="id",
            join_target_column="pet_id",
            field_name="assignment",
            many=True,
        )
        has_employee_rel = RelationshipMapping(
            rel_type="HAS_EMPLOYEE",
            source_label="Assignments",
            target_label="Employees",
            join_source_column="employee_id",
            join_target_column="id",
            field_name="employee",
            many=False,
        )
        lm = CypherLabelMap(
            nodes={"Pets": pets_node, "Assignments": assignments_node, "Employees": employees_node},
            relationships={
                "IS_ASSIGNMENT::Pets→Assignments": is_assignment_rel,
                "HAS_EMPLOYEE::Assignments→Employees": has_employee_rel,
            },
        )
        return ctx, lm

    def _sql(self) -> str:
        return (
            'SELECT t0."name",'
            " (SELECT json_agg(_t) FROM"
            "  (SELECT json_object(KEY 'breedName' VALUE t1.\"breed_name\","
            "                      KEY 'employee' VALUE"
            "                        (SELECT json_object(KEY 'lastName' VALUE t2.\"last_name\")"
            '                         FROM "shelter"."employees" AS t2'
            '                         WHERE t2."id" = t1."employee_id" LIMIT 1))'
            '   AS _t FROM "shelter"."assignments" AS t1'
            '   WHERE t1."pet_id" = t0."id" LIMIT 10000) _sub) AS assignment'
            ' FROM "shelter"."pets" AS t0 LIMIT 10000'
        )

    def test_matches_assignments_and_their_employees(self):
        """json_agg(json_object) with a nested json_object matches the assignments, as the list
        the field is (a COLLECT of its own, REQ-2136), and each one's employee inside it."""
        ctx, lm = self._make_ctx_and_label_map()
        result = semantic_sql_to_cypher(self._sql(), lm, ctx)
        assert result is not None, "semantic_sql_to_cypher returned None"
        assert "COLLECT { MATCH (a)-[:IS_ASSIGNMENT]->(b:Assignments)" in result, result
        assert "OPTIONAL MATCH (b)-[:HAS_EMPLOYEE]->(c:Employees)" in result, result

    def test_employees_source_is_assignments_not_pets(self):
        """Bug: OPTIONAL MATCH for Employees must chain from Assignments, not Pets."""
        ctx, lm = self._make_ctx_and_label_map()
        result = semantic_sql_to_cypher(self._sql(), lm, ctx)
        assert result is not None, "semantic_sql_to_cypher returned None"
        lines = [ln.strip() for ln in result.splitlines() if "Employees" in ln]
        assert lines, f"No line with Employees in:\n{result}"
        employees_line = lines[0]
        # The source node for Employees must be Assignments, not Pets
        assert "Assignments" in employees_line, (
            f"Employees OPTIONAL MATCH must chain from Assignments, not Pets. Got:\n{employees_line}"
        )
        assert employees_line.index("Assignments") < employees_line.index("Employees"), (
            f"Assignments must appear before Employees as source: {employees_line}"
        )

    def test_relationship_types_present(self):
        """Both IS_ASSIGNMENT and HAS_EMPLOYEE must appear in the generated Cypher."""
        ctx, lm = self._make_ctx_and_label_map()
        result = semantic_sql_to_cypher(self._sql(), lm, ctx)
        assert result is not None
        assert "IS_ASSIGNMENT" in result, f"Missing IS_ASSIGNMENT:\n{result}"
        assert "HAS_EMPLOYEE" in result, f"Missing HAS_EMPLOYEE:\n{result}"

    def _sql_direct(self) -> str:
        """Direct json_agg(json_object(...)) form — no LIMIT wrapper."""
        return (
            'SELECT t0."name",'
            " (SELECT json_agg(json_object(KEY 'breedName' VALUE t1.\"breed_name\","
            "                              KEY 'employee' VALUE"
            "                                (SELECT json_object(KEY 'lastName' VALUE t2.\"last_name\")"
            '                                 FROM "shelter"."employees" AS t2'
            '                                 WHERE t2."id" = t1."employee_id" LIMIT 1)))'
            '  FROM "shelter"."assignments" AS t1'
            '  WHERE t1."pet_id" = t0."id") AS assignment'
            ' FROM "shelter"."pets" AS t0 LIMIT 10000'
        )

    def test_direct_form_return_uses_collect_map_not_bare_node(self):
        """Regression: json_agg(json_object(...)) direct form must RETURN collect({...}) AS assignment,
        not the bare node alias (b AS assignment) which returns the entire node instead of fields."""
        ctx, lm = self._make_ctx_and_label_map()
        result = semantic_sql_to_cypher(self._sql_direct(), lm, ctx)
        assert result is not None, "semantic_sql_to_cypher returned None"
        # REQ-2136: the one-to-many is the list of its maps, a COLLECT of its own.
        assert "COLLECT {" in result and "RETURN {breedName:" in result, result
        # Must not return a bare node alias as 'assignment'
        import re

        bare = re.search(r"\bRETURN\b.*\b[a-z]\s+AS\s+assignment\b", result)
        assert bare is None, f"RETURN must not use bare node alias for assignment: {result}"
        # The map must include the selected fields
        assert "breedName" in result, f"breedName missing from RETURN map: {result}"


class TestFlatReturnClause:
    """Regression: flat=True (Include Fields [X] Aggregated [ ]) must emit per-property RETURN paths.

    Bug: RETURN clause emitted 'b AS assignment' (bare node alias) instead of
    expanding each field as 'b.breedName AS assignments__breedName'.
    """

    def _make_ctx_and_label_map(self):
        pets_meta = _TableMeta(
            table_id=1,
            field_name="shelter__pets",
            type_name="Pets",
            source_id="shelter-db",
            catalog_name="shelter",
            schema_name="shelter",
            table_name="pets",
            domain_id="shelter",
        )
        assignments_meta = _TableMeta(
            table_id=2,
            field_name="shelter__assignments",
            type_name="Assignments",
            source_id="shelter-db",
            catalog_name="shelter",
            schema_name="shelter",
            table_name="assignments",
            domain_id="shelter",
        )
        employees_meta = _TableMeta(
            table_id=3,
            field_name="shelter__employees",
            type_name="Employees",
            source_id="shelter-db",
            catalog_name="shelter",
            schema_name="shelter",
            table_name="employees",
            domain_id="shelter",
        )
        ctx = _Ctx(
            tables={
                "shelter__pets": pets_meta,
                "shelter__assignments": assignments_meta,
                "shelter__employees": employees_meta,
            },
            aggregate_columns={
                1: [("id", "integer"), ("name", "varchar"), ("breed_name", "varchar")],
                2: [
                    ("id", "integer"),
                    ("pet_id", "integer"),
                    ("employee_id", "integer"),
                    ("breed_name", "varchar"),
                ],
                3: [("id", "integer"), ("last_name", "varchar")],
            },
        )
        pets_node = NodeMapping(
            label="Pets",
            type_name="Pets",
            domain_label=None,
            table_label="Pets",
            table_id=1,
            source_id="shelter-db",
            id_column="id",
            pk_columns=[],
            catalog_name="shelter",
            schema_name="shelter",
            table_name="pets",
            properties={"id": "id", "name": "name", "breedName": "breed_name"},
        )
        assignments_node = NodeMapping(
            label="Assignments",
            type_name="Assignments",
            domain_label=None,
            table_label="Assignments",
            table_id=2,
            source_id="shelter-db",
            id_column="id",
            pk_columns=[],
            catalog_name="shelter",
            schema_name="shelter",
            table_name="assignments",
            properties={"id": "id", "breedName": "breed_name"},
        )
        employees_node = NodeMapping(
            label="Employees",
            type_name="Employees",
            domain_label=None,
            table_label="Employees",
            table_id=3,
            source_id="shelter-db",
            id_column="id",
            pk_columns=[],
            catalog_name="shelter",
            schema_name="shelter",
            table_name="employees",
            properties={"id": "id", "lastName": "last_name"},
        )
        is_assignment_rel = RelationshipMapping(
            rel_type="IS_ASSIGNMENT",
            source_label="Pets",
            target_label="Assignments",
            join_source_column="id",
            join_target_column="pet_id",
            field_name="assignment",
            many=True,
        )
        has_employee_rel = RelationshipMapping(
            rel_type="HAS_EMPLOYEE",
            source_label="Assignments",
            target_label="Employees",
            join_source_column="employee_id",
            join_target_column="id",
            field_name="employee",
            many=False,
        )
        lm = CypherLabelMap(
            nodes={"Pets": pets_node, "Assignments": assignments_node, "Employees": employees_node},
            relationships={
                "IS_ASSIGNMENT::Pets→Assignments": is_assignment_rel,
                "HAS_EMPLOYEE::Assignments→Employees": has_employee_rel,
            },
            nodes_by_table={
                "Pets": ["Pets"],
                "Assignments": ["Assignments"],
                "Employees": ["Employees"],
            },
        )
        return ctx, lm

    def _sql(self) -> str:
        return (
            'SELECT t0."name", t0."breed_name",'
            " (SELECT json_agg(_t) FROM"
            "  (SELECT json_object(KEY 'breedName' VALUE t1.\"breed_name\","
            "                      KEY 'employee' VALUE"
            "                        (SELECT json_object(KEY 'lastName' VALUE t2.\"last_name\")"
            '                         FROM "shelter"."employees" AS t2'
            '                         WHERE t2."id" = t1."employee_id" LIMIT 1))'
            '   AS _t FROM "shelter"."assignments" AS t1'
            '   WHERE t1."pet_id" = t0."id" LIMIT 10000) _sub) AS assignment'
            ' FROM "shelter"."pets" AS t0 LIMIT 10000'
        )

    def test_flat_return_expands_assignment_fields(self):
        """flat=True must expand assignment fields as node.prop AS label__prop, not bare node alias."""
        import re

        ctx, lm = self._make_ctx_and_label_map()
        result = semantic_sql_to_cypher(self._sql(), lm, ctx, flat=True)
        assert result is not None, "semantic_sql_to_cypher returned None"
        # Must not have bare 'b AS assignment'
        bare = re.search(r"\b[a-z]\s+AS\s+assignment\b", result)
        assert bare is None, f"RETURN must not use bare node alias: {result}"
        # Must have per-property paths
        assert "assignments__breedName" in result, f"Missing assignments__breedName in: {result}"
        assert "employees__lastName" in result, f"Missing employees__lastName in: {result}"

    def test_flat_return_root_fields_labelled(self):
        """flat=True must alias root-level columns as label__prop (e.g. pets__name)."""
        ctx, lm = self._make_ctx_and_label_map()
        result = semantic_sql_to_cypher(self._sql(), lm, ctx, flat=True)
        assert result is not None, "semantic_sql_to_cypher returned None"
        assert "pets__name" in result, f"Missing pets__name in: {result}"
        assert "pets__breedName" in result, f"Missing pets__breedName in: {result}"

    def test_non_flat_return_still_uses_collect_map(self):
        """flat=False (Aggregated mode) returns the list of maps AS assignment (REQ-2136: a
        COLLECT of its own)."""
        ctx, lm = self._make_ctx_and_label_map()
        result = semantic_sql_to_cypher(self._sql(), lm, ctx, flat=False)
        assert result is not None, "semantic_sql_to_cypher returned None"
        assert "COLLECT {" in result, f"Expected COLLECT in non-flat RETURN: {result}"
        assert "AS assignment" in result, f"Missing AS assignment in: {result}"


class TestCorrelatedSubqueries:
    """NL-generated SQL puts correlated subqueries in SELECT; RETURN must not carry the SQL text."""

    def _make_ctx_and_label_map(self):
        users_meta = _TableMeta(
            table_id=1,
            field_name="users",
            type_name="Users",
            source_id="pg-main",
            catalog_name="postgresql",
            schema_name="pet_store",
            table_name="users",
            domain_id="pet_store",
        )
        inq_meta = _TableMeta(
            table_id=2,
            field_name="inquiries",
            type_name="Inquiries",
            source_id="pg-main",
            catalog_name="postgresql",
            schema_name="pet_store",
            table_name="inquiries",
            domain_id="pet_store",
        )
        pets_meta = _TableMeta(
            table_id=3,
            field_name="pets",
            type_name="Pets",
            source_id="pg-main",
            catalog_name="postgresql",
            schema_name="pet_store",
            table_name="pets",
            domain_id="pet_store",
        )
        ctx = _Ctx(
            tables={"users": users_meta, "inquiries": inq_meta, "pets": pets_meta},
            aggregate_columns={
                1: [("id", "integer"), ("name", "varchar")],
                2: [("id", "integer"), ("user_id", "integer"), ("pet_id", "integer")],
                3: [("id", "integer"), ("name", "varchar")],
            },
        )
        users_node = NodeMapping(
            label="Users",
            type_name="Users",
            domain_label=None,
            table_label="Users",
            table_id=1,
            source_id="pg-main",
            id_column="id",
            pk_columns=[],
            catalog_name="postgresql",
            schema_name="pet_store",
            table_name="users",
            properties={"id": "id", "name": "name"},
        )
        inq_node = NodeMapping(
            label="Inquiries",
            type_name="Inquiries",
            domain_label=None,
            table_label="Inquiries",
            table_id=2,
            source_id="pg-main",
            id_column="id",
            pk_columns=[],
            catalog_name="postgresql",
            schema_name="pet_store",
            table_name="inquiries",
            properties={"id": "id", "userId": "user_id", "petId": "pet_id"},
        )
        pets_node = NodeMapping(
            label="Pets",
            type_name="Pets",
            domain_label=None,
            table_label="Pets",
            table_id=3,
            source_id="pg-main",
            id_column="id",
            pk_columns=[],
            catalog_name="postgresql",
            schema_name="pet_store",
            table_name="pets",
            properties={"id": "id", "name": "name"},
        )
        lm = CypherLabelMap(
            nodes={"Users": users_node, "Inquiries": inq_node, "Pets": pets_node},
            relationships={
                "HAS_INQUIRIES::Users→Inquiries": RelationshipMapping(
                    rel_type="HAS_INQUIRIES",
                    source_label="Users",
                    target_label="Inquiries",
                    join_source_column="id",
                    join_target_column="user_id",
                    field_name="inquiries",
                    many=True,
                ),
                "HAS_PET::Inquiries→Pets": RelationshipMapping(
                    rel_type="HAS_PET",
                    source_label="Inquiries",
                    target_label="Pets",
                    join_source_column="pet_id",
                    join_target_column="id",
                    field_name="pet",
                    many=False,
                ),
            },
        )
        return ctx, lm

    def test_correlated_count_becomes_count_subquery(self):
        ctx, lm = self._make_ctx_and_label_map()
        sql = (
            'SELECT users.id AS user_id, (SELECT COUNT(*) FROM "pet_store"."inquiries" AS inquiries '
            "WHERE inquiries.user_id = users.id) AS inquiry_count "
            'FROM "pet_store"."users" AS users LIMIT 100'
        )
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None, "correlated COUNT(*) must translate, not fall through to None"
        assert "SELECT" not in result, f"SQL text leaked into Cypher: {result}"
        assert "COUNT { MATCH (a:Users)-[:HAS_INQUIRIES]->" in result, result
        assert "AS inquiry_count" in result

    def test_correlated_count_parses_as_cypher(self):
        from provisa.cypher.expr_parser import parse_expression
        from provisa.cypher.parser import parse_cypher

        ctx, lm = self._make_ctx_and_label_map()
        sql = (
            'SELECT users.id AS user_id, (SELECT COUNT(*) FROM "pet_store"."inquiries" AS inquiries '
            "WHERE inquiries.user_id = users.id) AS inquiry_count "
            'FROM "pet_store"."users" AS users LIMIT 100'
        )
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        parse_cypher(result)
        count_item = next(
            item
            for item in result.split("RETURN ")[1].split("\n")[0].split(", ")
            if "COUNT" in item
        )
        parse_expression(count_item.split(" AS ")[0])

    def test_jsonb_build_object_subquery_translates(self):
        """The jsonb spelling must reach the json-subquery pass, not the raw-SQL RETURN path."""
        ctx, lm = self._make_ctx_and_label_map()
        sql = (
            "SELECT users.id AS user_id, (SELECT JSON_AGG(JSONB_BUILD_OBJECT("
            '\'pet_id\', inquiries.pet_id)) FROM "pet_store"."inquiries" AS inquiries '
            "WHERE inquiries.user_id = users.id) AS pet_details "
            'FROM "pet_store"."users" AS users LIMIT 100'
        )
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None, "jsonb_build_object subquery must translate"
        assert "JSONB_BUILD_OBJECT" not in result.upper(), result
        assert "RETURN {pet_id: b.pet_id} } AS pet_details" in result, result

    def test_untranslatable_subquery_returns_none(self):
        """A subquery no pass claims must yield None — never SQL text pasted into RETURN."""
        ctx, lm = self._make_ctx_and_label_map()
        sql = (
            'SELECT users.id AS user_id, (SELECT MAX(inquiries.id) FROM "pet_store"."inquiries" AS '
            "inquiries WHERE inquiries.user_id = users.id) AS last_inquiry "
            'FROM "pet_store"."users" AS users LIMIT 100'
        )
        assert semantic_sql_to_cypher(sql, lm, ctx) is None

    def test_json_subquery_join_gets_its_own_traversal(self):
        """A table JOINed inside the json subquery must become a hop, not a bare SQL alias."""
        from provisa.cypher.parser import parse_cypher

        ctx, lm = self._make_ctx_and_label_map()
        sql = (
            "SELECT users.id AS user_id, (SELECT JSON_AGG(JSONB_BUILD_OBJECT("
            "'pet_id', pets.id, 'pet_name', pets.name)) FROM \"pet_store\".\"inquiries\" AS "
            'inquiries JOIN "pet_store"."pets" AS pets ON inquiries.pet_id = pets.id '
            "WHERE inquiries.user_id = users.id) AS pet_details "
            'FROM "pet_store"."users" AS users LIMIT 100'
        )
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        assert "[:HAS_PET]->" in result, result
        assert "pets." not in result, f"raw SQL alias leaked: {result}"
        parse_cypher(result)


class TestRelationshipDirectionAndAmbiguity:
    """The ordered (source, target) label pair picks the relationship, not the target label alone.

    Two relationships landing on Pets used to collapse into one target-keyed entry, so a
    playgroup-membership join came out as ``(:Playgroups)-[:SHARES_ENCLOSURE]->(:Pets)`` — a real
    type, the wrong edge, in the wrong direction.
    """

    def _make_ctx_and_label_map(self):
        pets_meta = _TableMeta(
            table_id=1,
            field_name="pets",
            type_name="Pets",
            source_id="pg-main",
            catalog_name="postgresql",
            schema_name="public",
            table_name="pets",
            domain_id="public",
        )
        pg_meta = _TableMeta(
            table_id=2,
            field_name="playgroups",
            type_name="Playgroups",
            source_id="pg-main",
            catalog_name="postgresql",
            schema_name="public",
            table_name="playgroups",
            domain_id="public",
        )
        enc_meta = _TableMeta(
            table_id=3,
            field_name="enclosures",
            type_name="Enclosures",
            source_id="pg-main",
            catalog_name="postgresql",
            schema_name="public",
            table_name="enclosures",
            domain_id="public",
        )
        ctx = _Ctx(
            tables={"pets": pets_meta, "playgroups": pg_meta, "enclosures": enc_meta},
            aggregate_columns={
                1: [("id", "integer"), ("name", "varchar"), ("breed", "varchar")],
                2: [("id", "integer"), ("name", "varchar")],
                3: [("id", "integer"), ("name", "varchar")],
            },
        )
        pets_node = NodeMapping(
            label="Pets",
            type_name="Pets",
            domain_label=None,
            table_label="Pets",
            table_id=1,
            source_id="pg-main",
            id_column="id",
            pk_columns=[],
            catalog_name="postgresql",
            schema_name="public",
            table_name="pets",
            properties={"id": "id", "name": "name", "breed": "breed"},
        )
        pg_node = NodeMapping(
            label="Playgroups",
            type_name="Playgroups",
            domain_label=None,
            table_label="Playgroups",
            table_id=2,
            source_id="pg-main",
            id_column="id",
            pk_columns=[],
            catalog_name="postgresql",
            schema_name="public",
            table_name="playgroups",
            properties={"id": "id", "name": "name"},
        )
        enc_node = NodeMapping(
            label="Enclosures",
            type_name="Enclosures",
            domain_label=None,
            table_label="Enclosures",
            table_id=3,
            source_id="pg-main",
            id_column="id",
            pk_columns=[],
            catalog_name="postgresql",
            schema_name="public",
            table_name="enclosures",
            properties={"id": "id", "name": "name"},
        )
        members_rel = RelationshipMapping(
            rel_type="PLAYGROUP_MEMBERS",
            source_label="Pets",
            target_label="Playgroups",
            join_source_column="playgroup_id",
            join_target_column="id",
            field_name="playgroup",
            many=False,
        )
        # A second edge landing on Pets — the one that used to win the target-keyed lookup.
        enclosure_rel = RelationshipMapping(
            rel_type="SHARES_ENCLOSURE",
            source_label="Enclosures",
            target_label="Pets",
            join_source_column="id",
            join_target_column="enclosure_id",
            field_name="pets",
            many=True,
        )
        lm = CypherLabelMap(
            nodes={"Pets": pets_node, "Playgroups": pg_node, "Enclosures": enc_node},
            relationships={
                "PLAYGROUP_MEMBERS::Pets→Playgroups": members_rel,
                "SHARES_ENCLOSURE::Enclosures→Pets": enclosure_rel,
            },
        )
        return ctx, lm

    def test_reverse_pair_flips_the_arrow(self):
        """Joining Playgroups→Pets must emit <-[:PLAYGROUP_MEMBERS]-, never SHARES_ENCLOSURE."""
        ctx, lm = self._make_ctx_and_label_map()
        sql = (
            'SELECT "playgroups"."name", "pets"."breed" '
            'FROM "public"."playgroups" '
            'JOIN "public"."pets" ON "pets"."playgroup_id" = "playgroups"."id"'
        )
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        assert "<-[:PLAYGROUP_MEMBERS]-" in result, result
        assert "SHARES_ENCLOSURE" not in result, result

    def test_forward_pair_keeps_the_arrow(self):
        """The same pair in declared order stays a forward arrow."""
        ctx, lm = self._make_ctx_and_label_map()
        sql = (
            'SELECT "pets"."breed", "playgroups"."name" '
            'FROM "public"."pets" '
            'JOIN "public"."playgroups" ON "playgroups"."id" = "pets"."playgroup_id"'
        )
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        assert "-[:PLAYGROUP_MEMBERS]->" in result, result

    def test_unresolved_pair_has_no_cypher_form(self):
        """No relationship declared between Playgroups and Enclosures: no -[]- and no wrong type.
        The statement has no Cypher form, refused by name (REQ-464)."""
        ctx, lm = self._make_ctx_and_label_map()
        sql = (
            'SELECT "playgroups"."name", "enclosures"."name" '
            'FROM "public"."playgroups" '
            'JOIN "public"."enclosures" ON "enclosures"."id" = "playgroups"."id"'
        )
        with pytest.raises(UnresolvedRelationship) as refused:
            semantic_sql_to_cypher(sql, lm, ctx)
        assert (refused.value.src_label, refused.value.tgt_label) == ("Playgroups", "Enclosures")
        assert "Playgroups" in str(refused.value) and "Enclosures" in str(refused.value)

    def test_three_way_join_column_collision_stays_ambiguous(self):
        """Reproduces the reported bug: pets.id = playgroups.id resolving to SHARES_ENCLOSURE.

        The real schema has three Pets→Pets relationships (BONDED_PAIR, LITTERMATE,
        SHARES_ENCLOSURE) that all declare join_source_column="id", join_target_column="id",
        target_label="Pets" — identical to _build_join_to_rel's dedup key. Once the first
        collision (BONDED_PAIR vs LITTERMATE) correctly marked that key ambiguous (None), a
        *third* relationship landing on the same key (SHARES_ENCLOSURE) used to overwrite the
        None marker instead of leaving it ambiguous, so the join-column lookup handed back
        SHARES_ENCLOSURE as if it were the one true edge — a real type, the wrong edge, in the
        wrong direction. The fix must fall through to the ordered (source, target) pair lookup,
        which resolves this join as PLAYGROUP_MEMBERS.
        """
        ctx, lm = self._make_ctx_and_label_map()
        bonded_rel = RelationshipMapping(
            rel_type="BONDED_PAIR",
            source_label="Pets",
            target_label="Pets",
            join_source_column="id",
            join_target_column="id",
            field_name="bonded_pair",
            many=True,
        )
        littermate_rel = RelationshipMapping(
            rel_type="LITTERMATE",
            source_label="Pets",
            target_label="Pets",
            join_source_column="id",
            join_target_column="id",
            field_name="littermate",
            many=True,
        )
        shares_enclosure_rel = RelationshipMapping(
            rel_type="SHARES_ENCLOSURE",
            source_label="Pets",
            target_label="Pets",
            join_source_column="id",
            join_target_column="id",
            field_name="shares_enclosure",
            many=True,
        )
        members_rel = RelationshipMapping(
            rel_type="PLAYGROUP_MEMBERS",
            source_label="Pets",
            target_label="Playgroups",
            join_source_column="id",
            join_target_column="id",
            field_name="playgroup",
            many=False,
        )
        lm = CypherLabelMap(
            nodes=lm.nodes,
            relationships={
                "BONDED_PAIR::Pets→Pets": bonded_rel,
                "LITTERMATE::Pets→Pets": littermate_rel,
                "SHARES_ENCLOSURE::Pets→Pets": shares_enclosure_rel,
                "PLAYGROUP_MEMBERS::Pets→Playgroups": members_rel,
            },
        )
        sql = (
            "SELECT playgroups.name AS playgroup_name, pets.breed_name, "
            "COUNT(pets.id) AS pet_count "
            'FROM "pet_store"."playgroups" AS playgroups '
            'JOIN "pet_store"."pets" AS pets ON pets.id = playgroups.id '
            "LIMIT 100"
        )
        result = semantic_sql_to_cypher(sql, lm, ctx)
        assert result is not None
        assert "SHARES_ENCLOSURE" not in result, result
        assert "BONDED_PAIR" not in result, result
        assert "LITTERMATE" not in result, result
        assert "<-[:PLAYGROUP_MEMBERS]-" in result, result
