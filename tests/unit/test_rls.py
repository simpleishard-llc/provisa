# Copyright (c) 2026 Kenneth Stott
# Canary: 3d56c839-336d-436b-a37f-a937d682a902
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Unit tests for RLS WHERE clause injection."""

import pytest

from provisa.compiler.rls import (
    RLSContext,
    build_rls_context,
    _qualify_filter,
)
from provisa.compiler.sql_gen import CompilationContext, TableMeta
from provisa.security.row_filters import resolve_table_rules
from tests.helpers import governed_for_role
from tests.rules import rules_of
from tests.governed_pg import assert_same_answer, governed_database


def _inject_where(sql: str, clause: str) -> str:
    """The statement with ``clause`` ANDed into its WHERE, as text (REQ-913: the stage itself
    takes and returns the tree)."""
    import sqlglot

    from provisa.compiler import rls

    return rls._inject_where(sqlglot.parse_one(sql, read="postgres"), clause).sql(
        dialect="postgres"
    )


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_rls")


def _meta(table_id=1, field_name="orders", table_name="orders", source_id="pg"):
    return TableMeta(
        table_id=table_id,
        field_name=field_name,
        type_name=field_name.capitalize(),
        source_id=source_id,
        catalog_name=source_id,
        schema_name="public",
        table_name=table_name,
    )


def _ctx(tables=None, joins=None):
    ctx = CompilationContext()
    ctx.tables = tables or {"orders": _meta()}
    ctx.joins = joins or {}
    return ctx


def _resolved(rules: list[dict], meta: TableMeta, role: str = "a") -> RLSContext:
    """The role's row filters as the server builds them: each table's own rule, else its
    domain's, folded into one table-level rule (security/row_filters.resolve_table_rules)."""
    tables = [{"id": meta.table_id, "domain_id": meta.domain_id}]
    return build_rls_context(resolve_table_rules(rules, tables, {role: [role]}, [], {}), role)


class TestBuildRLSContext:
    def test_filters_by_role(self):
        rules = [
            {
                "description": "Test rule.",
                "table_id": 1,
                "role_id": "analyst",
                "filter_expr": "\"region\" = 'us'",
            },
            {"description": "Test rule.", "table_id": 1, "role_id": "admin", "filter_expr": "1=1"},
            {
                "description": "Test rule.",
                "table_id": 2,
                "role_id": "analyst",
                "filter_expr": "active = true",
            },
        ]
        rls = build_rls_context(rules, "analyst")
        assert rls.rules == rules_of({1: "\"region\" = 'us'", 2: "active = true"})

    def test_empty_for_no_rules(self):
        rls = build_rls_context([], "admin")
        assert not rls.has_rules()

    def test_empty_for_unmatched_role(self):
        rules = [
            {"description": "Test rule.", "table_id": 1, "role_id": "other", "filter_expr": "x = 1"}
        ]
        rls = build_rls_context(rules, "admin")
        assert not rls.has_rules()


