# Copyright (c) 2026 Kenneth Stott
# Canary: 922b19ba-a234-47bc-9f22-8475a0983746
# (run scripts/canary_stamp.py on this file after creating it)

"""Unit tests for Stage 2 SQL governance transformer."""

import pytest

from provisa.compiler.stage2 import GovernanceContext, build_governance_context
from tests.sql_text import apply_governance
from provisa.security.masking import MaskingRule, MaskType
from provisa.compiler.sql_types import CompilationContext
from tests.governed_pg import governed_database
from tests.helpers import unscoped_role


def _gov(**kwargs) -> GovernanceContext:
    defaults = dict(
        rls_rules={},
        masking_rules={},
        visible_columns={},
        table_map={},
        all_columns={},
        limit_ceiling=None,
        sample_size=None,
    )
    defaults.update(kwargs)
    return GovernanceContext(**defaults)


_ORDERS = [
    ("id", "integer"),
    ("region", "varchar"),
    ("status", "varchar"),
    ("active", "boolean"),
    ("cid", "integer"),
]
_ORDER_ROWS = [
    {"id": 1, "region": "us", "status": "active", "active": True, "cid": 1},
    {"id": 2, "region": "eu", "status": "active", "active": True, "cid": 2},
    {"id": 3, "region": "us", "status": "closed", "active": False, "cid": 2},
]
_CUSTOMER_ROWS = [{"id": 1, "active": True}, {"id": 2, "active": False}]


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_stage2")


class TestRLSInjection:
    def test_rls_where_injected(self, pg):
        gov = _gov(
            rls_rules={1: "region = 'us'"}, table_map={"orders": 1}, all_columns={1: _ORDERS}
        )
        result = apply_governance("SELECT id FROM orders ORDER BY id", gov)
        assert pg.answer(result, {"orders": _ORDER_ROWS}) == [(1,), (3,)]

    def test_rls_ands_with_existing_where(self, pg):
        gov = _gov(
            rls_rules={1: "region = 'us'"}, table_map={"orders": 1}, all_columns={1: _ORDERS}
        )
        result = apply_governance("SELECT id FROM orders WHERE status = 'active'", gov)
        assert pg.answer(result, {"orders": _ORDER_ROWS}) == [(1,)]

    def test_rls_injected_on_subquery(self, pg):
        gov = _gov(
            rls_rules={1: "active = true"}, table_map={"orders": 1}, all_columns={1: _ORDERS}
        )
        result = apply_governance("SELECT * FROM (SELECT id FROM orders) AS sub ORDER BY id", gov)
        assert pg.answer(result, {"orders": _ORDER_ROWS}) == [(1,), (2,)]

    def test_rls_injected_for_joined_table(self, pg):
        gov = _gov(
            rls_rules={1: "region = 'us'", 2: "active = true"},
            table_map={"orders": 1, "customers": 2},
            all_columns={1: _ORDERS, 2: [("id", "integer"), ("active", "boolean")]},
        )
        sql = "SELECT o.id FROM orders o JOIN customers c ON o.cid = c.id"
        result = apply_governance(sql, gov)
        tables = {"orders": _ORDER_ROWS, "customers": _CUSTOMER_ROWS}
        assert pg.answer(result, tables) == [(1,)]

    def test_no_rls_rule_unchanged(self):
        gov = _gov(rls_rules={99: "x = 1"}, table_map={"orders": 1}, all_columns={1: _ORDERS})
        result = apply_governance("SELECT id FROM orders", gov)
        assert "WHERE" not in result


_USERS = [("id", "integer"), ("email", "varchar")]
_USER_ROWS = [{"id": 1, "email": "ann@x.com"}]


