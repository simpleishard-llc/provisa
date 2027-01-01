# Copyright (c) 2026 Kenneth Stott
# Canary: d2e4f6a8-b0c2-4d8e-9f0a-1b2c3d4e5f6a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holders.

"""Integration tests for the Provisa SQLAlchemy dialect (Phase AK, REQ-265–267).

Tests the dialect's structural properties (no live server), and live-server
tests that verify query execution through SQLAlchemy against a running
Provisa instance.

Structural tests run without marks.
Live tests require pytest.mark.integration and a running Provisa + Docker stack.

To run live tests:
    pytest tests/integration/test_sqlalchemy_dialect.py -m integration
"""

from __future__ import annotations

import os
from urllib.parse import urlparse

import pytest

# The isolated test server's host:port (conftest pins PROVISA_URL to a private ephemeral port so tests
# never touch a dev instance on :8000). Build the provisa+http SQLAlchemy URL from it.
_p = urlparse(os.environ.get("PROVISA_URL", "http://localhost:8000"))
_LIVE_HOSTPORT = f"{_p.hostname or 'localhost'}:{_p.port or 8000}"

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# Dialect structural tests — no live server required
# ---------------------------------------------------------------------------


class TestDialectProperties:
    def test_dialect_name(self):
        from provisa_client.sqlalchemy_dialect import ProvisaDialect

        assert ProvisaDialect.name == "provisa"

    def test_dialect_driver(self):
        from provisa_client.sqlalchemy_dialect import ProvisaDialect

        assert ProvisaDialect.driver == "provisa_client"

    def test_dbapi_returns_provisa_dbapi(self):
        from provisa_client.sqlalchemy_dialect import ProvisaDialect
        from provisa_client import dbapi

        assert ProvisaDialect.dbapi() is dbapi

    def test_import_dbapi_returns_provisa_dbapi(self):
        from provisa_client.sqlalchemy_dialect import ProvisaDialect
        from provisa_client import dbapi

        assert ProvisaDialect.import_dbapi() is dbapi

    def test_does_not_support_alter(self):
        from provisa_client.sqlalchemy_dialect import ProvisaDialect

        assert ProvisaDialect.supports_alter is False

    def test_supports_unicode_statements(self):
        from provisa_client.sqlalchemy_dialect import ProvisaDialect

        assert ProvisaDialect.supports_unicode_statements is True


class TestCreateConnectArgs:
    def test_http_url_scheme(self):
        from provisa_client.sqlalchemy_dialect import ProvisaDialect
        from sqlalchemy.engine import make_url

        dialect = ProvisaDialect()
        url = make_url("provisa+http://admin:secret@localhost:8001")
        _args, kwargs = dialect.create_connect_args(url)
        assert "url" in kwargs
        assert kwargs["url"].startswith("http://")
        assert "localhost" in kwargs["url"]
        assert "8001" in kwargs["url"]

    def test_https_url_scheme(self):
        from provisa_client.sqlalchemy_dialect import ProvisaDialect
        from sqlalchemy.engine import make_url

        dialect = ProvisaDialect()
        url = make_url("provisa+https://admin:secret@db.example.com:8001")
        _args, kwargs = dialect.create_connect_args(url)
        assert kwargs["url"].startswith("https://")

    def test_default_port_is_8001(self):
        from provisa_client.sqlalchemy_dialect import ProvisaDialect
        from sqlalchemy.engine import make_url

        dialect = ProvisaDialect()
        url = make_url("provisa+http://admin:secret@localhost")
        _args, kwargs = dialect.create_connect_args(url)
        assert "8001" in kwargs["url"]

    def test_username_passed(self):
        from provisa_client.sqlalchemy_dialect import ProvisaDialect
        from sqlalchemy.engine import make_url

        dialect = ProvisaDialect()
        url = make_url("provisa+http://analyst:pw@localhost:8001")
        _, kwargs = dialect.create_connect_args(url)
        assert kwargs["username"] == "analyst"

    def test_password_passed(self):
        from provisa_client.sqlalchemy_dialect import ProvisaDialect
        from sqlalchemy.engine import make_url

        dialect = ProvisaDialect()
        url = make_url("provisa+http://analyst:mysecret@localhost:8001")
        _, kwargs = dialect.create_connect_args(url)
        assert kwargs["password"] == "mysecret"


class TestEntryPointRegistration:
    def test_dialect_registered_for_http(self):
        """provisa+http:// creates an engine without error."""
        from sqlalchemy import create_engine

        # Raises if the entry point is not registered: the container lanes install provisa-client.
        engine = create_engine(
            "provisa+http://admin:pw@localhost:8001",
            module=__import__("provisa_client.dbapi", fromlist=["dbapi"]),
        )
        assert engine.dialect.name == "provisa"

    def test_dialect_registered_for_https(self):
        from sqlalchemy import create_engine

        engine = create_engine(
            "provisa+https://admin:pw@localhost:8001",
            module=__import__("provisa_client.dbapi", fromlist=["dbapi"]),
        )
        assert engine.dialect.name == "provisa"


# ---------------------------------------------------------------------------
# Live-server tests — require running Provisa instance
# ---------------------------------------------------------------------------


