# Copyright (c) 2026 Kenneth Stott
# Canary: 4c9e2b1a-7f3d-4a8e-9c6b-1d5f0e2a8b3c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration tests for GraphQL mutation compilation and execution.

Tests INSERT, UPDATE, DELETE, and UPSERT against the real PostgreSQL instance.
All test data is cleaned up after each test using the tenant_db fixture.
"""

import os

import pytest
import pytest_asyncio
from graphql import parse, validate

from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.mutation_gen import compile_mutation
from provisa.compiler import naming as _naming
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.context import build_context
from provisa.executor.direct import execute_direct
from provisa.executor.pool import SourcePool
from tests import source_login
from tests.helpers import ALL_DATA_CAPABILITIES, registry_write_ops, registry_write_returns_rows

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

# Sentinel region tag used to identify and clean up all test-inserted rows
_TEST_REGION = "integration-test-mutations"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _col(name: str, data_type: str = "varchar(100)", nullable: bool = False) -> ColumnMetadata:
    return ColumnMetadata(column_name=name, data_type=data_type, is_nullable=nullable)


def _build_schema_and_ctx():
    """Build a minimal SchemaInput + CompilationContext for mutation tests."""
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
            "columns": [
                {"column_name": "id", "visible_to": ["admin"]},
                {"column_name": "customer_id", "visible_to": ["admin"]},
                {"column_name": "product_id", "visible_to": ["admin"]},
                {"column_name": "amount", "visible_to": ["admin"]},
                {"column_name": "region", "visible_to": ["admin"]},
                {"column_name": "status", "visible_to": ["admin"]},
            ],
        },
    ]
    column_types = {
        1: [
            _col("id", "integer", nullable=False),
            _col("customer_id", "integer", nullable=True),
            _col("product_id", "integer", nullable=True),
            _col("amount", "decimal(10,2)", nullable=True),
            _col("region", "varchar(50)", nullable=True),
            _col("status", "varchar(20)", nullable=True),
        ],
    }
    role = {
        "description": "Test role.",
        "id": "admin",
        "capabilities": ALL_DATA_CAPABILITIES,
        "domain_access": ["*"],
    }
    domains = [{"id": "sales", "description": "Sales"}]
    si = SchemaInput(
        tables=tables,
        relationships=[],
        column_types=column_types,
        naming_rules=[],
        role=role,
        domains=domains,
        source_types={"sales-pg": "postgresql"},
    )
    schema = generate_schema(si)
    ctx = build_context(si)
    return schema, ctx


# ---------------------------------------------------------------------------
# Session-scoped source pool
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture(scope="session")
async def mut_pool():
    sp = SourcePool()
    await sp.add(
        "sales-pg",
        source_type="postgresql",
        host=os.environ.get("PG_HOST", "localhost"),
        port=int(os.environ.get("PG_PORT", "5432")),
        database=os.environ.get("PG_DATABASE", "provisa"),
        # REQ-2387: the source signs in as the source login, not the control plane's.
        user=source_login.USER,
        password=source_login.password(),
        made_at=0,
    )
    yield sp.now("a test")
    await sp.close_all()


async def _cleanup(tenant_db):
    """Delete all rows inserted by mutation tests using the sentinel region."""
    async with tenant_db.acquire() as conn:
        await conn.execute("DELETE FROM orders WHERE region = $1", _TEST_REGION)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestInsertMutation:
    async def test_insert_mutation(self, mut_pool, tenant_db):
        """Compile + execute insert mutation; verify the row is persisted."""
        schema, ctx = _build_schema_and_ctx()

        # Get a valid customer_id from the DB
        async with tenant_db.acquire() as conn:
            cid = await conn.fetchval("SELECT id FROM customers LIMIT 1")

        # Get a valid product_id from the DB
        async with tenant_db.acquire() as conn:
            pid = await conn.fetchval("SELECT id FROM products LIMIT 1")

        doc = parse(f"""
            mutation {{
                insert_orders(input: {{
                    customer_id: {cid},
                    product_id: {pid},
                    amount: 99.99,
                    region: "{_TEST_REGION}"
                }}) {{ affected_rows }}
            }}
        """)
        assert not validate(schema, doc)
        mutations = compile_mutation(doc, ctx, {"sales-pg": "postgresql"})
        assert len(mutations) == 1
        m = mutations[0]
        assert m.mutation_type == "insert"

        try:
            result = await execute_direct(
                mut_pool, "sales-pg", mut_pool.bound("sales-pg", m.sql, m.params)
            )
            # One row comes back for the row inserted
            assert len(result.rows) == 1

            # Verify row exists in the DB
            async with tenant_db.acquire() as conn:
                count = await conn.fetchval(
                    "SELECT COUNT(*) FROM orders WHERE region = $1", _TEST_REGION
                )
            assert count >= 1
        finally:
            await _cleanup(tenant_db)

    async def test_update_mutation(self, mut_pool, tenant_db):
        """Compile + execute update mutation; verify affected rows are updated."""
        schema, ctx = _build_schema_and_ctx()

        # Insert a row to update
        async with tenant_db.acquire() as conn:
            cid = await conn.fetchval("SELECT id FROM customers LIMIT 1")
            pid = await conn.fetchval("SELECT id FROM products LIMIT 1")
            await conn.execute(
                "INSERT INTO orders (customer_id, product_id, amount, region) VALUES ($1, $2, $3, $4)",
                cid,
                pid,
                50.00,
                _TEST_REGION,
            )

        try:
            doc = parse(f"""
                mutation {{
                    update_orders(
                        set: {{ amount: 111.11 }},
                        where: {{ region: {{ eq: "{_TEST_REGION}" }} }}
                    ) {{ affected_rows }}
                }}
            """)
            assert not validate(schema, doc)
            mutations = compile_mutation(doc, ctx, {"sales-pg": "postgresql"})
            assert len(mutations) == 1
            m = mutations[0]
            assert m.mutation_type == "update"

            result = await execute_direct(
                mut_pool, "sales-pg", mut_pool.bound("sales-pg", m.sql, m.params)
            )
            # One row comes back for each row updated, holding no column of it
            async with tenant_db.acquire() as conn:
                held = await conn.fetch("SELECT amount FROM orders WHERE region = $1", _TEST_REGION)
            assert len(held) >= 1
            assert [tuple(row) for row in result.rows] == [(1,)] * len(held)
            for row in held:
                assert float(row["amount"]) == pytest.approx(111.11, abs=0.01)
        finally:
            await _cleanup(tenant_db)

    async def test_delete_mutation(self, mut_pool, tenant_db):
        """Compile + execute delete mutation; verify rows are removed."""
        schema, ctx = _build_schema_and_ctx()

        # Insert a row to delete
        async with tenant_db.acquire() as conn:
            cid = await conn.fetchval("SELECT id FROM customers LIMIT 1")
            pid = await conn.fetchval("SELECT id FROM products LIMIT 1")
            await conn.execute(
                "INSERT INTO orders (customer_id, product_id, amount, region) VALUES ($1, $2, $3, $4)",
                cid,
                pid,
                77.77,
                _TEST_REGION,
            )

        doc = parse(f"""
            mutation {{
                delete_orders(where: {{ region: {{ eq: "{_TEST_REGION}" }} }}) {{
                    affected_rows
                }}
            }}
        """)
        assert not validate(schema, doc)
        mutations = compile_mutation(doc, ctx, {"sales-pg": "postgresql"})
        assert len(mutations) == 1
        m = mutations[0]
        assert m.mutation_type == "delete"

        result = await execute_direct(
            mut_pool, "sales-pg", mut_pool.bound("sales-pg", m.sql, m.params)
        )
        # One row comes back for each row deleted
        assert len(result.rows) >= 1

        # Verify rows are gone
        async with tenant_db.acquire() as conn:
            count = await conn.fetchval(
                "SELECT COUNT(*) FROM orders WHERE region = $1", _TEST_REGION
            )
        assert count == 0

    async def test_upsert_mutation(self, mut_pool, tenant_db):
        """Test the upsert path (ON CONFLICT ... DO UPDATE)."""
        schema, ctx = _build_schema_and_ctx()

        # Insert an initial row
        async with tenant_db.acquire() as conn:
            cid = await conn.fetchval("SELECT id FROM customers LIMIT 1")
            pid = await conn.fetchval("SELECT id FROM products LIMIT 1")
            inserted_id = await conn.fetchval(
                "INSERT INTO orders (customer_id, product_id, amount, region) VALUES ($1, $2, $3, $4) RETURNING id",
                cid,
                pid,
                10.00,
                _TEST_REGION,
            )

        try:
            # Upsert on the id column — update amount
            doc = parse(f"""
                mutation {{
                    upsert_orders(
                        input: {{ id: {inserted_id}, customer_id: {cid}, product_id: {pid}, amount: 200.00, region: "{_TEST_REGION}" }},
                        on_conflict: [id]
                    ) {{ affected_rows }}
                }}
            """)
            assert not validate(schema, doc)
            mutations = compile_mutation(doc, ctx, {"sales-pg": "postgresql"})
            assert len(mutations) == 1
            m = mutations[0]
            assert m.mutation_type == "upsert"
            assert "ON CONFLICT" in m.sql
            assert "DO UPDATE" in m.sql

            result = await execute_direct(
                mut_pool, "sales-pg", mut_pool.bound("sales-pg", m.sql, m.params)
            )
            # One row comes back for the row upserted
            assert len(result.rows) >= 1
        finally:
            await _cleanup(tenant_db)

    async def test_mutation_respects_column_preset(self, mut_pool, tenant_db):
        """A write grant's literal preset (REQ-2074) is added to the INSERT where it is admitted,
        and the row lands with it."""
        from tests.sql_text import apply_governance
        from tests.write_governance import write_governance

        async with tenant_db.acquire() as conn:
            cid = await conn.fetchval("SELECT id FROM customers LIMIT 1")
            pid = await conn.fetchval("SELECT id FROM products LIMIT 1")

        columns = ["customer_id", "product_id", "amount"]
        gov = write_governance({"public.orders": (1, [*columns, "region"])})
        gov.write_grants[1]["insert"] = {
            "role": gov.role_id,
            "operation": "insert",
            "columns": columns,
            "rows": None,
            "check": None,
            "presets": [{"column": "region", "source": "literal", "value": _TEST_REGION}],
        }
        sql = (
            'INSERT INTO "public"."orders" ("customer_id", "product_id", "amount") '
            'VALUES ($1, $2, $3) RETURNING "region"'
        )
        governed = apply_governance(sql, gov, {}, [cid, pid, 55.55])
        try:
            result = await execute_direct(
                mut_pool, "sales-pg", mut_pool.bound("sales-pg", governed, [cid, pid, 55.55])
            )
            assert len(result.rows) == 1
            assert result.rows[0][result.column_names.index("region")] == _TEST_REGION
        finally:
            await _cleanup(tenant_db)

    async def test_mutation_blocked_for_read_only_column(self, mut_pool, tenant_db):
        """A table whose source takes no writes (a MongoDB collection,
        executor/write_capability.py) is refused by the one write admission, naming the table and
        the operation."""
        from provisa.compiler.write_admission import WriteNotSupported
        from tests.write_governance import admitted, write_governance

        schema, ctx = _build_schema_and_ctx()

        doc = parse(f"""
            mutation {{
                insert_orders(input: {{ customer_id: 1, amount: 9.99, region: "{_TEST_REGION}" }}) {{
                    affected_rows
                }}
            }}
        """)
        assert not validate(schema, doc)

        m = compile_mutation(doc, ctx, {"sales-pg": "mongodb"})[0]
        columns = ["id", "customer_id", "product_id", "amount", "region", "status"]
        with pytest.raises(WriteNotSupported, match="does not take INSERT"):
            admitted(
                m.sql,
                write_governance({"public.orders": (1, columns)}, write_ops={1: set()}),
                m.params,
            )
