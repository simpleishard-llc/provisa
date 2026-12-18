# Copyright (c) 2026 Kenneth Stott
# Canary: 43e1b200-3aad-4e78-8e53-4b046a4f2ef8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""E2E: PgFederationRuntime federates a Postgres source in place via postgres_fdw (REQ-904).

Drives the runtime object directly — the NativeEngineBackend protocol (attach_source, run/run_sync,
connection, ensure_materialize_attached) — against a stock embedded PG with the contrib FDWs built in
(on the embedded PostgreSQL with the FDW bundle staged, tests/embedded_pg.py). A green run proves
the pg engine's runtime, not just its connectors: a loopback Postgres source is imported as a foreign
schema, wrapped in a physical-named view, and a federated query returns its rows.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.local_platform,
    pytest.mark.asyncio(loop_scope="session"),
]

asyncpg = pytest.importorskip("asyncpg")

from provisa.federation.pg_runtime import PgFederationRuntime  # noqa: E402
from tests.embedded_pg import start_local_postgres  # noqa: E402
from tests.integration.test_embedded_pg_fdw_engine_e2e import _loopback_source_params  # noqa: E402
from tests.bound_statements import pg  # noqa: E402


@pytest.fixture(scope="session")
def pg_with_fdw():
    # An embedded PostgreSQL run from a private install with the product's FDW bundle staged.
    pg = start_local_postgres(fdws=True)
    yield pg
    pg.stop()


async def test_pg_runtime_federates_postgres_source(pg_with_fdw):
    server = pg_with_fdw
    dsn = server.dsn()

    # A loopback "remote" the pg runtime will attach via postgres_fdw: orders in demo_remote.
    conn = await asyncpg.connect(dsn=dsn)
    try:
        await conn.execute("CREATE SCHEMA IF NOT EXISTS demo_remote")
        await conn.execute("DROP TABLE IF EXISTS demo_remote.orders")
        await conn.execute("CREATE TABLE demo_remote.orders(id int, amount numeric)")
        await conn.execute("INSERT INTO demo_remote.orders VALUES (1,10.0),(2,20.0),(3,30.0)")
    finally:
        await conn.close()

    lp = _loopback_source_params(server)
    rt = PgFederationRuntime(engine_dsn=dsn)
    try:
        src = SimpleNamespace(
            id="ord",
            catalog="ord",
            type=SimpleNamespace(value="postgresql"),
            host=lp["host"],
            port=lp["port"],
            database=lp["database"],
            username=lp["username"],
            password="",
            federation_hints={"schema": "demo_remote"},
            schema_name="sales",
            table_name="orders",
        )
        rt.attach_source(src)

        # REQ-1730: attach_source folds catalog.schema into one schema segment
        # (live_view_schema(source.catalog, schema_name)) on this catalog-incapable engine — the
        # view lands at "ord_sales"."orders", not the source's bare native "sales"."orders".
        from provisa.compiler.naming import live_view_schema

        folded = live_view_schema(src.catalog, src.schema_name)

        res = rt.run_sync(pg(f'SELECT "id", "amount" FROM "{folded}"."orders" ORDER BY "id"'))
        assert res.column_names == ["id", "amount"]
        assert len(res.rows) == 3
        assert [r[0] for r in res.rows] == [1, 2, 3]

        # REQ-1220: ADBC zero-copy Arrow — materialized table.
        tbl = rt.run_arrow(pg(f'SELECT "id", "amount" FROM "{folded}"."orders" ORDER BY "id"'))
        assert tbl.column_names == ["id", "amount"]
        assert tbl.column("id").to_pylist() == [1, 2, 3]

        # REQ-1220: ADBC lazy record-batch stream — (schema, generator), memory-bounded.
        schema, batch_gen = rt.run_arrow_stream(
            pg(f'SELECT "id", "amount" FROM "{folded}"."orders" ORDER BY "id"')
        )
        assert schema.names == ["id", "amount"]
        import pyarrow as pa

        streamed = pa.Table.from_batches(list(batch_gen), schema=schema)
        assert streamed.column("id").to_pylist() == [1, 2, 3]

        # the materialization-store reference for a pg engine is its own database name
        assert rt.ensure_materialize_attached()  # non-empty
    finally:
        rt.close()


def _fetch_size(dsn: str, server: str) -> str | None:
    import psycopg2

    con = psycopg2.connect(dsn)
    try:
        cur = con.cursor()
        cur.execute("SELECT srvoptions FROM pg_foreign_server WHERE srvname = %s", (server,))
        options = dict(opt.split("=", 1) for opt in cur.fetchone()[0] or ())
        return options.get("fetch_size")
    finally:
        con.close()


async def test_the_foreign_server_fetches_the_setting_rows_and_an_older_one_is_altered(
    pg_with_fdw, monkeypatch
):
    """REQ-2404: a postgres_fdw server the runtime makes carries engine.pg_fdw_fetch_size; a
    server already there with another size is altered when a later start attaches the source."""
    from provisa.core import settings_registry

    dsn = pg_with_fdw.dsn()
    conn = await asyncpg.connect(dsn=dsn)
    try:
        await conn.execute("CREATE SCHEMA IF NOT EXISTS fetch_remote")
        await conn.execute("CREATE TABLE IF NOT EXISTS fetch_remote.items(id int)")
    finally:
        await conn.close()
    lp = _loopback_source_params(pg_with_fdw)
    src = SimpleNamespace(
        id="fsz",
        catalog="fsz",
        type=SimpleNamespace(value="postgresql"),
        host=lp["host"],
        port=lp["port"],
        database=lp["database"],
        username=lp["username"],
        password="",
        federation_hints={"schema": "fetch_remote"},
        schema_name="stock",
        table_name="items",
    )
    monkeypatch.setattr(settings_registry, "_frozen", None)
    for rows in ("4321", "9876"):  # the second start finds the first one's server
        monkeypatch.setenv("PROVISA_ENGINE_PG_FDW_FETCH_SIZE", rows)
        rt = PgFederationRuntime(engine_dsn=dsn)
        try:
            rt.attach_source(src)
            server = rt._engine.resolve(src).details["server"]
            assert _fetch_size(dsn, server) == rows
        finally:
            rt.close()
