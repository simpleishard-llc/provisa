# Copyright (c) 2026 Kenneth Stott
# Canary: 11f8c32b-4658-4756-b6a8-7d1b845fa3ef
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Column-level masking through the pipeline (REQ-087 through REQ-091).

Tests the full masking pipeline: config → compile → govern (compiler/stage2) → execute.
A regex mask is written in the governed SQL as the universal provisa_regex_replace (REQ-2142) and
lowered to each engine's own form at transpile; the regex cases lower it and run it on DuckDB, so
the value a reader gets is what is asserted.
"""

from __future__ import annotations

from provisa.compiler.mask_inject import MaskingRules
from provisa.compiler.sql_gen import (
    ColumnRef,
    CompilationContext,
    CompiledQuery,
    JoinMeta,
    TableMeta,
)
from provisa.security.masking import (
    UNIVERSAL_REGEX_REPLACE,
    MaskType,
    MaskingRule,
    MaskingValidationError,
    validate_masking_rule,
)
from provisa.transpiler.transpile import transpile

import duckdb
import pytest

from tests.helpers import governed_for_role
from tests.governed_pg import assert_same_answer, governed_database


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_masking_pipeline")


# --- Fixtures ---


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


def _ctx_with_customers_and_orders():
    orders_meta = _meta(table_id=1, field_name="orders", table_name="orders")
    customers_meta = _meta(table_id=2, field_name="customers", table_name="customers")
    ctx = CompilationContext()
    ctx.tables = {"orders": orders_meta, "customers": customers_meta}
    ctx.joins = {
        ("Orders", "customers"): JoinMeta(
            source_column="customer_id",
            target_column="id",
            source_column_type="integer",
            target_column_type="integer",
            target=customers_meta,
            cardinality="many-to-one",
        ),
    }
    return ctx


def _regex_masks(governed: str) -> int:
    """How many regex masks ``governed`` applies: each is the universal call (REQ-2142)."""
    return governed.lower().count(f"{UNIVERSAL_REGEX_REPLACE}(")


def _lowered_for_postgres(governed: str) -> str:
    """``governed`` as PostgreSQL runs it: every universal call lowered to REGEXP_REPLACE."""
    sql = transpile(governed, "postgres", generated=False)
    assert UNIVERSAL_REGEX_REPLACE not in sql.lower()
    assert sql.upper().count("REGEXP_REPLACE(") == _regex_masks(governed)
    return sql


def _read_on_duckdb(governed: str, *ddl: str) -> list[tuple]:
    """The rows a reader of ``governed`` gets: lowered to DuckDB's SQL and run over the tables
    ``ddl`` creates and fills in the ``public`` schema."""
    conn = duckdb.connect()
    conn.execute("CREATE SCHEMA public")
    for statement in ddl:
        conn.execute(statement)
    return conn.execute(transpile(governed, "duckdb", generated=False)).fetchall()


_CUSTOMERS = (
    "CREATE TABLE public.customers (id INTEGER, email VARCHAR, name VARCHAR, region VARCHAR)",
    "INSERT INTO public.customers VALUES (7, 'alice@example.com', 'Ada Lovelace', 'east')",
)


# --- Full Pipeline Tests ---


class TestAdminSeesRawData:
    """Admin role with no masking rules sees raw values (REQ-087)."""

    def test_admin_email_unmasked(self, pg):
        compiled = CompiledQuery(
            sql='SELECT "email", "name" FROM "public"."customers"',
            params=[],
            root_field="customers",
            columns=[
                ColumnRef(alias=None, column="email", field_name="email", nested_in=None),
                ColumnRef(alias=None, column="name", field_name="name", nested_in=None),
            ],
            sources={"pg"},
        )
        ctx = CompilationContext()
        ctx.tables = {
            "customers": _meta(table_id=2, field_name="customers", table_name="customers")
        }
        ctx.joins = {}

        # Analyst has masking, admin does not
        rules: MaskingRules = {
            (2, "analyst"): {
                "email": (
                    MaskingRule(
                        mask_type=MaskType.regex, pattern="^(.{2}).*(@.*)$", replace="$1***$2"
                    ),
                    "varchar",
                ),
            }
        }
        result = governed_for_role(compiled.sql, ctx, "admin", masking_rules=rules)
        # Admin SQL unchanged — raw columns
        assert_same_answer(pg, result, compiled.sql)
        assert _regex_masks(result) == 0


class TestAnalystRegexMasking:
    """Analyst sees regex-masked email: al***@example.com (REQ-088)."""

    def test_analyst_email_regex_masked(self):
        compiled = CompiledQuery(
            sql='SELECT "email", "region" FROM "public"."customers"',
            params=[],
            root_field="customers",
            columns=[
                ColumnRef(alias=None, column="email", field_name="email", nested_in=None),
                ColumnRef(alias=None, column="region", field_name="region", nested_in=None),
            ],
            sources={"pg"},
        )
        ctx = CompilationContext()
        ctx.tables = {
            "customers": _meta(table_id=2, field_name="customers", table_name="customers")
        }
        ctx.joins = {}

        rules: MaskingRules = {
            (2, "analyst"): {
                "email": (
                    MaskingRule(
                        mask_type=MaskType.regex, pattern="^(.{2}).*(@.*)$", replace="$1***$2"
                    ),
                    "varchar",
                ),
            }
        }
        result = governed_for_role(compiled.sql, ctx, "analyst", masking_rules=rules)
        assert _regex_masks(result) == 1
        assert 'AS "email"' in result
        # region not masked
        assert '"region"' in result
        _lowered_for_postgres(result)
        assert _read_on_duckdb(result, *_CUSTOMERS) == [("al***@example.com", "east")]

    def test_analyst_name_initials_masked(self):
        compiled = CompiledQuery(
            sql='SELECT "name" FROM "public"."customers"',
            params=[],
            root_field="customers",
            columns=[
                ColumnRef(alias=None, column="name", field_name="name", nested_in=None),
            ],
            sources={"pg"},
        )
        ctx = CompilationContext()
        ctx.tables = {
            "customers": _meta(table_id=2, field_name="customers", table_name="customers")
        }
        ctx.joins = {}

        rules: MaskingRules = {
            (2, "analyst"): {
                "name": (
                    MaskingRule(
                        mask_type=MaskType.regex, pattern="^(.).* (.).*$", replace="$1. $2."
                    ),
                    "varchar",
                ),
            }
        }
        result = governed_for_role(compiled.sql, ctx, "analyst", masking_rules=rules)
        assert _regex_masks(result) == 1
        assert 'AS "name"' in result
        _lowered_for_postgres(result)
        assert _read_on_duckdb(result, *_CUSTOMERS) == [("A. L.",)]


class TestMaskedViewerConstantMasking:
    """masked_viewer sees constant-masked values (REQ-089)."""

    def test_email_constant_masked(self):
        compiled = CompiledQuery(
            sql='SELECT "email" FROM "public"."customers"',
            params=[],
            root_field="customers",
            columns=[
                ColumnRef(alias=None, column="email", field_name="email", nested_in=None),
            ],
            sources={"pg"},
        )
        ctx = CompilationContext()
        ctx.tables = {
            "customers": _meta(table_id=2, field_name="customers", table_name="customers")
        }
        ctx.joins = {}

        rules: MaskingRules = {
            (2, "masked_viewer"): {
                "email": (
                    MaskingRule(mask_type=MaskType.constant, value="***@***.***"),
                    "varchar",
                ),
            }
        }
        result = governed_for_role(compiled.sql, ctx, "masked_viewer", masking_rules=rules)
        assert "'***@***.***' AS \"email\"" in result


class TestNumericConstantMasking:
    """Numeric column masked with a constant reads as NULL, keeping its type (REQ-089, REQ-2131)."""

    def test_amount_masked_to_null(self):
        compiled = CompiledQuery(
            sql='SELECT "t0"."amount" FROM "public"."orders" "t0"',
            params=[],
            root_field="orders",
            columns=[
                ColumnRef(alias="t0", column="amount", field_name="amount", nested_in=None),
            ],
            sources={"pg"},
        )
        ctx = CompilationContext()
        ctx.tables = {"orders": _meta()}
        ctx.joins = {}

        rules: MaskingRules = {
            (1, "masked_viewer"): {
                "amount": (
                    MaskingRule(mask_type=MaskType.constant, value=0),
                    "integer",
                ),
            }
        }
        result = governed_for_role(compiled.sql, ctx, "masked_viewer", masking_rules=rules)
        assert 'CAST(NULL AS INT) AS "amount"' in result


class TestDateTruncateMasking:
    """Date column truncated to month precision (REQ-090)."""

    def test_created_at_truncated(self):
        compiled = CompiledQuery(
            sql='SELECT "t0"."created_at" FROM "public"."orders" "t0"',
            params=[],
            root_field="orders",
            columns=[
                ColumnRef(alias="t0", column="created_at", field_name="created_at", nested_in=None),
            ],
            sources={"pg"},
        )
        ctx = CompilationContext()
        ctx.tables = {"orders": _meta()}
        ctx.joins = {}

        rules: MaskingRules = {
            (1, "analyst"): {
                "created_at": (
                    MaskingRule(mask_type=MaskType.truncate, precision="month"),
                    "timestamp",
                ),
            }
        }
        result = governed_for_role(compiled.sql, ctx, "analyst", masking_rules=rules)
        # sqlglot re-serializes the DATE_TRUNC field literal in uppercase (postgres accepts
        # either case) when it regenerates SQL through the governed pipeline.
        assert "DATE_TRUNC('MONTH'" in result
        assert 'AS "created_at"' in result


class TestJoinedTableMasking:
    """Masking applies correctly across JOINed tables."""

    def test_joined_customer_email_masked(self, pg):
        ctx = _ctx_with_customers_and_orders()
        compiled = CompiledQuery(
            sql='SELECT "t0"."id", "t1"."email" FROM "public"."orders" "t0" LEFT JOIN "public"."customers" "t1" ON "t0"."customer_id" = "t1"."id"',
            params=[],
            root_field="orders",
            columns=[
                ColumnRef(alias="t0", column="id", field_name="id", nested_in=None),
                ColumnRef(alias="t1", column="email", field_name="email", nested_in="customers"),
            ],
            sources={"pg"},
        )
        rules: MaskingRules = {
            (2, "analyst"): {
                "email": (
                    MaskingRule(
                        mask_type=MaskType.regex, pattern="^(.{2}).*(@.*)$", replace="$1***$2"
                    ),
                    "varchar",
                ),
            }
        }
        result = governed_for_role(compiled.sql, ctx, "analyst", masking_rules=rules)
        assert _regex_masks(result) == 1
        assert 'AS "email"' in result
        # Root table columns unchanged
        assert '"t0"."id"' in result
        _lowered_for_postgres(result)
        orders = (
            "CREATE TABLE public.orders (id INTEGER, customer_id INTEGER)",
            "INSERT INTO public.orders VALUES (1, 7)",
        )
        assert _read_on_duckdb(result, *_CUSTOMERS, *orders) == [(1, "al***@example.com")]


class TestDifferentMasksPerRole:
    """Same column, different mask for different roles (REQ-087)."""

    def test_analyst_gets_regex_viewer_gets_constant(self):
        compiled = CompiledQuery(
            sql='SELECT "email" FROM "public"."customers"',
            params=[],
            root_field="customers",
            columns=[
                ColumnRef(alias=None, column="email", field_name="email", nested_in=None),
            ],
            sources={"pg"},
        )
        ctx = CompilationContext()
        ctx.tables = {
            "customers": _meta(table_id=2, field_name="customers", table_name="customers")
        }
        ctx.joins = {}

        rules: MaskingRules = {
            (2, "analyst"): {
                "email": (
                    MaskingRule(
                        mask_type=MaskType.regex, pattern="^(.{2}).*(@.*)$", replace="$1***$2"
                    ),
                    "varchar",
                ),
            },
            (2, "masked_viewer"): {
                "email": (
                    MaskingRule(mask_type=MaskType.constant, value="***@***.***"),
                    "varchar",
                ),
            },
        }

        analyst_result = governed_for_role(compiled.sql, ctx, "analyst", masking_rules=rules)
        assert _regex_masks(analyst_result) == 1
        _lowered_for_postgres(analyst_result)
        assert _read_on_duckdb(analyst_result, *_CUSTOMERS) == [("al***@example.com",)]

        viewer_result = governed_for_role(compiled.sql, ctx, "masked_viewer", masking_rules=rules)
        assert "'***@***.***'" in viewer_result
        assert _regex_masks(viewer_result) == 0
        assert _read_on_duckdb(viewer_result, *_CUSTOMERS) == [("***@***.***",)]


class TestTypeValidationAtConfigTime:
    """Invalid masking configs rejected at config load time (REQ-091)."""

    def test_regex_on_integer_rejected(self):
        rule = MaskingRule(mask_type=MaskType.regex, pattern=".*", replace="X")
        with pytest.raises(MaskingValidationError):
            validate_masking_rule(rule, "amount", "integer")

    def test_truncate_on_varchar_rejected(self):
        rule = MaskingRule(mask_type=MaskType.truncate, precision="month")
        with pytest.raises(MaskingValidationError):
            validate_masking_rule(rule, "name", "varchar")

    def test_null_is_accepted_whatever_the_column_declares(self):
        """REQ-091 (amended 2026-12-31): a NOT NULL column takes a NULL mask as any other does."""
        rule = MaskingRule(mask_type=MaskType.constant, value=None)
        validate_masking_rule(rule, "id", "integer")
