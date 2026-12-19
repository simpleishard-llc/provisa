# Copyright (c) 2026 Kenneth Stott
# Canary: 1752a496-d179-48be-9d79-32bfd3b4b664
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-874: the delta apply path writes a SQL source's incremental rows into the replica store.

Exercises ``delta.apply_sql_delta`` end-to-end against a REAL DuckDB store at the store boundary:
the source read is stubbed (a fake ``execute_native`` returns the rows a generated SQL delta would),
and the keyed apply (``materialize_exec.apply_cdc`` over ``store_writer.store_connection``) runs for
real, so the test proves the upsert/tombstone application and the cursor advance, not a mock of them.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = [pytest.mark.integration]

pytest.importorskip("duckdb")

from provisa.core.models import DeltaConfig  # noqa: E402
from provisa.executor.result import QueryResult  # noqa: E402
from provisa.federation import delta as _delta  # noqa: E402
from tests.bound_statements import Binds  # noqa: E402

_COLS = [
    ("id", "integer"),
    ("amount", "integer"),
    ("updated_at", "integer"),
    ("_deleted", "integer"),
]
_NAMES = [n for n, _ in _COLS]


class _FakeEngine:
    """Stands in for the EngineRuntime: its ``execute_native`` returns canned rows (the delta read)
    and answers the MAX(watermark) probe, capturing the generated SQL and bound params."""

    def __init__(self, delta_rows: list[tuple], max_wm: object | None = None) -> None:
        self._delta_rows = delta_rows
        self._max_wm = max_wm
        self.last_sql: str | None = None
        self.last_params: list | None = None

    async def execute_native(self, source_pools, source_id, statement):  # noqa: ANN001
        if statement.text.strip().upper().startswith("SELECT MAX"):
            return QueryResult(rows=[(self._max_wm,)], column_names=["m"])
        self.last_sql = statement.text
        self.last_params = list(statement.values)
        return QueryResult(rows=self._delta_rows, column_names=_NAMES)


def _ctx(store: Path):
    # A PostgreSQL source's pool: the statement lowered for it, written for psycopg (%(pN)s).
    state = SimpleNamespace(source_pools=Binds("postgresql"))
    source = SimpleNamespace(id="pg")
    table = SimpleNamespace(
        table_name="orders",
        schema_name="public",
        watermark_column="updated_at",
        landing_filter=None,
        delta=DeltaConfig(apply="upsert", deletes="tombstone", tombstone_column="_deleted"),
    )
    args = SimpleNamespace(columns=_COLS, pk_columns=["id"])
    address = SimpleNamespace(schema="org_x_replicas", table="pg__public__orders")
    return state, source, table, args, address, f"duckdb:///{store}"


def _seed_replica(store: Path) -> None:
    """Create the replica schema + (empty) table, as a prior whole build would have (REQ-874: a
    delta only ever refreshes a replica that already exists)."""
    import duckdb

    con = duckdb.connect(str(store))
    try:
        con.execute('CREATE SCHEMA IF NOT EXISTS "org_x_replicas"')
        con.execute(
            'CREATE TABLE "org_x_replicas"."pg__public__orders" '
            '("id" INTEGER PRIMARY KEY, "amount" INTEGER, "updated_at" INTEGER, "_deleted" INTEGER)'
        )
    finally:
        con.close()


def _store_rows(store: Path) -> dict[int, int]:
    import duckdb

    con = duckdb.connect(str(store), read_only=True)
    try:
        rows = con.execute(
            'SELECT "id", "amount" FROM "org_x_replicas"."pg__public__orders" ORDER BY "id"'
        ).fetchall()
        return {int(r[0]): int(r[1]) for r in rows}
    finally:
        con.close()


async def _apply(engine, ctx, cursor):
    state, source, table, args, address, dsn = ctx
    return await _delta.apply_sql_delta(state, engine, source, table, args, address, cursor, dsn)


