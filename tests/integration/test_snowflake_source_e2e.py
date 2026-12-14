# Copyright (c) 2026 Kenneth Stott
# Canary: 4c063ab1-5008-42c5-b293-47d7c73cbdfa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""E2E: Snowflake as a first-class NAMED SOURCE (REQ-988), reachable on ANY engine.

Mirrors the Databricks source e2e: register Snowflake through the REAL pool path (``SourcePool.add``
→ registry ``create_driver`` → ``configure`` with federation_hints account/warehouse → ``connect`` →
``execute``) and read a live table. SKIPPED here — snowflake-connector-python is not installed and no
account creds are set (REQ-988). Set SNOWFLAKE_ACCOUNT / SNOWFLAKE_USER / SNOWFLAKE_PASSWORD (and
install the connector) to enable.
"""

from __future__ import annotations

import os
from decimal import Decimal

import pytest

from tests.env_creds import unset

pytestmark = [pytest.mark.integration, pytest.mark.requires_warehouse]

pytest.importorskip("snowflake.connector", reason="snowflake-connector-python not installed")

_ENV = ("SNOWFLAKE_ACCOUNT", "SNOWFLAKE_USER", "SNOWFLAKE_PASSWORD")
_HAVE_CREDS = all(os.environ.get(v) for v in _ENV)
pytestmark.append(pytest.mark.skipif(not _HAVE_CREDS, reason=f"not set: {unset(*_ENV)}"))

from provisa.executor.pool import SourcePool  # noqa: E402
from provisa.executor.result import is_arrow  # noqa: E402
from tests.bound_statements import authored  # noqa: E402

from tests.integration.live_teardown import run_name  # noqa: E402

_SID = "sf_src_e2e"
# The run's own database (REQ-254); unquoted, so Snowflake folds it upper case.
_DB = run_name("PROVISA_SRC_E2E").upper()
_SCHEMA = "PUBLIC"
_TABLE = "WIDGETS"


@pytest.fixture(scope="module", autouse=True)
def _warehouse_left_as_found():
    """The module's statements resume the Snowflake warehouse if it is suspended; it is suspended
    again after the module however it ends, unless it was running before (REQ-254). Module-scoped
    autouse: its state is read before, and the suspend runs after, every other fixture here."""
    from tests.integration.snowflake_warehouse import warehouse_in_use

    with warehouse_in_use(os.environ.get("SNOWFLAKE_WAREHOUSE", "COMPUTE_WH")):
        yield


@pytest.fixture
def seeded():
    import snowflake.connector as sf

    from tests.integration.live_teardown import run_every

    conn = sf.connect(
        account=os.environ["SNOWFLAKE_ACCOUNT"],
        user=os.environ["SNOWFLAKE_USER"],
        password=os.environ["SNOWFLAKE_PASSWORD"],
        warehouse=os.environ.get("SNOWFLAKE_WAREHOUSE", "COMPUTE_WH"),
    )
    try:
        cur = conn.cursor()
        try:
            cur.execute(f"CREATE DATABASE IF NOT EXISTS {_DB}")
            cur.execute(f"CREATE SCHEMA IF NOT EXISTS {_DB}.{_SCHEMA}")
            cur.execute(
                f"CREATE OR REPLACE TABLE {_DB}.{_SCHEMA}.{_TABLE} (id NUMBER, name STRING, price NUMBER(10,2))"
            )
            cur.execute(
                f"INSERT INTO {_DB}.{_SCHEMA}.{_TABLE} VALUES (1,'a',1.50),(2,'b',NULL),(3,'c',30.25)"
            )
        finally:
            cur.close()
        yield f"{_DB}.{_SCHEMA}.{_TABLE}"
    finally:
        from tests.integration.snowflake_warehouse import drop_database

        # Drop the whole database the fixture created (cascades schema + table), read back gone,
        # so runs never leak databases into the account -- also when the seed itself failed.
        run_every(
            [
                (f"drop database {_DB}", lambda: drop_database(conn, _DB)),
                ("close the connection", conn.close),
            ]
        )


@pytest.mark.asyncio
async def test_snowflake_named_source_reads_through_source_pool(seeded):
    pool = SourcePool()
    await pool.add(
        source_id=_SID,
        source_type="snowflake",
        host=os.environ["SNOWFLAKE_ACCOUNT"],
        port=443,
        database=_DB,
        user=os.environ["SNOWFLAKE_USER"],
        password=os.environ["SNOWFLAKE_PASSWORD"],
        # account/warehouse can't ride the standard args — they come via federation_hints → configure.
        extra={
            "account": os.environ["SNOWFLAKE_ACCOUNT"],
            "warehouse": os.environ.get("SNOWFLAKE_WAREHOUSE", "COMPUTE_WH"),
        },
    )
    assert pool.has(_SID)
    assert pool.dialect_for(_SID) == "snowflake"
    driver = pool.get(_SID)
    # The test's own Snowflake SQL, written from its tree for the driver (REQ-913). Snowflake is
    # written with every identifier quoted, so the names are spelled as Snowflake folded them.
    result = await driver.execute(
        authored(
            f"SELECT ID, NAME, PRICE FROM {seeded} ORDER BY ID", "snowflake", driver.bind_style
        )
    )
    # REQ-2194: read through the connector's Arrow fetch, handed on as the Arrow table.
    assert is_arrow(result)
    assert result.column_names == ["ID", "NAME", "PRICE"]  # unquoted identifiers upper-cased
    assert result.rows == [
        (1, "a", Decimal("1.50")),
        (2, "b", None),
        (3, "c", Decimal("30.25")),
    ]
    assert all(isinstance(r[2], Decimal) for r in result.rows if r[2] is not None)
    await driver.close()


if __name__ == "__main__":
    pytest.main([__file__, "-q"])


@pytest.mark.asyncio
async def test_a_bulk_load_is_whole_or_not_at_all(seeded):  # REQ-586
    from tests.integration.bulk_load_checks import load_and_fail

    pool = SourcePool()
    await pool.add(
        source_id=_SID,
        source_type="snowflake",
        host=os.environ["SNOWFLAKE_ACCOUNT"],
        port=443,
        database=_DB,
        user=os.environ["SNOWFLAKE_USER"],
        password=os.environ["SNOWFLAKE_PASSWORD"],
        extra={
            "account": os.environ["SNOWFLAKE_ACCOUNT"],
            "warehouse": os.environ.get("SNOWFLAKE_WAREHOUSE", "COMPUTE_WH"),
        },
    )
    try:
        await load_and_fail(
            pool, _SID, _SCHEMA, _TABLE, ("ID", "NAME"), ["not a number", "x"], count=1500
        )
    finally:
        await pool.close_all()
