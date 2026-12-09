# Copyright (c) 2026 Kenneth Stott
# Canary: 2265785e-ad6b-44e8-8083-210d512234aa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Infrastructure integration tests — PG + Trino connectivity and sample data."""

import os
import time

import pytest
import trino.dbapi

from provisa.core.catalog import create_catalog
from provisa.core.models import Source, SourceType
from tests import source_login

pytestmark = [pytest.mark.requires_trino, pytest.mark.integration]


@pytest.fixture(scope="module", autouse=True)
def _wait_for_trino():
    """Wait for Trino to finish initializing before running Trino tests."""
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            conn = trino.dbapi.connect(
                host="localhost", port=int(os.environ.get("TRINO_PORT", "8080")), user="test"
            )
            cur = conn.cursor()
            cur.execute("SELECT 1")
            cur.fetchall()
            conn.close()
            return
        except Exception:
            time.sleep(2)
    raise RuntimeError("Trino did not become ready within 120s")


@pytest.fixture(scope="module", autouse=True)
def _sales_pg_catalog(_wait_for_trino):
    """Provision the ``sales_pg`` Trino catalog TestTrinoConnectivity queries.

    Must not depend on another module having registered it first: that hidden cross-file ordering
    dependency is CATALOG_NOT_FOUND whenever this module runs before one that registers it
    (same defect class and fix as test_introspect.py's ``_sales_pg_catalog``).
    """
    source = Source(
        id="sales-pg",
        type=SourceType.postgresql,
        host=os.environ.get("PG_HOST", "localhost"),
        port=int(os.environ.get("PG_PORT", "5432")),
        database=os.environ.get("PG_DATABASE", "provisa"),
        # REQ-2387: the source signs in as the source login, not the control plane's.
        username=source_login.USER,
        password=source_login.password(),
    )
    conn = trino.dbapi.connect(
        host=os.environ.get("TRINO_HOST", "localhost"),
        port=int(os.environ.get("TRINO_PORT", "8080")),
        user="test",
    )
    try:
        create_catalog(conn, source, resolved_password=source.password)
    finally:
        conn.close()


@pytest.mark.asyncio(loop_scope="session")
class TestPostgresConnectivity:
    async def test_pg_connects(self, tenant_db):
        async with tenant_db.acquire() as conn:
            result = await conn.fetchval("SELECT 1")
        assert result == 1

    async def test_customers_table_exists(self, tenant_db):
        async with tenant_db.acquire() as conn:
            count = await conn.fetchval("SELECT COUNT(*) FROM customers")
        assert count >= 20  # seed data; CDC/subscription tests may add rows

    async def test_products_table_exists(self, tenant_db):
        async with tenant_db.acquire() as conn:
            count = await conn.fetchval("SELECT COUNT(*) FROM products")
        assert count >= 15  # seed data; CDC/subscription tests may add rows

    async def test_orders_table_exists(self, tenant_db):
        async with tenant_db.acquire() as conn:
            count = await conn.fetchval("SELECT COUNT(*) FROM orders")
        assert count >= 25  # seed data; CDC tests may add rows

    async def test_orders_fk_to_customers(self, tenant_db):
        async with tenant_db.acquire() as conn:
            count = await conn.fetchval("""
                SELECT COUNT(*)
                FROM orders o
                JOIN customers c ON o.customer_id = c.id
            """)
        assert count >= 25  # seed data; CDC tests may add rows


class TestTrinoConnectivity:
    def test_trino_connects(self, trino_conn):
        cur = trino_conn.cursor()
        cur.execute("SELECT 1")
        result = cur.fetchone()
        assert result[0] == 1

    def test_trino_queries_pg_customers(self, trino_conn):
        cur = trino_conn.cursor()
        cur.execute("SELECT COUNT(*) FROM sales_pg.public.customers")
        result = cur.fetchone()
        assert result[0] >= 20  # seed data; CDC/subscription tests may add rows

    def test_trino_queries_pg_orders(self, trino_conn):
        cur = trino_conn.cursor()
        cur.execute("SELECT COUNT(*) FROM sales_pg.public.orders")
        result = cur.fetchone()
        assert result[0] >= 25  # seed data; CDC tests may add rows

    def test_trino_information_schema_columns(self, trino_conn):
        cur = trino_conn.cursor()
        cur.execute("""
            SELECT column_name, data_type
            FROM sales_pg.information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'orders'
            ORDER BY ordinal_position
        """)
        rows = cur.fetchall()
        column_names = [r[0] for r in rows]
        assert "id" in column_names
        assert "customer_id" in column_names
        assert "amount" in column_names
        assert "region" in column_names

    def test_trino_cross_join_pg_tables(self, trino_conn):
        cur = trino_conn.cursor()
        cur.execute("""
            SELECT o.id, c.name
            FROM sales_pg.public.orders o
            JOIN sales_pg.public.customers c ON o.customer_id = c.id
            LIMIT 5
        """)
        rows = cur.fetchall()
        assert len(rows) == 5
        assert all(isinstance(r[1], str) for r in rows)
