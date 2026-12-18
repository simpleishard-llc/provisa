# Copyright (c) 2026 Kenneth Stott
# Canary: cebff8e1-edf4-4f04-8753-7af9b37c5f9c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A live Amazon Athena source (REQ-1981): its catalog through the metadata API, and reads and
writes through its driver.

Each run makes its own Glue database, ``provisa_itest_<run>``, holding a Hive table over a CSV it
writes under ``itest/<run>/`` of the test bucket, and an Iceberg table; everything it makes is
dropped and deleted whether the run passes or fails. It reads ATHENA_REGION and ATHENA_S3_BUCKET,
and ATHENA_AWS_ACCESS_KEY_ID / ATHENA_AWS_SECRET_ACCESS_KEY when set (else boto3's credential
chain, as a source with no key pair has).
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Sequence
from types import SimpleNamespace

import pytest
import pytest_asyncio

from provisa.core import request_deadline
from provisa.core.connection_loop import connection_loop
from provisa.executor.drivers.athena import AthenaDriver
from provisa.transpiler.bind_style import BoundStatement
from tests.bound_statements import authored, bound
from tests.integration.live_teardown import none_remain, run_every_async, run_name

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_athena,
    pytest.mark.requires_warehouse,
    pytest.mark.asyncio(loop_scope="session"),
]

_DB = run_name("provisa_itest")
# Everything the run writes to the bucket lies under this prefix: its tables' data and the results
# Athena writes for each of its queries (REQ-254), so one prefix delete removes all of it.
_PREFIX = f"itest/{_DB}"


def _athena_sql(sql: str) -> BoundStatement:
    """``sql``, written in Athena's own SQL, as its driver takes it (REQ-913)."""
    return authored(sql, "athena", AthenaDriver.bind_style)


def _pg_sql(sql: str, values: Sequence[object] = ()) -> BoundStatement:
    """``sql`` (PostgreSQL, its values ``$1`` ...) lowered for Athena, as a source's statement
    reaches its driver (REQ-913)."""
    return bound(sql, values, style=AthenaDriver.bind_style, dialect="athena")


def _hints() -> dict[str, str]:
    return {
        "region": os.environ["ATHENA_REGION"],
        "s3_staging_dir": f"s3://{os.environ['ATHENA_S3_BUCKET']}/{_PREFIX}/results/",
    }


def _key_pair() -> tuple[str, str]:
    return (
        os.environ.get("ATHENA_AWS_ACCESS_KEY_ID", ""),
        os.environ.get("ATHENA_AWS_SECRET_ACCESS_KEY", ""),
    )


def _source():
    key, secret = _key_pair()
    return SimpleNamespace(
        id="athena-itest", federation_hints=_hints(), username=key, password=secret
    )


def _s3():
    import boto3

    key, secret = _key_pair()
    kwargs = {"aws_access_key_id": key, "aws_secret_access_key": secret} if key else {}
    return boto3.client("s3", region_name=os.environ["ATHENA_REGION"], **kwargs)


@pytest_asyncio.fixture(loop_scope="session", scope="module")
async def driver():
    """The driver, connected, over a database of this run's own: a Hive table ``pets`` and an
    Iceberg table ``notes``."""
    bucket = os.environ["ATHENA_S3_BUCKET"]
    s3 = _s3()
    d = AthenaDriver()
    connected = False
    try:
        s3.put_object(
            Bucket=bucket,
            Key=f"{_PREFIX}/pets/pets.csv",
            Body=b"1,rex,dog\n2,tom,cat\n3,ada,dog\n",
        )
        d.configure(_hints())
        await d.connect("", 0, "default", *_key_pair())
        connected = True
        await d.execute(_athena_sql(f"CREATE DATABASE {_DB}"))
        await d.execute(
            _athena_sql(
                f"CREATE EXTERNAL TABLE {_DB}.pets (id int, name string, kind string) "
                "ROW FORMAT DELIMITED FIELDS TERMINATED BY ',' "
                f"LOCATION 's3://{bucket}/{_PREFIX}/pets/'"
            )
        )
        await d.execute(
            _athena_sql(
                f"CREATE TABLE {_DB}.notes (id int, body string) "
                f"LOCATION 's3://{bucket}/{_PREFIX}/notes/' "
                "TBLPROPERTIES ('table_type'='ICEBERG')"
            )
        )
        yield d
    finally:
        # Every step attempted, every failure raised (REQ-254): the Glue database and its tables,
        # then the run's prefix -- data and query results -- each read back gone.
        steps = []
        if connected:
            steps += [
                (statement, lambda statement=statement: d.execute(_athena_sql(statement)))
                for statement in (
                    f"DROP TABLE IF EXISTS {_DB}.notes",
                    f"DROP TABLE IF EXISTS {_DB}.pets",
                    f"DROP DATABASE IF EXISTS {_DB}",
                )
            ]
            steps.append(("close the driver", d.close))
        steps += [
            (f"read back Glue database {_DB} gone", _no_database_left),
            (f"delete s3://{bucket}/{_PREFIX}/", lambda: _remove_prefix(s3, bucket)),
        ]
        await run_every_async(steps)


