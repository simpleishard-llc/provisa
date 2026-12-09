# Copyright (c) 2026 Kenneth Stott
# Canary: d85fb46c-a35d-4741-882b-1d2051994c72
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""E2E: ClickHouseFederationRuntime federates a file source in place (REQ-909).

Drives the runtime object directly — the NativeEngineBackend execution protocol (attach_source,
run/run_sync) — against embedded chdb (in-process ClickHouse, no server). A green run proves the
ClickHouse engine's runtime: a CSV source is mounted via a File table engine, wrapped in a physical-
named view, and a federated query returns its rows.
"""

from __future__ import annotations

import sqlite3
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.bound_statements import authored

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

chdb = pytest.importorskip("chdb")

from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime  # noqa: E402
from tests.bound_statements import ch_authored  # noqa: E402

_FILES = Path(__file__).parent.parent.parent / "demo" / "files"


def _make_sqlite(path: Path) -> None:
    """A tiny SQLite database file with one populated table — the remote of a federated read."""
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE widget (id INTEGER, name TEXT, qty INTEGER)")
    con.executemany(
        "INSERT INTO widget VALUES (?, ?, ?)",
        [(1, "sprocket", 10), (2, "gear", 20), (3, "cog", 30)],
    )
    con.commit()
    con.close()


async def test_clickhouse_runtime_federates_csv_source():
    rt = ClickHouseFederationRuntime.embedded()
    try:
        src = SimpleNamespace(
            id="cust",
            catalog="cust",
            type=SimpleNamespace(value="csv"),
            path=str(_FILES / "customers.csv"),
            schema_name="sales",
            table_name="customers",
            federation_hints={},
        )
        rt.attach_source(src)

        res = rt.run_sync(ch_authored('SELECT count(*) AS n FROM "cust_sales"."customers"'))
        assert res.rows[0][0] > 0

        rows = rt.run_sync(
            ch_authored('SELECT "id" FROM "cust_sales"."customers" ORDER BY "id" LIMIT 3')
        )
        assert len(rows.rows) == 3
    finally:
        rt.close()


async def test_detach_removes_the_live_view_and_nothing_else():
    """REQ-1912: when a table's reads move to its replica its live view is removed, so no
    statement can read the source through the engine. A table that is not a view is left alone,
    and detaching what was never attached does nothing."""
    rt = ClickHouseFederationRuntime.embedded()
    try:
        src = SimpleNamespace(
            id="cust",
            catalog="cust",
            type=SimpleNamespace(value="csv"),
            path=str(_FILES / "customers.csv"),
            schema_name="sales",
            table_name="customers",
            federation_hints={},
        )
        rt.attach_source(src)
        assert (
            rt.run_sync(ch_authored('SELECT count(*) FROM "cust_sales"."customers"')).rows[0][0] > 0
        )

        rt.detach_source(src)
        with pytest.raises(Exception, match="(?i)unknown|doesn't exist|does not exist"):
            rt.run_sync(ch_authored('SELECT count(*) FROM "cust_sales"."customers"'))
        rt.detach_source(src)  # nothing left: no error

        rt._backend.command('CREATE TABLE "cust_sales"."kept" (id Int32) ENGINE = Memory')
        rt.detach_source(
            SimpleNamespace(id="cust", catalog="cust", schema_name="sales", table_name="kept")
        )
        assert rt.run_sync(ch_authored('SELECT count(*) FROM "cust_sales"."kept"')).rows[0][0] == 0
    finally:
        rt.close()


async def test_clickhouse_runtime_federates_sqlite_source(tmp_path):
    """REQ-1178: the OOTB ClickHouse SQLite connector mounts a SQLite file via the SQLite DATABASE
    engine (auto-exposes every table) and a federated query returns its rows — no server."""
    db = tmp_path / "shop.db"
    _make_sqlite(db)
    rt = ClickHouseFederationRuntime.embedded()
    try:
        src = SimpleNamespace(
            id="shop",
            catalog="shop",
            type=SimpleNamespace(value="sqlite"),
            path=str(db),
            schema_name="inv",
            table_name="widget",
            federation_hints={},
        )
        rt.attach_source(src)

        total = rt.run_sync(ch_authored('SELECT count(*) AS n FROM "shop_inv"."widget"'))
        assert total.rows[0][0] == 3

        rows = rt.run_sync(
            ch_authored('SELECT "name" FROM "shop_inv"."widget" WHERE "qty" >= 20 ORDER BY "id"')
        )
        assert [r[0] for r in rows.rows] == ["gear", "cog"]
    finally:
        rt.close()


async def test_clickhouse_config_driven_connector_federates_sqlite(tmp_path, monkeypatch):
    """REQ-1178: a config-DECLARED ClickHouse connector (no code) for a new source_type reaches a real
    source end-to-end. A clickhouse_database descriptor drives the SQLite DATABASE engine; the runtime
    builds its engine from the same custom-connector config, so the descriptor alone grants reach."""
    db = tmp_path / "ledger.db"
    _make_sqlite(db)
    cfg = tmp_path / "custom_connectors.yaml"
    cfg.write_text(
        textwrap.dedent(
            """
            connectors:
              - engine: clickhouse
                source_type: sqlite_custom
                kind: clickhouse_database
                ch_engine: SQLite
                engine_template: "SQLite({path})"
            """
        )
    )
    monkeypatch.setenv("PROVISA_CUSTOM_CONNECTORS", str(cfg))

    rt = ClickHouseFederationRuntime.embedded()  # builds its engine AFTER the env override
    try:
        assert rt._engine.reachable("sqlite_custom")  # the descriptor granted reach — no code
        src = SimpleNamespace(
            id="ledger",
            catalog="ledger",
            type=SimpleNamespace(value="sqlite_custom"),
            path=str(db),
            schema_name="fin",
            table_name="widget",
            federation_hints={},
        )
        rt.attach_source(src)

        rows = rt.run_sync(
            ch_authored('SELECT "id", "name" FROM "ledger_fin"."widget" ORDER BY "id"')
        )
        assert [(r[0], r[1]) for r in rows.rows] == [(1, "sprocket"), (2, "gear"), (3, "cog")]
    finally:
        rt.close()


async def test_clickhouse_runtime_arrow_transport():
    """REQ-986: the ENGINE ARROW terminal returns a native pyarrow Table, no row materialization."""
    import pyarrow as pa

    rt = ClickHouseFederationRuntime.embedded()
    try:
        table = rt.run_arrow(
            ch_authored("SELECT number AS n, toString(number) AS s FROM numbers(5) ORDER BY n")
        )
        assert isinstance(table, pa.Table)
        assert table.num_rows == 5
        assert table.column_names == ["n", "s"]
        assert table.column("n").to_pylist() == [0, 1, 2, 3, 4]
    finally:
        rt.close()


async def test_clickhouse_runtime_arrow_stream_transport():
    """REQ-986: the ENGINE ARROW_STREAM terminal returns (schema, lazy RecordBatch iterator)."""
    import pyarrow as pa

    rt = ClickHouseFederationRuntime.embedded()
    try:
        schema, batches = rt.run_arrow_stream(
            ch_authored("SELECT number AS n FROM numbers(9) ORDER BY n")
        )
        assert isinstance(schema, pa.Schema)
        assert schema.names == ["n"]
        collected = list(batches)
        assert all(isinstance(b, pa.RecordBatch) for b in collected)
        assert sum(b.num_rows for b in collected) == 9
    finally:
        rt.close()


async def test_clickhouse_backend_arrow_capabilities_wired():
    """REQ-986: the engine declares ARROW/ARROW_STREAM and the backend honors both."""
    import pyarrow as pa

    from provisa.federation.clickhouse_backend import ClickHouseBackend
    from provisa.federation.engine import build_clickhouse_engine
    from provisa.federation.runtime import EngineCapability

    engine = build_clickhouse_engine()
    assert EngineCapability.ARROW in engine.capabilities
    assert EngineCapability.ARROW_STREAM in engine.capabilities

    backend = ClickHouseBackend(engine)
    state = SimpleNamespace(config=None)
    table = backend.execute_arrow(
        state, authored("SELECT number AS n FROM numbers(3)", "clickhouse")
    )
    assert isinstance(table, pa.Table)
    assert table.num_rows == 3

    schema, batches = backend.execute_stream(
        state, authored("SELECT number AS n FROM numbers(4)", "clickhouse")
    )
    assert schema.names == ["n"]
    assert sum(b.num_rows for b in batches) == 4


async def test_whether_a_table_is_landed_is_read_from_system_tables():
    """REQ-318: absent is False, landed is True, and a listing that cannot be read raises --
    never read as a table that is not there."""
    rt = ClickHouseFederationRuntime.embedded()
    try:
        # A table's DDL is reconciled before it is landed (its database too), as a replica's is.
        columns = [("id", "bigint")]
        await rt.reconcile_replica(schema="lte", table="landed", columns=columns)
        await rt.land_table(schema="lte", table="landed", columns=columns, rows=[{"id": 1}])
        assert await rt.landed_table_exists(schema="lte", table="landed") is True
        assert await rt.landed_table_exists(schema="lte", table="never") is False
        assert await rt.landed_table_exists(schema="no_such_db", table="x") is False
    finally:
        rt.close()
    with pytest.raises(Exception):  # noqa: B017 -- the engine's own error, whatever its class
        await rt.landed_table_exists(schema="lte", table="landed")
