# Copyright (c) 2026 Kenneth Stott
# Canary: 7a1e94c5-2b0d-4f68-8e33-d95c06b7a1f2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A small table whose columns are a uuid, a bytea, times and an interval is held hot, and a statement
answers the same over HTTP SQL, GraphQL and pgwire with it held as with the hot tier holding nothing
(REQ-230, REQ-232), on the DuckDB engine and on the PostgreSQL one. Each table is read joined to one
of another source, so the engine runs the read (REQ-236)."""

# Requirements: REQ-230, REQ-232, REQ-236, REQ-1965

from __future__ import annotations

import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest
import sqlalchemy as sa

from tests.integration.cross_worker_evidence import Worker
from tests.integration.test_hot_promotion_pg_engine_e2e import _Postgres
from tests.integration.worker_boot_harness import WorkerBoot, _config, model_settled

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_HOT_WITHIN_S = 30.0
_LABELS_DATABASE = "shop"  # the one _Postgres creates beside the control plane's

#: Each column of ``typed``: its PostgreSQL type, its registered type and its value.
_TYPED = {
    "cuuid": ("uuid", "uuid", "0d6f3b8a-71c4-4e25-9a5e-c2b84f1e7d93"),
    "cbytea": ("bytea", "bytea", "\\x00ff27615c"),
    "ctime": ("time", "time", "01:02:03.000456"),
    "cdate": ("date", "date", "2026-12-24"),
    "ctimestamp": ("timestamp", "timestamp", "2026-12-24 01:02:03.000456"),
    "ctimestamptz": ("timestamptz", "timestamptz", "2026-12-24 01:02:03+02"),
    "cnumeric": ("numeric(20,5)", "numeric(20,5)", "1234567890.12345"),
    "cjsonb": ("jsonb", "json", '{"a": 1.50, "b": [1, null]}'),
}
#: ``spans``: held, and read of its source on DuckDB, which holds neither PostgreSQL's interval nor
#: its money (REQ-2171).
_SPANS = {
    "cinterval": ("interval", "interval", "14 mons 3 days 04:05:06.5"),
    "cmoney": ("money", "numeric(21,4)", "12.34"),
    "cprice": ("money", "money", "-1234.56"),
    "ctimetz": ("timetz", "text", "01:02:03.000456+02"),
    "cjson": ("json", "json", '{"b": 1.50, "a": null}'),
}
_TABLES = {"typed": _TYPED, "spans": _SPANS}
#: What each table is joined to: one of its own, since with it hot a table read of its source is the
#: statement's one source, which is sent straight there and held for nothing (REQ-236).
_LABELS = {table: f"{table}_labels" for table in _TABLES}
_LABEL_ROWS = [
    statement
    for labels in _LABELS.values()
    for statement in (
        f"CREATE TABLE {labels} (id INTEGER PRIMARY KEY, name TEXT)",
        f"INSERT INTO {labels} VALUES (1, 'one'), (2, 'two')",
    )
]
#: The tables a statement is answered from the rows held of, by engine.
_INLINED = {"duckdb": ["typed"], "pg": ["typed", "spans"]}


def _column(name: str, data_type: str) -> dict:
    return {
        "name": name,
        "data_type": data_type,
        "visible_to": ["org_admin"],
        "is_primary_key": name == "id",
    }


def _registered(source: str, schema: str, table: str, columns: dict[str, str]) -> dict:
    return {
        "source_id": source,
        "domain_id": "sales",
        "schema": schema,
        "table": table,
        "columns": [_column(name, data_type) for name, data_type in columns.items()],
    }


@pytest.fixture(params=sorted(_INLINED))
def engine(request) -> Iterator[tuple[str, str, int]]:
    """The engine, and the PostgreSQL of the control plane and the source: for the PostgreSQL
    engine, that server too, which its foreign servers dial at the address the host does."""
    if request.param == "duckdb":
        yield "duckdb", _PG_HOST, _PG_PORT
        return
    server = _Postgres()
    server.start()
    try:
        # In a database of its own: sources of one database are read there, not by the engine.
        with psycopg.connect(server.url(_LABELS_DATABASE), autocommit=True) as conn:
            for statement in _LABEL_ROWS:
                conn.execute(statement)  # pyright: ignore[reportArgumentType]
        yield "pg", "127.0.0.1", server.port
    finally:
        server.stop()


@contextmanager
def _booted(engine: tuple[str, str, int], threshold: int) -> Iterator[WorkerBoot]:
    name, host, port = engine
    boot = WorkerBoot(
        1,
        pg_host=host,
        pg_port=port,
        engine=name,
        app="tests.settled_main:app",  # it says when the model has settled
        extra_config={
            "hot_tables": {"auto_threshold": threshold},
            "tables": [
                *(
                    _registered(
                        "sales-pg",
                        "public",
                        table,
                        {"id": "integer", **{c: ir for c, (_, ir, _v) in columns.items()}},
                    )
                    for table, columns in _TABLES.items()
                ),
                *(
                    _registered(
                        "labels-db",
                        "public" if name == "pg" else "labels",
                        labels,
                        {"id": "integer", "name": "varchar"},
                    )
                    for labels in _LABELS.values()
                ),
            ],
            "relationships": [
                {
                    "id": f"{table}-labels",
                    "source_table_id": table,
                    "target_table_id": _LABELS[table],
                    "source_column": "id",
                    "target_column": "id",
                    "cardinality": "many-to-one",
                    "graphql_alias": "label",
                }
                for table in _TABLES
            ],
        },
    )
    if name == "pg":  # it lands its replicas in the database it runs in
        boot._extra_env["PROVISA_MATERIALIZE_URL"] = (
            f"postgresql://provisa:provisa@{host}:{port}/{boot.database}"
        )
    path = os.path.join(boot.data_dir, "labels.db")
    with sqlite3.connect(path) as conn:
        for statement in _LABEL_ROWS:
            conn.execute(statement)
    conn.close()
    (source,) = _config(host, port, boot.database)["sources"]
    boot._extra_config["sources"] = [
        source,
        source | {"id": "labels-db", "database": _LABELS_DATABASE}
        if name == "pg"
        else {"id": "labels-db", "type": "sqlite", "path": path},
    ]
    boot.create_database()
    try:
        for table, columns in _TABLES.items():
            typed = ", ".join(f"{c} {pg}" for c, (pg, _ir, _v) in columns.items())
            _at_the_source(boot, f"CREATE TABLE public.{table} (id integer PRIMARY KEY, {typed})")
            given = {c: v for c, (_pg, _ir, v) in columns.items()}
            values = ", ".join(f"CAST(:{c} AS {pg})" for c, (pg, _ir, _v) in columns.items())
            _at_the_source(boot, f"INSERT INTO public.{table} VALUES (1, {values})", given)
            _at_the_source(boot, f"INSERT INTO public.{table} (id) VALUES (2)")
        boot.start()
        boot.wait_all_ready(timeout=300)
        # The types first recorded of the sources' columns are a change of the model (REQ-2320),
        # which ends what is held hot: a table held before it is read of its source again.
        model_settled(f"http://127.0.0.1:{boot.ports['http']}")
        yield boot
    finally:
        boot.cleanup()


def _at_the_source(boot: WorkerBoot, sql: str, given: dict | None = None) -> None:
    engine = sa.create_engine(boot.url)
    with engine.begin() as conn:
        conn.execute(sa.text(sql), given or {})
    engine.dispose()


def _sql(table: str) -> str:
    columns = ", ".join(f"t.{c}" for c in ("id", *_TABLES[table]))
    return (
        f"SELECT {columns}, l.name FROM sales.{table} t JOIN sales.{_LABELS[table]} l ON l.id = t.id "
        "ORDER BY t.id"
    )


def _pgwire(boot: WorkerBoot) -> psycopg.Connection:
    return psycopg.connect(
        host="127.0.0.1",
        port=boot.ports["pgwire"],
        user="org_admin",
        password="x",
        dbname="provisa",
        autocommit=True,
    )


def _answers(boot: WorkerBoot, worker: Worker, table: str) -> dict[str, Any]:
    """What each surface answers of ``table``."""
    resp, by_http = worker._post("/data/sql", {"sql": _sql(table)}, {"x-provisa-role": "org_admin"})
    assert resp.status == 200, by_http
    fields = " ".join(("id", *_TABLES[table]))
    by_graphql = worker.data(f"{{ s__{table} {{ {fields} label {{ name }} }} }}", role="org_admin")
    assert "errors" not in by_graphql and "data" in by_graphql, by_graphql
    with _pgwire(boot) as conn:
        cur = conn.execute(_sql(table))  # pyright: ignore[reportArgumentType]
        by_pgwire = [(d.name, d.type_code) for d in cur.description or []], cur.fetchall()
    return {
        "sql": by_http["data"]["sql"],
        "graphql": sorted(by_graphql["data"][f"s__{table}"], key=lambda r: r["id"]),
        "pgwire": by_pgwire,
    }


def _held(worker: Worker) -> set[str]:
    """The tables held hot, less those only named a candidate."""
    listed = worker.admin("{ hotTables { tableName kind } }")["data"]["hotTables"]
    return {t["tableName"] for t in listed if t["kind"] == "hot"}


def _until_hot(boot: WorkerBoot, worker: Worker, table: str) -> None:
    deadline = time.monotonic() + _HOT_WITHIN_S
    while time.monotonic() < deadline:
        _answers(boot, worker, table)
        if table in _held(worker):
            return
        time.sleep(0.2)
    raise AssertionError(
        f"{table} is not hot in {_HOT_WITHIN_S}s: {_held(worker)}\n{boot.log_text()}"
    )


def test_each_type_is_answered_the_same_held_hot_as_read_of_its_source(engine):
    with _booted(engine, threshold=0) as boot:
        worker = Worker(boot.ports["http"])
        of_the_source = {t: _answers(boot, worker, t) for t in _TABLES}
        assert _held(worker) == set()
        worker.conn.close()

    with _booted(engine, threshold=1000) as boot:
        worker = Worker(boot.ports["http"])
        for table in _TABLES:
            _until_hot(boot, worker, table)
        for table in _TABLES:
            assert _answers(boot, worker, table) == of_the_source[table]
        # Changed at the source outside Provisa: what is still answered is the rows held.
        for table in _INLINED[engine[0]]:
            _at_the_source(boot, f"DELETE FROM public.{table} WHERE id = 1")
            assert _answers(boot, worker, table) == of_the_source[table]
        worker.conn.close()


def test_a_json_column_is_json_over_pgwire_whichever_reads_it(engine):
    """REQ-1965: a jsonb column registered as json is json (114) read by the engine, sent straight
    to its source or read of the rows held, its text and its binary form alike."""
    straight = "SELECT cjsonb FROM sales.typed ORDER BY id"
    joined = (
        "SELECT t.cjsonb FROM sales.typed t JOIN sales.typed_labels l ON l.id = t.id ORDER BY t.id"
    )
    with _booted(engine, threshold=1000) as boot:
        with _pgwire(boot) as conn:

            def read(sql: str, binary: bool) -> tuple[int, list]:
                cur = conn.execute(sql, binary=binary)  # pyright: ignore[reportArgumentType, reportCallIssue]
                assert cur.description is not None
                return cur.description[0].type_code, cur.fetchall()

            asked = [(sql, binary) for sql in (joined, straight) for binary in (False, True)]
            answer = (114, [({"a": 1.5, "b": [1, None]},), (None,)])
            assert {a: read(*a) for a in asked} == dict.fromkeys(asked, answer)
            worker = Worker(boot.ports["http"])
            _until_hot(boot, worker, "typed")
            assert {a: read(*a) for a in asked} == dict.fromkeys(asked, answer)
            worker.conn.close()
