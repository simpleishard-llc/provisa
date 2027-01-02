# Copyright (c) 2026 Kenneth Stott
# Canary: 6c1f0d52-8a47-4e0b-9b7e-3f52c86ad714
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404 (amended 2026-12-24, A READ ON ANY ENGINE IS KEPT, DUCKDB FIRST): a read on the DuckDB
engine that runs as one statement is kept for the compiled HTTP adapter. The adapter takes the
request, the caller, the rights and the plan, judges each stored copy and writes the records; the
engine's own driver runs the statement on a thread of the engine's line, and the compiled encoder
writes the engine's Arrow columns, with no Python rows between.

A server of its own on the DuckDB engine. Each request is sent both ways: one with a ``baggage``
header is always Python's (tests/unit/test_http_graphql_adapter.py)."""

# Requirements: REQ-2404

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import psycopg
import pytest

from provisa.compiler.sql_types import ColumnRef
from provisa.compiler.sql_where import timestamp_text
from provisa.core import limits, settings_registry
from provisa.executor.drivers.duckdb_arrow import LOSSLESS_ARROW, engine_rows, written_as_its_rows
from provisa.executor.json_encoders import _encoders, arrow_batches, plan_tuples
from provisa.executor.result import ArrowStreamResult
from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
from tests import source_login
from tests.embedded_pg import PASSWORD, ROLE
from tests.integration.worker_boot_harness import WorkerBoot, _config, kept_reads_settled
from tests.unit.rdflib_writers import rdflib_select
from tests.unit.test_duckdb_arrow_rows import _SHAPES, _VALUES
from tests.unit.test_http_graphql_adapter import (
    _PYTHONS,
    Records,
    _ask,
    _connect,
    _query_log,
    _set,
    _state,
    _until,
    _with_stats,
    made_hot,
    postgres,  # noqa: F401 -- the module's fixture
)
from tests.unit.test_http_sparql_adapter import _BASE
from tests.unit.test_http_sparql_adapter import _ask as _ask_sparql

_ROLES = ["org_admin", "analyst", "masked"]
_BRIEF_TTL = 4
_ROWS = 150_000

_TRIPS = """
CREATE TABLE public.trips (
    id integer PRIMARY KEY, meter bigint, picked_up timestamptz, seen timestamp, day date,
    at time, fare numeric(10, 2), distance double precision, ratio real, shared boolean,
    note text, code uuid, tags jsonb, zone_id integer);
INSERT INTO public.trips VALUES
    (1, 9007199254740993, '2024-01-01 00:00Z', '2024-01-01 00:00', '2024-01-01', '08:30', 10.50,
     1.25, 0.1, true, 'plain', '00000000-0000-0000-0000-000000000007', '{"b": 1.50, "a": [1, null]}', 1),
    (2, -1, '2024-07-01 12:30:45.123456Z', '2024-07-01 12:30:45.5', '1999-12-31', '23:59:59.5',
     0.00, 1e300, 1e30, false, 'é "q" \\ ' || chr(8232), NULL, '"text"', 2),
    (3, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL),
    (4, 0, 'infinity', '-infinity', 'infinity', '00:00', -7.25, 'NaN', '-Infinity', true, '', NULL,
     'null', 1);
"""
_COLUMNS = {
    "id": "integer",
    "meter": "bigint",
    "picked_up": "timestamp with time zone",
    "seen": "timestamp",
    "day": "date",
    "at": "time",
    "fare": "decimal(10,2)",
    "distance": "double",
    "ratio": "real",
    "shared": "boolean",
    "note": "varchar",
    "code": "uuid",
    "tags": "jsonb",
    "zone_id": "integer",
}
_SETUP = f"""
{_TRIPS}
CREATE TABLE public.brief_trips AS SELECT * FROM public.trips;
CREATE TABLE public.broken_trips AS SELECT * FROM public.trips;
CREATE TABLE public.stops (id integer PRIMARY KEY, trip_id integer, place text);
INSERT INTO public.stops VALUES (1, 1, 'a'), (2, 1, 'b'), (3, 2, 'c');
CREATE TABLE public.zones (id integer PRIMARY KEY, name text);
INSERT INTO public.zones VALUES (1, 'north'), (2, 'south');
CREATE TABLE public.many (id integer PRIMARY KEY, label text, "of" integer);
INSERT INTO public.many SELECT i, 'label ' || i, 1 FROM generate_series(1, {_ROWS}) i;
CREATE TABLE public.live_trips AS SELECT id, note, zone_id FROM public.trips;
"""