class TestMaskingInjection:
    def test_masked_column_wrapped(self, pg):
        rule = MaskingRule(mask_type=MaskType.regex, pattern=r".+@", replace="***@")
        gov = _gov(
            masking_rules={(1, "email"): (rule, "varchar")},
            table_map={"users": 1},
            all_columns={1: _USERS},
        )
        result = apply_governance("SELECT email FROM users", gov)
        assert pg.answer(result, {"users": _USER_ROWS}) == [("***@x.com",)]

    def test_non_masked_column_unchanged(self, pg):
        rule = MaskingRule(mask_type=MaskType.regex, pattern=r".+@", replace="***@")
        gov = _gov(
            masking_rules={(1, "email"): (rule, "varchar")},
            table_map={"users": 1},
            all_columns={1: _USERS},
        )
        result = apply_governance("SELECT id FROM users", gov)
        assert pg.answer(result, {"users": _USER_ROWS}) == [(1,)]

    def test_constant_mask_applied(self, pg):
        rule = MaskingRule(mask_type=MaskType.constant, value=None)
        gov = _gov(
            masking_rules={(1, "secret"): (rule, "varchar")},
            table_map={"data": 1},
            all_columns={1: [("id", "integer"), ("secret", "varchar")]},
        )
        result = apply_governance("SELECT secret FROM data", gov)
        assert pg.answer(result, {"data": [{"id": 1, "secret": "s3"}]}) == [(None,)]


class TestVisibilityFiltering:
    def test_invisible_column_removed(self, pg):
        gov = _gov(
            visible_columns={1: frozenset({"id"})},
            table_map={"orders": 1},
            all_columns={1: [("id", "integer"), ("secret", "varchar")]},
        )
        # The governed relation has no secret: naming it is refused before anything is sent.
        with pytest.raises(PermissionError, match=r"\[V003\] Column 'secret' is not visible"):
            apply_governance("SELECT id, secret FROM orders", gov)
        assert pg.answer(
            apply_governance("SELECT * FROM orders", gov), {"orders": [{"id": 1, "secret": "s3"}]}
        ) == [(1,)]

    def test_visible_column_kept(self):
        gov = _gov(
            visible_columns={1: frozenset({"id", "amount"})},
            table_map={"orders": 1},
            all_columns={1: [("id", "integer"), ("amount", "numeric")]},
        )
        sql = "SELECT id, amount FROM orders"
        result = apply_governance(sql, gov)
        assert "id" in result
        assert "amount" in result


class TestLimitCeiling:
    def test_limit_injected_when_none(self):
        gov = _gov(limit_ceiling=100)
        sql = "SELECT id FROM orders"
        result = apply_governance(sql, gov)
        assert "LIMIT 100" in result

    def test_limit_capped_when_over_ceiling(self):
        gov = _gov(limit_ceiling=50)
        sql = "SELECT id FROM orders LIMIT 1000"
        result = apply_governance(sql, gov)
        assert "LIMIT 50" in result
        assert "LIMIT 1000" not in result

    def test_limit_not_reduced_when_under_ceiling(self):
        gov = _gov(limit_ceiling=100)
        sql = "SELECT id FROM orders LIMIT 10"
        result = apply_governance(sql, gov)
        assert "LIMIT 10" in result

    def test_sample_size_used_when_no_ceiling(self):
        gov = _gov(sample_size=25)
        sql = "SELECT id FROM orders"
        result = apply_governance(sql, gov)
        assert "LIMIT 25" in result


class TestStarExpansion:
    def test_star_expanded_to_columns(self):
        gov = _gov(
            visible_columns={1: frozenset({"id", "name"})},
            table_map={"users": 1},
            all_columns={1: [("id", "integer"), ("name", "varchar"), ("secret", "varchar")]},
        )
        sql = "SELECT * FROM users"
        result = apply_governance(sql, gov)
        assert "id" in result
        assert "name" in result
        assert "secret" not in result

    def test_star_with_masking(self):
        rule = MaskingRule(mask_type=MaskType.constant, value=None)
        gov = _gov(
            visible_columns={1: None},
            masking_rules={(1, "email"): (rule, "varchar")},
            table_map={"users": 1},
            all_columns={1: [("id", "integer"), ("email", "varchar")]},
        )
        sql = "SELECT * FROM users"
        result = apply_governance(sql, gov)
        assert "NULL" in result

    def test_an_api_parameter_is_not_expanded_from_star(self):  # REQ-301
        """A native filter column (``_nf_status``) is an input the payload never carries: no
        relation an API table is read from (hot CTE, engine-cache table) holds it, and ``SELECT *``
        naming it answered "Table pet_by_status does not have a column named _nf_status"."""
        ctx = CompilationContext()
        columns = [
            {"column_name": "id", "visible_to": []},
            {"column_name": "status", "visible_to": []},
            {"column_name": "_nf_status", "visible_to": [], "native_filter_type": "query_param"},
        ]
        gov = build_governance_context(
            "analyst",
            None,
            {},
            ctx,
            [{"id": 1, "source_id": "pet-store", "domain_id": "d", "columns": columns}],
            role={"id": "analyst", "domain_access": ["*"]},
        )
        assert [name for name, _ in gov.all_columns[1]] == ["id", "status"]


