# Copyright (c) 2026 Kenneth Stott
# Canary: 41c6707d-0099-4296-ba66-1d13134cde4d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""E2E: Databricks as a first-class NAMED SOURCE (REQ-987), reachable on ANY engine.

Exercises the REAL source-registration path — ``SourcePool.add`` → registry ``create_driver`` →
``configure`` (federation_hints: http_path) → ``connect`` → ``execute`` — reading a live Databricks
Delta table. This is the read-directly-then-land face: the same databricks-sql-connector connection
the Databricks federation ENGINE uses, proving the engine capability IS the source capability (no
Trino / delta_lake detour). Skipped when creds are absent (CI-safe); needs SSL_CERT_FILE pointing at
a CA bundle incl. the proxy CA in a TLS-intercepting dev environment.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import uuid
from decimal import Decimal

import pytest

from tests.env_creds import unset

pytestmark = [pytest.mark.integration, pytest.mark.requires_warehouse]

pytest.importorskip("databricks.sql", reason="databricks-sql-connector required")

_ENV = ("DATABRICKS_SERVER_HOSTNAME", "DATABRICKS_HTTP_PATH", "DATABRICKS_TOKEN")
_HAVE_CREDS = all(os.environ.get(v) for v in _ENV)
pytestmark.append(pytest.mark.skipif(not _HAVE_CREDS, reason=f"not set: {unset(*_ENV)}"))

from provisa.executor.pool import SourcePool  # noqa: E402
from tests.bound_statements import authored, bound  # noqa: E402
from tests.integration import databricks_uc  # noqa: E402
from tests.integration.databricks_values import (  # noqa: E402
    MARKER_STATEMENT,
    MARKER_VALUE,
    TYPED,
    assert_markers_unchanged,
    assert_same_value,
)
from tests.integration.databricks_warehouse import warehouse_running  # noqa: E402
from tests.integration.live_teardown import run_every, run_name  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def _warehouse_awake():
    """A suspended serverless warehouse rejects OpenSession outright -- wake it before anything in
    this module connects, and stop it again after the module however it ends, if this module
    started it (REQ-254). Module-scoped autouse: set up before, and torn down after, every other
    fixture of the module, so the stop never cuts a connection still in use."""
    with warehouse_running():
        yield


_SID = "dbx_src_e2e"
# The run's own schema (REQ-254): dropped whole after the test, never another run's.
_SCHEMA = run_name("provisa_src_e2e")
_TABLE = "widgets"


@pytest.fixture
def seeded():
    """Seed a Delta table directly, yield a ready-to-read fully-qualified name, then drop it."""
    from databricks import sql as dbsql

    from provisa.federation.databricks_tls import databricks_tls_kwargs

    conn = dbsql.connect(
        server_hostname=os.environ["DATABRICKS_SERVER_HOSTNAME"],
        http_path=os.environ["DATABRICKS_HTTP_PATH"],
        access_token=os.environ["DATABRICKS_TOKEN"],
        _socket_timeout=60,
        _retry_stop_after_attempts_count=2,
        **databricks_tls_kwargs(),
    )
    fq = f"`workspace`.`{_SCHEMA}`.`{_TABLE}`"
    try:
        cur = conn.cursor()
        try:
            cur.execute(f"CREATE SCHEMA `workspace`.`{_SCHEMA}`")
            cur.execute(f"CREATE TABLE {fq} (id BIGINT, name STRING) USING DELTA")
            cur.execute(f"INSERT INTO {fq} VALUES (1,'a'),(2,'b'),(3,'c')")
        finally:
            cur.close()
        yield fq
    finally:
        # The schema, its table with it, read back gone; then the connection (REQ-254).
        run_every(
            [
                (
                    f"drop schema workspace.{_SCHEMA}",
                    lambda: databricks_uc.drop_schema(conn, "workspace", _SCHEMA),
                ),
                ("close the connection", conn.close),
            ]
        )


@pytest.mark.asyncio
async def test_databricks_named_source_reads_through_source_pool(seeded):
    """Register Databricks as a source via the production pool path and read a Delta table."""
    pool = SourcePool()
    await pool.add(
        source_id=_SID,
        source_type="databricks",
        host=os.environ["DATABRICKS_SERVER_HOSTNAME"],
        port=443,
        database="workspace",
        user="token",
        password=os.environ["DATABRICKS_TOKEN"],
        # http_path can't ride the standard args — it comes via federation_hints → configure.
        extra={"http_path": os.environ["DATABRICKS_HTTP_PATH"]},
        made_at=0,
    )
    assert pool.has(_SID)
    assert pool.dialect_for(_SID) == "databricks"  # drives transpile of the direct-read SQL

    driver = pool.now("a test").get(_SID)
    # The test's own Databricks SQL, written from its tree for the driver (REQ-913).
    result = await driver.execute(
        authored(f"SELECT id, name FROM {seeded} ORDER BY id", "databricks", driver.bind_style)
    )
    assert result.column_names == ["id", "name"]
    assert result.rows == [(1, "a"), (2, "b"), (3, "c")]

    await driver.close()
    assert driver.is_connected is False