#: A source of another kind, in a file: no one source answers a join with it.
_PLACES = """
CREATE TABLE live_zones (id INTEGER PRIMARY KEY, name TEXT);
INSERT INTO live_zones VALUES (1, 'north'), (2, 'south');
"""


def _table(
    source: str, name: str, columns: dict[str, str], *, schema: str = "public", **more: Any
) -> dict[str, Any]:
    masks = [
        {"to": ["org_admin", "analyst"], "mask": None},
        {"mask": {"type": "constant", "value": None}},
    ]
    return {
        "source_id": source,
        "domain_id": "sales",
        "schema": schema,
        "table": name,
        "enable_aggregates": True,
        "columns": [
            {
                "name": column,
                "data_type": data_type,
                "visible_to": _ROLES,
                "is_primary_key": column == "id",
                **({"masks": masks} if column == "distance" else {}),
            }
            for column, data_type in columns.items()
        ],
        **more,
    }


def _relationship(at: str, source: str, target: str, on: tuple[str, str], many: str) -> dict:
    return {
        "id": f"{source}-{at}",
        "source_table_id": source,
        "target_table_id": target,
        "source_column": on[0],
        "target_column": on[1],
        "cardinality": many,
        "graphql_alias": at,
    }


@contextmanager
def _launched(postgres: Any, database: str, places: Path) -> Iterator[WorkerBoot]:  # noqa: F811
    with sqlite3.connect(places) as conn:
        conn.executescript(_PLACES)
    conn.close()
    config = _config("127.0.0.1", postgres.port, database)
    sales = config["sources"][0]
    fares = {**sales, "id": "fares-pg", "gql_naming_convention": "hasura-default"}
    copied = {"replicate": 0, "cache_ttl": 3600}
    brief = {"replicate": 0, "cache_ttl": _BRIEF_TTL}
    zones = {"id": "integer", "name": "varchar"}
    boot = WorkerBoot(
        1,
        pg_host="127.0.0.1",
        pg_port=postgres.port,
        pg_user=ROLE,
        pg_password=PASSWORD,
        app="tests.kept_reads_main:app",
        database=database,
        engine="duckdb",
        extra_config={
            "federation_engine": "duckdb",
            "server": {"config_reload_interval": 0.5},
            "sources": [
                sales,
                fares,
                {**fares, "id": "places-pg"},
                {
                    "id": "places-file",
                    "type": "sqlite",
                    "path": str(places),
                    "gql_naming_convention": "hasura-default",
                },
            ],
            "tables": [
                config["tables"][0],
                _table("fares-pg", "trips", _COLUMNS, **copied),
                _table("fares-pg", "brief_trips", _COLUMNS, **brief),
                _table("fares-pg", "broken_trips", _COLUMNS, **brief),
                _table(
                    "fares-pg",
                    "stops",
                    {"id": "integer", "trip_id": "integer", "place": "varchar"},
                    **copied,
                ),
                _table(
                    "fares-pg",
                    "many",
                    {"id": "integer", "label": "varchar", "of": "integer"},
                    **copied,
                ),
                # Each row of ``many`` with every other: 22,500 million rows.
                {
                    "source_id": "__derived__",
                    "domain_id": "sales",
                    "schema": "sales",
                    "table": "pairs",
                    "view_sql": 'SELECT "a"."id", "b"."id" AS "other" FROM "sales"."many" "a" '
                    'JOIN "sales"."many" "b" ON "a"."of" = "b"."of"',
                    "columns": [
                        {"name": n, "data_type": "integer", "visible_to": _ROLES}
                        for n in ("id", "other")
                    ],
                },
                _table("places-pg", "zones", zones, **copied),
                _table(
                    "fares-pg",
                    "live_trips",
                    {"id": "integer", "note": "varchar", "zone_id": "integer"},
                ),
                _table("places-file", "live_zones", zones, schema=places.stem),
            ],
            "relationships": [
                _relationship("zone", "trips", "zones", ("zone_id", "id"), "many-to-one"),
                _relationship("stops", "trips", "stops", ("id", "trip_id"), "one-to-many"),
                _relationship("alike", "many", "many", ("of", "of"), "one-to-many"),
                _relationship("zone", "live_trips", "live_zones", ("zone_id", "id"), "many-to-one"),
            ],
            "roles": [
                {
                    "id": "masked",
                    "description": "Test role.",
                    "capabilities": ["query_development"],
                    "domain_access": ["*"],
                }
            ],
            "rls_rules": [
                {
                    "description": "Test rule.",
                    "table_id": table,
                    "role_id": "masked",
                    "filter": "id <> 2",
                }
                for table in ("trips", "brief_trips", "broken_trips", "live_trips")
            ],
        },
        env={
            "PROVISA_REDIRECT_ENABLED": "false",
            "PROVISA_SOURCE_INDEXES_MINUTES": "1440",
        },
    )
    boot.create_database()
    with psycopg.connect(postgres.dsn(database), autocommit=True) as conn:
        conn.execute(_SETUP.encode())
        for statement in source_login.grant_statements("public"):
            conn.execute(statement)
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        kept_reads_settled(boot)
        yield boot
    finally:
        print(boot.log_text()[-6000:])
        boot.cleanup()
        boot.drop_database()