async def _no_database_left() -> None:
    from provisa.federation import athena

    none_remain("the run's Glue database", [db for db in athena.databases(_source()) if db == _DB])


async def _remove_prefix(s3, bucket: str) -> None:
    def keys() -> list[str]:
        found: list[str] = []
        pages = s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=f"{_PREFIX}/")
        for page in pages:
            found.extend(o["Key"] for o in page.get("Contents", []))
        return found

    for key in keys():
        s3.delete_object(Bucket=bucket, Key=key)
    none_remain(f"objects under s3://{bucket}/{_PREFIX}/", keys())


async def test_its_catalog_is_read_through_the_metadata_api(driver):
    from provisa.federation import athena

    del driver
    assert _DB in athena.databases(_source())
    listed = {t.name: t.table_format for t in athena.tables(_source(), _DB)}
    assert listed == {"pets": "hive", "notes": "iceberg"}
    assert athena.columns(_source(), _DB, "pets") == [
        ("id", "integer"),
        ("name", "text"),
        ("kind", "text"),
    ]


async def test_a_table_is_read_with_a_filter_a_parameter_and_a_limit(driver):
    result = await driver.execute(
        _pg_sql(f"SELECT name FROM {_DB}.pets WHERE kind = $1 ORDER BY id LIMIT 5", ["dog"])
    )
    assert result.rows == [("rex",), ("ada",)]


async def test_an_iceberg_table_is_inserted_updated_and_deleted(driver):
    inserted = await driver.execute(_pg_sql(f"INSERT INTO {_DB}.notes VALUES (1, 'a'), (2, 'b')"))
    assert inserted.rowcount == 2
    updated = await driver.execute(
        _pg_sql(f"UPDATE {_DB}.notes SET body = $1 WHERE id = $2", ["z", 2])
    )
    assert updated.rowcount == 1
    await driver.execute(_pg_sql(f"DELETE FROM {_DB}.notes WHERE id = 1"))
    assert (await driver.execute(_pg_sql(f"SELECT id, body FROM {_DB}.notes"))).rows == [(2, "z")]


async def test_a_result_is_read_as_arrow_with_the_values_its_rows_had(driver):
    """REQ-2194: the result file is read as Arrow, a decimal, date and timestamp as themselves."""
    from datetime import date, datetime
    from decimal import Decimal

    from provisa.executor.result import is_arrow

    result = await driver.execute(
        _athena_sql(
            "SELECT CAST(1.50 AS decimal(10, 2)) AS price, DATE '2024-01-02' AS day, "
            "TIMESTAMP '2024-01-02 03:04:05.123' AS at, CAST(NULL AS decimal(10, 2)) AS missing"
        )
    )
    assert is_arrow(result)
    assert result.rows == [
        (Decimal("1.50"), date(2024, 1, 2), datetime(2024, 1, 2, 3, 4, 5, 123000), None)
    ]


#: A budget Athena starts the statement below well within, and that the statement far outruns: it
#: counts over 10^12 generated rows and reads no table, so it bills no scan.
_BUDGET = 10.0
_OUTRUNS = (
    "SELECT count(*) FROM UNNEST(sequence(1, 10000)) AS a(x) "
    "CROSS JOIN UNNEST(sequence(1, 10000)) AS b(y) "
    "CROSS JOIN UNNEST(sequence(1, 10000)) AS c(z) WHERE x * y + z < 0"
)


async def test_a_statement_is_cancelled_in_athena_at_its_requests_deadline(driver):
    """REQ-1882: the request ends with its timeout, and Athena itself stops the statement."""
    client = driver._conn.client
    started: list[str] = []

    def _started(parsed, **_kwargs) -> None:
        started.append(parsed["QueryExecutionId"])

    def _request() -> None:
        statement = _athena_sql(_OUTRUNS)  # written before the budget starts
        with connection_loop() as request_thread:
            with pytest.raises(TimeoutError):
                with request_deadline.within(_BUDGET):
                    request_thread.run(driver.execute(statement))

    def _state(query_id: str) -> str:
        execution = client.get_query_execution(QueryExecutionId=query_id)["QueryExecution"]
        return execution["Status"]["State"]

    started_event = "after-call.athena.StartQueryExecution"
    client.meta.events.register(started_event, _started)
    try:
        await asyncio.to_thread(_request)  # a request has a thread of its own, this loop's is not
        (query_id,) = started
        ends = time.monotonic() + 30
        while (state := _state(query_id)) in ("QUEUED", "RUNNING") and time.monotonic() < ends:
            await asyncio.sleep(1)
        assert state == "CANCELLED"
    finally:
        client.meta.events.unregister(started_event, _started)
        for left in started:  # whatever failed above, the statement does not run on
            if _state(left) in ("QUEUED", "RUNNING"):
                client.stop_query_execution(QueryExecutionId=left)
    # The connection is fit for the next request.
    assert (await driver.execute(_pg_sql("SELECT 1 AS n"))).rows == [(1,)]
