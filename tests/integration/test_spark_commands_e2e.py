# Copyright (c) 2026 Kenneth Stott
# Canary: 4d7a1c93-e620-4b8f-95d1-0c3f7e2b6a18
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Spark cluster's procedures and maintenance statements as commands, on real clusters (REQ-2275).

- Delta's OPTIMIZE, VACUUM and RESTORE on the demo's own cluster (``demo_spark``, Spark 4.3 with
  Delta Lake's pinned jars).
- Iceberg's system procedures on a Spark 4.1 container with Iceberg's pinned runtime: Iceberg
  publishes none for Spark 4.3, and the one for 4.1 does not load there.

Each is offered for the table it applies to with its typed parameters, registered as the mutation it
is, refused to a role without its grant, and changes the table when it is run.

Lands on the TEST instance only: each cluster is this run's own, under a temp directory or in a
container of this run on a leased loopback port, and is removed at its end."""

# Requirements: REQ-2275

from __future__ import annotations

import asyncio
import os
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from provisa.api.admin.actions_router import FunctionInput, _as_source_operation
from provisa.api.data.action_exec import invoke_tracked_function
from provisa.api.errors import ApiError
from provisa.audit.context import audit_identity_scope
from provisa.core import demo_spark
from provisa.executor import source_operation as ops
from provisa.executor.drivers.spark_connect import SparkConnectDriver, SparkStatementFailed
from provisa.executor.pool import SourcePool
from provisa.transpiler.bind_style import BoundStatement

pytestmark = [pytest.mark.integration]

_SRC = "lake"
_DB = "provisa_itest"

#: Iceberg's newest runtime, with the SHA-256 Maven Central publishes for it, and the Spark it is
#: built for.
_ICEBERG = demo_spark.Jar(
    "org/apache/iceberg/iceberg-spark-runtime-4.1_2.13/1.12.0/"
    "iceberg-spark-runtime-4.1_2.13-1.12.0.jar",
    "3123c3798af642dd537230923548e013ef41cc28b6626e5225808cf5670a0f82",
)
_ICEBERG_SPARK_IMAGE = "apache/spark:4.1.4"
_CONNECT_PORT = 15002
_SERVER_START_S = 240


async def _connected(address: str) -> None:
    driver = SparkConnectDriver()
    driver.configure({"cluster": address})
    await driver.connect("", 0, "", "", "")
    await driver.close()


def _await_server(address: str, container: str) -> None:
    deadline = time.monotonic() + _SERVER_START_S
    while True:
        try:
            asyncio.run(_connected(address))
            return
        except SparkStatementFailed as refused:
            if time.monotonic() > deadline:
                logs = subprocess.run(["docker", "logs", container], capture_output=True, text=True)
                raise AssertionError(
                    f"Spark Connect did not answer within {_SERVER_START_S}s: {refused}\n"
                    f"{logs.stdout[-4000:]}{logs.stderr[-4000:]}"
                ) from None
        time.sleep(3)


@pytest.fixture(scope="module")
def delta_cluster(tmp_path_factory):
    """The demo's cluster under a directory of this run; its Spark Connect address."""
    running = demo_spark.start(tmp_path_factory.mktemp("delta-cluster"))
    try:
        yield running.address
    finally:
        demo_spark.stop_process(running.process)


@pytest.fixture(scope="module")
def iceberg_cluster(tmp_path_factory):
    """A single-node Spark Connect server whose catalog is Iceberg's; its Spark Connect address."""
    from provisa.core.port_lease import lease_ports

    jars: Path = tmp_path_factory.mktemp("iceberg-jars")
    jar = demo_spark.download(jars / _ICEBERG.name, url=_ICEBERG.url, sha256=_ICEBERG.sha256)
    jar.chmod(0o644)  # read by the container's own user
    jars.chmod(0o755)
    (port,) = lease_ports(1)
    name = f"provisa-itest-spark-commands-{os.getpid()}"
    settings = (
        "spark.sql.extensions=org.apache.iceberg.spark.extensions.IcebergSparkSessionExtensions",
        "spark.sql.defaultCatalog=lake",
        "spark.sql.catalog.lake=org.apache.iceberg.spark.SparkCatalog",
        "spark.sql.catalog.lake.type=hadoop",
        "spark.sql.catalog.lake.warehouse=/tmp/lake",
    )
    subprocess.run(
        ["docker", "run", "-d", "--rm", "--memory", "3g", "--name", name,
         "-e", "SPARK_NO_DAEMONIZE=1", "-p", f"127.0.0.1:{port}:{_CONNECT_PORT}",
         "-v", f"{jar}:/opt/lake/{jar.name}:ro",
         _ICEBERG_SPARK_IMAGE, "/opt/spark/sbin/start-connect-server.sh",
         "--jars", f"/opt/lake/{jar.name}",
         *(part for setting in settings for part in ("--conf", setting))],
        check=True,
        capture_output=True,
    )  # fmt: skip
    address = f"sc://127.0.0.1:{port}"
    try:
        _await_server(address, name)
        yield address
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


async def _source(address: str, monkeypatch) -> SimpleNamespace:
    """A process holding one Spark source on the cluster at ``address``."""
    pool = SourcePool()
    await pool.add(_SRC, "spark", "", 0, "", "", "", extra={"cluster": address})
    state = SimpleNamespace(
        multitenancy=False,
        source_types={_SRC: "spark"},
        source_pools=pool,
        tables=[],
        tracked_functions={},
        roles={
            role: {
                "id": role,
                "capabilities": ["write", "command_execution"],
                "domain_access": ["*"],
            }
            for role in ("steward", "guest")
        },
    )
    monkeypatch.setattr("provisa.api.app.state", state)
    return state


async def _sql(state, sql: str) -> list[tuple]:
    result = await state.source_pools.execute(_SRC, BoundStatement(sql, (), None))
    return [tuple(row) for row in result.rows]


async def _table_of_two_writes(state, table: str, provider: str) -> None:
    await _sql(state, f"CREATE DATABASE IF NOT EXISTS {_DB}")
    await _sql(state, f"CREATE TABLE {_DB}.{table} (id BIGINT, region STRING) USING {provider}")
    await _sql(state, f"INSERT INTO {_DB}.{table} VALUES (1, 'east')")
    await _sql(state, f"INSERT INTO {_DB}.{table} VALUES (2, 'west')")


async def _ids(state, table: str) -> list[int]:
    return [row[0] for row in await _sql(state, f"SELECT id FROM {_DB}.{table} ORDER BY id")]


async def _offered(state) -> dict[str, ops.Operation]:
    offered = await ops.offered_operations(state, _SRC, _DB)
    assert offered is not None
    return {op.name: op for op in offered}


async def _registered(state, name: str, operation: str) -> None:
    """``operation`` registered as the command ``name``, granted to the steward alone."""
    form = FunctionInput(name=name, sourceId=_SRC, schemaName=_DB, functionName=operation)
    await _as_source_operation(form)
    assert (form.implKind, form.kind) == ("source_operation", "mutation")
    state.tracked_functions[name] = {
        "name": name,
        "source_id": form.sourceId,
        "schema_name": form.schemaName,
        "function_name": form.functionName,
        "impl_kind": form.implKind,
        "kind": form.kind,
        "arguments": form.arguments,
        "visible_to": ["steward"],
        "writable_by": ["steward"],
    }


async def test_deltas_statements_are_offered_and_run_on_a_delta_table(delta_cluster, monkeypatch):
    state = await _source(delta_cluster, monkeypatch)
    try:
        await _table_of_two_writes(state, "orders", "delta")
        await _sql(state, f"CREATE TABLE {_DB}.plain (id BIGINT) USING parquet")

        offered = await _offered(state)
        assert sorted(n for n in offered if n.endswith(".orders")) == [
            "optimize.orders",
            "restore.orders",
            "vacuum.orders",
        ]
        assert not [n for n in offered if n.endswith(".plain")]
        assert [(a["name"], a["type"]) for a in offered["restore.orders"].declared] == [
            ("version", "bigint"),
            ("timestamp", "timestamp"),
        ]
        for verb in ("optimize", "vacuum", "restore"):
            await _registered(state, verb, f"{verb}.orders")

        (optimized,) = await invoke_tracked_function(
            "optimize", {"zorder_by": ["id"]}, state, "steward"
        )
        assert optimized["metrics"]["numFilesRemoved"] == 2

        await invoke_tracked_function("vacuum", {"retain_hours": 200}, state, "steward")
        assert await _ids(state, "orders") == [1, 2]

        # Version 1 is the first insert.
        await invoke_tracked_function("restore", {"version": 1}, state, "steward")
        assert await _ids(state, "orders") == [1]

        history = await state.source_pools.execute(
            _SRC, BoundStatement(f"DESCRIBE HISTORY {_DB}.orders", (), None)
        )
        done = {row[history.column_names.index("operation")] for row in history.rows}
        assert {"OPTIMIZE", "VACUUM END", "RESTORE"} <= done

        with pytest.raises(ApiError) as ungranted:
            await invoke_tracked_function("restore", {"version": 2}, state, "guest")
        assert ungranted.value.code == "functions.unknown_command"
        assert await _ids(state, "orders") == [1]

        with pytest.raises(ApiError) as refused:
            await invoke_tracked_function("restore", {"version": 99}, state, "steward")
        assert refused.value.code == "functions.remote_refused"
        assert "DELTA_CANNOT_RESTORE_TABLE_VERSION" in str(refused.value.detail)
    finally:
        await state.source_pools.close_all()


async def test_icebergs_procedures_are_offered_and_run_on_an_iceberg_table(
    iceberg_cluster, monkeypatch
):
    state = await _source(iceberg_cluster, monkeypatch)
    try:
        await _table_of_two_writes(state, "events", "iceberg")

        offered = await _offered(state)
        assert {
            "expire_snapshots.events",
            "rewrite_data_files.events",
            "rollback_to_snapshot.events",
        } <= set(offered)
        assert not {n for n in offered if n.startswith(("optimize.", "migrate.", "add_files."))}
        assert ("retain_last", "integer") in [
            (a["name"], a["type"]) for a in offered["expire_snapshots.events"].declared
        ]
        for verb in ("expire_snapshots", "rewrite_data_files", "rollback_to_snapshot"):
            await _registered(state, verb, f"{verb}.events")

        (rewritten,) = await invoke_tracked_function(
            "rewrite_data_files", {"options": {"min-input-files": "2"}}, state, "steward"
        )
        assert rewritten["rewritten_data_files_count"] == 2
        assert await _ids(state, "events") == [1, 2]

        snapshots = f"SELECT snapshot_id FROM {_DB}.events.snapshots ORDER BY committed_at"
        first, *later = [row[0] for row in await _sql(state, snapshots)]
        assert len(later) == 2

        with pytest.raises(ApiError) as ungranted:
            await invoke_tracked_function(
                "rollback_to_snapshot", {"snapshot_id": first}, state, "guest"
            )
        assert ungranted.value.code == "functions.unknown_command"
        assert await _ids(state, "events") == [1, 2]

        # A 64-bit id arrives from GraphQL as text.
        await invoke_tracked_function(
            "rollback_to_snapshot", {"snapshot_id": str(first)}, state, "steward"
        )
        assert await _ids(state, "events") == [1]

        await invoke_tracked_function(
            "expire_snapshots",
            {"older_than": "2100-01-01 00:00:00", "retain_last": 1, "snapshot_ids": later},
            state,
            "steward",
        )
        assert [row[0] for row in await _sql(state, snapshots)] == [first]
        assert await _ids(state, "events") == [1]
    finally:
        await state.source_pools.close_all()


async def test_a_statement_runs_as_the_caller(delta_cluster, monkeypatch):
    """The caller is the request's Spark Connect user, whose session is their own: a temporary view
    they made is there for their next statement and not for the source's."""
    state = await _source(delta_cluster, monkeypatch)
    try:
        driver = state.source_pools.get(_SRC)
        mine = BoundStatement("CREATE TEMPORARY VIEW mine AS SELECT 7 AS n", (), None)
        await driver.execute_as(mine, "ana@example.com")
        read = BoundStatement("SELECT n FROM mine", (), None)
        assert [tuple(r) for r in (await driver.execute_as(read, "ana@example.com")).rows] == [(7,)]
        with pytest.raises(SparkStatementFailed, match="TABLE_OR_VIEW_NOT_FOUND"):
            await driver.execute(read)

        await _table_of_two_writes(state, "audited", "delta")
        with audit_identity_scope("ana@example.com", "http"):
            await ops.call_operation(state, _SRC, "optimize.audited", {}, _DB)
        assert await _ids(state, "audited") == [1, 2]
    finally:
        await state.source_pools.close_all()