@pytest.fixture(scope="module")
def server(postgres, tmp_path_factory):  # noqa: F811
    places = tmp_path_factory.mktemp("places") / "places.sqlite"
    with _launched(postgres, "provisa_kept_duckdb", places) as boot:
        yield boot


@pytest.fixture(scope="module")
def records(server):
    return Records(server)


def _until_kept(boot: WorkerBoot, *asked: Any, **how: Any) -> None:
    """Ask until the adapter has answered without a break for longer than the server takes to see
    a write: what the launch still settles ends what was kept before it."""
    since, deadline = None, time.monotonic() + 60
    while since is None or time.monotonic() - since < 1.5:
        served = _state(boot)["served"]
        answer = _ask(boot, *asked, **how)
        assert answer.status == 200, answer
        if _state(boot)["served"] == served:
            since = None
        elif since is None:
            since = time.monotonic()
        assert time.monotonic() < deadline, _state(boot)["why"]
        time.sleep(0.05)


_ALL = " ".join(_COLUMNS)
_LIVE = "{ live_trips(order_by: {id: asc}) { id note zone { name } } }"
READS: dict[str, tuple[str, dict[str, Any] | None, int]] = {
    "every kind of value": (f"{{ trips(order_by: {{id: asc}}) {{ {_ALL} }} }}", None, 1),
    "limited by a variable": (
        "query($n: Int!) { trips(order_by: {id: asc}, limit: $n) { id fare picked_up } }",
        {"n": 2},
        1,
    ),
    "a bound number": (
        "query($id: Int) { trips(where: {id: {_gt: $id}}, order_by: {id: asc}) { id note } }",
        {"id": 1},
        1,
    ),
    "bound text": (
        "query($s: String) { trips(where: {note: {_eq: $s}}) { id note } }",
        {"s": "plain"},
        1,
    ),
    "no row": ("{ trips(where: {id: {_eq: 99}}) { id } }", None, 1),
    "one row by its key": (
        "query($id: Int!) { trips_by_pk(id: $id) { id fare distance } }",
        {"id": 1},
        1,
    ),
    "no row by its key": ("{ trips_by_pk(id: 99) { id } }", None, 1),
    "two roots": (
        "{ a: trips(order_by: {id: asc}) { id } b: zones(order_by: {id: desc}) { name } }",
        None,
        2,
    ),
    "a join of two sources": (
        "{ trips(order_by: {id: asc}) { id fare zone { id name } } }",
        None,
        1,
    ),
    "a nested list": (
        "{ trips(order_by: {id: asc}) { id stops(order_by: {id: asc}) { id place } } }",
        None,
        1,
    ),
    "an aggregate": (
        "{ trips_aggregate { aggregate { count sum { fare meter } max { id ratio } } } }",
        None,
        1,
    ),
    "a join read at its sources": (_LIVE, None, 1),
}