def test_delta_upserts_tombstones_and_advances_the_cursor(monkeypatch):
    import asyncio

    # REQ-2282: the rows a delta deletes are named for the table's text embeddings, which read the
    # org's model (text_runtime.rows_changed); what is named is asserted, not read from a model.
    noted: list[tuple[tuple[str, str, str], list[dict]]] = []

    async def rows_changed(_state, key, rows):
        noted.append((key, list(rows)))

    monkeypatch.setattr("provisa.vector.text_runtime.rows_changed", rows_changed)

    with tempfile.TemporaryDirectory() as d:
        store = Path(d) / "mat.duckdb"
        _seed_replica(store)
        ctx = _ctx(store)

        # First delta from the empty cursor: two inserts. The generated query binds the cursor as a
        # parameter ($1), never spliced, and selects the registered fields ordered by the watermark.
        e1 = _FakeEngine([(1, 10, 1, 0), (2, 20, 2, 0)])
        applied, cursor = asyncio.run(_apply(e1, ctx, 0))
        assert applied == 2
        assert cursor == 2  # max(updated_at)
        assert e1.last_params == [0]
        assert e1.last_sql is not None
        assert '"updated_at" > %(p1)s' in e1.last_sql and 'ORDER BY "updated_at"' in e1.last_sql
        assert _store_rows(store) == {1: 10, 2: 20}

        # Second delta: id=2 updated (upsert), id=1 tombstoned (deleted). One transaction.
        e2 = _FakeEngine([(2, 25, 3, 0), (1, 0, 4, 1)])
        applied, cursor = asyncio.run(_apply(e2, ctx, cursor))
        assert applied == 2
        assert cursor == 4
        assert _store_rows(store) == {2: 25}  # id=1 gone, id=2 updated
        assert [(key, [row["id"] for row in rows]) for key, rows in noted] == [
            (("pg", "public", "orders"), [1])
        ]

        # Fresh read: empty result is a no-op that keeps the cursor and the store unchanged.
        e3 = _FakeEngine([])
        applied, cursor = asyncio.run(_apply(e3, ctx, cursor))
        assert (applied, cursor) == (0, 4)
        assert _store_rows(store) == {2: 25}


def test_source_max_watermark_reads_the_current_max():
    import asyncio

    state, source, table, _args, _addr, _dsn = _ctx(Path("/unused"))
    engine = _FakeEngine([], max_wm=99)
    assert asyncio.run(_delta.source_max_watermark(state, engine, source, table)) == 99
    engine_empty = _FakeEngine([], max_wm=None)
    assert asyncio.run(_delta.source_max_watermark(state, engine_empty, source, table)) is None


# -- REQ-926: rows deleted at the source, with a real PostgreSQL source and a real PostgreSQL store --


@pytest.fixture
def two_databases():
    """A source database and a store database of this test's own on the lane's PostgreSQL:
    ``(connection arguments, source name, store name)``."""
    import os
    import uuid

    import psycopg

    at = {
        "host": os.environ.get("PG_HOST", "localhost"),
        "port": int(os.environ.get("PG_PORT", "5432")),
        "user": os.environ.get("PG_USER", "provisa"),
        "password": os.environ.get("PG_PASSWORD", "provisa"),
    }
    names = [f"faithful_{side}_{uuid.uuid4().hex[:8]}" for side in ("source", "store")]
    home = os.environ.get("PG_DATABASE", "provisa")
    with psycopg.connect(**at, dbname=home, autocommit=True) as admin:
        for name in names:
            admin.execute(f'CREATE DATABASE "{name}"')
    try:
        yield at, *names
    finally:
        with psycopg.connect(**at, dbname=home, autocommit=True) as admin:
            for name in names:
                admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


_WIDE = [
    ("tenant", "uuid"),
    ("code", "text"),
    ("id", "bigint"),
    ("amount", "integer"),
    ("updated_at", "timestamptz"),
]
_SEED = (
    "SELECT md5((i % 3)::text)::uuid AS tenant, CASE WHEN i % 2 = 0 THEN 'a' ELSE 'B' END || i AS "
    "code, i::bigint AS id, i AS amount, TIMESTAMPTZ '2026-01-01 00:00:00+00' + i * INTERVAL "
    "'1 second' AS updated_at FROM generate_series(1, {rows}) AS i"
)


