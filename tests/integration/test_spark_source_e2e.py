# Copyright (c) 2026 Kenneth Stott
# Canary: 6f1a8d42-3b7e-4c95-8e20-d5c9a7b4f163
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Spark source's driver against a real one-node Spark Connect server (REQ-2272).

The driver speaks Spark Connect itself (ExecutePlan over gRPC, Arrow answers), with no Spark
client. Against a real server it:
- reads the catalog with the statements introspection writes in the Spark dialect (SHOW SCHEMAS,
  SHOW TABLES IN, DESCRIBE) and a table's format from DESCRIBE TABLE EXTENDED;
- inserts into a Parquet table and reads the rows back as Arrow;
- names the cluster and its words when the cluster refuses a statement.

Lands on the TEST instance only: a Spark container of this run on a leased loopback port."""

# Requirements: REQ-2272

from __future__ import annotations

import asyncio
import os
import subprocess
import time

import pytest
from sqlglot import exp

import provisa.transpiler.catalog_writers  # noqa: F401  -- registers the Spark SHOW writer
from provisa.api.admin.introspect import _relation, _spark_columns, spark_described_format
from provisa.executor.drivers.spark_connect import SparkConnectDriver, SparkStatementFailed
from provisa.transpiler.bind_style import BoundStatement

pytestmark = [pytest.mark.integration]

_SPARK_IMAGE = "apache/spark:4.3.0"
_CONNECT_PORT = 15002
_SERVER_START_S = 240
_DB = "provisa_itest"


def _free_port() -> int:
    from provisa.core.port_lease import lease_ports

    (port,) = lease_ports(1)
    return port


async def _connected(address: str) -> SparkConnectDriver:
    driver = SparkConnectDriver()
    driver.configure({"cluster": address})
    await driver.connect("", 0, "", "", "")
    return driver


async def _rows(driver: SparkConnectDriver, statement: exp.Expr | str) -> list[tuple]:
    sql = statement if isinstance(statement, str) else statement.sql(dialect="spark")
    return [tuple(r) for r in (await driver.execute(BoundStatement(sql, (), None))).rows]


@pytest.fixture(scope="module")
def cluster():
    """A single-node Spark Connect server on a port of this run; its Spark Connect address."""
    port = _free_port()
    name = f"provisa-itest-spark-source-{os.getpid()}"
    subprocess.run(
        ["docker", "run", "-d", "--rm", "--memory", "3g", "--name", name,
         "-e", "SPARK_NO_DAEMONIZE=1", "-p", f"127.0.0.1:{port}:{_CONNECT_PORT}",
         _SPARK_IMAGE, "/opt/spark/sbin/start-connect-server.sh"],
        check=True,
        capture_output=True,
    )  # fmt: skip
    address = f"sc://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + _SERVER_START_S
        while True:
            try:
                driver = asyncio.run(_connected(address))
                asyncio.run(driver.close())
                break
            except SparkStatementFailed as refused:
                if time.monotonic() > deadline:
                    logs = subprocess.run(["docker", "logs", name], capture_output=True, text=True)
                    raise AssertionError(
                        f"Spark Connect did not answer within {_SERVER_START_S}s: {refused}\n"
                        f"{logs.stdout[-4000:]}{logs.stderr[-4000:]}"
                    ) from None
            time.sleep(3)
        yield address
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


async def test_the_catalog_reads_and_a_parquet_table_takes_inserts(cluster):
    driver = await _connected(cluster)
    try:
        await _rows(driver, f"CREATE DATABASE IF NOT EXISTS {_DB}")
        await _rows(
            driver,
            f"CREATE TABLE IF NOT EXISTS {_DB}.orders (id BIGINT, region STRING) USING parquet",
        )
        await _rows(driver, f"CREATE OR REPLACE VIEW {_DB}.east AS SELECT 1 AS id")

        schemas = [r[0] for r in await _rows(driver, exp.Show(this="SCHEMAS"))]
        assert _DB in schemas

        listing = exp.Show(this="TABLES", db=exp.to_identifier(_DB, quoted=True))
        tables = {r[1] for r in await _rows(driver, listing) if not r[2]}
        assert {"orders", "east"} <= tables

        described = exp.Describe(this=_relation(_DB, "orders"))
        assert list(_spark_columns(await _rows(driver, described))) == [
            ("id", "bigint"),
            ("region", "string"),
        ]

        def extended(table: str) -> exp.Describe:
            return exp.Describe(this=_relation(_DB, table), style="EXTENDED")

        assert spark_described_format(await _rows(driver, extended("orders"))) == "parquet"
        assert spark_described_format(await _rows(driver, extended("east"))) == "view"

        await _rows(driver, f"INSERT INTO {_DB}.orders VALUES (1, 'east'), (2, 'west')")
        read = await driver.execute(
            BoundStatement(f"SELECT id, region FROM {_DB}.orders ORDER BY id", (), None)
        )
        assert read.column_names == ["id", "region"]
        assert [tuple(r) for r in read.rows] == [(1, "east"), (2, "west")]
    finally:
        await driver.close()


async def test_a_refused_statement_names_the_cluster(cluster):
    driver = await _connected(cluster)
    try:
        with pytest.raises(SparkStatementFailed) as failed:
            await _rows(driver, f"SELECT * FROM {_DB}.nowhere")
        assert cluster.removeprefix("sc://") in str(failed.value)
        assert "nowhere" in str(failed.value)
    finally:
        await driver.close()
