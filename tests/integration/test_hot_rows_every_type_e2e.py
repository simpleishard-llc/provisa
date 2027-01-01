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
(REQ-230, REQ-232), on the DuckDB engine and on the PostgreSQL one. Its money and JSON are read over
gRPC, Bolt, SPARQL and Flight SQL as well. Each table is read joined to one of another source, so
the engine runs the read (REQ-236). A money column configured as its plain numeric is money on every
one of them (REQ-2171, REQ-2320)."""

# Requirements: REQ-230, REQ-232, REQ-236, REQ-1867, REQ-1965, REQ-2171, REQ-2320

from __future__ import annotations

import json
import os
import sqlite3
import time
import urllib.parse
import urllib.request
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
#: The columns of each table read over gRPC, Bolt, SPARQL and Flight SQL too: its money and JSON.
_OVER_WIRES = {"typed": ("cjsonb",), "spans": ("cmoney", "cprice", "cjson")}
_PUBLIC_URL = "http://hot-rows.test"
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
        env={"PROVISA_PUBLIC_URL": _PUBLIC_URL},  # what SPARQL's vocabulary is named under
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


def _answers(
    boot: WorkerBoot, worker: Worker, table: str, over_bolt: tuple[int, ...] = (1, 2)
) -> dict[str, Any]:
    """What each surface answers of ``table``. ``over_bolt``: the ids Bolt is to answer."""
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
        "grpc": _over_grpc(boot, table),
        "bolt": _over_bolt(boot, table, over_bolt),
        "sparql": _over_sparql(boot, table),
        "flight": _over_flight_sql(boot, table),
    }


def _over_grpc(boot: WorkerBoot, table: str) -> dict[str, Any]:
    """The rows by the role's published proto, with the row each is joined to: each column's proto
    type and its values."""
    import grpc
    from google.protobuf.descriptor import FieldDescriptor
    from google.protobuf.message_factory import GetMessageClass

    from tests.grpc_proto_client import role_descriptor_pool

    _pool, service = role_descriptor_pool(f"http://127.0.0.1:{boot.ports['http']}", "org_admin")
    (method,) = [
        m
        for m in service.methods
        if m.name.lower().replace("_", "") in (f"query{table}", f"querys{table}")
    ]
    kinds = {
        value: name for name, value in vars(FieldDescriptor).items() if name.startswith("TYPE_")
    }
    asked = GetMessageClass(method.input_type)()
    asked.read_mask.paths.extend(["id", *_OVER_WIRES[table], "label.name"])
    with grpc.insecure_channel(f"127.0.0.1:{boot.ports['grpc']}") as channel:
        call = channel.unary_stream(
            f"/{service.full_name}/{method.name}",
            request_serializer=type(asked).SerializeToString,
            response_deserializer=GetMessageClass(method.output_type).FromString,
        )
        rows = sorted(
            call(asked, metadata=(("x-provisa-role", "org_admin"),), timeout=60),
            key=lambda row: row.id,
        )
    assert [row.label.name for row in rows] == ["one", "two"], rows
    return {
        c: (
            kinds[method.output_type.fields_by_name[c].type],
            [getattr(row, c) if row.HasField(c) else None for row in rows],
        )
        for c in _OVER_WIRES[table]
    }


def _vocabulary(boot: WorkerBoot, table: str) -> tuple[dict, dict[str, str]]:
    """The edge from ``table`` to what it is joined to, as the role's graph names it, and its
    columns' predicates."""
    asked = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}/data/sparql/vocabulary",
        headers={"X-Provisa-Role": "org_admin"},
    )
    with urllib.request.urlopen(asked, timeout=60) as resp:
        told = json.loads(resp.read())
    (edge,) = [
        e
        for e in told["edges"]
        if e["source"].lower().endswith(table) and e["target"].lower().endswith(f"{table}labels")
    ]
    ends = {edge["source"], edge["target"]}
    predicates = {
        p["iri"].rsplit("#", 1)[1]: p["iri"]
        for p in told["predicates"]
        if p.get("label") in ends and (p["label"] == edge["source"] or p["property"] == "name")
    }
    return edge, predicates


def _over_bolt(boot: WorkerBoot, table: str, ids: tuple[int, ...]) -> list[dict]:
    from neo4j import GraphDatabase

    edge, _predicates = _vocabulary(boot, table)
    source, target = ("".join(map(str.title, t.split("_"))) for t in (table, _LABELS[table]))
    values = ", ".join(f"t.{c} AS {c}" for c in _OVER_WIRES[table])
    asked = (
        f"MATCH (t:{source})-[:{edge['type']}]->(l:{target}) "
        f"RETURN t.id AS id, l.name AS name, {values} ORDER BY id"
    )
    address = f"bolt://127.0.0.1:{boot.ports['bolt']}"
    with GraphDatabase.driver(address, auth=("org_admin", "")) as driver:
        with driver.session() as session:
            rows = [r.data() for r in session.run(asked)]  # pyright: ignore[reportArgumentType]
    names = {1: "one", 2: "two"}
    assert [(r["id"], r["name"]) for r in rows] == [(i, names[i]) for i in ids], rows
    return rows