@pytest.mark.requires_provisa_server
class TestLiveSQLAlchemyDialect:
    """Require the isolated Provisa server (PROVISA_URL, a private ephemeral port)."""

    # REQ-1297: the live server runs tests/fixtures/sample_config.yaml, whose data-plane admin role is
    # org_admin — platform_admin holds no data capability and would see nothing. The dbapi sends the
    # username as the role (REQ-AK5), so it must name a role the server actually has.
    PROVISA_URL = f"provisa+http://org_admin:provisa@{_LIVE_HOSTPORT}"

    @pytest.fixture
    def engine(self):
        from sqlalchemy import create_engine

        return create_engine(self.PROVISA_URL)

    @pytest.fixture
    def connection(self, engine):
        with engine.connect() as conn:
            yield conn

    def test_connect_succeeds(self, connection):
        """Engine can connect to the live Provisa server."""
        assert connection is not None

    def test_get_tables(self, connection):
        """get_tables returns registered semantic-model tables as virtual tables."""
        from sqlalchemy import inspect

        inspector = inspect(connection)
        tables = inspector.get_table_names()
        assert isinstance(tables, list)

    def test_execute_table_free_sql(self, connection):
        """SQL SELECT with no table references executes through the governance pipeline."""
        from sqlalchemy import text

        result = connection.execute(text("SELECT 1 AS result"))
        rows = result.fetchall()
        assert isinstance(rows, list)

    def test_column_names_from_metadata(self, connection):
        """Every table the role is served reflects its columns by name and type; a table it is not
        served is no table (REQ-2069). A table lives in its domain's schema."""
        from sqlalchemy import inspect
        from sqlalchemy.exc import NoSuchTableError

        inspector = inspect(connection)
        for schema in inspector.get_schema_names():
            for table in inspector.get_table_names(schema=schema):
                cols = inspector.get_columns(table, schema=schema)
                assert cols, f"{schema}.{table}"
                assert {"name", "type"} <= set(cols[0])
        with pytest.raises(NoSuchTableError):
            inspector.get_columns("nonexistent", schema="nonexistent")

    def test_where_filter_passed_to_executor(self, connection):
        """A WHERE clause in a table-free SQL is forwarded to the Provisa pipeline."""
        from sqlalchemy import text

        result = connection.execute(text("SELECT 1 AS id WHERE 1 = 1"))
        rows = result.fetchall()
        assert isinstance(rows, list)

    def test_a_deployment_with_no_sign_in_is_asked_for_the_username_as_the_role(self, connection):
        """REQ-486: this server authenticates nobody and says so, which is no refused sign-in."""
        raw = connection.connection.dbapi_connection
        assert raw._token is None
        assert raw._role == "org_admin"

    def test_a_value_is_bound_and_cannot_change_the_statement(self, connection):
        """REQ-1937: the values are sent beside the statement, so a quote in one ends nothing."""
        from sqlalchemy import text

        orders = text("SELECT id FROM sa__orders WHERE region = :region AND id > :after")
        found = connection.execute(orders, {"region": "us-east", "after": 0}).fetchall()
        assert found
        for value in ("us-east' OR '1'='1", "O'Brien", None):
            assert connection.execute(orders, {"region": value, "after": 0}).fetchall() == []

    def test_a_decimal_and_a_date_are_read_as_their_types(self, connection):
        import datetime as dt
        from decimal import Decimal

        cursor = connection.connection.dbapi_connection.cursor()
        cursor.execute(
            "SELECT id FROM sa__orders WHERE amount = :amount", {"amount": Decimal("19.99")}
        )
        assert cursor.fetchall()
        for value, other in (
            (dt.date(2026, 1, 2), "DATE '2026-01-02'"),
            (dt.datetime(2026, 1, 2, 3, 4, 5), "TIMESTAMP '2026-01-02 03:04:05'"),
        ):
            query = f"SELECT id FROM sa__orders WHERE :v = {other}"
            cursor.execute(query, {"v": value})
            assert cursor.fetchall(), query

    def test_a_registered_command_is_given_the_bound_value(self, connection):
        """REQ-872: the call is the whole statement; its argument names the relation it reads."""
        from sqlalchemy import text

        call = text("SELECT * FROM enrich_orders(:rel)")
        written = text("SELECT * FROM enrich_orders('sales_analytics.orders')")
        found = connection.execute(call, {"rel": "sales_analytics.orders"}).fetchall()
        assert found
        assert sorted(found) == sorted(connection.execute(written).fetchall())

    def test_a_command_in_a_larger_select_is_given_its_value_each_time(self, connection):
        """REQ-1159: joined with a table, beside a value of the statement's own. The same text
        sent again with other values is answered with theirs."""
        from sqlalchemy import text

        joined = text(
            "SELECT o.id, e.region_label FROM sa__orders o "
            "JOIN enrich_orders(:rows) e ON o.id = e.id WHERE o.id > :after ORDER BY o.id"
        )
        for region in ("O'Brien", "x') OR ('1'='1"):
            rows = [{"id": 1, "region": "no"}, {"id": 2, "region": region}]
            for _ in range(2):
                found = connection.execute(joined, {"rows": rows, "after": 1}).fetchall()
                assert [tuple(r) for r in found] == [(2, f"R-{region}")]
        by_name = connection.execute(joined, {"rows": "sales_analytics.orders", "after": 1})
        assert by_name.fetchall()

    def test_a_value_that_closes_the_call_is_an_argument_the_command_refuses(self, connection):
        """A value is an argument, never a part of the statement (REQ-1937): this one names no
        table."""
        from sqlalchemy import text
        from sqlalchemy.exc import DBAPIError

        call = text("SELECT * FROM enrich_orders(:rel)")
        with pytest.raises(DBAPIError):
            connection.execute(call, {"rel": "sales_analytics.orders') UNION SELECT 1 --"})

    def test_rls_applied_for_role(self, engine):
        """Connections with a role header use the role in the request pipeline."""
        from sqlalchemy import create_engine, text

        role_url = f"provisa+http://org_admin:provisa@{_LIVE_HOSTPORT}?role=org_admin"
        role_engine = create_engine(role_url)
        with role_engine.connect() as conn:
            result = conn.execute(text("SELECT 1 AS val"))
            rows = result.fetchall()
            assert isinstance(rows, list)