async def _delta_refresh(two_databases, key: list[str], rows: int, change: str) -> dict:
    """A copy of ``rows`` rows keyed by ``key``, built whole, then refreshed by the table's delta
    after ``change`` ran at the source: what the refresh counted, the statements it sent, the
    seconds it took, and the rows each side holds that the other does not."""
    import time

    import psycopg

    from provisa.executor.pool import SourcePool

    at, source_db, store_db = two_databases
    seed = _SEED.format(rows=rows)
    with psycopg.connect(**at, dbname=source_db, autocommit=True) as source:
        source.execute(f"CREATE TABLE orders AS {seed}")
        source.execute(f"ALTER TABLE orders ADD PRIMARY KEY ({', '.join(key)})")
        (cursor,) = source.execute("SELECT MAX(updated_at) FROM orders").fetchone() or (None,)
        source.execute(change)
    with psycopg.connect(**at, dbname=store_db, autocommit=True) as store:
        store.execute('CREATE SCHEMA "org_x_replicas"')
        store.execute(f'CREATE TABLE "org_x_replicas"."pg__public__orders" AS {seed}')
        store.execute(
            f'ALTER TABLE "org_x_replicas"."pg__public__orders" ADD PRIMARY KEY ({", ".join(key)})'
        )

    pools = SourcePool()
    await pools.add(
        "pg", "postgresql", at["host"], at["port"], source_db, at["user"], at["password"], made_at=0
    )
    sent: list[tuple[str, int]] = []

    class _Engine:
        async def execute_native(self, source_pools, source_id, statement):  # noqa: ANN001
            result = await source_pools.execute(source_id, statement)
            sent.append((statement.text, len(result.rows)))
            return result

    table = SimpleNamespace(
        table_name="orders",
        schema_name="public",
        watermark_column="updated_at",
        landing_filter=None,
        delta=DeltaConfig(),
    )
    started = time.monotonic()
    try:
        applied, _ = await _delta.apply_sql_delta(
            SimpleNamespace(source_pools=pools),
            _Engine(),
            SimpleNamespace(id="pg"),
            table,
            SimpleNamespace(columns=_WIDE, pk_columns=key),
            SimpleNamespace(schema="org_x_replicas", table="pg__public__orders"),
            cursor,
            f"postgresql+psycopg://{at['user']}:{at['password']}@{at['host']}:{at['port']}/{store_db}",
        )
        seconds = time.monotonic() - started
    finally:
        await pools.close_all()
    with psycopg.connect(**at, dbname=source_db) as source:
        there = set(source.execute("SELECT * FROM orders").fetchall())
    with psycopg.connect(**at, dbname=store_db) as store:
        here = set(store.execute('SELECT * FROM "org_x_replicas"."pg__public__orders"').fetchall())
    return {"applied": applied, "sent": sent, "seconds": seconds, "differ": there ^ here}


@pytest.mark.parametrize(
    "key", [["id"], ["code"], ["tenant", "id"], ["tenant", "updated_at"]], ids="-".join
)
async def test_a_refresh_leaves_the_copy_holding_what_its_source_holds(two_databases, key):
    """An edit, a delete and an insert since the last build, by keys of every kind."""
    done = await _delta_refresh(
        two_databases,
        key,
        5000,
        "DELETE FROM orders WHERE id IN (3, 2500, 4999); "
        "INSERT INTO orders SELECT tenant, 'new', 5001, 1, TIMESTAMPTZ '2027-01-01 00:00:00+00' "
        "FROM orders WHERE id = 1; "
        "UPDATE orders SET amount = -1, updated_at = TIMESTAMPTZ '2027-01-02 00:00:00+00' "
        "WHERE id = 10",
    )
    # Two changed rows and three deleted. An edit of a column of the key is a delete of one key
    # and an insert of another.
    assert done["applied"] == (6 if "updated_at" in key else 5)
    assert done["differ"] == set()


async def test_the_comparison_of_a_million_keys(two_databases):
    """Three rows of 1,000,000 deleted: the counts, the counts of 500 ranges, then the keys of the
    three ranges that differ, never the whole table's."""
    done = await _delta_refresh(
        two_databases, ["id"], 1_000_000, "DELETE FROM orders WHERE id IN (7, 500000, 999000)"
    )
    print(f"1,000,000 keys compared in {done['seconds']:.2f}s")
    assert done["applied"] == 3 and done["differ"] == set()
    # the delta, the count, the range counts, the keys of three ranges of 2000, the three by value
    assert [rows for _, rows in done["sent"]] == [0, 1, 500, 5997, 0]
