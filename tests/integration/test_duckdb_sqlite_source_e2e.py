# Copyright (c) 2026 Kenneth Stott
# Canary: a60d05f0-adff-4046-9898-7bbef027b105
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""E2E: a SQLite source on the DuckDB engine, queried over GraphQL.

Answers the question end-to-end, through the real HTTP GraphQL interface (not SQL):

  * federation engine   — DuckDB (``PROVISA_ENGINE=duckdb``)
  * data source         — a SQLite file (``inquiries.sqlite``), federated in place by the
                          DuckDB sqlite connector (``Mechanism.ATTACH_RW``)
  * control plane       — a PostgreSQL database of the server's own (REQ-2014), into which the
                          source is CONSUMED (registered)
  * materialize store   — DuckDB (``materialize_store_url=duckdb:///...``)

A real Provisa server is booted with exactly that wiring; the SQLite source is then queried
by POSTing a GraphQL query to ``/data/graphql`` and asserting GraphQL-shaped rows come back.
The dedicated server + its SQLite/DuckDB files are torn down afterwards.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

pytest.importorskip("duckdb")

_ISOLATED_ORG = "duckdb_sqlite_cp"
_CONFIG = "tests/fixtures/duckdb_sqlite_config.yaml"


@pytest_asyncio.fixture(scope="module")
async def duckdb_sqlite_server():
    """A dedicated Provisa server: DuckDB engine, SQLite control plane, DuckDB materialize store."""
    from tests.integration.isolated_server import IsolatedServer

    store_dir = tempfile.TemporaryDirectory()
    store_url = f"duckdb:///{Path(store_dir.name) / 'materialize.duckdb'}"
    server = IsolatedServer(
        _ISOLATED_ORG,
        engine="duckdb",
        config=_CONFIG,
        control_plane="own",
        materialize_store_url=store_url,
    )
    server.start()
    try:
        yield server
    finally:
        server.stop_process()
        store_dir.cleanup()


async def test_sqlite_source_queryable_over_graphql_on_duckdb(duckdb_sqlite_server):
    server = duckdb_sqlite_server

    async with httpx.AsyncClient(base_url=server.base_url, timeout=60.0) as client:
        # Sanity: the server is up (SQLite control plane + DuckDB engine booted, no Postgres).
        health = await client.get("/health")
        assert health.status_code == 200

        # Query the SQLite source THROUGH GRAPHQL (not SQL): the DuckDB engine ATTACHes the
        # sqlite file and the request is served by the real /data/graphql pipeline.
        resp = await client.post(
            "/data/graphql",
            json={"query": "{ inquiries { petId userId status } }"},
        )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "errors" not in body or not body["errors"], body
    rows = body["data"]["inquiries"]
    assert isinstance(rows, list) and len(rows) > 0
    first = rows[0]
    # GraphQL-shaped result — keyed by the camelCase field names, not raw SQL columns.
    assert {"petId", "userId", "status"} <= set(first)


async def test_sqlite_time_column_compares_as_a_timestamp(duckdb_sqlite_server):
    # The file declares submitted_at TIMESTAMP and the config registers it timestamp, so a filter
    # compares instants, not text: '2025-10-20 09:30:00' (inquiry 17) is on or after
    # 2025-10-20T00:00:00, which a varchar comparison (' ' sorts before 'T') would drop.
    async with httpx.AsyncClient(base_url=duckdb_sqlite_server.base_url, timeout=60.0) as client:
        resp = await client.post(
            "/data/graphql",
            json={
                "query": '{ inquiries(where: {submittedAt: {gte: "2025-10-20T00:00:00"}}, '
                "order_by: [{id: asc}]) { id submittedAt } }"
            },
        )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "errors" not in body or not body["errors"], body
    assert [r["id"] for r in body["data"]["inquiries"]] == [14, 17, 21]


async def _inquiries(server, arguments: str) -> dict:
    async with httpx.AsyncClient(base_url=server.base_url, timeout=60.0) as client:
        resp = await client.post(
            "/data/graphql", json={"query": "{ inquiries%s { id } }" % arguments}
        )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_a_sample_keeps_its_percentage_of_the_rows_on_duckdb(duckdb_sqlite_server):
    # REQ-478: sample is a percentage. 100 keeps every row; 50 keeps some and not all of them
    # (each row independently: with at least 20 rows, none or all is under one in a million).
    every = [r["id"] for r in (await _inquiries(duckdb_sqlite_server, ""))["data"]["inquiries"]]
    assert len(every) >= 20
    whole = (await _inquiries(duckdb_sqlite_server, "(sample: 100)"))["data"]["inquiries"]
    assert sorted(r["id"] for r in whole) == sorted(every)
    half = (await _inquiries(duckdb_sqlite_server, "(sample: 50)"))["data"]["inquiries"]
    assert 0 < len(half) < len(every)
    assert {r["id"] for r in half} <= set(every)


@pytest.mark.parametrize("value", ["0", "150"])
async def test_a_sample_outside_its_range_is_a_graphql_error(duckdb_sqlite_server, value):
    # REQ-478: refused naming the argument, never an empty answer or a server error.
    body = await _inquiries(duckdb_sqlite_server, f"(sample: {value})")
    assert "data" not in body or not body.get("data"), body
    (error,) = body["errors"]
    assert error["message"].startswith("sample is a percentage of the rows"), body
    assert f"got {value}" in error["message"], body
