# Copyright (c) 2026 Kenneth Stott
# Canary: a8bf11c1-080f-4d14-a986-e647b63f0cc4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration tests: role inheritance propagating RLS rules and masking (REQ-040, REQ-087)."""

from __future__ import annotations

import pytest

from provisa.compiler.rls import RLSContext, build_rls_context
from provisa.compiler.sql_gen import CompilationContext, TableMeta
from provisa.compiler.mask_inject import MaskingRules
from provisa.core.models import Role, flatten_roles
from provisa.security.inheritance import materialize_rls
from provisa.security.masking import MaskType, MaskingRule
from provisa.security.row_filters import resolve_table_rules
from tests.governed_pg import assert_same_rows, governed_database
from tests.helpers import governed_for_role


# ---------------------------------------------------------------------------
# These tests do NOT require a database connection.
# ---------------------------------------------------------------------------

ORDERS_TABLE_ID = 1
CUSTOMERS_TABLE_ID = 2


# ---------------------------------------------------------------------------
# Role builder helpers
# ---------------------------------------------------------------------------


def _role(role_id: str, caps: list[str], domains: list[str], parent: str | None = None) -> Role:
    return Role(
        id=role_id,
        description="Test role.",
        capabilities=caps,
        domain_access=domains,
        parents=[parent] if parent else [],
    )


# ---------------------------------------------------------------------------
# RLS helper — build RLSContext for a role from a flat rule list
# ---------------------------------------------------------------------------


def _rls_for_role(
    rules: list[tuple[int, str, str]],  # (table_id, role_id, filter_expr)
    role_id: str,
) -> RLSContext:
    """Build RLSContext for a specific role_id from a flat list of rules."""
    matching = {t_id: expr for t_id, r_id, expr in rules if r_id == role_id}
    return RLSContext(rules=matching)


# ---------------------------------------------------------------------------
# SQL builder helpers
# ---------------------------------------------------------------------------


_ORDERS_SQL = 'SELECT "id", "amount", "region" FROM "public"."orders"'
_ORDERS_T0_SQL = 'SELECT "t0"."id", "t0"."amount" FROM "public"."orders" "t0"'


def _inherited_rls(rules: list[dict], chains: dict[str, list[str]], role_id: str) -> RLSContext:
    """The role's row filters as the server builds them: inherited rules materialized down the
    role chain (security/inheritance.materialize_rls), folded per table (row_filters)."""
    tables = [{"id": ORDERS_TABLE_ID, "domain_id": ""}]
    parents = {role: chain[1:2] for role, chain in chains.items()}  # each chain is one parent deep
    resolved = resolve_table_rules(
        materialize_rls(rules, tables, parents, domain_parents={}), tables, chains, [], {}
    )
    return build_rls_context(resolved, role_id)


#: What each governed read is answered over, on PostgreSQL (tests/governed_pg.py).
_ROWS = {
    "public.orders": [
        {"id": 1, "amount": 50, "region": "us-east"},
        {"id": 2, "amount": 150, "region": "us-east"},
        {"id": 3, "amount": 150, "region": "eu-west"},
    ]
}


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_inherited_roles")


def _orders_ctx() -> CompilationContext:
    ctx = CompilationContext()
    ctx.tables["orders"] = TableMeta(
        table_id=ORDERS_TABLE_ID,
        field_name="orders",
        type_name="Orders",
        source_id="test-pg",
        catalog_name="test_pg",
        schema_name="public",
        table_name="orders",
    )
    return ctx


# ---------------------------------------------------------------------------
# flatten_roles unit tests (no DB)
# ---------------------------------------------------------------------------


class TestFlattenRoles:
    def test_flatten_roles_produces_merged_context(self):
        """flatten_roles() narrows a role to what its parents hold (REQ-2155)."""
        parent = _role("parent", caps=["read", "export"], domains=["sales", "support"])
        child = _role("child", caps=["export", "other"], domains=["support", "hr"], parent="parent")

        result = flatten_roles([parent, child])
        by_id = {r.id: r for r in result}

        assert by_id["child"].capabilities == ["export"]
        assert by_id["child"].domain_access == ["support"]

    def test_child_retains_own_capabilities(self):
        """A capability its parent holds and it was given is held after flattening."""
        parent = _role("base", caps=["read", "aggregate"], domains=["*"])
        child = _role("reporter", caps=["aggregate"], domains=["finance"], parent="base")

        result = flatten_roles([parent, child])
        by_id = {r.id: r for r in result}

        assert by_id["reporter"].capabilities == ["aggregate"]

    def test_parent_unchanged_after_flatten(self):
        """Parent role must not gain child's capabilities after flatten."""
        parent = _role("base", caps=["read"], domains=["*"])
        child = _role("analyst", caps=["aggregate"], domains=["finance"], parent="base")

        result = flatten_roles([parent, child])
        by_id = {r.id: r for r in result}

        assert "aggregate" not in by_id["base"].capabilities

    def test_wildcard_domain_does_not_propagate(self):
        """REQ-2155: a parent reaching every domain holds whatever its child is given; the child
        holds its own list."""
        parent = _role("super", caps=["read"], domains=["*"])
        child = _role("sub", caps=["read"], domains=["finance"], parent="super")

        result = flatten_roles([parent, child])
        by_id = {r.id: r for r in result}

        assert by_id["sub"].domain_access == ["finance"]

    def test_no_parent_role_is_unchanged(self):
        """A role with no parent must remain identical after flattening."""
        solo = _role("solo", caps=["read"], domains=["sales"])
        result = flatten_roles([solo])
        assert result[0].capabilities == ["read"]
        assert result[0].domain_access == ["sales"]
        assert result[0].parents == []