@pytest.mark.parametrize("logged", [True, False], ids=["audited", "not audited"])
@pytest.mark.parametrize("name", READS)
@pytest.mark.parametrize("role", ["analyst", "masked"])
def test_a_kept_read_is_answered_and_recorded_as_python_does(server, records, name, logged, role):
    """The masked role's row rule and mask hold in the kept statement, as in Python's."""
    query, variables, fields = READS[name]
    _query_log(server, logged)
    pythons = _ask(server, query, variables, role=role, **_PYTHONS)
    assert pythons.status == 200, pythons
    body = json.loads(pythons.body)
    assert "errors" not in body, pythons
    if name == "every kind of value":
        masked = role == "masked"
        assert [row["id"] for row in body["data"]["trips"]] == (
            [1, 3, 4] if masked else [1, 2, 3, 4]
        )
        assert (body["data"]["trips"][0]["distance"] is None) == masked
    _until_kept(server, query, variables, role=role)
    records.settled()

    before = _state(server)
    assert _ask(server, query, variables, role=role) == pythons
    after = _state(server)
    assert after["served"] == before["served"] + 1
    assert after["duckdb_runs"] == before["duckdb_runs"] + fields  # the engine's driver ran each
    if logged:
        kept = records.take(fields + 1)
        _ask(server, query, variables, role=role, **_PYTHONS)
        assert kept == records.take(fields + 1)
    else:
        _ask(server, query, variables, role=role, **_PYTHONS)
        assert records.rest() == []


def test_a_kept_join_of_tables_made_hot_stays_the_adapters(server, records):
    """REQ-236: a statement of another surface has the engine hold both tables of the join in
    memory. The GraphQL read keeps its compiled route and its sources' current rows, before and
    after, and Python answers it the same."""
    _query_log(server, True)
    _until_kept(server, _LIVE)
    made_hot(
        server,
        records,
        "SELECT t.id, z.name FROM sales.live_trips t JOIN sales.live_zones z "
        "ON z.id = t.zone_id ORDER BY t.id",
        {"live_trips", "live_zones"},
    )
    pythons = _ask(server, _LIVE, **_PYTHONS)
    its = records.take(2)
    assert not [r for r in its if "in_memory" in (r["data_age"] or {})]
    _until_kept(server, _LIVE)
    records.settled()
    served = _state(server)["served"]
    assert _ask(server, _LIVE) == pythons
    assert _state(server)["served"] == served + 1
    assert records.take(2) == its


@pytest.mark.parametrize("name", ["every kind of value", "a join of two sources", "an aggregate"])
def test_a_kept_reads_query_stats_are_pythons(server, name):
    query, variables, _ = READS[name]
    pythons = _with_stats(server, query, variables, **_PYTHONS)
    _until_kept(server, query, variables)
    served = _state(server)["served"]
    assert _with_stats(server, query, variables) == pythons
    assert _state(server)["served"] == served + 1


def test_a_bound_variables_other_values_are_the_same_reads(server):
    query, _, _ = READS["a bound number"]
    _until_kept(server, query, {"id": 1})
    for value in (0, 2, 3, 99, None):
        served = _state(server)["served"]
        kept = _ask(server, query, {"id": value})
        assert value is None or _state(server)["served"] == served + 1
        assert kept == _ask(server, query, {"id": value}, **_PYTHONS)


@pytest.mark.parametrize("sent", ["2024-01-01T00:00:00Z", "2024-07-01 08:30:45.123456-04:00"])
def test_a_bound_instant_is_read_as_python_reads_it(server, sent):
    query = (
        "query($t: DateTime!) { trips(where: {picked_up: {_lte: $t}}, order_by: {id: asc}) { id } }"
    )
    pythons = _ask(server, query, {"t": sent}, **_PYTHONS)
    assert json.loads(pythons.body)["data"]["trips"], pythons
    _until_kept(server, query, {"t": sent})
    assert _ask(server, query, {"t": sent}) == pythons


def test_an_answer_of_several_batches_is_sent_as_it_is_read(server, records):
    """More rows than one of the engine's batches holds."""
    _query_log(server, True)
    _set(server, limits__default_row_limit=2 * _ROWS)
    try:
        query = f"{{ many(order_by: {{id: asc}}, limit: {_ROWS}) {{ id label }} }}"
        pythons = _ask(server, query, role="org_admin", **_PYTHONS)
        assert len(json.loads(pythons.body)["data"]["many"]) == _ROWS
        _until_kept(server, query, role="org_admin")
        records.settled()
        kept = _ask(server, query, role="org_admin")
        assert (kept.status, kept.body) == (pythons.status, pythons.body)
        its = records.take(2)
        _ask(server, query, role="org_admin", **_PYTHONS)
        assert its == records.take(2)
    finally:
        _set(server, limits__default_row_limit=None)


