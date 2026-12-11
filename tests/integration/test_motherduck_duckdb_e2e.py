# Copyright (c) 2026 Kenneth Stott
# Canary: 0e6044a7-d167-4ab1-8b4d-f4ffcf1f21a8
#
# This source code is licensed under the Business Source License 1.1
"""E2E (REQ-1998): a MotherDuck source on the DuckDB engine, on the DuckDB this install pins.

MotherDuck's extension refuses the pinned DuckDB by its own version check (2.0.0: "Your DuckDB
version (v2.0.0) is not supported by MotherDuck. Please upgrade your DuckDB to v2.0.1."), so the
engine does not attach MotherDuck: a MotherDuck source is a replica, landed through MotherDuck's
own Postgres endpoint with the source's token (REQ-1998, Amended 2026-11-06, MOTHERDUCK IS A
REPLICA WHERE IT CANNOT ATTACH; MOTHERDUCK LANDS THROUGH ITS POSTGRES ENDPOINT). The guard
(tests/integration/motherduck_account.py) fails once the pinned DuckDB is one MotherDuck loads on;
the attach assertions then come back (read in place through md:, a local file joined with
MotherDuck as one statement, a second account refused by name:
``git show 1d77538936:tests/integration/test_motherduck_duckdb_e2e.py``).

Writes to the account: the land-path tests read a database of the run's own, made through the
Postgres endpoint and dropped when the run ends (tests/integration/motherduck_account.py,
scratch_database). MotherDuck's sample_data is a share, which the endpoint does not open alone
(attach_mode=single: "Invalid share URL format"), so it is not the land path's table. Needs
MOTHERDUCK_API_TOKEN (tests/env_creds loads it locally; the warehouse lane's secret in CI)."""

# Requirements: REQ-1998

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pyarrow as pa
import pytest

from provisa.core.models import SourceType
from tests.integration.motherduck_account import (
    endpoint_host,
    pinned_duckdb_refusal,
    scratch_database,
    token,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_warehouse]

#: The table of the run's scratch database the replica lands, and its registered columns.
SCHEMA, TABLE = "main", "titles"
COLUMNS = [("id", "integer"), ("title", "varchar")]
#: The rows the table holds, and the rows one batch of the replica build holds.
ROWS = 120
BATCH_ROWS = 50
CREATE = [
    f"CREATE TABLE {{db}}.{SCHEMA}.{TABLE} AS SELECT i::INTEGER AS id, 'title ' || i AS title "
    f"FROM range(1, {ROWS + 1}) t(i)"
]


@pytest.fixture(scope="module")
def scratch():
    with scratch_database(token(), CREATE) as name:
        yield name


def _source(md_token: str, database: str):
    return SimpleNamespace(
        id="md-scratch",
        type=SourceType.motherduck,
        host=endpoint_host(md_token),
        port=0,
        username="",
        password=md_token,
        database=database,
        path=None,
        federation_hints={},
        mapping={},
        region=None,
    )


def _table():
    return SimpleNamespace(
        schema_name=SCHEMA,
        table_name=TABLE,
        columns=[SimpleNamespace(name=name, native_filter_type=None) for name, _ in COLUMNS],
        landing_filter=None,
    )


def test_the_duckdb_engine_lands_motherduck_instead_of_attaching_it():
    from provisa.federation.connector_duckdb import DuckDBMotherDuckConnector
    from provisa.federation.engine import build_engine
    from provisa.federation.strategy import Strategy, engine_attaches, federate

    pinned_duckdb_refusal()
    engine = build_engine("duckdb")
    assert not engine_attaches(engine, "motherduck")
    assert engine.unreachable_reason("motherduck") is None
    connector = engine.connectors["motherduck"]
    assert not isinstance(connector, DuckDBMotherDuckConnector)
    assert not connector.reads_in_place
    assert federate(_source(token(), "my_db"), engine) is Strategy.MATERIALIZED


def test_a_motherduck_replica_lands_through_motherduck_s_postgres_endpoint(scratch):
    from provisa.events.motherduck_reader import make_motherduck_loader

    pinned_duckdb_refusal()
    replica = make_motherduck_loader().replica_source(_source(token(), scratch), _table(), COLUMNS)

    async def _batches() -> list[pa.RecordBatch]:
        return [batch async for batch in replica.batches(BATCH_ROWS)]

    batches = asyncio.run(_batches())
    # A bounded batch at a time, of the registered column types.
    assert [b.num_rows for b in batches] == [50, 50, 20]
    assert all(b.schema == pa.schema([("id", pa.int32()), ("title", pa.string())]) for b in batches)
    landed = pa.Table.from_batches(batches).sort_by("id")
    assert landed.column("id").to_pylist() == list(range(1, ROWS + 1))
    assert landed.column("title").to_pylist()[:2] == ["title 1", "title 2"]


def test_a_whole_motherduck_table_loads_through_the_postgres_endpoint(scratch):
    from provisa.events.motherduck_reader import make_motherduck_loader

    pinned_duckdb_refusal()
    rows = asyncio.run(make_motherduck_loader()(_source(token(), scratch), _table()))
    assert sorted(r["id"] for r in rows) == list(range(1, ROWS + 1))
    assert {"id": 7, "title": "title 7"} in rows


def test_a_wrong_token_is_refused_by_the_endpoint_and_never_echoed():
    import psycopg

    from provisa.events.motherduck_reader import make_motherduck_loader

    pinned_duckdb_refusal()
    source = _source(token(), "my_db")
    source.password = "not-a-motherduck-token"
    with pytest.raises(psycopg.OperationalError) as refused:
        asyncio.run(make_motherduck_loader()(source, _table()))
    assert "not-a-motherduck-token" not in str(refused.value)