# ---------------------------------------------------------------------------
# RLS inheritance tests (SQL injection level — no DB required)
# ---------------------------------------------------------------------------


class TestInheritedRolesRLS:
    def test_child_inherits_parent_rls(self, pg):
        """A child role with no rule of its own for a table reads under its parent's rule."""
        parent_rule = {
            "description": "Test rule.",
            "role_id": "parent",
            "table_id": ORDERS_TABLE_ID,
            "domain_id": None,
            "filter_expr": "\"region\" = 'us-east'",
        }
        rls = _inherited_rls(
            [parent_rule], {"parent": ["parent"], "child": ["child", "parent"]}, "child"
        )
        result = governed_for_role(_ORDERS_SQL, _orders_ctx(), "child", rls=rls)
        assert assert_same_rows(
            pg, result, f"{_ORDERS_SQL} WHERE \"region\" = 'us-east'", _ROWS
        ) == [(1, 50, "us-east"), (2, 150, "us-east")]

    def test_child_s_own_rule_is_anded_with_its_parent_s(self, pg):
        """REQ-1677: a role reads no row its parent could not."""
        rules = [
            {
                "description": "Test rule.",
                "role_id": "parent",
                "table_id": ORDERS_TABLE_ID,
                "domain_id": None,
                "filter_expr": "\"region\" = 'us-east'",
            },
            {
                "description": "Test rule.",
                "role_id": "child",
                "table_id": ORDERS_TABLE_ID,
                "domain_id": None,
                "filter_expr": '"amount" > 100',
            },
        ]
        rls = _inherited_rls(rules, {"parent": ["parent"], "child": ["child", "parent"]}, "child")
        result = governed_for_role(_ORDERS_SQL, _orders_ctx(), "child", rls=rls)
        expected = f'{_ORDERS_SQL} WHERE "amount" > 100 AND "region" = \'us-east\''
        assert assert_same_rows(pg, result, expected, _ROWS) == [(2, 150, "us-east")]

    def test_grandchild_inherits_two_levels(self):
        """Three-level chain: a role narrowing its parent narrows every role below it."""
        grandparent = _role("gp", caps=["read", "aggregate"], domains=["sales", "support"])
        parent = _role("parent", caps=["aggregate"], domains=["support"], parent="gp")
        child = _role(
            "child", caps=["read", "aggregate"], domains=["sales", "support"], parent="parent"
        )

        result = flatten_roles([grandparent, parent, child])
        by_id = {r.id: r for r in result}

        assert by_id["child"].capabilities == ["aggregate"]
        assert by_id["child"].domain_access == ["support"]

    def test_child_rls_sql_where_injected_correctly(self, pg):
        """The row filter is placed before ORDER BY, on the table's alias."""
        result = governed_for_role(
            f'{_ORDERS_T0_SQL} ORDER BY "t0"."id"',
            _orders_ctx(),
            "child",
            rls={ORDERS_TABLE_ID: "\"region\" = 'us-east'"},
        )
        expected = f'{_ORDERS_T0_SQL} WHERE "t0"."region" = \'us-east\' ORDER BY "t0"."id"'
        # Stored out of key order, so only the statement's own ORDER BY orders the answer.
        unordered = {"public.orders": list(reversed(_ROWS["public.orders"]))}
        assert assert_same_rows(pg, result, expected, unordered, ordered=True) == [
            (1, 50),
            (2, 150),
        ]


# ---------------------------------------------------------------------------
# Masking inheritance tests (SQL injection level — no DB required)
# ---------------------------------------------------------------------------


class TestInheritedRolesMasking:
    def test_child_overrides_parent_mask(self, pg):
        """The mask the child role is given for a column is the one its reads carry. A text
        column, so each constant reads as itself (a non-text one reads as NULL, REQ-2131)."""
        child_rule = MaskingRule(mask_type=MaskType.constant, value="child")
        child_masking: MaskingRules = {
            (ORDERS_TABLE_ID, "child"): {"region": (child_rule, "varchar")},
            (ORDERS_TABLE_ID, "parent"): {
                "region": (MaskingRule(mask_type=MaskType.constant, value="parent"), "varchar")
            },
        }
        sql = 'SELECT "t0"."id", "t0"."region" FROM "public"."orders" "t0"'
        result = governed_for_role(sql, _orders_ctx(), "child", masking_rules=child_masking)
        expected = 'SELECT "t0"."id", \'child\' AS "region" FROM "public"."orders" AS "t0"'
        assert assert_same_rows(pg, result, expected, _ROWS) == [
            (1, "child"),
            (2, "child"),
            (3, "child"),
        ]

    def test_no_masking_rules_for_role_leaves_sql_unchanged(self, pg):
        """A role with no masking rules must not alter the compiled SQL."""
        result = governed_for_role(_ORDERS_T0_SQL, _orders_ctx(), "some-role", masking_rules={})
        assert assert_same_rows(pg, result, _ORDERS_T0_SQL, _ROWS) == [(1, 50), (2, 150), (3, 150)]

    def test_parent_mask_applied_when_child_has_none(self, pg):
        """The parent's mask, held by the child (it is not in the column's ``unmasked_to``),
        is applied to the child's read."""
        parent_rule = MaskingRule(mask_type=MaskType.constant, value=0)
        inherited_masking: MaskingRules = {
            (ORDERS_TABLE_ID, "child"): {"amount": (parent_rule, "integer")},
        }
        result = governed_for_role(
            _ORDERS_T0_SQL, _orders_ctx(), "child", masking_rules=inherited_masking
        )
        expected = 'SELECT "t0"."id", NULL AS "amount" FROM "public"."orders" AS "t0"'
        assert assert_same_rows(pg, result, expected, _ROWS) == [(1, None), (2, None), (3, None)]