def test_a_sparql_answer_of_several_batches_is_streamed_as_rdflib_writes_it(server, records):
    """REQ-2194: DuckDB's own batches, the rest of them read after the answer has begun, and one
    record of the read."""
    query = (
        f"PREFIX m: <{_BASE}/vocab/sales/many#> "
        f"SELECT ?m ?label WHERE {{ ?m m:id ?id ; m:label ?label }} ORDER BY ?id LIMIT {_ROWS}"
    )
    _query_log(server, True)
    _set(server, limits__default_row_limit=2 * _ROWS, server__public_url=_BASE)
    try:
        records.settled()
        answer = _ask_sparql(server, query, role="org_admin", accept="text/csv", **_PYTHONS)
        [record] = records.take(1)
    finally:
        _set(server, limits__default_row_limit=None, server__public_url=None)
    assert answer.status == 200, answer.body[:500]
    assert ("transfer-encoding", "chunked") in answer.headers
    assert (record["status_code"], record["route"], record["row_count"]) == (200, "engine", _ROWS)
    solutions = [
        {"m": {"iri": f"{_BASE}/id/sales/many/{i}"}, "label": {"literal": f"label {i}"}}
        for i in range(1, _ROWS + 1)
    ]
    assert answer.body == rdflib_select(["m", "label"], solutions, _BASE, "csv")


def test_a_row_limit_that_cuts_the_answer_is_told_as_python_tells_it(server):
    _set(server, limits__default_row_limit=2)
    try:
        query = "{ trips(order_by: {id: asc}) { id note } }"
        pythons = _ask(server, query, **_PYTHONS)
        assert len(json.loads(pythons.body)["data"]["trips"]) == 2, pythons
        _until(lambda: _asked_twice(server, query) == [pythons, pythons])
    finally:
        _set(server, limits__default_row_limit=None)


def _asked_twice(boot: WorkerBoot, query: str) -> list[Any]:
    return [_ask(boot, query) for _ in range(2)]


def _built(records: Records) -> str:
    [replica] = records.take(2)[0]["data_age"]["replicas"]
    return replica["built_at"]


def test_a_refresh_ends_no_kept_read_and_the_next_one_reads_the_new_copy(server, records, postgres):  # noqa: F811
    query = "{ brief_trips(order_by: {id: asc}, limit: 1) { id note } }"
    _query_log(server, True)
    _until_kept(server, query)
    with psycopg.connect(postgres.dsn(server.database), autocommit=True) as conn:
        conn.execute("UPDATE public.brief_trips SET note = 'written since' WHERE id = 1")
    deadline = time.monotonic() + 60
    while True:
        records.settled()
        served = _state(server)["served"]
        kept = _ask(server, query)
        by_adapter = _state(server)["served"] == served + 1
        built = _built(records)
        pythons = _ask(server, query, **_PYTHONS)
        if by_adapter and b"written since" in kept.body and _built(records) == built:
            assert kept == pythons
            return
        assert time.monotonic() < deadline, _state(server)
        time.sleep(0.1)


def test_an_old_copy_whose_refresh_failed_is_answered_with_its_warning(server, postgres):  # noqa: F811
    """REQ-860, REQ-1350."""
    query = "{ broken_trips(order_by: {id: asc}) { id note } }"
    _set(server, replication__retry_interval=600, replication__retry_interval_max=600)
    _until_kept(server, query)
    with psycopg.connect(postgres.dsn(server.database), autocommit=True) as conn:
        conn.execute("ALTER TABLE public.broken_trips RENAME TO gone_trips")
        try:
            deadline = time.monotonic() + 60
            while b"old_copy_served" not in _ask(server, query, **_PYTHONS).body:
                assert time.monotonic() < deadline
                time.sleep(0.2)
            _until_kept(server, query)
            served = _state(server)["served"]
            kept = _ask(server, query)
            assert _state(server)["served"] == served + 1
            assert b"old_copy_served" in kept.body
            assert kept == _ask(server, query, **_PYTHONS)
        finally:
            conn.execute("ALTER TABLE public.gone_trips RENAME TO broken_trips")
            _set(server, replication__retry_interval=1, replication__retry_interval_max=1)