class TestUnionGovernance:
    def test_union_branches_governed_independently(self, pg):
        gov = _gov(
            rls_rules={1: "region = 'us'"}, table_map={"orders": 1}, all_columns={1: _ORDERS}
        )
        sql = "SELECT id FROM orders UNION ALL SELECT id FROM orders ORDER BY id"
        result = apply_governance(sql, gov)
        # Both branches read the governed relation, its row rule applied.
        assert pg.answer(result, {"orders": _ORDER_ROWS}) == [(1,), (1,), (3,), (3,)]


class TestCeilingWiring:
    """REQ-005 / REQ-263(4): per-role and per-table row ceilings populated from config."""

    def test_role_max_rows_populates_limit_ceiling(self):
        ctx = CompilationContext()
        gov = build_governance_context(
            "analyst", None, {}, ctx, [], role={"max_rows": 500, "domain_access": ["*"]}
        )
        assert gov.limit_ceiling == 500

    def test_role_without_full_results_gets_default_row_limit(self, monkeypatch):
        monkeypatch.setenv("PROVISA_DEFAULT_ROW_LIMIT", "10000")
        ctx = CompilationContext()
        gov = build_governance_context(
            "analyst", None, {}, ctx, [], role={"capabilities": [], "domain_access": ["*"]}
        )
        assert gov.limit_ceiling == 10000

    def test_full_results_role_is_uncapped(self):
        ctx = CompilationContext()
        gov = build_governance_context(
            "admin",
            None,
            {},
            ctx,
            [],
            role={"capabilities": ["full_results"], "domain_access": ["*"]},
        )
        assert gov.limit_ceiling is None

    def test_missing_role_arg_gets_default_row_limit(self, monkeypatch):
        monkeypatch.setenv("PROVISA_DEFAULT_ROW_LIMIT", "10000")
        ctx = CompilationContext()
        gov = build_governance_context("analyst", None, {}, ctx, [], role=unscoped_role("analyst"))
        assert gov.limit_ceiling == 10000

    def test_table_max_rows_populates_table_ceilings(self):
        ctx = CompilationContext()
        tables = [{"id": 1, "columns": [], "max_rows": 10}]
        gov = build_governance_context(
            "analyst", None, {}, ctx, tables, role=unscoped_role("analyst")
        )
        assert gov.table_ceilings == {1: 10}


class TestPerTableCeiling:
    """REQ-005: LIMIT injected from the most restrictive ceiling on a referenced table."""

    def test_per_table_ceiling_applied_for_referenced_table(self):
        gov = _gov(table_map={"orders": 1}, all_columns={1: _ORDERS}, table_ceilings={1: 10})
        result = apply_governance("SELECT id FROM orders", gov)
        assert "LIMIT 10" in result

    def test_per_table_ceiling_ignored_when_table_not_referenced(self):
        gov = _gov(
            table_map={"orders": 1, "users": 2}, all_columns={1: _ORDERS}, table_ceilings={2: 5}
        )
        result = apply_governance("SELECT id FROM orders", gov)
        assert "LIMIT" not in result

    def test_min_of_role_and_table_ceiling_wins(self):
        gov = _gov(
            table_map={"orders": 1},
            all_columns={1: _ORDERS},
            table_ceilings={1: 10},
            limit_ceiling=100,
        )
        result = apply_governance("SELECT id FROM orders", gov)
        assert "LIMIT 10" in result

    def test_role_ceiling_used_when_more_restrictive(self):
        gov = _gov(
            table_map={"orders": 1},
            all_columns={1: _ORDERS},
            table_ceilings={1: 100},
            limit_ceiling=20,
        )
        result = apply_governance("SELECT id FROM orders", gov)
        assert "LIMIT 20" in result