@pytest.fixture(scope="module")
def direct():
    """The source's direct driver, connected as the pool connects it."""
    from provisa.executor.drivers.registry import create_driver

    driver = create_driver("databricks")
    driver.configure({"http_path": os.environ["DATABRICKS_HTTP_PATH"]})
    host, token = os.environ["DATABRICKS_SERVER_HOSTNAME"], os.environ["DATABRICKS_TOKEN"]
    asyncio.run(driver.connect(host, 443, "workspace", "token", token))
    try:
        yield driver
    finally:
        asyncio.run(driver.close())


_DIRECT_TERMINALS = ["result", "stream"]


def _direct_rows(driver, sql: str, values: list, terminal: str) -> list[dict]:
    """``sql`` (PostgreSQL) written for the direct driver with ``values`` and run on it."""
    statement = bound(sql, values, style=driver.bind_style, dialect="databricks")

    async def _read() -> list[dict]:
        if terminal == "result":
            result = await driver.execute(statement)
            return [dict(zip(result.column_names, row)) for row in result.rows]
        stream = await driver.open_stream(statement)
        rows: list[dict] = []
        while batch := await stream.fetch(100):
            rows += [dict(zip(stream.column_names, row)) for row in batch]
        return rows

    return asyncio.run(_read())


@pytest.mark.parametrize("terminal", _DIRECT_TERMINALS)
def test_databricks_direct_read_keeps_marker_text_inside_strings(direct, terminal):
    """REQ-913: text that reads as a parameter comes back as written, inside a string of the
    statement and inside a bound value alike."""
    (row,) = _direct_rows(direct, MARKER_STATEMENT, [7, MARKER_VALUE], terminal)
    assert_markers_unchanged(row)


@pytest.mark.parametrize("terminal", _DIRECT_TERMINALS)
@pytest.mark.parametrize("kind", list(TYPED))
def test_databricks_direct_read_binds_a_value_of_each_kind(direct, kind, terminal):
    """REQ-913: a null, a list (empty, of texts, of a thousand numbers), a date, a decimal and a
    timestamp with a zone are read back as the value sent."""
    (row,) = _direct_rows(direct, "SELECT $1 AS v", [TYPED[kind]], terminal)
    assert_same_value(row["v"], TYPED[kind])


def test_databricks_direct_read_binds_values_over_a_table(direct, seeded):
    """REQ-913: two values, one value used in the filter, the select list and the grouping, and a
    list, over a Delta table."""
    table = seeded.replace("`", '"')
    two = f"SELECT id, name FROM {table} WHERE name <> $2 AND id > $1"
    repeated = (
        f"SELECT name || $1 AS k, count(*) AS n FROM {table} WHERE name <> $1 AND id < 3 "
        "GROUP BY name || $1"
    )
    listed = f"SELECT id FROM {table} WHERE id < $2 AND name = ANY($1)"
    many = [f"it's {n}" for n in range(1000)]
    for terminal in _DIRECT_TERMINALS:
        assert _direct_rows(direct, two, [1, "c"], terminal) == [{"id": 2, "name": "b"}]
        assert _direct_rows(direct, repeated, ["a"], terminal) == [{"k": "ba", "n": 1}]
        assert _direct_rows(direct, listed, [["a", "c"], 3], terminal) == [{"id": 1}]
        assert _direct_rows(direct, listed, [[*many, "b"], 3], terminal) == [{"id": 2}]
        assert _direct_rows(direct, listed, [[], 3], terminal) == []


#: Every kind of Python value a query can bind, beside :data:`TYPED`.
_OTHER_KINDS = {
    "text": "it's",
    "empty text": "",
    "true": True,
    "whole number": -5,
    "big whole number": 2**40,
    "float": 2.5,
    "small decimal": Decimal("0.05"),
    "zoneless timestamp": dt.datetime(2026, 1, 2, 3, 4, 5, 600),
    "list with a null": ["a", None],
    "list of numbers": [1, 2**40],
    "map": {"k": "it's"},
    "bytes": b"\x00\xff",
    "time": dt.time(3, 4, 5),
    "uuid": uuid.UUID(int=7),
}


@pytest.mark.parametrize("kind", [*TYPED, *_OTHER_KINDS])
def test_the_connector_takes_a_value_by_position_as_it_does_by_name(direct, kind):
    """REQ-913: Databricks is bound by position; the connector and the warehouse do with a value
    sent so exactly what they do with the same value sent by name."""
    value = {**TYPED, **_OTHER_KINDS}[kind]

    def _answer(conn, sql: str, parameters) -> object:
        cur = conn.cursor()
        try:
            cur.execute(sql, parameters)
            table = cur.fetchall_arrow()
        except Exception as refusal:  # noqa: BLE001 -- the refusal is the answer compared
            return type(refusal)
        finally:
            cur.close()
        return str(table.schema.field(0).type), table.column(0).to_pylist()

    with direct._pool.connection(is_broken=direct._is_broken) as conn:
        by_position = _answer(conn, "SELECT ? AS v", [value])
        by_name = _answer(conn, "SELECT :v AS v", {"v": value})
    print(f"{kind}: by position {by_position}; by name {by_name}")
    assert by_position == by_name


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