def test_the_engines_failure_is_answered_as_python_answers_it(server, records, postgres):  # noqa: F811
    """The adapter hands the request over with the failure it met, and Python raises that one: the
    statement is not run again."""
    _query_log(server, True)
    _until_kept(server, _LIVE)
    with psycopg.connect(postgres.dsn(server.database), autocommit=True) as conn:
        conn.execute("ALTER TABLE public.live_trips RENAME TO trips_away")
        try:
            records.settled()
            runs = _state(server)["duckdb_runs"]
            failed = _ask(server, _LIVE)
            assert _state(server)["duckdb_runs"] == runs + 1
            kept = records.rest()
            records.settled()
            pythons = _ask(server, _LIVE, **_PYTHONS)
            its = records.rest()
        finally:
            conn.execute("ALTER TABLE public.trips_away RENAME TO live_trips")
    assert failed.status == pythons.status == 500
    assert failed == pythons
    assert [r["status_code"] for r in kept] == [r["status_code"] for r in its] != []
    assert _ask(server, _LIVE).status == 200


#: The engine joins each of ``n`` rows with every one of the table and answers one row: at ``_ROWS``
#: of them it takes far longer than any request here waits.
_JOINED = "query($n: Int!) { s__pairs(where: {id: {lte: $n}}, order_by: {other: desc}, limit: 1) { other } }"


def test_a_kept_read_ends_at_the_requests_deadline_as_python_ends_it(server, records):
    _query_log(server, True)
    _until_kept(server, _JOINED, {"n": 1})  # its copy is built, which may take a request longer
    _set(server, limits__request_timeout=2)
    try:
        _until_kept(server, _JOINED, {"n": 1})
        records.settled()
        runs = _state(server)["duckdb_runs"]
        start = time.monotonic()
        late = _ask(server, _JOINED, {"n": _ROWS})
        assert 1.5 < time.monotonic() - start < 10
        _until(lambda: _state(server)["duckdb_running"] == 0)
        assert _state(server)["duckdb_runs"] == runs + 1
        kept = records.rest()
        records.settled()
        pythons = _ask(server, _JOINED, {"n": _ROWS}, **_PYTHONS)
        assert late.status == 504
        assert late == pythons
        told = ("status_code", "table_names", "query_hash", "enforced", "sources")
        pythons_rows = records.rest()
        # One record each, the request's: a failure here shows what else was recorded.
        assert (len(kept), len(pythons_rows)) == (1, 1), (kept, pythons_rows)
        [its], [pythons_own] = kept, pythons_rows
        assert {k: its[k] for k in told} == {k: pythons_own[k] for k in told}
        assert its["status_code"] == 504
        assert _ask(server, _JOINED, {"n": 1}).status == 200
    finally:
        _set(server, limits__request_timeout=None)


def test_a_client_that_leaves_ends_its_kept_reads_statement(server):
    _until_kept(server, _JOINED, {"n": 1})
    body = json.dumps({"query": _JOINED, "variables": {"n": _ROWS}}).encode()
    with _connect(server) as sock:
        sock.sendall(
            b"POST /data/graphql HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Provisa-Role: analyst\r\n"
            b"Content-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\n\r\n".encode()
            + body
        )
        _until(lambda: _state(server)["duckdb_running"] == 1)
        time.sleep(0.5)
        assert _state(server)["duckdb_running"] == 1
    left = time.monotonic()
    _until(lambda: _state(server)["duckdb_running"] == 0)
    assert time.monotonic() - left < 5
    time.sleep(1)
    assert _state(server)["duckdb_running"] == 0  # nor one Python began for the client gone
    assert _ask(server, _JOINED, {"n": 1}).status == 200