class TestDomainRLS:
    """REQ-402: domain-scoped RLS rules must survive load and apply per domain."""

    def test_domain_rule_populates_domain_rules(self):
        rules = [
            {
                "description": "Test rule.",
                "table_id": None,
                "domain_id": "sales",
                "role_id": "analyst",
                "filter_expr": "\"region\" = 'us'",
            },
        ]
        rls = build_rls_context(rules, "analyst")
        assert rls.domain_rules == rules_of({"sales": "\"region\" = 'us'"})
        assert rls.rules == {}

    def test_table_and_domain_rules_coexist(self):
        rules = [
            {
                "description": "Test rule.",
                "table_id": 5,
                "domain_id": None,
                "role_id": "analyst",
                "filter_expr": "active",
            },
            {
                "description": "Test rule.",
                "table_id": None,
                "domain_id": "sales",
                "role_id": "analyst",
                "filter_expr": "\"region\" = 'us'",
            },
        ]
        rls = build_rls_context(rules, "analyst")
        assert rls.rules == rules_of({5: "active"})
        assert rls.domain_rules == rules_of({"sales": "\"region\" = 'us'"})

    def test_domain_rule_injected_for_table_in_domain(self, pg):
        meta = TableMeta(
            table_id=1,
            field_name="orders",
            type_name="Orders",
            source_id="pg",
            catalog_name="pg",
            schema_name="public",
            table_name="orders",
            domain_id="sales",
        )
        ctx = _ctx(tables={"orders": meta})
        rls = _resolved(
            [
                {
                    "description": "Test rule.",
                    "table_id": None,
                    "domain_id": "sales",
                    "role_id": "a",
                    "filter_expr": "\"region\" = 'us'",
                }
            ],
            meta,
        )
        result = governed_for_role('SELECT "id" FROM "public"."orders"', ctx, "a", rls=rls)
        assert_same_answer(
            pg, result, 'SELECT "id" FROM "public"."orders" WHERE ("orders"."region" = \'us\')'
        )

    def test_table_rule_takes_precedence_over_domain_rule(self, pg):
        meta = TableMeta(
            table_id=1,
            field_name="orders",
            type_name="Orders",
            source_id="pg",
            catalog_name="pg",
            schema_name="public",
            table_name="orders",
            domain_id="sales",
        )
        ctx = _ctx(tables={"orders": meta})
        rls = _resolved(
            [
                {
                    "description": "Test rule.",
                    "table_id": 1,
                    "domain_id": None,
                    "role_id": "a",
                    "filter_expr": "\"owner\" = 'me'",
                },
                {
                    "description": "Test rule.",
                    "table_id": None,
                    "domain_id": "sales",
                    "role_id": "a",
                    "filter_expr": "\"region\" = 'us'",
                },
            ],
            meta,
        )
        result = governed_for_role('SELECT "id" FROM "public"."orders"', ctx, "a", rls=rls)
        assert_same_answer(
            pg, result, 'SELECT "id" FROM "public"."orders" WHERE ("orders"."owner" = \'me\')'
        )

    def test_startup_loader_selects_domain_id(self):
        """Regression: the app RLS loader must load domain_id (else domain rules drop).

        The loader funnels through ``rls_repo.list_all`` (REQ-686 decrypts filter_expr at
        that boundary); ``list_all`` does ``SELECT *``, so domain_id is included.
        """
        import inspect

        from sqlalchemy import select

        import provisa.api.app as app_module
        from provisa.core.repositories import rls as rls_repo
        from provisa.core.schema_org import rls_rules

        assert "_rls_repo.list_all(conn)" in inspect.getsource(app_module)
        # list_all selects the whole table (select(rls_rules)) => domain_id included
        assert "select(rls_rules)" in inspect.getsource(rls_repo.list_all)
        assert "domain_id" in str(select(rls_rules))


class TestInjectRLS:
    def test_no_rules_returns_unchanged(self, pg):
        sql = 'SELECT "id" FROM "public"."orders"'
        assert_same_answer(pg, governed_for_role(sql, _ctx(), "a", rls=RLSContext.empty()), sql)

    def test_injects_where_on_simple_query(self, pg):
        result = governed_for_role(
            'SELECT "id" FROM "public"."orders"', _ctx(), "a", rls={1: "\"region\" = 'us'"}
        )
        assert_same_answer(
            pg, result, 'SELECT "id" FROM "public"."orders" WHERE ("orders"."region" = \'us\')'
        )

    def test_ands_with_existing_where(self, pg):
        result = governed_for_role(
            'SELECT "id" FROM "public"."orders" WHERE "status" = $1',
            _ctx(),
            "a",
            rls={1: "\"region\" = 'us'"},
        )
        assert_same_answer(
            pg,
            result,
            (
                'SELECT "id" FROM "public"."orders" WHERE "status" = $1 '
                'AND ("orders"."region" = \'us\')'
            ),
        )

    def test_injects_before_order_by(self, pg):
        result = governed_for_role(
            'SELECT "id" FROM "public"."orders" ORDER BY "id"',
            _ctx(),
            "a",
            rls={1: "\"region\" = 'us'"},
        )
        assert_same_answer(
            pg,
            result,
            ('SELECT "id" FROM "public"."orders" WHERE ("orders"."region" = \'us\') ORDER BY "id"'),
        )

    def test_injects_before_limit(self, pg):
        result = governed_for_role(
            'SELECT "id" FROM "public"."orders" LIMIT 10',
            _ctx(),
            "a",
            rls={1: "\"region\" = 'us'"},
        )
        assert_same_answer(
            pg,
            result,
            ('SELECT "id" FROM "public"."orders" WHERE ("orders"."region" = \'us\') LIMIT 10'),
        )

    def test_no_rule_for_table_unchanged(self, pg):
        sql = 'SELECT "id" FROM "public"."orders"'
        # table_id 99 doesn't match
        assert_same_answer(pg, governed_for_role(sql, _ctx(), "a", rls={99: "x = 1"}), sql)


