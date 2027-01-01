# Copyright (c) 2026 Kenneth Stott
# Canary: 0e6044a7-d167-4ab1-8b4d-f4ffcf1f21a8
#
# This source code is licensed under the Business Source License 1.1
"""E2E (REQ-1998): a MotherDuck source on the DuckDB engine.

MotherDuck's extension loads on the pinned DuckDB, so the engine reads a MotherDuck table in place
(md:), and a statement joining a local DuckDB file with MotherDuck runs as one DuckDB statement on
the engine's connection (MotherDuck's dual execution). Where the extension is not staged a
MotherDuck source is a replica, landed through MotherDuck's own Postgres endpoint with the
source's token: the reader is run here as that install runs it.

Writes to the account: the land-path tests read a database of the run's own, made through the
Postgres endpoint and dropped when the run ends (tests/integration/motherduck_account.py,
scratch_database). The attach tests read MotherDuck's public sample_data share. Needs
MOTHERDUCK_API_TOKEN (tests/env_creds loads it locally; the warehouse lane's secret in CI)."""

# Requirements: REQ-1998

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import duckdb
import pyarrow as pa
import pytest

from provisa.core.models import SourceType
from tests.bound_statements import duck
from tests.integration.motherduck_account import (
    endpoint_host,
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


def test_the_duckdb_engine_attaches_motherduck():
    from provisa.federation.connector_duckdb import DuckDBMotherDuckConnector
    from provisa.federation.engine import build_engine
    from provisa.federation.strategy import Strategy, engine_attaches, federate

    engine = build_engine("duckdb")
    assert engine_attaches(engine, "motherduck")
    assert isinstance(engine.connectors["motherduck"], DuckDBMotherDuckConnector)
    assert federate(_source(token(), "my_db"), engine) is Strategy.VIRTUAL


#: MotherDuck's public sample data, as its documentation names the share.
SAMPLE_DATA = "_share/sample_data/23b0d623-1361-421d-ae77-62d701d471e6"


def _attached(source_id: str, type_: SourceType, **kw):
    return SimpleNamespace(
        id=source_id,
        type=type_,
        host="",
        port=0,
        username="",
        password="",
        database="",
        path=None,
        federation_hints={},
        mapping={},
        region=None,
        **kw,
    )


@pytest.fixture
def runtime():
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime

    rt = DuckDBFederationRuntime()
    try:
        yield rt
    finally:
        rt.close()


@pytest.fixture
def local_file(tmp_path):
    path = str(tmp_path / "local.duckdb")
    con = duckdb.connect(path)
    con.execute(
        "CREATE TABLE regions AS SELECT * FROM (VALUES (1, 'north'), (2, 'south')) t(id, name)"
    )
    con.close()
    return path


def _motherduck(table: str, schema: str):
    source = _attached(
        "md-sample",
        SourceType.motherduck,
        schema_name=schema,
        table_name=table,
    )
    source.password = token()
    source.database = SAMPLE_DATA
    return source


def test_the_duckdb_engine_reads_a_motherduck_table_in_place(runtime):
    source = _motherduck("movies", "kaggle")
    runtime.attach_source(source)
    rows = list(runtime.run_sync(duck(f"SELECT count(*) FROM {runtime._phys_name(source)}")).rows)
    assert rows[0][0] > 0


def test_a_join_of_a_local_file_and_motherduck_is_one_statement_on_the_engine(runtime, local_file):
    md = _motherduck("movies", "kaggle")
    local = _attached("local-regions", SourceType.duckdb, schema_name="main", table_name="regions")
    local.path = local_file
    runtime.attach_source(md)
    runtime.attach_source(local)
    sql = (
        f"SELECT r.name, count(*) FROM {runtime._phys_name(local)} r "
        f"CROSS JOIN (SELECT 1 FROM {runtime._phys_name(md)} LIMIT 3) m GROUP BY r.name ORDER BY 1"
    )
    rows = list(runtime.run_sync(duck(sql)).rows)
    assert rows == [("north", 3), ("south", 3)]
    plan = "\n".join(str(r[1]) for r in runtime._con.execute(f"EXPLAIN {sql}").fetchall())
    # MotherDuck plans the one statement: its operators carry where each part runs.
    assert "(L)" in plan and "(R)" in plan, plan
    # The local file is attached read-only (REQ-1997).
    with pytest.raises(duckdb.Error, match="read-only"):
        runtime._con.execute("INSERT INTO \"_src_local-regions\".main.regions VALUES (3, 'east')")


def test_a_second_motherduck_account_on_the_same_engine_is_refused_by_name(runtime):
    runtime.attach_source(_motherduck("movies", "kaggle"))
    other = _motherduck("taxi", "nyc")
    other.id = "md-other"
    other.password = "not-the-same-account"
    with pytest.raises(ValueError, match="'md-other'.*another MotherDuck account"):
        runtime.attach_source(other)


def test_a_motherduck_replica_lands_through_motherduck_s_postgres_endpoint(scratch):
    from provisa.events.motherduck_reader import make_motherduck_loader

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

    rows = asyncio.run(make_motherduck_loader()(_source(token(), scratch), _table()))
    assert sorted(r["id"] for r in rows) == list(range(1, ROWS + 1))
    assert {"id": 7, "title": "title 7"} in rows


def test_a_wrong_token_is_refused_by_the_endpoint_and_never_echoed():
    import psycopg

    from provisa.events.motherduck_reader import make_motherduck_loader

    source = _source(token(), "my_db")
    source.password = "not-a-motherduck-token"
    with pytest.raises(psycopg.OperationalError) as refused:
        asyncio.run(make_motherduck_loader()(source, _table()))
    assert "not-a-motherduck-token" not in str(refused.value)
