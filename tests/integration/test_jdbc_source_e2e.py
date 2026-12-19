# Copyright (c) 2026 Kenneth Stott
# Canary: 456454b8-d362-4acb-90bf-c2d739b055d9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: a JDBC source with a postgresql URL (REQ-2191), read through the SQLAlchemy dialect
its scheme names, against the compose Postgres: written in the SQL dialect its admin chose, listed
by the dialect's inspector, and nothing checked when it connects."""

# Requirements: REQ-2191

from __future__ import annotations

import os

import pytest

from provisa.executor.pool import SourcePool
from provisa.jdbc_source.url import MissingDialect
from tests import source_login

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_HOST = os.environ.get("PG_HOST", "localhost")
_PORT = int(os.environ.get("PG_PORT", "5432"))
_DB = os.environ.get("PG_DATABASE", "provisa")
_SCHEMA = "jdbc_source_e2e"


def _hints(scheme: str) -> dict[str, str]:
    return {"url": f"{scheme}://{_HOST}:{_PORT}/{_DB}", "sql_dialect": "postgres"}


async def _control_plane(*statements: str) -> None:
    """Run ``statements`` as the control plane's login: the source login makes no schema."""
    import asyncpg

    conn = await asyncpg.connect(
        host=_HOST,
        port=_PORT,
        database=_DB,
        user=os.environ.get("PG_USER", "provisa"),
        password=os.environ.get("PG_PASSWORD", "provisa"),
    )
    try:
        for statement in statements:
            await conn.execute(statement)
    finally:
        await conn.close()


async def test_a_postgresql_url_reads_lists_and_writes_in_its_chosen_dialect() -> None:
    pool = SourcePool()
    # REQ-2387: the source signs in as the source login, not the control plane's; the control
    # plane's login makes the schema and opens it to the source login.
    await _control_plane(
        f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE",
        f"CREATE SCHEMA {_SCHEMA}",
        *source_login.grant_statements(_SCHEMA),
    )
    login = source_login.credentials()
    await pool.add(
        "gsql",
        "jdbc",
        "",
        0,
        "",
        login["username"],
        login["password"],
        extra=_hints("postgresql+psycopg2"),
        made_at=0,
    )
    try:
        assert pool.dialect_for("gsql") == "postgres"
        assert pool.vector_capability("gsql") is None  # nothing is checked on connect
        await pool.now("a test").execute(
            "gsql",
            pool.bound(
                "gsql", f"CREATE TABLE {_SCHEMA}.orders (id integer PRIMARY KEY, region text)", ()
            ),
        )
        await pool.now("a test").execute(
            "gsql",
            pool.bound(
                "gsql",
                f"INSERT INTO {_SCHEMA}.orders VALUES (1, 'east'), (2, 'west'), (3, 'east')",
                (),
            ),
        )
        result = await pool.now("a test").execute(
            "gsql",
            pool.bound(
                "gsql", f"SELECT id FROM {_SCHEMA}.orders WHERE region = $1 ORDER BY id", ["east"]
            ),
        )
        assert result.rows == [(1,), (3,)]
        driver = pool.now("a test").get("gsql")
        assert _SCHEMA in await driver.schema_names()
        assert await driver.table_names(_SCHEMA) == [("orders", None)]
        assert await driver.column_types(_SCHEMA, "orders") == [
            ("id", "INTEGER"),
            ("region", "TEXT"),
        ]
    finally:
        await pool.close_all()
        await _control_plane(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")


async def test_a_scheme_whose_driver_is_not_shipped_fails_naming_the_package() -> None:
    pool = SourcePool()
    with pytest.raises(MissingDialect, match="'pg8000'"):
        await pool.add(
            "gsql8000",
            "jdbc",
            "",
            0,
            "",
            # REQ-2387: the source signs in as the source login, not the control plane's.
            source_login.USER,
            source_login.password(),
            extra=_hints("postgresql+pg8000"),
            made_at=0,
        )
    assert not pool.has("gsql8000")
