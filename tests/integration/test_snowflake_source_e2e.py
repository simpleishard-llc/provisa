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
        made_at=0,
    )
    assert pool.has(_SID)
    assert pool.dialect_for(_SID) == "snowflake"
    driver = pool.now("a test").get(_SID)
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


@pytest.mark.asyncio
async def test_a_request_that_ends_early_aborts_its_statement(seeded):
    """REQ-2282, REQ-1905: a request's statement answers as any does, and one its deadline cuts is
    cancelled in Snowflake, as Snowflake's own history says."""
    import asyncio
    import time

    from provisa.core import request_deadline
    from provisa.executor.drivers.snowflake import SnowflakeDriver, run_cancellable

    driver = SnowflakeDriver()
    driver.configure(
        {
            "account": os.environ["SNOWFLAKE_ACCOUNT"],
            "warehouse": os.environ.get("SNOWFLAKE_WAREHOUSE", "COMPUTE_WH"),
        }
    )
    await driver.connect(
        os.environ["SNOWFLAKE_ACCOUNT"],
        443,
        _DB,
        os.environ["SNOWFLAKE_USER"],
        os.environ["SNOWFLAKE_PASSWORD"],
    )
    conn = driver._conn

    def timed(run) -> float:
        started = time.monotonic()
        run()
        return time.monotonic() - started

    def read(sql: str) -> None:
        cur = conn.cursor()
        run_cancellable(conn, cur, sql)
        assert cur.fetch_arrow_all().num_rows == 3
        cur.close()

    def checked() -> list[tuple]:
        # What waiting for a statement by its id costs a request, against the plain call.
        alone = [timed(lambda n=n: read(f"SELECT ID + {n} AS I FROM {seeded}")) for n in range(5)]
        with request_deadline.within(120):
            asked = [
                timed(lambda n=n: read(f"SELECT ID - {n} AS I FROM {seeded}")) for n in range(5)
            ]
        print(f"[snowflake] execute {alone} request {asked}")
        # A statement that fails says why, and a write answers the rows it wrote.
        with request_deadline.within(60):
            with pytest.raises(Exception, match="(?i)no_such_table"):
                read(f"SELECT * FROM {_DB}.{_SCHEMA}.NO_SUCH_TABLE")
            cur = conn.cursor()
            run_cancellable(conn, cur, f"INSERT INTO {seeded} VALUES (%(p1)s, 'd', 1)", {"p1": 4})
            assert cur.rowcount == 1 and cur.fetchall() == [(1,)]
            run_cancellable(conn, cur, f"CREATE TABLE {_DB}.{_SCHEMA}.MADE (ID NUMBER)")
            assert "successfully created" in cur.fetchall()[0][0]
            cur.close()
        with pytest.raises(TimeoutError), request_deadline.within(5):
            cur = conn.cursor()
            run_cancellable(conn, cur, "SELECT SYSTEM$WAIT(60)")
        history = conn.cursor()
        ends = time.monotonic() + 20
        while True:
            history.execute(
                f"SELECT EXECUTION_STATUS, ERROR_MESSAGE FROM TABLE({_DB}.INFORMATION_SCHEMA."
                "QUERY_HISTORY_BY_SESSION()) WHERE QUERY_TEXT = 'SELECT SYSTEM$WAIT(60)'"
            )
            found = history.fetchall()
            if (found and found[0][0] != "RUNNING") or time.monotonic() > ends:
                return found
            time.sleep(0.5)

    try:
        [(status, message)] = await asyncio.to_thread(checked)
        assert status == "FAILED_WITH_ERROR" and "cancel" in message.lower()
    finally:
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
        made_at=0,
    )
    try:
        await load_and_fail(
            pool, _SID, _SCHEMA, _TABLE, ("ID", "NAME"), ["not a number", "x"], count=1500
        )
    finally:
        await pool.close_all()


@pytest.mark.asyncio
async def test_a_text_columns_declared_length_is_read_from_the_catalog(seeded):
    """REQ-2282: Snowflake lists a varchar as TEXT, its length left out, so the length a short
    label declares is read from the catalog, and the label is not proposed as prose."""
    import snowflake.connector as sf

    from provisa.api.admin.introspect import native_columns
    from provisa.discovery.text_sample import catalog_lengths
    from provisa.entities.prose import LEAST_DECLARED_LENGTH, SampledColumn, may_hold_prose

    conn = sf.connect(
        account=os.environ["SNOWFLAKE_ACCOUNT"],
        user=os.environ["SNOWFLAKE_USER"],
        password=os.environ["SNOWFLAKE_PASSWORD"],
        warehouse=os.environ.get("SNOWFLAKE_WAREHOUSE", "COMPUTE_WH"),
    )
    try:
        conn.cursor().execute(  # dropped with the run's database, by ``seeded``
            f"CREATE TABLE {_DB}.{_SCHEMA}.TICKETS (TICKET_ID NUMBER(10,0), NOTES STRING, "
            "SKU VARCHAR(400), LABEL VARCHAR(60))"
        )
    finally:
        conn.close()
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
        made_at=0,
    )
    try:
        handles = pool.now("a test")
        listed = await native_columns(_SID, "snowflake", _SCHEMA, "TICKETS", handles)
        lengths = await catalog_lengths(handles, "snowflake", _SID, _SCHEMA, "TICKETS")
    finally:
        await pool.close_all()
    assert listed is not None
    assert dict(listed)["LABEL"] == "TEXT"  # the listing's type: no length
    assert (lengths["SKU"], lengths["LABEL"]) == (400, 60)
    assert lengths["NOTES"] >= LEAST_DECLARED_LENGTH  # a STRING states Snowflake's largest
    assert "TICKET_ID" not in lengths
    held = {
        name: may_hold_prose(SampledColumn(name, "text", length=lengths[name]))
        for name in ("NOTES", "SKU", "LABEL")
    }
    assert held == {"NOTES": True, "SKU": True, "LABEL": False}