def test_a_client_that_leaves_at_any_moment_leaves_no_statement_running(server):
    """The request of a client that left is handed to Python, which may begin the statement again just
    as it hears that the client is gone: DuckDB clears the interrupt sent then as it begins."""
    _until_kept(server, _JOINED, {"n": 1})
    body = json.dumps({"query": _JOINED, "variables": {"n": _ROWS}}).encode()
    for i in range(20):
        with _connect(server) as sock:
            sock.sendall(
                b"POST /data/graphql HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Provisa-Role: analyst\r\n"
                b"Content-Type: application/json\r\n"
                + f"Content-Length: {len(body)}\r\n\r\n".encode()
                + body
            )
            _until(lambda: _state(server)["duckdb_running"] == 1)
            time.sleep(i * 0.02)
        _until(lambda: _state(server)["duckdb_running"] == 0)
    assert _ask(server, _JOINED, {"n": 1}).status == 200


def test_more_requests_than_the_line_has_threads_are_all_answered(server):
    """A run no thread takes waits, as a request of Python's does."""
    query, variables, _ = READS["a join of two sources"]
    _until_kept(server, query, variables)
    pythons = _ask(server, query, variables, **_PYTHONS)
    served = _state(server)["served"]
    with ThreadPoolExecutor(16) as many:
        answers = list(many.map(lambda _: _ask(server, query, variables), range(400)))
    assert all(answer == pythons for answer in answers)
    assert _state(server)["served"] - served >= 380


def test_a_change_of_the_request_threads_keeps_the_reads_anew(server):
    query, variables, _ = READS["a bound number"]
    _until_kept(server, query, variables)
    pythons = _ask(server, query, variables, **_PYTHONS)
    _set(server, concurrency__request_threads=2)
    try:
        assert _ask(server, query, variables) == pythons
        _until_kept(server, query, variables)
        assert _ask(server, query, variables) == pythons
    finally:
        _set(server, concurrency__request_threads=None)


# -- the bytes of each kind of value -----------------------------------------------------------------

_MORE_VALUES = {
    "real_third": "0.1::FLOAT",
    "real_exponent": "1e30::FLOAT",
    "nan": "'NaN'::DOUBLE",
    "infinity": "'-Infinity'::DOUBLE",
    "negative_zero": "'-0'::DOUBLE",
    "double_exponent": "1e300::DOUBLE",
    "double_whole": "3.0::DOUBLE",
    "bigint": "9007199254740993::BIGINT",
    "date_bc": "'0044-03-15 (BC)'::DATE",
    "date_infinity": "'infinity'::DATE",
    "date_far": "'12024-01-01'::DATE",
    "timestamp_bc": "'0044-03-15 (BC) 01:02:03'::TIMESTAMP",
    "timestamp_infinity": "'infinity'::TIMESTAMP",
    "timestamptz_infinity": "'-infinity'::TIMESTAMPTZ",
    "interval": "INTERVAL '1 year 2 months 3 days 04:05:06.5'",
    "json_text": '\'{"b": 1.50, "a": [1, null]}\'::JSON',
    "text": "'é\u2028\"\\'",
    "empty_list": "[]::INTEGER[]",
}


@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize("kind", [*_VALUES, *_MORE_VALUES])
def test_the_engines_columns_are_written_as_pythons_rows(kind, shape):
    """The field's bytes of the engine's Arrow columns, where ``written_as_its_rows`` says so, are
    those of the rows Python's own path writes; the reader writes any other from the rows."""
    con = duckdb.connect()
    try:
        con.execute(LOSSLESS_ARROW)
        value = {**_VALUES, **_MORE_VALUES}[kind]
        relation = con.sql(f"SELECT {_SHAPES[shape].format(v=value)} AS v FROM range(3)")
        kinds = [str(column[1]) for column in relation.description]
        batches = list(relation.to_arrow_reader(1024))
    finally:
        con.close()
    if not written_as_its_rows(batches[0].schema):
        assert kind.startswith(("real", "time_ns"))
        return
    rows = _encoders().RowBatches([engine_rows(batch) for batch in batches], kinds)

    def written(source: Any) -> bytes:
        writer = _encoders().graphql.open_field(
            plan_tuples([ColumnRef(None, "v", "v", None)], "duckdb"), None
        )
        return writer.push(source) + writer.finish()[0]

    assert written(arrow_batches(batches)) == written(rows)