def _over_sparql(boot: WorkerBoot, table: str) -> list[dict]:
    """The rows as SPARQL's JSON results: each value with its datatype, a null left out."""
    edge, predicates = _vocabulary(boot, table)
    values = " ".join(f"OPTIONAL {{ ?t <{predicates[c]}> ?{c} }}" for c in _OVER_WIRES[table])
    asked = (
        f"SELECT * WHERE {{ ?t <{edge['iri']}> ?l . ?l <{predicates['name']}> ?name . {values} }} "
        "ORDER BY ?name"
    )
    request = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}/data/sparql",
        data=urllib.parse.urlencode({"query": asked}).encode(),
        headers={"X-Provisa-Role": "org_admin", "Accept": "application/sparql-results+json"},
    )
    with urllib.request.urlopen(request, timeout=60) as resp:
        rows = json.loads(resp.read())["results"]["bindings"]
    assert [r["name"]["value"] for r in rows] == ["one", "two"], rows
    return [{c: v for c, v in r.items() if c in _OVER_WIRES[table]} for r in rows]


def _over_flight_sql(boot: WorkerBoot, table: str) -> dict[str, Any]:
    """Each column's Arrow type and its values, by a Flight SQL driver."""
    import adbc_driver_flightsql.dbapi as flight_sql

    with (
        flight_sql.connect(
            f"grpc://127.0.0.1:{boot.ports['flight']}",
            db_kwargs={"adbc.flight.sql.rpc.call_header.x-provisa-role": "org_admin"},
        ) as conn,
        conn.cursor() as cursor,
    ):
        columns = ", ".join(f"t.{c}" for c in _OVER_WIRES[table])
        cursor.execute(
            f"SELECT {columns}, l.name FROM sales.{table} t "
            f"JOIN sales.{_LABELS[table]} l ON l.id = t.id ORDER BY t.id"
        )
        read = cursor.fetch_arrow_table()
    assert read["name"].to_pylist() == ["one", "two"], read
    return {c: (str(read.schema.field(c).type), read[c].to_pylist()) for c in _OVER_WIRES[table]}


def _money_and_json(answers: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """What each surface answered of the money and JSON columns, by column and surface: the row that
    holds a value, and, over a wire that says one, the column's type."""
    out: dict[str, dict[str, Any]] = {}
    for table, columns in _OVER_WIRES.items():
        of = answers[table]
        described, rows = of["pgwire"]
        places = {name: at for at, (name, _oid) in enumerate(described)}
        for c in columns:
            nulls = [
                *(of[surface][1][c] for surface in ("sql", "graphql", "bolt")),
                rows[1][places[c]],
                of["sparql"][1].get(c),
                *(of[surface][c][1][1] for surface in ("grpc", "flight")),
            ]
            assert nulls == [None] * len(nulls), (c, nulls)
            literal = of["sparql"][0][c]
            out[c] = {
                **{surface: of[surface][0][c] for surface in ("sql", "graphql", "bolt")},
                "pgwire": (described[places[c]][1], rows[0][places[c]]),
                "sparql": (literal["datatype"].rsplit("#", 1)[1], literal["value"]),
                **{
                    surface: (of[surface][c][0], of[surface][c][1][0])
                    for surface in ("grpc", "flight")
                },
            }
    return out


def _money(number: str, shown: str) -> dict[str, Any]:
    """What each surface answers of a money: its number, but PostgreSQL's own type and text over
    pgwire. Bolt has no decimal and says its digits."""
    return {
        "sql": float(number),
        "graphql": float(number),
        "bolt": number,
        "pgwire": (790, shown),
        "sparql": ("decimal", number),
        "grpc": ("TYPE_STRING", number),
        "flight": ("double", float(number)),
    }


def _json(text: str) -> dict[str, Any]:
    """What each surface answers of a JSON value: the value where the surface has one (SQL over HTTP
    writes a column typed json as its JSON, REQ-1867), or PostgreSQL's text of it."""
    value = json.loads(text)
    return {
        "sql": value,
        "graphql": value,
        "bolt": value,
        "pgwire": (114, value),
        "sparql": ("string", text),
        "grpc": ("TYPE_STRING", json.dumps(value, separators=(",", ":"))),
        "flight": ("string", text),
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
    read = _money_and_json(of_the_source)
    # cmoney is configured as its plain numeric, cprice as money: one answer of either (REQ-2320).
    assert read == {
        "cjsonb": _json(_TYPED["cjsonb"][2]),
        "cmoney": _money("12.34", "$12.34"),
        "cprice": _money("-1234.56", "-$1,234.56"),
        "cjson": _json(_SPANS["cjson"][2]),
    }

    with _booted(engine, threshold=1000) as boot:
        worker = Worker(boot.ports["http"])
        for table in _TABLES:
            _until_hot(boot, worker, table)
        for table in _TABLES:
            assert _answers(boot, worker, table) == of_the_source[table]
        # Changed at the source outside Provisa: what is still answered is the rows held, but over
        # GraphQL, and over Bolt on PostgreSQL, whose reads on the engine are of the sources'
        # current rows (REQ-236, REQ-2404).
        bolt_is_current = engine[0] == "pg"
        for table in _INLINED[engine[0]]:
            _at_the_source(boot, f"DELETE FROM public.{table} WHERE id = 1")
            current = [r for r in of_the_source[table]["graphql"] if r["id"] != 1]
            expected = {**of_the_source[table], "graphql": current}
            if bolt_is_current:
                expected["bolt"] = [r for r in of_the_source[table]["bolt"] if r["id"] != 1]
            over_bolt = (2,) if bolt_is_current else (1, 2)
            assert _answers(boot, worker, table, over_bolt) == expected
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
