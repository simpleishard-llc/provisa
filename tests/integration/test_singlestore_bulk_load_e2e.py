# Copyright (c) 2026 Kenneth Stott
# Canary: dac2804b-0781-449c-b158-805169e5b990
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""E2E (REQ-990): a SingleStore materialization store bulk-loads through streaming LOAD DATA LOCAL
INFILE — the ingest-only land path (SingleStore has no in-place external scan). Exercises the real
Connection.bulk_copy on a live SingleStore via the singlestoredb SQLAlchemy dialect, proving a mixed
-type row set round-trips byte-for-byte (NULL distinct from empty string, JSON/Decimal/datetime and
tab/newline/backslash exact) and that the row count is exact. Runs only in the warehouse lane where
.env creds load; a skip there is a failure (tests/skip_is_failure.py)."""

# Requirements: REQ-990

from __future__ import annotations

import datetime
import decimal
import os
from urllib.parse import quote_plus

import pytest
from sqlalchemy import JSON, Column, DateTime, Integer, MetaData, Numeric, String, Table

from tests.env_creds import unset

pytestmark = [pytest.mark.integration, pytest.mark.requires_warehouse]

pytest.importorskip("singlestoredb", reason="singlestoredb client required")
pytest.importorskip("sqlalchemy_singlestoredb", reason="sqlalchemy-singlestoredb dialect required")

_ENV = (
    "SINGLESTORE_HOST",
    "SINGLESTORE_PORT",
    "SINGLESTORE_USERNAME",
    "SINGLESTORE_PASSWORD",
    "SINGLESTORE_DATABASE",
)
_HAVE_CREDS = all(os.environ.get(v) for v in _ENV)
pytestmark.append(pytest.mark.skipif(not _HAVE_CREDS, reason=f"not set: {unset(*_ENV)}"))

from provisa.core.database import Database, create_engine_from_url  # noqa: E402

_TABLE = "__provisa_ss_bulk_e2e"


def _dsn() -> str:
    e = {v: os.environ[v] for v in _ENV}
    return (
        f"singlestoredb://{e['SINGLESTORE_USERNAME']}:{quote_plus(e['SINGLESTORE_PASSWORD'])}"
        f"@{e['SINGLESTORE_HOST']}:{e['SINGLESTORE_PORT']}/{e['SINGLESTORE_DATABASE']}"
    )


def _table() -> Table:
    return Table(
        _TABLE,
        MetaData(),
        Column("id", Integer, primary_key=True),
        Column("name", String(128)),
        Column("amount", Numeric(18, 6)),
        Column("ts", DateTime),
        Column("payload", JSON),
        Column("note", String(255)),
    )


_ROWS = [
    {
        "id": 1,
        "name": "plain",
        "amount": decimal.Decimal("12.345678"),
        "ts": datetime.datetime(2026, 1, 2, 3, 4, 5),
        "payload": {"a": 1, "b": [1, 2]},
        "note": "ok",
    },
    {  # empty string vs NULL, extreme decimal
        "id": 2,
        "name": "",
        "amount": decimal.Decimal("0.000001"),
        "ts": datetime.datetime(2026, 12, 31, 23, 59, 59),
        "payload": {"x": "y"},
        "note": None,
    },
    {  # tab/newline/backslash and unicode, NULL amount/ts/payload
        "id": 3,
        "name": "tab\tnew\nline\\back",
        "amount": None,
        "ts": None,
        "payload": None,
        "note": "unicode: café",
    },
]


async def test_singlestore_bulk_copy_streams_load_data_and_round_trips():
    engine = create_engine_from_url(_dsn())
    db = Database(engine, name="singlestore")
    table = _table()
    async with db.acquire() as conn:
        assert conn.capabilities.dialect == "singlestoredb"
        await conn.execute(f"DROP TABLE IF EXISTS `{_TABLE}`")
        await conn.execute(
            f"CREATE TABLE `{_TABLE}` (id INT PRIMARY KEY, name VARCHAR(128), "
            f"amount DECIMAL(18,6), ts DATETIME, payload JSON, note VARCHAR(255))"
        )
        try:
            n = await conn.bulk_copy(table, _ROWS)
            assert n == len(_ROWS)
            got = await conn.fetch(
                f"SELECT id, name, amount, ts, payload, note FROM `{_TABLE}` ORDER BY id"
            )
            assert len(got) == len(_ROWS)
            by_id = {dict(r)["id"]: dict(r) for r in got}

            # NULL stays distinct from an empty string
            assert by_id[2]["name"] == ""
            assert by_id[2]["note"] is None
            assert by_id[3]["amount"] is None and by_id[3]["ts"] is None

            # exact values
            assert decimal.Decimal(str(by_id[1]["amount"])) == decimal.Decimal("12.345678")
            assert decimal.Decimal(str(by_id[2]["amount"])) == decimal.Decimal("0.000001")
            assert by_id[3]["name"] == "tab\tnew\nline\\back"
            assert by_id[3]["note"] == "unicode: café"

            import json as _json

            def _obj(v):
                return _json.loads(v) if isinstance(v, (str, bytes)) else v

            assert _obj(by_id[1]["payload"]) == {"a": 1, "b": [1, 2]}
            assert by_id[3]["payload"] is None
        finally:
            await conn.execute(f"DROP TABLE IF EXISTS `{_TABLE}`")


_ENGINE_COLUMNS = [("id", "integer"), ("name", "varchar"), ("payload", "json")]
_ENGINE_ROWS = [
    {"id": 1, "name": "tab\tnew\nline\\back", "payload": {"a": [1, 2]}},
    {"id": 2, "name": "", "payload": None},
    {"id": 3, "name": None, "payload": {"x": "y"}},
]


def _engine_rows(sa_engine, table: str) -> dict[int, dict]:
    import json as _json

    from sqlalchemy import text

    with sa_engine.connect() as conn:
        got = conn.execute(text(f"SELECT id, name, payload FROM `{table}` ORDER BY id")).mappings()
        out = {}
        for r in got:
            payload = r["payload"]
            out[r["id"]] = {
                "name": r["name"],
                "payload": _json.loads(payload) if isinstance(payload, (str, bytes)) else payload,
            }
        return out


def _drop(sa_engine, *tables: str) -> None:
    from sqlalchemy import text

    with sa_engine.begin() as conn:
        for t in tables:
            conn.execute(text(f"DROP TABLE IF EXISTS `{t}`"))


async def test_engine_runtime_replace_land_streams_load_data_and_round_trips():
    """SingleStore as the ENGINE's own store: the runtime's REPLACE land (delete + bulk insert in
    one transaction) streams LOAD DATA, and a second REPLACE leaves exactly the second rows."""
    from provisa.federation.sqlalchemy_runtime import SqlAlchemyFederationRuntime

    runtime = SqlAlchemyFederationRuntime(url=_dsn())
    db_name = os.environ["SINGLESTORE_DATABASE"]
    table = "__provisa_ss_engine_land_e2e"
    _drop(runtime._sa, table)
    try:
        await runtime.land_table(
            schema=db_name,
            table=table,
            columns=_ENGINE_COLUMNS,
            rows=_ENGINE_ROWS,
            change_signal="ttl",
            shape="replace",
        )
        got = _engine_rows(runtime._sa, table)
        assert set(got) == {1, 2, 3}
        assert got[1] == {"name": "tab\tnew\nline\\back", "payload": {"a": [1, 2]}}
        assert got[2] == {"name": "", "payload": None}  # empty string distinct from NULL
        assert got[3] == {"name": None, "payload": {"x": "y"}}

        await runtime.land_table(
            schema=db_name,
            table=table,
            columns=_ENGINE_COLUMNS,
            rows=_ENGINE_ROWS[:1],
            change_signal="ttl",
            shape="replace",
        )
        assert set(_engine_rows(runtime._sa, table)) == {1}
    finally:
        _drop(runtime._sa, table)


def test_replica_build_target_streams_load_data_and_swaps():
    """SingleStore as the ENGINE's own store: a replica build writes its batches through LOAD DATA
    into the build table and swaps it in (rows in one transaction). Driven on the target's own
    synchronous steps against the instance's one database: the shared tier grants no CREATE
    DATABASE, so no replicas-named schema can stand there."""
    from provisa.federation.replica_target import LOAD_SINGLESTORE_INFILE, SqlAlchemyStoreTarget
    from provisa.federation.sqlalchemy_runtime import SqlAlchemyFederationRuntime

    runtime = SqlAlchemyFederationRuntime(url=_dsn())
    db_name = os.environ["SINGLESTORE_DATABASE"]
    table = "__provisa_ss_replica_build_e2e"
    target = SqlAlchemyStoreTarget(
        runtime._sa, schema=db_name, table=table, columns=_ENGINE_COLUMNS, pk_columns=["id"]
    )
    assert target.load_method == LOAD_SINGLESTORE_INFILE
    _drop(runtime._sa, table, target._build)
    try:
        target._begin()
        target._write(_ENGINE_ROWS[:2])
        target._write(_ENGINE_ROWS[2:])
        target._swap()
        got = _engine_rows(runtime._sa, table)
        assert set(got) == {1, 2, 3}
        assert got[1]["name"] == "tab\tnew\nline\\back"
        assert got[2] == {"name": "", "payload": None}
    finally:
        _drop(runtime._sa, table, target._build)


async def test_engine_runs_a_statement_with_its_values(monkeypatch):
    """REQ-913: SingleStore as the engine: a statement its backend writes runs with its values, one
    used twice and written before the other, beside strings holding the driver's own markers."""
    from provisa.federation.engine import build_engine
    from provisa.federation.native_backend import runtime_args

    monkeypatch.setenv("PROVISA_ENGINE_URL", _dsn())
    backend = build_engine("singlestore").backend
    runtime = backend._new_runtime()
    db_name, table = os.environ["SINGLESTORE_DATABASE"], "__provisa_ss_engine_values_e2e"
    source = f'FROM "{db_name}"."{table}"'
    statements = [
        (
            f'SELECT "id" {source} WHERE "name" = $2 AND "id" > $1 AND "name" <> \'$2 ? %s :1\' '
            'AND "name" LIKE \'%w%\' AND "name" = $2',
            [1, "owl"],
            [2],
        ),
        (f'SELECT "id" {source} WHERE "name" LIKE \'%w%\' ORDER BY "id"', [], [1, 2, 3]),
    ]
    _drop(runtime._sa, table)
    try:
        await runtime.land_table(
            schema=db_name,
            table=table,
            columns=[("id", "integer"), ("name", "varchar")],
            rows=[
                {"id": 1, "name": "owl"},
                {"id": 2, "name": "owl"},
                {"id": 3, "name": "newt"},
                {"id": 4, "name": "cat"},
            ],
            shape="replace",
        )
        got = []
        for sql, values, _ids in statements:
            for terminal in ("run", "run_sync"):
                # Each failure is kept beside the others: one run says what every terminal does.
                try:
                    call = runtime_args(
                        backend.bound_physical(backend.lower_physical(sql, generated=False), values)
                    )
                    result = (
                        await runtime.run(*call) if terminal == "run" else runtime.run_sync(*call)
                    )
                    got.append([int(r[0]) for r in result.rows])
                except Exception as exc:  # noqa: BLE001 -- compared below, never dropped
                    got.append(f"{type(exc).__name__}: {str(exc)[:200]}")
        assert got == [ids for _sql, _values, ids in statements for _ in range(2)]
    finally:
        _drop(runtime._sa, table)
        runtime.close()


def test_a_request_that_ends_early_kills_its_singlestore_statement():
    """REQ-2282, REQ-1905: the engine's statement is killed by its thread on a second connection,
    and the server's own list no longer holds it."""
    import time

    from provisa.core import request_deadline
    from provisa.federation.sqlalchemy_runtime import SqlAlchemyFederationRuntime

    runtime = SqlAlchemyFederationRuntime(url=_dsn())
    try:
        started = time.monotonic()
        with pytest.raises(TimeoutError), request_deadline.within(4):
            list(runtime.run_sync("SELECT SLEEP(60) AS held").iter_rows())
        assert time.monotonic() - started < 30
        ends = time.monotonic() + 10
        listed = (
            "SELECT COUNT(*) FROM information_schema.PROCESSLIST "
            "WHERE INFO LIKE 'SELECT SLEEP(60)%'"
        )
        while (running := list(runtime.run_sync(listed).iter_rows())) != [(0,)]:
            assert time.monotonic() < ends, running
            time.sleep(0.2)
    finally:
        runtime.close()