@pytest.mark.parametrize(
    "sent",
    [
        "2024-01-01T10:00:00",
        "2024-01-01T10:00:00.123456",
        "2024-01-01T10:00:00Z",
        "2024-01-01T10:00:00+02:00",
        "2024-01-01T10:00:00.5-0730",
        "2024-01-01T10:00",
    ],
)
@pytest.mark.parametrize("zone", ["UTC", "America/New_York"])
def test_duckdb_reads_an_instant_alike_with_a_t_or_a_space(sent, zone):
    """A kept read binds the value as it was sent; Python's binds it with a space for its 'T'."""
    con = duckdb.connect()
    try:
        con.execute(f"SET TimeZone = '{zone}'")
        for kind in ("TIMESTAMP", "TIMESTAMPTZ"):
            read = f"SELECT CAST(CAST(? AS {kind}) AS VARCHAR)"
            as_sent = con.execute(read, [sent]).fetchall()
            assert as_sent == con.execute(read, [timestamp_text(sent)]).fetchall()
    finally:
        con.close()


# -- what the engine leaves to Python ----------------------------------------------------------------


class _Runtime:
    set_aside_read = DuckDBFederationRuntime.set_aside_read

    def __init__(self) -> None:
        self._dbx_relations: dict[tuple[str, str, str], Any] = {}
        self._unreachable: dict[str, str] = {}
        self._remote_tables: dict[tuple[str, str, str], tuple[str, str, str]] = {}
        self.ran = 0

    def drive_kept_reads(self, _connections: int) -> None:
        pass

    def run_kept(self, _statement: Any) -> ArrowStreamResult:
        self.ran += 1
        import pyarrow as pa

        schema = pa.schema([("a", pa.int32())])
        return ArrowStreamResult(schema, [], ["INTEGER"], to_rows=engine_rows)


@pytest.fixture
def backend(monkeypatch):
    from provisa.federation.duckdb_backend import DuckDBBackend

    built = DuckDBBackend(SimpleNamespace(name="duckdb", dialect="duckdb"))
    built._runtime = _Runtime()
    monkeypatch.setattr(built, "_covers", lambda _registry: True)
    monkeypatch.setattr(built, "_runtime_for", lambda _state: built._runtime)
    return built


def _statement(sql: str = "SELECT a FROM cat.s.t") -> Any:
    import sqlglot

    from provisa.transpiler.bind_style import QMARK
    from provisa.transpiler.transpile import Lowered

    return Lowered(sqlglot.parse_one(sql, dialect="duckdb"), "duckdb").bound(QMARK, [])


def _aside(backend: Any) -> None:
    backend._runtime._unreachable["raw_cat"] = "ATTACH"
    backend._runtime._remote_tables["cat", "s", "t"] = ("raw_cat", "s", "t")


def _live(backend: Any) -> None:
    backend._runtime._dbx_relations["cat", "s", "t"] = object()


def _unattached(backend: Any) -> None:
    backend._failed[("cat", "s1", "s", "t")] = "offline"


@pytest.mark.parametrize("left", [_aside, _live, _unattached])
def test_a_statement_something_is_done_for_first_is_pythons(backend, left: Callable[[Any], None]):
    state = SimpleNamespace()
    assert backend.kept_read(state, _statement()) is not None
    left(backend)
    assert backend.kept_read(state, _statement()) is None
    assert backend._runtime.ran == 1
    assert backend.kept_read(state, _statement("SELECT a FROM other.s.t")) is not None


def test_a_read_of_a_relation_refreshed_first_is_not_kept(backend):
    tree = _statement().lowered
    assert backend.keeps(SimpleNamespace(), tree)
    _live(backend)
    assert not backend.keeps(SimpleNamespace(), tree)


def test_the_engines_line_is_one_until_its_runtime_or_a_setting_changes(backend, monkeypatch):
    state = SimpleNamespace()
    line = backend.kept_line(state)
    assert backend.kept_line(state) is line and line.is_connected
    assert line.pool_max == settings_registry.value("concurrency.request_threads")
    assert line._ACQUIRE_TIMEOUT == limits.longest_request_timeout()
    monkeypatch.setattr(limits, "longest_request_timeout", lambda: 7.0)
    second = backend.kept_line(state)
    assert second is not line and second.is_connected and not line.is_connected
    backend._runtime = _Runtime()
    assert not second.is_connected
    assert backend.kept_line(state).is_connected
