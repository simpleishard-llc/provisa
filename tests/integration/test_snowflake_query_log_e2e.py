# Copyright (c) 2026 Kenneth Stott
# Canary: a0aeca85-9544-4ac5-aa42-134353d75e47
#
# This source code is licensed under the Business Source License 1.1
"""REQ-2451: the log a registered Snowflake source holds, against a live account: QUERY_HISTORY has
the columns the preset's version reads, and the log, read over the source's connection and over a
login of its own, gives rows of statements.

It reads the history the account already has and creates nothing. Gated like the other Snowflake
tests on SNOWFLAKE_ACCOUNT / SNOWFLAKE_USER / SNOWFLAKE_PASSWORD (REQ-988)."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from tests.env_creds import unset

pytestmark = [pytest.mark.integration, pytest.mark.requires_warehouse]

pytest.importorskip("snowflake.connector", reason="snowflake-connector-python not installed")

_ENV = ("SNOWFLAKE_ACCOUNT", "SNOWFLAKE_USER", "SNOWFLAKE_PASSWORD")
_HAVE_CREDS = all(os.environ.get(v) for v in _ENV)
pytestmark.append(pytest.mark.skipif(not _HAVE_CREDS, reason=f"not set: {unset(*_ENV)}"))

from provisa.executor.pool import SourcePool  # noqa: E402
from provisa.logs.presets import SNOWFLAKE  # noqa: E402
from provisa.logs.kept import KeptLog  # noqa: E402
from provisa.logs.settings import LogsSettings, held  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def _warehouse_left_as_found():
    """The reads resume the warehouse if it is suspended; it is suspended again after the module,
    unless it was running before (REQ-254)."""
    from tests.integration.snowflake_warehouse import warehouse_in_use

    with warehouse_in_use(os.environ.get("SNOWFLAKE_WAREHOUSE", "COMPUTE_WH")):
        yield


def _source() -> SimpleNamespace:
    return SimpleNamespace(
        id="warehouse",
        type="snowflake",
        host=os.environ["SNOWFLAKE_ACCOUNT"],
        port=443,
        database="SNOWFLAKE",
        federation_hints={
            "account": os.environ["SNOWFLAKE_ACCOUNT"],
            "warehouse": os.environ.get("SNOWFLAKE_WAREHOUSE", "COMPUTE_WH"),
        },
    )


def _log(**given) -> LogsSettings:
    """The query log of the source, switched on."""
    return held("warehouse", "snowflake", "query", {"on": True, **given})


async def test_the_history_is_read_over_the_source_connection():
    source = _source()
    pool = SourcePool()
    await pool.add(
        source_id=source.id,
        source_type=source.type,
        host=source.host,
        port=source.port,
        database=source.database,
        user=os.environ["SNOWFLAKE_USER"],
        password=os.environ["SNOWFLAKE_PASSWORD"],
        extra=source.federation_hints,
        made_at=0,
    )
    try:
        log = KeptLog(SimpleNamespace(source_pools=pool), source, _log())
        token = await log.token()
        assert token is not None, "the account's history has no statement in it"
        latest, count = token.split("|")
        assert int(count) > 0
        # Read on from the latest statement: what the look above counted is read again.
        columns = [*SNOWFLAKE.columns.items()]
        rows = {}
        async for batch, reached in log.rows(columns, latest, 500):
            rows.update({row["QUERY_ID"]: row for row in batch})
            assert datetime.fromisoformat(reached) >= datetime.fromisoformat(latest)
        assert len(rows) >= int(count)
        since = datetime.fromisoformat(latest) - timedelta(minutes=45)
        for row in rows.values():
            assert row["END_TIME"].replace(tzinfo=UTC) >= since
            values = SNOWFLAKE.mapping
            assert row[values["statement_id"]]
            assert row[values["executed_at"]] is not None
            assert row[values["db_user"]]
            assert row[values["outcome"]]
        # A log's first read: the whole history, from its start.
        first = [(name, SNOWFLAKE.columns[name]) for name in ("QUERY_ID", "START_TIME", "END_TIME")]
        whole = {}
        async for batch, _reached in log.rows(first, None, 5000):
            whole.update({row["QUERY_ID"]: row for row in batch})
        assert set(rows) <= set(whole)
    finally:
        await pool.close_all()


async def test_the_history_is_read_with_the_log_s_own_login():
    own = {
        "username": "${env:SNOWFLAKE_USER}",
        "password": "${env:SNOWFLAKE_PASSWORD}",
        "warehouse": os.environ.get("SNOWFLAKE_WAREHOUSE", "COMPUTE_WH"),
    }
    # No pool is given: the read has a connection of its own.
    log = KeptLog(SimpleNamespace(), _source(), _log(credential=own))
    rows = await log.sample(5)
    assert 0 < len(rows) <= 5
    assert set(rows[0]) == set(SNOWFLAKE.columns)