class TestInjectWhere:
    def test_no_existing_where(self):
        sql = "SELECT 1 FROM t"
        result = _inject_where(sql, "x = 1")
        assert result == "SELECT 1 FROM t WHERE x = 1"

    def test_existing_where(self):
        sql = "SELECT 1 FROM t WHERE y = 2"
        result = _inject_where(sql, "x = 1")
        assert "x = 1" in result
        assert "y = 2" in result
        assert "AND" in result

    def test_before_order_by(self):
        sql = "SELECT 1 FROM t ORDER BY id"
        result = _inject_where(sql, "x = 1")
        assert "WHERE x = 1" in result
        assert result.index("WHERE") < result.index("ORDER BY")

    def test_before_limit(self):
        sql = "SELECT 1 FROM t LIMIT 5"
        result = _inject_where(sql, "x = 1")
        assert "WHERE x = 1" in result
        assert result.index("WHERE") < result.index("LIMIT")


class TestQualifyFilter:
    def test_qualifies_column(self):
        result = _qualify_filter("\"region\" = 'us'", "t0")
        assert '"t0"."region"' in result

    def test_does_not_qualify_string_literal(self):
        result = _qualify_filter("\"region\" = 'us'", "t0")
        # 'us' should not be qualified
        assert "'us'" in result

    def test_does_not_double_qualify(self):
        result = _qualify_filter("\"t0\".region = 'us'", "t0")
        # Should not add another t0 prefix
        assert result.count('"t0"') == 1


class TestSessionTermCast:  # REQ-1686
    def test_session_term_takes_the_columns_type(self):
        from provisa.compiler.rls import _qualify_filter

        sql = _qualify_filter("id = current_setting('provisa.user_id')", "t0", {"id": "integer"})
        # sqlglot renders the function name upper-case; the pipeline's resolver is case-insensitive.
        assert sql.lower() == '"t0"."id" = cast(current_setting(\'provisa.user_id\') as int)'

    def test_reversed_operands_and_in_lists(self):
        from provisa.compiler.rls import _qualify_filter

        sql = _qualify_filter(
            "current_setting('provisa.region') = region AND id IN (current_setting('provisa.a'), 3)",
            "t0",
            {"id": "integer", "region": "varchar"},
        )
        low = sql.lower()
        assert 'cast(current_setting(\'provisa.region\') as varchar) = "t0"."region"' in low
        assert "cast(current_setting('provisa.a') as int)" in low and ", 3)" in low

    def test_untyped_column_leaves_the_term_alone(self):
        from provisa.compiler.rls import _qualify_filter

        sql = _qualify_filter("id = current_setting('provisa.user_id')", "t0", {"other": "integer"})
        assert "CAST" not in sql

    def test_governance_stage_applies_the_cast(self):
        from provisa.compiler.stage2 import GovernanceContext
        from tests.sql_text import apply_governance

        gov = GovernanceContext()
        gov.table_map["albums"] = 7
        gov.all_columns[7] = [("id", "integer"), ("title", "varchar")]
        gov.visible_columns[7] = None
        gov.rls_rules[7] = "id = current_setting('provisa.user_id')"
        out = apply_governance('SELECT "title" FROM "albums"', gov)
        assert "cast(current_setting('provisa.user_id') as int)" in out.lower()
